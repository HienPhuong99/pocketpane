"""What a browser can control. Both have: name, source(on_frame, ready, bitrate) -> thread with request_key(),
set_quality() and stop(), longest, join(event, next)
-> one event for both or None, apply(event), release(), height(bitrate), trouble() -> note or None, cursor()."""
import ctypes
import math
from ctypes import wintypes

from . import pc_input
from .screen import PhoneSource, ScreenSource, monitors

SHARP_FROM = 2_500_000  # bit/s; with less, fewer pixels look better than more


class Pc:
    name = "pc"
    longest = 100  # characters typed at once

    def __init__(self, monitor=0):
        self.monitor = monitor
        self.input = pc_input.PcInput(self._rect)
        self.apply, self.release = self.input.apply, self.input.release_all
        self._why = None
        self._rect_now = None

    @staticmethod
    def join(a, b):
        return b if a[0] == b[0] == "m" else None

    def _find(self):
        found = monitors()
        self._rect_now = found[self.monitor if self.monitor < len(found) else 0]["rect"] if found else None

    def _rect(self):
        if self._rect_now is None:
            self._find()
        metrics = ctypes.windll.user32.GetSystemMetrics
        return self._rect_now or (0, 0, metrics(0), metrics(1))

    def height(self, bitrate):
        return 1080 if bitrate >= SHARP_FROM else 720

    def source(self, on_frame, ready, bitrate):
        self._find()
        return ScreenSource(on_frame, self.monitor, height=self.height(bitrate), bitrate=bitrate, ready=ready)

    def trouble(self):
        self._find()  # the resolution may have changed
        why, before = pc_input.out_of_reach(), self._why
        self._why = why
        return why if why == before else None  # for a moment while windows change it is always out of reach

    def cursor(self):
        at = wintypes.POINT()
        if not ctypes.windll.user32.GetCursorPos(ctypes.byref(at)):
            return None
        x, y, w, h = self._rect()
        return {"x": (at.x - x) / w, "y": (at.y - y) / h} if 0 <= at.x - x < w and 0 <= at.y - y < h else None


BUTTONS = {"home", "app_switcher", "notification_center", "control_center", "lock", "volumeUp", "volumeDown"}


class Phone:
    """device(): control.live.NativeDevice, or None while the iPhone is not connected. decoder: video.VideoDecoder."""
    name = "iphone"
    longest = 20_000  # a line is pasted, however long it is

    def __init__(self, device, decoder):
        self.device, self.decoder = device, decoder
        self._down = None  # where the finger is

    @staticmethod
    def join(a, b):
        """Each paste takes the iPhone 0.3 s, so what was typed meanwhile becomes one. Backspaces are characters."""
        if a[0] == b[0] == "pm":
            return b
        a, b = (e[1] if e[0] == "t" and len(e) == 2 else
                "\b" * e[1] if e[0] == "b" and len(e) == 2 and type(e[1]) is int and 0 < e[1] <= 200 else None
                for e in (a, b))
        return ["t", a + b] if isinstance(a, str) and isinstance(b, str) and len(a) + len(b) < 5000 else None

    def height(self, bitrate):
        return 1600 if bitrate >= SHARP_FROM else 1080

    def source(self, on_frame, ready, bitrate):
        return PhoneSource(on_frame, self.decoder, height=self.height(bitrate), bitrate=bitrate, ready=ready)

    def apply(self, event):
        kind, *a = event
        device = self.device()
        if device is None:
            self._down = None
            return
        if kind in ("pd", "pm", "pu"):
            x, y = (min(max(_number(v), 0.0), 1.0) for v in a)
            if kind != "pd" and self._down is None:
                return
            self._down = (x, y) if kind != "pu" else None
            device.touch(x, y, kind != "pu")
        elif kind == "w":
            x, y, amount = map(_number, a)
            device.glide(min(max(x, 0.0), 1.0), min(max(y, 0.0), 1.0), min(max(amount, -2.0), 2.0))
        elif kind == "t":
            if not isinstance(a[0], str) or len(a[0]) > pc_input.MAX_TEXT:
                raise ValueError("bad text")
            device.type_text(a[0])
        elif kind == "b":
            device.type_text("\b" * min(max(int(a[0]), 0), 200))
        elif kind == "h":
            if a[0] not in BUTTONS:
                raise ValueError("bad button")
            if a[0].startswith("volume"):
                device.press_button(a[0])
            else:
                getattr(device, a[0])()
        else:
            raise ValueError("bad event")

    def release(self):
        at, self._down = self._down, None
        device = self.device()
        if device is None:
            return
        if at is not None:
            device.touch(*at, False)
        else:
            device.stop_glide()

    def trouble(self):
        return None if self.device() is not None else "phone"

    def cursor(self):
        return None


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("not a number")
    return float(value)
