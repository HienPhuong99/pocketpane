"""Screen recording to MP4 (H.264 + AAC).

The iPhone sends a key frame only when mirroring starts or the format changes, so the
incoming H.264 stream cannot simply be copied into a file from the middle. Decoded frames
are re-encoded instead (libx264 'ultrafast', at most MAX_FPS) on a thread of their own;
when the encoder falls behind, frames are dropped rather than queued. PCM audio from the
player is encoded as AAC into the same file; audio is never dropped. The MP4 is written
fragmented (a key frame at least every GOP_S seconds), so a crash, a kill or a power cut
loses only the last few seconds instead of the whole file. iOS sends frames only when the
screen changes, so a still picture is repeated every STILL_S seconds: without that the video
would end at the last change. When the video size changes (the iPhone
rotates), the current file is finished and a new part is started, because an MP4 track
cannot change its size.

    rec = Recorder(folder, audio=True)
    rec.video(av_frame)      # decoder thread
    rec.audio(pcm_int16x2)   # audio thread
    paths = rec.stop()
"""
import logging
import queue
import threading
import time
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
from av.video.frame import PictureType

log = logging.getLogger(__name__)

MAX_FPS = 30
RATE = 44100
QUEUE = 90  # video frames waiting for the encoder thread; more are dropped
GOP_S = 2  # seconds between key frames = longest stretch a hard kill can lose
STILL_S = 0.5  # seconds without a new frame after which the current picture is written again
AUDIO_RESYNC = RATE // 10  # audio this much later than its expected position starts a new run
MOVFLAGS = "frag_keyframe+empty_moov+default_base_moof"
MS = Fraction(1, 1000)


def turned(frame, turn):
    """A yuv420p frame turned clockwise by a multiple of 90 degrees."""
    size = (frame.height, frame.width) if turn % 180 else (frame.width, frame.height)
    out = av.VideoFrame(*size, "yuv420p")
    for a, b in zip(frame.planes, out.planes):
        a, b = (np.frombuffer(p, np.uint8).reshape(p.height, p.line_size)[:, :p.width] for p in (a, b))
        b[:] = np.rot90(a, -(turn // 90))
    return out


class Recorder:
    def __init__(self, folder: Path, audio: bool = True, stamp: str = None):
        self.folder = Path(folder)
        self.with_audio = audio
        self.stamp = stamp or time.strftime("%Y-%m-%d %H-%M-%S")
        self.paths = []  # finished or current files
        # perf_counter, not monotonic: monotonic() only ticks every ~16 ms on Windows
        self.t0 = time.perf_counter()
        self._part_t0 = self.t0  # pts 0 of the current file
        self.dropped = 0
        self.frames = 0
        self.error = None  # set (str) when the file could not be written or finished; nothing is recorded any more
        self._q = queue.Queue()  # bounded for video only (see _put), so audio is never dropped
        self._next_video = 0.0  # when the frame-rate cap lets the next one pass
        self._shown = None  # (frame, turn): what the iPhone shows now, also when the frame-rate cap skipped it
        self._written = self._last_key = 0.0  # when the last frame / key frame was encoded
        self._last_pts = -1
        self._out = self._vs = self._as = None
        self._size = None
        self._audio_next = None  # pts (in samples) the next audio chunk would have
        self._thread = threading.Thread(target=self._run, name="recorder", daemon=True)
        self._thread.start()

    @property
    def seconds(self) -> float:
        return time.perf_counter() - self.t0

    # ------------------------------------------------------------ producers (any thread)
    @property
    def alive(self) -> bool:
        return self.error is None and self._thread.is_alive()

    def video(self, frame, turn=0):
        """turn: degrees clockwise that make the picture upright."""
        now = time.perf_counter()
        if self.error is not None:
            return
        self._shown = shown = frame, turn
        if now < self._next_video:
            return
        # counted from when it was due, not from now: else 30 fps that come a little early lose every other frame
        on_time = now - self._next_video < 1 / MAX_FPS
        self._next_video = (self._next_video if on_time else now) + 1 / MAX_FPS
        self._put(("v", shown, now))

    def audio(self, pcm):
        if self.with_audio and self.error is None:
            self._q.put(("a", pcm, time.perf_counter()))

    def video_ended(self):
        """Mirroring stopped: nothing is shown any more, so there is nothing to repeat."""
        self._shown = None

    def _put(self, item):
        if self._q.qsize() >= QUEUE:  # the encoder is behind: skip the frame, keep the mirror smooth
            self.dropped += 1
            return
        self._q.put(item)

    def stop(self) -> list:
        """Finish the file. Never blocks for long, also when the encoder thread has died."""
        self._q.put(("end", None, time.perf_counter()))  # the queue is unbounded: this cannot block
        self._thread.join(timeout=10)
        if self._thread.is_alive():
            self.error = self.error or "the encoder did not finish in time"
        return [p for p in self.paths if p.exists()]

    # ------------------------------------------------------------ encoder thread
    def _run(self):
        try:
            while True:
                try:
                    kind, data, t = self._q.get(timeout=STILL_S)
                except queue.Empty:
                    kind, data, t = "still", None, time.perf_counter()
                if kind == "v":
                    self._encode_video(*data, t)
                    continue
                if kind == "a" and self._out is not None:
                    self._encode_audio(data, t)
                # read _shown before looking at the queue: with an empty queue every older frame is
                # already written, so a repeat cannot jump ahead of one with another size
                shown = self._shown
                if (self._out is not None and shown is not None and self._q.empty()
                        and t - self._written >= (1 / MAX_FPS if kind == "end" else STILL_S)):
                    self._encode_video(*shown, t)
                if kind == "end":
                    break
        except Exception as e:
            log.exception("recording failed")
            self.error = str(e) or type(e).__name__
            self._shown = None
            while not self._q.empty():  # free the memory of what will never be encoded
                self._q.get_nowait()
        finally:
            self._close()
            log.info("recording stopped: %d frames, %d dropped, %s", self.frames, self.dropped,
                     ", ".join(str(p) for p in self.paths))

    def _open(self, w, h, t):
        self.folder.mkdir(parents=True, exist_ok=True)
        part = len(self.paths) + 1
        path = self.folder / (f"iPhone {self.stamp}" + (f" ({part})" if part > 1 else "") + ".mp4")
        while path.exists():  # another recording started in the same second
            part += 1
            path = self.folder / f"iPhone {self.stamp} ({part}).mp4"
        # flush_packets: hand every fragment to the OS at once, or a kill also loses the AVIO buffer
        out = av.open(str(path), "w", options={"movflags": MOVFLAGS, "flush_packets": "1"})
        vs = out.add_stream("libx264", rate=MAX_FPS,
                            options={"preset": "ultrafast", "crf": "23", "g": str(GOP_S * MAX_FPS)})
        vs.width, vs.height = w, h
        vs.pix_fmt = "yuv420p"
        vs.time_base = vs.codec_context.time_base = MS  # millisecond pts: frames arrive at a variable rate
        a = None
        if self.with_audio:
            a = out.add_stream("aac", rate=RATE, layout="stereo")
            a.time_base = Fraction(1, RATE)
        self._out, self._vs, self._as, self._size = out, vs, a, (w, h)
        self._audio_next = None
        self._last_pts = -1
        self._part_t0 = t
        self._last_key = t
        self.paths.append(path)
        log.info("recording to %s (%dx%d)", path, w, h)

    def _close(self):
        out, self._out = self._out, None
        if out is None:
            return
        try:
            for p in self._vs.encode():
                out.mux(p)
            if self._as is not None:
                for p in self._as.encode():
                    out.mux(p)
        except Exception as e:
            log.exception("could not finish the recording")
            self.error = self.error or str(e) or type(e).__name__
        try:
            out.close()
        except Exception as e:
            log.exception("could not close the recording")
            self.error = self.error or str(e) or type(e).__name__

    def _encode_video(self, frame, turn, t):
        # yuv420p needs even sizes
        f = frame.reformat(width=frame.width & ~1, height=frame.height & ~1, format="yuv420p")
        if turn % 360:
            f = turned(f, turn)
        if self._size != (f.width, f.height):
            self._close()
            self._open(f.width, f.height, t)
        f.pts = self._last_pts = max(int((t - self._part_t0) * 1000), self._last_pts + 1)
        f.time_base = MS
        # key frames by time: a still screen gives only a few frames per second. Always set the type:
        # reformat() can return the very same frame, and a repeated one would stay a key frame
        key = t - self._last_key >= GOP_S
        f.pict_type = PictureType.I if key else PictureType.NONE
        if key:
            self._last_key = t
        for p in self._vs.encode(f):
            self._out.mux(p)
        self._written = t
        self.frames += 1

    def _encode_audio(self, pcm, t):
        start = int((t - self._part_t0) * RATE) - len(pcm)  # the chunk ends about now
        if self._audio_next is None or start > self._audio_next + AUDIO_RESYNC:
            self._audio_next = max(0, start)  # first chunk, or a gap (audio paused or packets lost)
        f = av.AudioFrame.from_ndarray(pcm.reshape(1, -1), format="s16", layout="stereo")
        f.sample_rate = RATE
        f.pts = self._audio_next
        f.time_base = self._as.time_base
        self._audio_next += len(pcm)
        for p in self._as.encode(f):
            self._out.mux(p)
