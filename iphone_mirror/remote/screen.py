"""H.264 for browsers. This PC's screen: captured (Desktop Duplication), scaled and encoded on the Intel GPU
without a copy through memory; libx264 where that does not work, GDI as the last resort. The iPhone's screen:
what the window decoded, made smaller, as few browsers play the iPhone's own HEVC and no slow connection
carries it."""
import ctypes
import gc
import logging
import re
import threading
import time
from ctypes import wintypes
from fractions import Fraction

import av
import av.video.reformatter
from av.codec.hwaccel import HWDevice
from av.video.frame import PictureType

log = logging.getLogger(__name__)

SETTLE_S = 2.0  # after the last change: go on for up to so long, each frame sharpens the picture ...
SETTLED = 1500  # ... until one is this small (bytes): nothing left to sharpen
US = Fraction(1, 1_000_000)


class _OutputDesc(ctypes.Structure):
    _fields_ = [("name", wintypes.WCHAR * 32), ("rect", wintypes.RECT), ("attached", wintypes.BOOL),
                ("rotation", ctypes.c_int), ("monitor", wintypes.HMONITOR)]


def monitors():
    """[{adapter, output, name, rect (x, y, w, h in physical pixels), rotated}], the main one first.
    The process must be DPI aware (Qt 6 is), else the rects are scaled."""
    def call(obj, index, *args):  # a COM method by its place in the vtable
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        types = [ctypes.c_void_p] + [ctypes.c_uint if isinstance(a, int) else ctypes.c_void_p for a in args]
        return ctypes.WINFUNCTYPE(ctypes.c_long, *types)(table[index])(obj, *args)

    iid = (ctypes.c_ubyte * 16).from_buffer_copy(bytes.fromhex("78ae0a776ff2ba4da829253c83d1b387"))  # IDXGIFactory1
    factory, found = ctypes.c_void_p(), []
    if ctypes.WinDLL("dxgi").CreateDXGIFactory1(iid, ctypes.byref(factory)) < 0:
        return []
    a, adapter = 0, ctypes.c_void_p()
    while call(factory, 7, a, ctypes.byref(adapter)) == 0:  # EnumAdapters
        o, output = 0, ctypes.c_void_p()
        while call(adapter, 7, o, ctypes.byref(output)) == 0:  # EnumOutputs
            desc = _OutputDesc()
            if call(output, 7, ctypes.byref(desc)) == 0 and desc.attached:  # GetDesc
                r = desc.rect
                found.append(dict(adapter=a, output=o, name=desc.name, rotated=desc.rotation > 1,
                                  rect=(r.left, r.top, r.right - r.left, r.bottom - r.top)))
            call(output, 2)  # Release
            o += 1
        call(adapter, 2)
        a += 1
    call(factory, 2)
    return sorted(found, key=lambda m: m["rect"][:2] != (0, 0))


class ScreenSource(threading.Thread):
    """on_frame(annexb, is_key, width, height, turn), on this thread; every key frame starts with SPS and PPS.
    ready(): False while the viewers are behind. Nothing is encoded then, the next frame is the newest picture."""
    MODES = "gpu", "cpu", "gdi"
    CPU_FPS = 30  # ponytail: 60 would take 1.4 cores of an i7-7700HQ
    turn = 0  # degrees clockwise that make the picture upright

    def __init__(self, on_frame, monitor=0, fps=60, height=1080, bitrate=8_000_000, ready=lambda: True):
        super().__init__(name="screen", daemon=True)
        self.on_frame, self.ready, self.monitor = on_frame, ready, monitor
        self.fps, self.height, self.bitrate = fps, height, bitrate
        self.mode = None  # one of MODES, once it delivers
        self._quit, self._key = threading.Event(), threading.Event()
        self._new_encoder = self._new_graph = False

    def request_key(self):
        self._key.set()

    def set_quality(self, bitrate=None, height=None, fps=None):
        """Takes effect at the next frame, which is a key frame."""
        if bitrate and bitrate != self.bitrate:
            self.bitrate, self._new_encoder = bitrate, True
        if (height or self.height, fps or self.fps) != (self.height, self.fps):
            self.height, self.fps, self._new_graph = height or self.height, fps or self.fps, True

    def stop(self):
        self._quit.set()
        if threading.current_thread() is not self:
            self.join(5)

    # ---- on the thread
    def run(self):
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000003)  # stay awake, display on, until this thread ends
        failed = 0
        while not self._quit.is_set():
            # what worked before is what works again after a UAC prompt, the lock screen or a new resolution
            mode = self.mode or self.MODES[failed % len(self.MODES)]
            try:
                self._capture(mode)
                continue
            except (av.error.FFmpegError, OSError) as e:
                log.info("screen capture (%s) interrupted: %s", mode, e)
            finally:
                gc.collect()  # frames and graph refer to each other; Windows allows one capture per process
            failed += 1
            if self.mode or mode == self.MODES[-1]:
                self._quit.wait(0.25)

    def _capture(self, mode):
        self._new_graph = False
        encoder, pending, settled, start = None, True, 0, time.perf_counter()
        self._rate = self.fps if mode == "gpu" else min(self.fps, self.CPU_FPS)
        for frame, changed in getattr(self, "_grab_" + mode)():
            if self._quit.is_set() or self._new_graph:
                return
            now = time.perf_counter()
            if changed:
                pending, settled = True, now + SETTLE_S
            if not (pending or now < settled or self._key.is_set()):
                continue
            if not self.ready():
                pending = True
                continue
            if encoder is None or self._new_encoder or (encoder.width, encoder.height) != (frame.width, frame.height):
                self._new_encoder = False
                encoder = self._encoder(mode, frame)
            if self._key.is_set():
                self._key.clear()
                frame.pict_type = PictureType.I
            frame.time_base, frame.pts = US, int((now - start) * 1e6)
            pending = False
            for packet in encoder.encode(frame):
                self.mode = mode
                if not changed and packet.size < SETTLED:
                    settled = 0
                self.on_frame(bytes(packet), packet.is_keyframe, frame.width, frame.height, self.turn)

    def _encoder(self, mode, frame):
        gpu = mode == "gpu"
        c = av.CodecContext.create("h264_qsv" if gpu else "libx264", "w")
        c.width, c.height, c.pix_fmt = frame.width, frame.height, frame.format.name
        c.time_base, c.framerate = US, self._rate
        c.colorspace = c.color_primaries = c.color_trc = 1  # BT.709
        c.color_range = 1  # limited
        c.gop_size, c.max_b_frames = 1_000_000, 0  # key frames only on request
        c.bit_rate, c.max_bit_rate = self.bitrate * 9 // 10, self.bitrate  # equal: padded to the full rate
        c.rc_buffer_size = self.bitrate // 4  # a key frame may take a quarter of a second
        c.qmin = 20  # sharp enough; without it a still picture takes the full bit rate for ever
        c.options = (dict(preset="medium", async_depth="1", forced_idr="1", min_qp_i="20", min_qp_p="20") if gpu
                     else {"preset": "ultrafast", "tune": "zerolatency", "forced-idr": "1"})
        return c

    def _size(self):
        """Of the picture sent, as expressions for ffmpeg: never enlarged, always even."""
        return (rf"trunc(iw*min(1\,{self.height}/ih)/2)*2", rf"trunc(min(ih\,{self.height})/2)*2")

    def _where(self):
        found = monitors()
        if not found:
            raise OSError("no monitor")
        return found[self.monitor if self.monitor < len(found) else 0]

    def _duplication(self, split):
        where = self._where()
        graph = av.filter.Graph(HWDevice("d3d11va", str(where["adapter"])))
        source = graph.add("ddagrab", f"output_idx={where['output']}:framerate={self._rate}:draw_mouse=1")
        sinks, chains = [], [[("buffersink", None)]]
        if split:
            fork = graph.add("split", "2")
            source.link_to(fork)
            source = fork
            w, h = self._size()
            chains.append([("hwmap", "derive_device=qsv"), ("format", "qsv"),
                           ("vpp_qsv", f"w={w}:h={h}:async_depth=1"), ("buffersink", None)])
        for pad, chain in enumerate(chains):
            last = source
            for name, args in chain:
                node = graph.add(name, args)
                last.link_to(node, pad if last is source else 0)
                last = node
            sinks.append(last)
        graph.configure()
        return graph, sinks

    def _textures(self, sinks):
        """(texture, last sink's frame, changed). ffmpeg repeats the same texture while nothing changes."""
        last = None
        while True:
            texture = sinks[0].pull()
            at = texture.planes[0].buffer_ptr
            yield texture if len(sinks) == 1 else sinks[1].pull(), at != last
            last = at

    def _grab_gpu(self):
        graph, sinks = self._duplication(True)
        yield from self._textures(sinks)

    def _grab_cpu(self):
        graph, sinks = self._duplication(False)
        yield from self._to_yuv(self._textures(sinks))

    def _to_yuv(self, frames):
        scaler, small = av.video.reformatter.VideoReformatter(), None
        for frame, changed in frames:
            if changed or small is None:
                h = min(frame.height, self.height) // 2 * 2
                w = frame.width * h // frame.height // 2 * 2
                small = scaler.reformat(frame, w, h, "yuv420p", dst_colorspace="ITU709", dst_color_range="MPEG")
            small.pict_type = PictureType.NONE
            yield small, changed

    def _grab_gdi(self):
        x, y, w, h = self._where()["rect"]
        with av.open("desktop", format="gdigrab", options=dict(
                framerate=str(self._rate), draw_mouse="1", offset_x=str(x), offset_y=str(y),
                video_size=f"{w}x{h}")) as desktop:
            def frames(last=b""):
                for packet in desktop.demux(video=0):
                    picture = bytes(packet)
                    for frame in packet.decode():
                        yield frame, picture != last
                    last = picture
            yield from self._to_yuv(frames())


class PhoneSource(ScreenSource):
    """The iPhone's picture out of a video.VideoDecoder."""
    MODES = "gpu", "cpu"
    CPU_FPS = 60  # far fewer pixels

    def __init__(self, on_frame, decoder, **options):
        super().__init__(on_frame, **options)
        self.decoder = decoder

    def _grab_gpu(self):
        return self._pictures("nv12")

    def _grab_cpu(self):
        return self._pictures("yuv420p")

    def _pictures(self, form):
        scaler, last, small, at, changed = av.video.reformatter.VideoReformatter(), None, None, 0, False
        while not self._quit.is_set():
            frame = self.decoder.last_frame
            if frame is not None and frame is not last:
                changed = True
                h = min(frame.height, self.height) // 2 * 2
                small = scaler.reformat(frame, frame.width * h // frame.height // 2 * 2, h, form,
                                        dst_colorspace="ITU709", dst_color_range="MPEG", interpolation="AREA")
                last = frame
                if self.turn != self.decoder.turn:
                    self.turn = self.decoder.turn
                    self.request_key()
            now = time.perf_counter()
            if small is not None and now - at >= (0.6 if changed else 2) / self._rate:
                at = now
                small.pict_type = PictureType.NONE
                yield small, changed
                changed = False
            else:
                time.sleep(0.003)  # Event.wait() would take 16 ms


# ---- for WebCodecs
def nal_units(annexb):
    return [n for n in re.split(rb"\x00{2,}\x01", annexb) if n]


def codec_string(sps):
    return "avc1." + sps[1:4].hex()
