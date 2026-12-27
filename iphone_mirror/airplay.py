"""AirPlay screen-mirroring receiver: RTSP control connection and session setup."""
import asyncio
import concurrent.futures
import hashlib
import logging
import math
import plistlib
import re
import secrets
import struct
import threading
import time
import unicodedata

from . import discovery, net
from .audio import AudioStream, Player
from .fairplay import FairPlay
from .pairing import PairingSession, PinSetup, ServerIdentity, WrongPin
from .record import Recorder
from .video import MirrorStream, VideoDecoder

log = logging.getLogger(__name__)

SERVER = f"AirTunes/{discovery.SRCVERS}"
NTP_EPOCH = 2208988800
MAX_RTSP_BODY = 1 << 20  # 1 MiB cap for RTSP request bodies


def _bplist(obj) -> bytes:
    return plistlib.dumps(obj, fmt=plistlib.FMT_BINARY, sort_keys=False)


def clean_id(device_id) -> str:
    """One spelling for a device ID, from the network or from a settings.json edited by hand."""
    return str(device_id or "").strip().upper()[:64]


PIN_S = 120  # how long a code is good
PIN_TRIES, PIN_PAUSE_S = 5, 300  # after so many wrong codes in a row, none for a while
ADDRESS_CHECK_S = 10  # how soon the iPhone finds this PC again after its address changed


def clean_name(name) -> str:
    """One spelling for the name of an iPhone, over AirPlay and from its own connection."""
    name = re.sub("[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", str(name or ""))  # they turn text around, to look like another
    return " ".join(unicodedata.normalize("NFC", name).split())[:64]


class DeviceDenied(Exception):
    """The iPhone is not on the user's list of allowed devices."""


class Request:
    def __init__(self, method, url, protocol, headers, body):
        self.method, self.url, self.protocol = method, url, protocol
        self.headers = headers  # lower-case keys
        self.body = body

    def header(self, name, default=None):
        return self.headers.get(name.lower(), default)


class Response:
    def __init__(self, status=200, reason="OK"):
        self.status, self.reason = status, reason
        self.headers = []
        self.body = b""
        self.close = False

    def set(self, body: bytes, content_type: str):
        self.body = body
        self.headers.append(("Content-Type", content_type))


class _TimingProto(asyncio.DatagramProtocol):
    def datagram_received(self, data, addr):
        pass  # replies are not needed: we render as soon as frames arrive


class TimingSender:
    """Sends NTP timing requests to the client like an Apple TV does."""

    def __init__(self):
        self.transport = None
        self.task = None
        self.port = 0

    async def start(self, remote_ip, remote_port):
        loop = asyncio.get_running_loop()
        self.transport, _ = await loop.create_datagram_endpoint(_TimingProto, local_addr=(net.BIND_HOST, 0))
        self.port = self.transport.get_extra_info("sockname")[1]
        if remote_port:
            self.task = asyncio.create_task(self._loop((remote_ip, remote_port)))
        return self.port

    async def _loop(self, addr):
        try:
            while True:
                now = time.time() + NTP_EPOCH
                sec = int(now)
                frac = int((now - sec) * (1 << 32)) & 0xFFFFFFFF
                pkt = bytes([0x80, 0xD2, 0x00, 0x07]) + bytes(20) + struct.pack(">II", sec, frac)
                self.transport.sendto(pkt, addr)
                await asyncio.sleep(3)
        except asyncio.CancelledError:
            pass

    def stop(self):
        if self.task:
            self.task.cancel()
        if self.transport:
            self.transport.close()


class Connection:
    def __init__(self, receiver, reader, writer):
        self.rx = receiver
        self.reader, self.writer = reader, writer
        peer = writer.get_extra_info("peername") or ("?", 0)
        self.remote_ip = peer[0]
        self.pairing = PairingSession(receiver.identity)
        self.pin_setup = None
        self.fairplay = FairPlay()
        self.aeskey = None
        self.aesiv = None
        self.timing = None
        self.mirror = None
        self.audio = None
        self.client_name = None
        self.sent_name = None  # what the iPhone itself said, None if nothing
        self.device_id = ""
        self.volume_db = 0.0

    # ---------------------------------------------------------------- I/O
    async def serve(self):
        log.info("connection from %s", self.remote_ip)
        try:
            while True:
                req = await self._read_request()
                if req is None:
                    break
                resp = await self._dispatch(req)
                await self._write(req, resp)
                if resp.close:
                    break
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        except Exception:
            log.exception("connection error")
        finally:
            await self.cleanup()
            self.writer.close()
            log.info("connection from %s closed", self.remote_ip)

    async def _read_request(self):
        try:
            head = await self.reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            return None
        lines = head.decode("utf-8", "replace").split("\r\n")
        parts = lines[0].split(" ")
        if len(parts) < 3:
            return None
        method, url, protocol = parts[0], parts[1], parts[2]
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        raw_len = headers.get("content-length", "0") or "0"
        try:
            n = int(raw_len)
        except ValueError:
            log.warning("invalid Content-Length %r from %s", raw_len, self.remote_ip)
            return None
        if n < 0 or n > MAX_RTSP_BODY:
            log.warning("rejected Content-Length %d from %s", n, self.remote_ip)
            return None
        body = await self.reader.readexactly(n) if n else b""
        return Request(method, url, protocol, headers, body)

    async def _write(self, req: Request, resp: Response):
        out = [f"{req.protocol} {resp.status} {resp.reason}"]
        cseq = req.header("CSeq")
        if cseq is not None:
            out.append(f"CSeq: {cseq}")
        out.append(f"Server: {SERVER}")
        for k, v in resp.headers:
            out.append(f"{k}: {v}")
        out.append(f"Content-Length: {len(resp.body)}")
        self.writer.write(("\r\n".join(out) + "\r\n\r\n").encode() + resp.body)
        await self.writer.drain()

    async def _dispatch(self, req: Request) -> Response:
        path = req.url.split("?")[0]
        if req.method == "POST" and path == "/feedback":
            log.debug("%s %s", req.method, req.url)
        else:
            log.info("%s %s (%d bytes)", req.method, req.url, len(req.body))
        resp = Response()
        try:
            if req.method == "GET" and path == "/info":
                self.on_info(req, resp)
            elif req.method == "POST" and path == "/pair-setup":
                resp.set(self.pairing.pair_setup(req.body), "application/octet-stream")
            elif req.method == "POST" and path == "/pair-pin-start":
                self.rx.new_pin()
            elif req.method == "POST" and path == "/pair-setup-pin":
                self.on_pair_setup_pin(req, resp)
            elif req.method == "POST" and path == "/pair-verify":
                resp.set(self.pairing.pair_verify(req.body), "application/octet-stream")
            elif req.method == "POST" and path == "/fp-setup":
                self.on_fp_setup(req, resp)
            elif req.method == "OPTIONS":
                resp.headers.append(("Public", "SETUP, RECORD, FLUSH, TEARDOWN, OPTIONS, GET_PARAMETER, SET_PARAMETER"))
            elif req.method == "SETUP":
                await self.on_setup(req, resp)
            elif req.method == "GET_PARAMETER":
                self.on_get_parameter(req, resp)
            elif req.method == "SET_PARAMETER":
                self.on_set_parameter(req)
            elif req.method == "RECORD":
                resp.headers.append(("Audio-Latency", "11025"))
                resp.headers.append(("Audio-Jack-Status", "connected; type=analog"))
            elif req.method == "FLUSH":
                if self.audio:
                    self.audio.flush()
            elif req.method == "TEARDOWN":
                await self.on_teardown(req, resp)
            elif req.method == "POST" and path in ("/feedback", "/audioMode"):
                pass
            else:
                log.warning("unhandled request %s %s", req.method, req.url)
        except DeviceDenied:
            resp = Response(403, "Forbidden")
            resp.close = True
        except WrongPin:
            self.pin_setup = None
            log.warning("%s: wrong code", self.remote_ip)
            self.rx.pin_answered(False)
            resp = Response(470, "Client Authentication Failure")
        except Exception as e:
            log.exception("error handling %s %s", req.method, req.url)
            resp = Response(500, "Internal Server Error")
            if isinstance(e, ValueError):
                resp = Response(400, "Bad Request")
        return resp

    # ---------------------------------------------------------------- handlers
    def on_info(self, req, resp):
        rx = self.rx
        ct = req.header("Content-Type") or ""
        res = {}
        if "application/x-apple-binary-plist" in ct and req.body:
            try:
                q = plistlib.loads(req.body).get("qualifier") or []
            except Exception:
                q = []
            if "txtAirPlay" in q:
                res["txtAirPlay"] = discovery.txt_bytes(discovery.airplay_txt(rx.settings, rx.pk_hex))
            if "txtRAOP" in q:
                res["txtRAOP"] = discovery.txt_bytes(discovery.raop_txt(rx.settings, rx.pk_hex))
        if not ct:
            s = rx.settings
            res.update(
                {
                    "deviceID": s.device_id,
                    "macAddress": s.device_id,
                    "pk": rx.identity.public,
                    "features": discovery.FEATURES,
                    "name": s["name"],
                    "pi": discovery.PI,
                    "vv": 2,
                    "statusFlags": 68,
                    "keepAliveLowPower": True,
                    "sourceVersion": discovery.SRCVERS,
                    "keepAliveSendStatsAsBody": True,
                    "model": discovery.MODEL,
                }
            )
            if req.header("CSeq") is not None:
                res.update(
                    {
                        "initialVolume": 0.0,
                        "audioLatencies": [
                            {"type": 100, "inputLatencyMicros": 0, "audioType": "default", "outputLatencyMicros": False},
                            {"type": 101, "audioType": "default", "inputLatencyMicros": 0, "outputLatencyMicros": False},
                        ],
                        "audioFormats": [
                            {"audioOutputFormats": 0x3FFFFFC, "type": 100, "audioInputFormats": 0x3FFFFFC},
                            {"audioOutputFormats": 0x3FFFFFC, "type": 101, "audioInputFormats": 0x3FFFFFC},
                        ],
                        "displays": [
                            {
                                "uuid": "e0ff8a27-6738-3d56-8a16-cc53aacee925",
                                "widthPhysical": 0,
                                "heightPhysical": 0,
                                "width": int(s["width"]),
                                "height": int(s["height"]),
                                "widthPixels": int(s["width"]),
                                "heightPixels": int(s["height"]),
                                "rotation": False,
                                "refreshRate": 1.0 / int(s["fps"]),
                                "maxFPS": int(s["fps"]),
                                "overscanned": False,
                                "features": 14,
                            }
                        ],
                    }
                )
        resp.set(_bplist(res), "application/x-apple-binary-plist")

    def on_pair_setup_pin(self, req, resp):
        plist = plistlib.loads(req.body)
        if "method" in plist:
            self.pin_setup = PinSetup(self.rx.identity, self.rx.take_pin(), str(plist["user"]))
            res = self.pin_setup.hello()
        elif self.pin_setup is None:
            raise DeviceDenied
        elif "proof" in plist:
            res = self.pin_setup.check(plist["pk"], plist["proof"])
        else:
            key, res = self.pin_setup.finish(plist["epk"], plist["authTag"])
            self.rx.pair_device(key.hex(), self.pin_setup.user)
            self.pin_setup = None
            self.rx.pin_answered(True)
        resp.set(_bplist(res), "application/x-apple-binary-plist")

    def on_fp_setup(self, req, resp):
        if len(req.body) == 16:
            if req.body[4] != 0x03:
                log.error("unsupported FairPlay version %d", req.body[4])
                resp.status, resp.reason = 501, "Not Implemented"
                return
            resp.set(self.fairplay.setup(req.body), "application/octet-stream")
        elif len(req.body) == 164:
            resp.set(self.fairplay.handshake(req.body), "application/octet-stream")
        else:
            raise ValueError("invalid fp-setup length")

    def _mirror_event(self, event, **info):
        if event == "mirror_stopped":
            if self.rx._mirror_owner is not self:
                return
            self.rx.decoder.reset()
        self.rx.emit(event, **info)

    async def on_setup(self, req, resp):
        rx = self.rx
        plist = plistlib.loads(req.body) if req.body else {}
        out = {}
        if "ekey" in plist and "eiv" in plist:
            # both come from the network and end up in the UI and in settings.json
            self.sent_name = clean_name(plist.get("name")) or None
            self.client_name = self.sent_name or "iPhone"
            self.device_id = clean_id(plist.get("deviceID"))
            key = self.pairing.client_key
            if not rx.is_allowed(self.device_id, key):
                log.warning("refused %s (%s, %s): not an allowed device",
                            self.client_name, self.device_id or "no ID", self.remote_ip)
                rx.emit("device_denied", name=self.client_name, id=self.device_id)
                raise DeviceDenied
            if key in rx._keys():
                rx.pair_device(key, self.device_id, self.client_name)
            log.info("SETUP from %s (%s, %s)", self.client_name, plist.get("model"), plist.get("osVersion"))
            rx.emit("connecting", name=self.client_name, ip=self.remote_ip, model=plist.get("model") or "",
                    os=plist.get("osVersion") or "")
            loop = asyncio.get_running_loop()
            aeskey = await loop.run_in_executor(None, self.fairplay.decrypt, plist["ekey"])
            if self.pairing.ecdh_secret is not None:
                aeskey = hashlib.sha512(aeskey + self.pairing.ecdh_secret).digest()[:16]
            self.aeskey, self.aesiv = aeskey, plist["eiv"]
            if self.timing:
                self.timing.stop()
            self.timing = TimingSender()
            tport = await self.timing.start(self.remote_ip, int(plist.get("timingPort") or 0))
            out["timingPort"] = tport
            out["eventPort"] = 0
        streams = plist.get("streams")
        if streams:
            if self.aeskey is None:
                raise ValueError("stream SETUP before key exchange")
            res_streams = []
            for s in streams:
                stype = s.get("type")
                if stype == 110:
                    sid = int(s.get("streamConnectionID", 0)) & 0xFFFFFFFFFFFFFFFF
                    await rx.claim_mirror(self)
                    if self.mirror:
                        await self.mirror.stop()
                    self.mirror = MirrorStream(self.aeskey, sid, rx.decoder, self._mirror_event, self.remote_ip)
                    port = await self.mirror.start()
                    res_streams.append({"dataPort": port, "type": 110})
                elif stype == 96:
                    if self.audio:
                        self.audio.stop()
                        self.audio = None
                    ct = int(s.get("ct", 8))
                    player = rx.get_player()
                    if player is None:
                        res_streams.append({"dataPort": 0, "controlPort": 0, "type": 96})
                        continue
                    rx.claim_audio(self)
                    self.audio = AudioStream(self.aeskey, self.aesiv, ct, player, self.remote_ip)
                    dport, cport = await self.audio.start()
                    res_streams.append({"dataPort": dport, "controlPort": cport, "type": 96})
                else:
                    log.warning("unknown stream type %s", stype)
            out["streams"] = res_streams
        resp.set(_bplist(out), "application/x-apple-binary-plist")

    def on_get_parameter(self, req, resp):
        if req.body.startswith(b"volume"):
            resp.set(f"volume: {self.volume_db:9.6f}\r\n".encode(), "text/parameters")

    def on_set_parameter(self, req):
        ct = req.header("Content-Type") or ""
        if ct == "text/parameters" and req.body.startswith(b"volume:"):
            try:
                vol = float(req.body.split(b":", 1)[1].strip())
                if math.isfinite(vol):
                    self.volume_db = vol
                    if self.rx._audio_owner is self:  # anyone on the network can connect and send this
                        self.rx.set_volume(vol)
            except ValueError:
                pass

    async def on_teardown(self, req, resp):
        types = set()
        if req.body:
            try:
                types = {s.get("type") for s in plistlib.loads(req.body).get("streams", [])}
            except Exception:
                pass
        resp.headers.append(("Connection", "close"))
        if 96 in types:
            self.stop_audio()
        if 110 in types and self.mirror:
            await self.mirror.stop()
            self.mirror = None
            if self.rx.release_mirror(self):
                self.rx.emit("mirror_stopped")
        if not types:
            await self.cleanup()
            resp.close = True

    def stop_audio(self):
        if self.audio:
            self.audio.stop()
            self.audio = None
        self.rx.release_audio(self)

    async def cleanup(self):
        self.stop_audio()
        had_mirror = self.mirror is not None
        if self.mirror:
            await self.mirror.stop()
            self.mirror = None
        if self.timing:
            self.timing.stop()
            self.timing = None
        was_owner = self.rx.release_mirror(self)
        if had_mirror and was_owner:
            self.rx.emit("mirror_stopped")


class Receiver:
    """Runs the AirPlay receiver on its own asyncio thread."""

    def __init__(self, settings, on_frame, on_event):
        self.settings = settings
        seed = settings["ed25519_seed"]
        # An iPhone never asks for the code of a receiver whose key it knows from before: another key while
        # codes are needed, so that this PC is new to it.
        self._identities = ServerIdentity(seed), ServerIdentity(hashlib.sha256(b"code" + bytes.fromhex(seed)).hexdigest())
        self.on_event = on_event
        self.decoder = VideoDecoder(on_frame)
        self.player = None
        self.recorder = None
        self.volume_db = 0.0
        self.muted = False
        self.loop = None
        self.port = 0
        self.advertiser = None
        self.advertised = True  # False: hidden from Screen Mirroring (mDNS announcement withdrawn)
        # every mDNS change runs on this one thread, in order: start, hide, show and rename
        # must never overlap (Advertiser is not thread-safe) or finish out of order
        self._mdns = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="mdns")
        self._mirror_owner = None
        self._audio_owner = None  # the connection whose sound is played, and whose volume counts
        self._pin = None  # the code on the screen, and until when it is good
        self._pin_wrong, self._pin_pause = 0, 0.0
        self._live = False  # the iPhone sends its screen itself (control/live.py)
        self._live_shown = False  # ... and that is the picture in the window
        self._live_name = None
        self._heard = None  # whose sound came over AirPlay last
        self._gone_back = False  # muted by itself: the iPhone took its sound back, see _sound_back
        self._thread = None
        self._server = None

    @property
    def identity(self):
        return self._identities[bool(self.settings.get("only_allowed"))]

    @property
    def pk_hex(self):
        return self.identity.public.hex()

    def emit(self, event, **info):
        rec = self.recorder  # read once: the GUI thread may stop the recording
        if event == "mirror_stopped":
            info["live"] = self._live  # the iPhone's own stream follows at once
            if rec is not None:
                rec.video_ended()
        try:
            self.on_event(event, info)
        except Exception:
            log.exception("event handler failed")

    # ---------------------------------------------------------------- audio
    def get_player(self):
        if not self.settings.get("audio", True):
            return None
        if self.player is None:
            self.player = Player(str(self.settings.get("speaker") or ""))
            self.player.recorder = self.recorder
            self._apply_volume()
        return self.player

    def set_volume(self, db: float):
        self.volume_db = db
        self._apply_volume()

    def claim_audio(self, conn):
        old, self._audio_owner = self._audio_owner, conn
        if old is not None and old is not conn:
            old.stop_audio()
        self._heard = conn.client_name
        if self._gone_back:
            self.set_muted(False)
        self.set_volume(conn.volume_db)

    def release_audio(self, conn):
        if self._audio_owner is conn:
            self._audio_owner = None
            self.set_volume(0.0)  # the next iPhone starts with its own
            self._sound_back()

    def _sound_back(self):
        """The iPhone that is connected directly ended AirPlay, so its own speaker plays now. The direct stream has
        that sound too: silent here, until the user turns the sound on or chooses this PC on the iPhone again."""
        if self._audio_owner is None and self._mirror_owner is None and self._heard is not None:
            same, self._heard = self._live and self._heard == self._live_name, None
            if same and not self.muted:
                self.set_muted(True)
                self._gone_back = True
                self.emit("sound_back")

    def set_muted(self, muted: bool):
        self.muted, self._gone_back = muted, False
        self._apply_volume()

    def set_speaker(self, name: str):
        self.settings["speaker"] = name
        self.settings.save()
        if self.player is not None:
            self.player.select(name)

    def _apply_volume(self):
        if self.player is None:
            return
        db = self.volume_db
        self.player.muted = self.muted or db <= -144
        self.player.gain = 0.0 if db <= -144 else max(0.0, min(1.0, 10 ** (db / 20.0)))

    # ---------------------------------------------------------------- recording
    def start_recording(self, folder) -> Recorder:
        if self.recorder is None:
            self.recorder = Recorder(folder, audio=bool(self.settings.get("audio", True)))
            frame = self.decoder.last_frame  # read once: the decoder thread clears it when a stream starts
            if frame is not None and (self._mirror_owner is not None or self._live_shown):
                # iOS sends frames only when the screen changes: start from what is shown now
                self.recorder.video(frame, self.decoder.turn)
            self.decoder.recorder = self.recorder
            if self.player is not None:
                self.player.recorder = self.recorder
        return self.recorder

    def stop_recording(self) -> list:
        """Finish the recording; returns the saved files (empty if nothing was recorded)."""
        rec, self.recorder = self.recorder, None
        if rec is None:
            return []
        self.decoder.recorder = None
        if self.player is not None:
            self.player.recorder = None
        return rec.stop()

    # ---------------------------------------------------------------- allowed devices
    # While only allowed iPhones can connect, a new one asks for a code that this PC shows. From then on its
    # key counts, not its device ID, which anyone can copy. The ID alone still lets in what was allowed by ID.
    def is_allowed(self, device_id: str, key: str = "") -> bool:
        if not self.settings.get("only_allowed"):
            return True
        device_id, keys = clean_id(device_id), self._keys()
        return key in keys or device_id in self._allowed() and device_id not in keys.values()

    def _keys(self) -> dict:
        d = self.settings.get("paired_keys")
        return {str(k): clean_id(v) for k, v in d.items() if k} if isinstance(d, dict) else {}

    def pair_device(self, key: str, device_id: str, name: str = ""):
        """This key belongs to an iPhone that was given the code."""
        device_id, keys = clean_id(device_id), self._keys()
        if not device_id:
            return
        if keys.get(key, device_id) != device_id:  # it calls itself something else when it mirrors
            self.forget_device(keys[key])
        self.settings["paired_keys"] = {**{k: v for k, v in self._keys().items() if v != device_id}, key: device_id}
        self.allow_device(device_id, name or self._allowed().get(device_id, "iPhone"))

    def new_pin(self):
        """An iPhone asks for the code: show a new one, good for one try."""
        now = time.monotonic()
        if not self.settings.get("only_allowed") or now < self._pin_pause:
            raise DeviceDenied
        self._pin = f"{secrets.randbelow(10000):04}", now + PIN_S
        self.emit("pin", code=self._pin[0], seconds=PIN_S)

    def take_pin(self) -> str:
        pin, self._pin = self._pin, None
        if pin is None or time.monotonic() > pin[1]:
            raise DeviceDenied
        return pin[0]

    def cancel_pin(self):
        self._pin = None

    def pin_answered(self, right: bool):
        self._pin_wrong = 0 if right else self._pin_wrong + 1
        if self._pin_wrong >= PIN_TRIES:  # 4 digits: do not let anyone try them all
            self._pin_wrong, self._pin_pause = 0, time.monotonic() + PIN_PAUSE_S
        self.emit("pin", code="")

    def _allowed(self) -> dict:
        d = self.settings.get("allowed_devices")
        # an empty ID never counts: that is what a device without one has
        return {clean_id(k): str(v) for k, v in d.items() if clean_id(k)} if isinstance(d, dict) else {}

    def allow_device(self, device_id: str, name: str):
        device_id = clean_id(device_id)
        if device_id:
            self.settings["allowed_devices"] = {**self._allowed(), device_id: name}
            self.settings.save()

    def forget_device(self, device_id: str):
        self.settings["allowed_devices"] = {k: v for k, v in self._allowed().items() if k != clean_id(device_id)}
        self.settings["paired_keys"] = {k: v for k, v in self._keys().items() if v != clean_id(device_id)}
        self.settings.save()

    def set_only_allowed(self, on: bool):
        """Switching it on keeps the iPhone that is mirroring right now."""
        conn = self._mirror_owner
        if on and conn is not None:
            self.allow_device(conn.device_id, conn.client_name)
        self.settings["only_allowed"] = on
        self.settings.save()
        self._reannounce()  # says whether a code is needed

    # ---------------------------------------------------------------- mirror ownership
    @property
    def mirror_name(self):
        """Name of the iPhone that mirrors over AirPlay; None if there is none, or it did not say."""
        return getattr(self._mirror_owner, "sent_name", None)

    async def claim_mirror(self, conn):
        old = self._mirror_owner
        self._mirror_owner = conn
        if old is not None and old is not conn and old.mirror:
            await old.mirror.stop()
            old.mirror = None

    def release_mirror(self, conn) -> bool:
        if self._mirror_owner is conn:
            self.decoder.reset()  # first: once there is no owner, the iPhone's own stream may start
            self._mirror_owner = None
            self._sound_back()
            return True
        return False

    # ---------------------------------------------------------------- the iPhone's own stream
    # Shown while no iPhone mirrors over AirPlay. Called from the thread of control/live.py.
    def live_start(self, name):
        self._live, self._live_shown, self._live_name = True, False, name
        if self._gone_back:
            self.set_muted(False)
        if self._mirror_owner is None:
            self.emit("connecting", name=name)

    def live_video(self, data, key, turn) -> bool:
        """One HEVC access unit. False: not shown, and a key frame would help."""
        if not self._live or self._mirror_owner is not None:
            self._live_shown = False
            return True
        if not self._live_shown:
            if not key:
                return False
            self.decoder.reset("hevc")
            self._live_shown = True
            self.emit("source", name=self._live_name)  # another iPhone may have been shown before
        self.decoder.turn = turn
        self.decoder.submit(data)
        return True

    @property
    def live_shown(self):
        return self._live_shown and self._mirror_owner is None

    def live_audio(self, pcm):
        # not while the same sound comes over AirPlay: the two would be played in turns
        player = self.get_player() if self._live_shown and self._audio_owner is None else None
        if player is not None:
            player.write(pcm)

    def live_stop(self):
        shown, self._live, self._live_shown = self._live, False, False
        if shown and self._mirror_owner is None:
            self.decoder.reset()
            self.emit("mirror_stopped")

    # ---------------------------------------------------------------- lifecycle
    def start(self):
        self.decoder.start()
        self._thread = threading.Thread(target=self._run, name="airplay", daemon=True)
        self._thread.start()

    def _run(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._main())
            self.loop.run_forever()
        except asyncio.CancelledError:
            pass  # quit while start-up was still announcing the receiver: shutdown cancelled _main
        except Exception:
            log.exception("receiver crashed")
            self.emit("error", message="The AirPlay server crashed. See the log for details.")

    async def _main(self):
        handler = lambda r, w: Connection(self, r, w).serve()  # noqa: E731
        try:
            self._server = await asyncio.start_server(handler, host=net.BIND_HOST, port=net.PORT)
        except OSError:
            self._server = await asyncio.start_server(handler, host=net.BIND_HOST, port=0)
        self.port = self._server.sockets[0].getsockname()[1]
        log.info("RTSP server listening on port %d", self.port)
        if not net.ADVERTISE:
            self.emit("listening", name=self.settings["name"], addresses=[net.BIND_HOST], port=self.port)
            return
        self.advertiser = discovery.Advertiser(self.settings, self.pk_hex, self.port)
        try:
            await self.loop.run_in_executor(self._mdns, self._sync_advertisement)
        except Exception:
            log.exception("mDNS advertisement failed")
            self.emit("error", message="Could not announce this PC on the network (mDNS).")
            return
        self.emit("listening", name=self.settings["name"], addresses=self._addresses(), port=self.port)
        self._watcher = self.loop.create_task(self._watch_addresses())

    async def _watch_addresses(self):
        while True:
            await asyncio.sleep(ADDRESS_CHECK_S)
            await self.loop.run_in_executor(self._mdns, self._follow_address)

    def _follow_address(self):
        """Announce again when this PC has got another address (mDNS thread only): the iPhone would not find it."""
        now = discovery.local_ipv4_addresses()
        if not self.advertised or not now or now == self.advertiser.addresses:
            return
        log.info("this PC's address changed")
        try:
            self._sync_advertisement(restart=True)
            self.emit("listening", name=self.settings["name"], addresses=self._addresses(), port=self.port)
        except Exception:
            log.exception("re-announce failed")
            self.advertiser.addresses = []  # the next check tries again

    def _addresses(self):
        return self.advertiser.addresses or discovery.local_ipv4_addresses()

    def _sync_advertisement(self, restart=False):
        """Make the mDNS announcement match self.advertised (mDNS thread only). The wanted state is
        read when this runs, so quick hide/show clicks always end in the last one."""
        if restart or not self.advertised:
            self.advertiser.stop()
        if self.advertised:
            self.advertiser.pk_hex = self.pk_hex
            self.advertiser.start()

    def rename(self, name: str):
        """Change the name shown on the iPhone and re-announce the receiver."""
        name = discovery.fit_name(name)
        self.settings["name"] = name
        self.settings.save()
        self._reannounce()

    def _reannounce(self):
        if not self.loop or not self.advertiser:
            return

        def reannounce():
            try:
                self._sync_advertisement(restart=True)
                self.emit("listening", name=self.settings["name"], addresses=self._addresses(), port=self.port)
            except Exception:
                log.exception("re-announce failed")

        self._mdns.submit(reannounce)

    def set_advertised(self, on: bool):
        """Show or hide this PC in the iPhone's Screen Mirroring list. A session that is already
        running is not affected."""
        self.advertised = on
        if not self.advertiser:
            return  # still starting up: the first announcement reads the flag

        def apply():
            try:
                self._sync_advertisement()
                log.info("receiver %s", "announced" if self.advertised else "hidden")
            except Exception:
                log.exception("could not change the announcement")

        self._mdns.submit(apply)

    def stop(self):
        self.stop_recording()
        logging.getLogger("asyncio").setLevel(logging.CRITICAL)  # pending accept tasks at exit are harmless
        if self.advertiser:
            try:  # on the mDNS thread, after anything still queued there
                self._mdns.submit(self.advertiser.stop).result(timeout=3)
            except Exception:
                pass
        self._mdns.shutdown(wait=False, cancel_futures=True)
        if self.player:
            self.player.close()
        self.decoder.stop()
        if self.loop and self.loop.is_running():
            async def shutdown():
                if self._server:
                    self._server.close()
                # let open connections clean up while the loop and the UI are still alive;
                # otherwise their coroutines are finalised later and emit into deleted objects
                tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
                for t in tasks:
                    t.cancel()
                if tasks:
                    await asyncio.wait(tasks, timeout=1.5)
                self.loop.stop()

            asyncio.run_coroutine_threadsafe(shutdown(), self.loop)
            if self._thread:
                self._thread.join(timeout=2)
