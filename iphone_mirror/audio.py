"""AirPlay real-time audio (RTP over UDP): AES-CBC decryption, AAC-ELD/ALAC decode, playback."""
import asyncio
import collections
import ctypes
import logging
import threading
import time

import av
import numpy as np
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from . import net

log = logging.getLogger(__name__)

RATE = 44100

# codec configuration per AirPlay "ct" value
CODECS = {
    2: ("alac", bytes.fromhex("00000024616c616300000000000001600010280a0e0200ff00000000000000000000ac44")),
    4: ("aac", bytes.fromhex("1210")),  # AAC-LC 44.1k stereo
    8: ("aac", bytes.fromhex("f8e85000")),  # AAC-ELD 44.1k stereo, 480 spf
}


def _name(i):
    caps = ctypes.create_string_buffer(84)  # WAVEOUTCAPSW: 8 bytes, then the name as WCHAR[32]
    failed = ctypes.windll.winmm.waveOutGetDevCapsW(ctypes.c_size_t(i), caps, len(caps))
    return "" if failed else caps.raw[8:72].decode("utf-16-le", "replace").split("\0")[0]


def speakers() -> list:
    """The outputs that Windows has right now. It cuts their names at 31 characters."""
    return [n for n in map(_name, range(ctypes.windll.winmm.waveOutGetNumDevs())) if n]


def windows_speaker() -> str:
    """The one that Windows itself plays on; "" if there is none."""
    i, flags = ctypes.c_uint32(0xFFFFFFFF), ctypes.c_uint32()
    DRVM_MAPPER_PREFERRED_GET = 0x2015
    failed = ctypes.windll.winmm.waveOutMessage(
        ctypes.c_void_p(0xFFFFFFFF), DRVM_MAPPER_PREFERRED_GET, ctypes.byref(i), ctypes.byref(flags))
    return "" if failed or i.value == 0xFFFFFFFF else _name(i.value)


class Player:
    """Small jitter buffer in front of a sounddevice output stream."""

    SPARE = int(RATE * 0.02)  # what should be left in the buffer at its lowest; twice that before it starts
    MAX_SPARE = int(RATE * 0.06)
    MAX_BUFFER = int(RATE * 0.35)
    TRIM_S = 0.5  # what was never needed in this time is only delay

    CHECK_S = 1  # how often to see whether it is still the right speaker

    def __init__(self, speaker=""):
        self._chunks = collections.deque()
        self._buffered = 0
        self._lock = threading.Lock()
        self._started = False
        self._spare, self._low, self._trimmed, self._dry = self.SPARE, None, 0.0, 0.0
        self.gain = 1.0
        self.muted = False
        self.recorder = None  # record.Recorder while recording (muting only silences the speakers)
        self.speaker = speaker  # "": whatever Windows plays on
        self._device = threading.Lock()  # held while the output is opened or closed
        self._stream = None
        self._opened = self._closed = False
        self._on = None  # the name of the speaker in use
        self._called = self._checked = 0.0
        self._open()

    def select(self, speaker: str):
        self.speaker = speaker
        self._reopen()

    def _reopen(self):  # it takes a moment, which neither the window nor the network should wait for
        threading.Thread(target=self._open, name="speaker", daemon=True).start()

    def _wanted(self):
        """The chosen speaker, or the one of Windows while that is not connected."""
        return self.speaker if self.speaker and self.speaker in speakers() else windows_speaker()

    def _open(self):
        with self._device:
            self._close()
            if self._closed:
                return
            self._called = self._checked = time.monotonic()
            self._on = self._wanted()
            try:
                import sounddevice as sd

                if self._opened:  # PortAudio lists the devices only when it starts
                    sd._terminate()
                    sd._initialize()
                self._opened = True
                for api, latency, extra in (
                    ("Windows WASAPI", 0.03, sd.WasapiSettings(auto_convert=True)),
                    ("MME", "low", None),  # 90 ms; plays everywhere
                ):
                    try:
                        self._open_stream(sd, api, latency, extra)
                        log.info("speaker: %s (%s, %.0f ms)", self._on, api, self._stream.latency * 1000)
                        return
                    except Exception as e:
                        log.warning("no sound over %s: %s", api, e)
                        self._close()
            except Exception as e:
                log.error("audio output unavailable: %s", e)

    def _open_stream(self, sd, api, latency, extra):
        host = next(a for a in sd.query_hostapis() if a["name"] == api)
        found = [i for i in host["devices"] if (d := sd.query_devices(i))["max_output_channels"] and (
            d["name"] == self._on or len(self._on) == 31 and d["name"].startswith(self._on))]
        if not found and api != "MME":
            raise LookupError(self._on)
        self._stream = sd.OutputStream(
            device=found[0] if found else None, samplerate=RATE, channels=2, dtype="int16", latency=latency,
            extra_settings=extra, callback=self._callback)
        self._stream.start()

    def _check(self, now):
        """Follow Windows to another speaker, leave the chosen one when it is unplugged, and go back to it."""
        if now - self._checked < self.CHECK_S:
            return
        self._checked = now
        if self._wanted() != self._on or now - self._called > 3:
            self._reopen()

    def close(self):
        self._closed = True
        with self._device:
            self._close()

    def _close(self):
        if self._stream is not None:
            try:
                self._stream.abort()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def flush(self):
        with self._lock:
            self._chunks.clear()
            self._buffered = 0
            self._started = False
            self._spare, self._low, self._dry = self.SPARE, None, 0.0

    def write(self, pcm: np.ndarray):
        """pcm: int16 array shaped (n, 2)."""
        now = time.monotonic()
        self._check(now)
        rec = self.recorder
        if rec is not None:
            rec.audio(pcm)
        with self._lock:
            self._chunks.append(pcm)
            self._buffered += len(pcm)
            if self._dry and now - self._dry < 0.3:  # it came too late (after a longer time: there was no sound)
                self._spare = min(self._spare + self.SPARE // 2, self.MAX_SPARE)
            self._dry = 0.0
            if now - self._trimmed > self.TRIM_S:
                if self._low is not None and self._low > 1.5 * self._spare:
                    self._drop(self._low - self._spare)
                self._trimmed, self._low = now, None
            self._drop(self._buffered - self.MAX_BUFFER)
            if not self._started and self._buffered >= 2 * self._spare:
                self._started = True

    def _drop(self, n):
        """Skip n samples: what comes later is heard that much sooner."""
        while n > 0 and self._chunks:
            chunk = self._chunks.popleft()
            if len(chunk) > n:
                self._chunks.appendleft(chunk[n:])
            self._buffered -= min(n, len(chunk))
            n -= len(chunk)

    def _callback(self, outdata, frames, time_info, status):
        outdata.fill(0)
        self._called = time.monotonic()
        with self._lock:
            if not self._started:
                return
            pos = 0
            while pos < frames and self._chunks:
                chunk = self._chunks[0]
                n = min(frames - pos, len(chunk))
                outdata[pos:pos + n] = chunk[:n]
                if n == len(chunk):
                    self._chunks.popleft()
                else:
                    self._chunks[0] = chunk[n:]
                self._buffered -= n
                pos += n
            self._low = self._buffered if self._low is None else min(self._low, self._buffered)
            if pos < frames:  # underrun: refill before playing again
                self._started, self._dry = False, self._called
        if self.muted:
            outdata.fill(0)
        elif self.gain < 0.999:
            np.multiply(outdata, self.gain, out=outdata, casting="unsafe")


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, handler, remote_ip):
        self.handler, self.remote_ip = handler, remote_ip

    def datagram_received(self, data, addr):
        if self.remote_ip not in (None, addr[0]):
            return  # not from the iPhone
        try:
            self.handler(data)
        except Exception:
            log.exception("audio packet error")


class AudioStream:
    def __init__(self, aeskey: bytes, aesiv: bytes, ct: int, player: Player, remote_ip=None):
        self._cipher = Cipher(algorithms.AES(aeskey), modes.CBC(aesiv))  # every packet starts from the same IV
        self.ct = ct
        self.player = player
        self.remote_ip = remote_ip
        self.data_port = self.control_port = 0
        self._transports = []
        self._last_seq = None
        self._decoded = 0
        name, extradata = CODECS.get(ct, CODECS[8])
        self.codec = av.CodecContext.create(name, "r")
        self.codec.extradata = extradata
        self.codec.sample_rate = RATE
        try:
            self.codec.layout = "stereo"
        except Exception:
            pass
        self.resampler = av.AudioResampler(format="s16", layout="stereo", rate=RATE)
        log.info("audio stream ct=%d (%s)", ct, name)

    async def start(self):
        loop = asyncio.get_running_loop()
        t1, _ = await loop.create_datagram_endpoint(lambda: _Proto(self._data, self.remote_ip), local_addr=(net.BIND_HOST, 0))
        t2, _ = await loop.create_datagram_endpoint(lambda: _Proto(self._control, self.remote_ip), local_addr=(net.BIND_HOST, 0))
        self._transports = [t1, t2]
        self.data_port = t1.get_extra_info("sockname")[1]
        self.control_port = t2.get_extra_info("sockname")[1]
        return self.data_port, self.control_port

    def stop(self):
        for t in self._transports:
            t.close()
        self._transports = []
        self.player.flush()

    def flush(self):
        self._last_seq = None
        self.player.flush()

    def _control(self, pkt: bytes):
        if len(pkt) > 4 and pkt[1] & 0x7F == 0x56:  # retransmitted packet wrapped in a 4-byte header
            self._data(pkt[4:])

    def _data(self, pkt: bytes):
        if len(pkt) <= 12:  # empty payload would flush FFmpeg's decoder into permanent EOF
            return
        seq = int.from_bytes(pkt[2:4], "big")
        if self._last_seq is not None:
            diff = (seq - self._last_seq) & 0xFFFF
            if diff == 0 or diff > 0x8000:  # duplicate or late
                return
        self._last_seq = seq
        payload = pkt[12:]
        n = len(payload) // 16 * 16
        clear = self._cipher.decryptor().update(payload[:n]) + payload[n:]
        if not clear:
            return
        try:
            frames = self.codec.decode(av.Packet(clear))
        except av.error.FFmpegError as e:
            log.debug("audio decode error: %s", e)
            return
        for f in frames:
            for r in self.resampler.resample(f):
                pcm = r.to_ndarray().reshape(-1, 2)
                if not self._decoded:
                    log.info("audio decoding OK (%d samples/packet, peak %d)", len(pcm), int(np.abs(pcm).max()))
                self._decoded += 1
                self.player.write(pcm)
