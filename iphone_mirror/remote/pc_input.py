"""Mouse and keyboard of this PC, driven by the page on the phone. See apply() for the messages."""
import ctypes
import math
import threading
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


assert ctypes.sizeof(INPUT) == (40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)
user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
user32.VkKeyScanW.argtypes = [wintypes.WCHAR]
user32.VkKeyScanW.restype = ctypes.c_short
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                         ctypes.POINTER(wintypes.DWORD)]

MOVE, ABSOLUTE, VIRTUALDESK, WHEEL, HWHEEL = 0x0001, 0x8000, 0x4000, 0x0800, 0x1000
BUTTONS = {0: (0x0002, 0x0004), 1: (0x0008, 0x0010), 2: (0x0020, 0x0040)}  # left, right, middle: down, up
EXTENDED, KEYUP, UNICODE = 0x0001, 0x0002, 0x0004
KEYS = {"backspace": 0x08, "tab": 0x09, "enter": 0x0D, "shift": 0xA0, "ctrl": 0xA2, "alt": 0xA4, "esc": 0x1B,
        "space": 0x20, "pageup": 0x21, "pagedown": 0x22, "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26,
        "right": 0x27, "down": 0x28, "insert": 0x2D, "delete": 0x2E, "win": 0x5B,
        **{f"f{n}": 0x6F + n for n in range(1, 13)}}
EXTENDED_VK = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B}
MODIFIERS = {"ctrl", "alt", "shift", "win"}
MAX_TEXT = 20000


def _send(inputs):
    array = (INPUT * len(inputs))(*inputs)
    return user32.SendInput(len(inputs), array, ctypes.sizeof(INPUT))


class PcInput:
    """``rect()`` -> (x, y, width, height) of the shown monitor in physical pixels of the virtual desktop.
    The process must be per-monitor DPI aware (a PySide6 program is, once QApplication exists)."""

    def __init__(self, rect=None, send=_send, metrics=user32.GetSystemMetrics):
        self._rect = rect or (lambda: (0, 0, metrics(0), metrics(1)))
        self._send, self._metrics = send, metrics
        self._lock = threading.RLock()
        self._keys, self._buttons = {}, set()  # held: name -> vk; button numbers

    # ---- what the page sends
    def apply(self, event):
        """[kind, ...], see below. ValueError for anything that is not well formed."""
        try:
            kind, *a = event
            if kind == "m":
                self.move(*a)
            elif kind == "d" or kind == "u":
                self.button(a[0], kind == "d")
            elif kind == "w":
                self.wheel(*a)
            elif kind == "t":
                self.text(*a)
            elif kind == "b":
                self.key("backspace", times=min(int(a[0]), 1000))
            elif kind == "k":
                self.combo(a[0])
            elif kind == "kd" or kind == "ku":
                self.hold(a[0], kind == "kd")
            else:
                raise ValueError(kind)
        except (TypeError, IndexError, KeyError, OverflowError) as e:
            raise ValueError("bad event") from e

    # ---- mouse
    def move(self, x, y):
        """x, y: 0..1 on the shown monitor."""
        x, y = float(x), float(y)
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("bad position")
        rx, ry, rw, rh = self._rect()
        px = rx + min(max(int(x * rw), 0), rw - 1)
        py = ry + min(max(int(y * rh), 0), rh - 1)
        vx, vy, vw, vh = (self._metrics(i) for i in (76, 77, 78, 79))
        # the middle of the pixel, as Windows cuts the fraction off when it turns this back into pixels
        self._mouse(MOVE | ABSOLUTE | VIRTUALDESK, ((px - vx) * 65536 + 32768) // vw,
                    ((py - vy) * 65536 + 32768) // vh)

    def button(self, number, down):
        flags = BUTTONS[number]
        with self._lock:
            if down == (number in self._buttons):
                return
            (self._buttons.add if down else self._buttons.discard)(number)
            if self._metrics(23) and number < 2:  # SM_SWAPBUTTON: SendInput presses the physical one
                flags = BUTTONS[1 - number]
            self._mouse(flags[0] if down else flags[1])

    def wheel(self, dx, dy):
        """In 1/120 of a notch; dy > 0 shows what is further down, dx > 0 what is further right."""
        dx, dy = (max(-4800, min(4800, int(v))) for v in (dx, dy))
        if dy:
            self._mouse(WHEEL, data=-dy)
        if dx:
            self._mouse(HWHEEL, data=dx)

    def _mouse(self, flags, x=0, y=0, data=0):
        self._send([INPUT(type=0, mi=MOUSEINPUT(x, y, data & 0xFFFFFFFF, flags, 0, 0))])

    # ---- keyboard
    def text(self, text):
        """Types the characters themselves, whatever keyboard layout or Vietnamese input method is on."""
        if not isinstance(text, str) or len(text) > MAX_TEXT:
            raise ValueError("bad text")
        inputs = []
        for char in text.replace("\r\n", "\n").replace("\r", "\n"):
            if char in "\n\t":
                inputs += self._vk(0x0D if char == "\n" else 0x09)
            elif char >= " " and char != "\x7f":
                data = char.encode("utf-16-le", "ignore")  # nothing for half of a surrogate pair
                units = [int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)]
                inputs += [INPUT(type=1, ki=KEYBDINPUT(0, u, UNICODE | up, 0, 0)) for up in (0, KEYUP) for u in units]
        for i in range(0, len(inputs), 200):
            self._send(inputs[i:i + 200])

    def key(self, name, times=1):
        self._send(self._vk(self._code(name)) * max(times, 0) or [])

    def combo(self, text):
        """"ctrl+shift+esc": the last one is the key, the others are held around it."""
        if not isinstance(text, str) or len(text) > 40:
            raise ValueError("bad keys")
        if text == "+" or text.endswith("++"):
            names = [n for n in text[:-1].split("+") if n] + ["+"]
        else:
            names = text.split("+")
        *mods, name = names
        if not set(mods) <= MODIFIERS or len(mods) > 4:
            raise ValueError("bad keys")
        code = self._code(name)
        if code == 0x4C and "win" in {*mods, *self._keys}:
            return  # the lock screen cannot be seen or unlocked from the phone
        codes = [KEYS[m] for m in mods if m not in self._keys]
        self._send([i for c in codes for i in self._vk(c)[:1]] + self._vk(code) +
                   [i for c in reversed(codes) for i in self._vk(c)[1:]])

    def hold(self, name, down):
        with self._lock:
            if name not in MODIFIERS:
                raise ValueError("bad key")
            if down != (name in self._keys):
                if down:
                    self._keys[name] = KEYS[name]
                else:
                    del self._keys[name]
                self._send([self._vk(KEYS[name])[0 if down else 1]])

    @staticmethod
    def _code(name):
        if name in KEYS:
            return KEYS[name]
        if len(name) != 1:
            raise ValueError("bad key")
        code = user32.VkKeyScanW(name) & 0xFF
        if code == 0xFF:
            raise ValueError("bad key")
        return code

    @staticmethod
    def _vk(code):
        flags = EXTENDED if code in EXTENDED_VK else 0
        scan = user32.MapVirtualKeyW(code, 0)
        return [INPUT(type=1, ki=KEYBDINPUT(code, scan, flags | up, 0, 0)) for up in (0, KEYUP)]

    def release_all(self):
        with self._lock:
            for name in list(self._keys):
                self.hold(name, False)
            for number in list(self._buttons):
                self.button(number, False)


def out_of_reach():
    """Why the window in front does not react to the phone: "admin", "locked", or None. Windows drops input
    for windows of a program with more rights than this one without any error."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:  # also for a moment while windows change: tell the user only when it stays
        desktop = user32.OpenInputDesktop(0, False, 0x0001)
        if desktop:
            user32.CloseDesktop(ctypes.c_void_p(desktop))
        return None if desktop else "locked"
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if _elevated(kernel32.GetCurrentProcessId()):
        return None
    return "admin" if _elevated(pid.value) else None


user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
user32.OpenInputDesktop.restype = ctypes.c_void_p


def _elevated(pid):
    process = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return True
    token, value, size = wintypes.HANDLE(), wintypes.DWORD(), wintypes.DWORD()
    try:
        if not advapi32.OpenProcessToken(process, 0x0008, ctypes.byref(token)):
            return True  # refused: it has more rights than we do
        advapi32.GetTokenInformation(token, 20, ctypes.byref(value), 4, ctypes.byref(size))  # TokenElevation
        return bool(value.value)
    finally:
        if token:
            kernel32.CloseHandle(token)
        kernel32.CloseHandle(process)
