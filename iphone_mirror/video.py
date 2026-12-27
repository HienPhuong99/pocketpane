"""Screen-mirroring video: TCP stream parsing, AES-CTR decryption, H.264 decoding."""
import asyncio
import contextlib
import hashlib
import logging
import math
import queue
import struct
import threading

import av
import numpy as np
from av.codec.hwaccel import HWAccel
from av.video.reformatter import VideoReformatter
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from . import net

log = logging.getLogger(__name__)

START = b"\x00\x00\x00\x01"
MAX_VIDEO_PACKET = 16 * 1024 * 1024  # 16 MiB cap against corrupt length prefixes


def mirror_cipher(aeskey: bytes, stream_connection_id: int):
    """AES-128-CTR decryptor for the mirror stream (key/iv derived like the receiver)."""
    skey = f"AirPlayStreamKey{stream_connection_id}".encode()
    siv = f"AirPlayStreamIV{stream_connection_id}".encode()
    key = hashlib.sha512(skey + aeskey).digest()[:16]
    iv = hashlib.sha512(siv + aeskey).digest()[:16]
    return Cipher(algorithms.AES(key), modes.CTR(iv))


def avcc_to_annexb(data: bytes):
    """4-byte big-endian length prefixed NALs -> start-code NALs. None if malformed."""
    if not data:
        return None
    out = bytearray()
    pos, n = 0, len(data)
    while pos < n:
        if pos + 4 > n:
            return None
        size = int.from_bytes(data[pos:pos + 4], "big")
        if size <= 0 or pos + 4 + size > n or data[pos + 4] & 0x80:
            return None
        out += START
        out += data[pos + 4:pos + 4 + size]
        pos += 4 + size
    return bytes(out)


def to_bgra(frame, target, scaler, turn=0):
    """Scale a decoded frame to about `target` (w, h) pixels: BGRA ndarray shaped (h, w, 4).

    The array is a view of the scaler's output, not a copy. ffmpeg pads every row, so the
    view is usually not contiguous: its .base is the whole plane (1-D, starts at row 0) and
    strides[0] is the padded row length. `scaler` is a VideoReformatter owned by the calling
    thread (it caches one scaling context and must not be shared between threads).
    turn: degrees clockwise (a multiple of 90) that make the picture upright; `target` is its size then."""
    if turn % 180 and target:
        target = target[1], target[0]
    tw, th = target or (frame.width, frame.height)
    tw, th = max(16, int(tw)), max(16, int(th))
    # keep the source aspect if the UI has not adapted yet
    if abs(tw / th - frame.width / frame.height) > 0.02:
        th = max(16, round(tw * frame.height / frame.width))
    plane = scaler.reformat(frame, width=tw, height=th, format="bgra", interpolation="AREA").planes[0]
    rows = np.frombuffer(plane, np.uint8)[:th * plane.line_size].reshape(th, plane.line_size)
    img = rows[:, :tw * 4].reshape(th, tw, 4)
    return np.ascontiguousarray(np.rot90(img, -(turn // 90))) if turn % 360 else img


class VideoDecoder(threading.Thread):
    """Decodes Annex-B access units; hands the newest frame (BGRA ndarray) to on_frame."""

    def __init__(self, on_frame):
        super().__init__(name="video-decoder", daemon=True)
        self.on_frame = on_frame
        self.q = queue.Queue(maxsize=240)
        self.target = None  # (w, h) in device pixels, set by the UI
        # False while the window is hidden or minimized (set by the UI): frames are still decoded
        # (H.264 needs every one) but not scaled, and on_frame gets None instead of pixels
        self.visible = True
        self._scaler = VideoReformatter()
        self.last_frame = None  # full-resolution av.VideoFrame (for screenshots)
        self.recorder = None  # record.Recorder while recording: gets every decoded frame
        # statistics for the overlay (Ctrl+I); written by the network / decoder threads
        self.bytes = 0  # compressed video received
        self.decoded = 0  # frames decoded
        self.dropped = 0  # access units dropped because the queue was full
        self._codec = None
        self._codec_name = "h264"
        self.graphics_card, self._failed = True, 0  # decode HEVC there; errors in a row
        self.turn = 0  # degrees clockwise to turn the picture; AirPlay sends it upright
        # which stream is wanted, and which one the thread is working on: what is left of an
        # earlier one is neither decoded nor shown
        self._stream = self._playing = 0
        self._lock = threading.Lock()
        self._stopping = False

    def submit(self, data: bytes):
        self.bytes += len(data)
        try:
            self.q.put_nowait(data)
        except queue.Full:
            self.dropped += 1
            if self.dropped % 60 == 1:  # not every frame: this is the network thread, and it is already behind
                log.warning("decoder queue full, dropping frames (%d so far)", self.dropped)

    def reset(self, codec="h264"):
        """A stream has ended or a new one starts. After this, on_frame gets nothing of the old one."""
        with self._lock:
            self._stream += 1
            self.turn = 0
            with contextlib.suppress(queue.Empty):  # also makes room: this message must not get lost
                while True:
                    self.q.get_nowait()
            self.q.put_nowait((self._stream, codec))

    def stop(self):
        self._stopping = True
        self.submit(b"")

    def _new_codec(self):
        c = None
        if self._codec_name == "hevc" and self.graphics_card:
            # the iPhone's own stream has 3.8 million pixels per frame: at 60 fps too many for some processors
            with contextlib.suppress(Exception):
                c = av.CodecContext.create("hevc", "r", hwaccel=HWAccel("dxva2", allow_software_fallback=True))
        if c is None:
            c = av.CodecContext.create(self._codec_name, "r")
        try:
            c.thread_type = "SLICE"  # no frame-threading delay
        except Exception:
            pass
        c.options = {"flags": "low_delay"}
        return c

    def run(self):
        while not self._stopping:
            data = self.q.get()
            if self._stopping:
                break
            if isinstance(data, tuple):  # a new stream starts
                self._codec, (self._playing, self._codec_name) = None, data
                self.last_frame = None
                continue
            if self._playing != self._stream or not data:  # never pass an empty packet: it flushes the decoder into EOF
                continue
            if self._codec is None:
                self._codec = self._new_codec()
            try:
                frames = self._codec.decode(av.Packet(data))
            except av.error.FFmpegError as e:
                log.debug("decode error: %s", e)
                self._failed += 1
                if self._failed == 30 and self.graphics_card and self._codec_name == "hevc":
                    log.warning("the graphics card cannot decode this: %s", e)
                    self.graphics_card, self._codec = False, None  # the next key frame starts it again
                continue
            self._failed = 0
            self.decoded += len(frames)
            rec = self.recorder
            if rec is not None:
                for f in frames:
                    rec.video(f, self.turn)
            if not frames or not self.q.empty():
                continue  # behind: skip conversion, keep decoding references
            frame = frames[-1]
            try:
                self._deliver(frame)
            except Exception:
                log.exception("frame conversion failed")

    def _deliver(self, frame):
        turn = self.turn
        img = to_bgra(frame, self.target, self._scaler, turn) if self.visible else None
        size = (frame.height, frame.width) if turn % 180 else (frame.width, frame.height)
        with self._lock:
            if self._playing == self._stream:
                self.last_frame = frame
                self.on_frame(img, *size)


class MirrorStream:
    """Accepts the iPhone's mirror TCP connection and feeds the decoder."""

    def __init__(self, aeskey: bytes, stream_connection_id: int, decoder: VideoDecoder, events, remote_ip=None):
        self.decryptor = mirror_cipher(aeskey, stream_connection_id).decryptor()
        self.decoder = decoder
        self.events = events  # callable(event: str, **info)
        self.remote_ip = remote_ip  # the iPhone; nobody else may connect here
        self.server = None
        self.port = 0
        self._sps_pps = None
        self._checked = False
        self._bad = 0
        self._task = None
        self._stopped = False
        self.frames = 0

    async def start(self) -> int:
        # limit: the reader pauses the socket at twice this many buffered bytes; the default
        # (64 KiB) is smaller than one key frame, so every large frame stopped and restarted it
        self.server = await asyncio.start_server(self._handle, host=net.BIND_HOST, port=0, limit=1 << 20)
        self.port = self.server.sockets[0].getsockname()[1]
        log.info("mirror data port %d", self.port)
        return self.port

    async def stop(self):
        self._stopped = True
        if self.server:
            self.server.close()
            self.server = None
        if self._task:
            self._task.cancel()
            self._task = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        peer = writer.get_extra_info("peername")
        if self._stopped or self._task is not None or self.remote_ip not in (None, peer[0]):
            log.warning("refused a second or foreign mirror stream from %s", peer)
            writer.close()  # it must not disturb the picture that is shown
            return
        self._task = asyncio.current_task()
        log.info("mirror stream connected from %s", peer)
        sock = writer.get_extra_info("socket")
        try:
            import socket as _s
            sock.setsockopt(_s.SOL_SOCKET, _s.SO_RCVBUF, 4 * 1024 * 1024)
        except Exception:
            pass
        self.decoder.reset()
        try:
            while True:
                hdr = await reader.readexactly(128)
                size = struct.unpack_from("<I", hdr, 0)[0]
                if size > MAX_VIDEO_PACKET:
                    log.warning("dropping oversized mirror packet (%d bytes)", size)
                    break
                payload = await reader.readexactly(size) if size else b""
                self._packet(hdr, payload)
        except (asyncio.IncompleteReadError, ConnectionError):
            log.info("mirror stream closed")
        except asyncio.CancelledError:
            pass
        except Exception:
            log.exception("mirror stream error")
        finally:
            writer.close()
            self._task = None  # the iPhone may connect again
            if not self._stopped:
                self.events("mirror_stopped")

    def _packet(self, hdr: bytes, payload: bytes):
        ptype = hdr[4]
        if ptype == 0:  # encrypted video access unit
            if not payload:
                return
            dec = self.decryptor.update(payload)
            nal = avcc_to_annexb(dec)
            if nal is None:
                self._bad += 1
                if not self._checked:
                    self._checked = True
                    log.error("first video packet failed to decrypt into valid H.264 (key mismatch?)")
                    self.events("decrypt_error")
                return
            if not self._checked:
                self._checked = True
                log.info("video decryption OK")
            if self._sps_pps:
                nal = self._sps_pps + nal
                self._sps_pps = None
            self.frames += 1
            self.decoder.submit(nal)
        elif ptype == 1:  # unencrypted codec config (SPS + PPS)
            if len(payload) >= 8 and payload[4:8] == b"hvc1":
                log.error("client sent H.265, which is not supported")
                return
            if len(payload) < 11:
                log.warning("truncated codec config (%d bytes)", len(payload))
                return
            sps_size = struct.unpack_from(">H", payload, 6)[0]
            if sps_size <= 0 or 8 + sps_size + 3 > len(payload):
                log.warning("invalid SPS length %d in %d-byte codec config", sps_size, len(payload))
                return
            sps = payload[8:8 + sps_size]
            pps_size = struct.unpack_from(">H", payload, sps_size + 9)[0]
            if pps_size <= 0 or sps_size + 11 + pps_size > len(payload):
                log.warning("invalid PPS length %d in %d-byte codec config", pps_size, len(payload))
                return
            pps = payload[sps_size + 11:sps_size + 11 + pps_size]
            self._sps_pps = START + sps + START + pps
            w, h = struct.unpack_from("<ff", hdr, 56)
            sw, sh = struct.unpack_from("<ff", hdr, 40)
            log.info("codec config: video %sx%s (source %sx%s) option %02x", w, h, sw, sh, hdr[6])
            if hdr[6] in (0x56, 0x5E):
                self.events("paused")
            elif math.isfinite(w) and math.isfinite(h) and w > 0 and h > 0:
                self.events("format", width=int(w), height=int(h))
        # 2 = heartbeat (old protocol), 5 = streaming report: nothing to do
