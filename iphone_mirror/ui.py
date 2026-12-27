"""iPhone-shaped floating window (PySide6).

Control off (default): the window is a plain mirror. Drag it anywhere to move it,
double-click to switch between big and normal size.

Control on (WebDriverAgent ready, see control/): mouse and keyboard input on the
phone area goes to the iPhone. Click = tap, press and hold = long press, drag =
swipe, double-click = double tap, wheel = scroll, typing = text. Ctrl+drag = two
fingers on opposite sides of the middle: zoom, turn. On a PC with a touch screen
the fingers themselves go to the iPhone (iOS 27+). The window is then moved by
dragging the top bar or with Alt+drag anywhere.

The rim around the phone belongs to its edges: a drag that starts there is a swipe
from that edge. Below it lies the dock: Back, Home, App Switcher and Ask AI.
"""
import contextlib
import functools
import logging
import math
import os
import ctypes
import threading
import time
from pathlib import Path

from PySide6.QtCore import QBuffer, QEvent, QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QEventPoint,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QIcon,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
    QTransform,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QSystemTrayIcon,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from . import ai, autostart, lang, toast
from .config import APP_DIR, APP_NAME, save_folder
from .control import ERROR, MSG_CABLE, MSG_NO_CABLE, OFF, READY, STARTING
from .discovery import default_address
from .lang import t
from .launcher import OpenDialog, TextDialog
from .photos import PhotosDialog
from .remote.window import RemoteControl
from .settings_window import SettingsDialog
from .update import Updates
from .share import FileShare

log = logging.getLogger(__name__)

SHADOW = 22  # px around the phone: its rim of glass and the drop shadow of that. Drags from an edge start here
BAR = 40  # px above the phone for the top bar
DOCK = 50  # px below the phone (and its rim) for Ask AI
WING = 44  # px to the right of the phone (and its rim) for the buttons
RAIL = ("control", "back", "home2", "apps", "stats", "rec", "shot", "remote", "files")
FRAME_H = BAR + 2 * SHADOW + DOCK  # what the window is higher than the phone
DEFAULT_ASPECT = 1179 / 2556  # iPhone portrait

# input mapping when iPhone control is on
MAX_FINGERS = 5  # the iPhone takes no more at once
LONG_PRESS_S = 0.5  # hold at least this long without moving = long press
TAP_SLOP = 6.0  # px the mouse may move before a press becomes a swipe
SWIPE_MIN_S, SWIPE_MAX_S = 0.06, 1.5  # swipe duration = real drag time, clamped
DOUBLE_TAP_MS = 200  # a click is held back this long in case a second click makes it a double tap
WHEEL_BATCH_MS = 120  # wheel notches are summed for this long, then sent as one scroll
TYPE_BATCH_MS = 80  # typed characters are buffered for this long, then sent together
HINT_S = 2.6  # how long a status hint stays in the top bar

# Ctrl+wheel resizing: per 120 units of wheel delta (one notch). Touchpad pinches and smooth
# scrolling send many small deltas, which are summed and applied at most every ZOOM_MS.
ZOOM_PER_NOTCH = 1.06
ZOOM_MS = 30
ASK = "Ask AI..."
RESCALE_MS = 80  # after the last size change, the shown frame is scaled again from the original

# Windows virtual-key codes: shortcuts must also work with non-Latin keyboard layouts
VK_H, VK_I, VK_J, VK_M, VK_R, VK_S, VK_U = 0x48, 0x49, 0x4A, 0x4D, 0x52, 0x53, 0x55
VK_B, VK_K, VK_L, VK_N, VK_V = 0x42, 0x4B, 0x4C, 0x4E, 0x56
VK_A, VK_C, VK_X, VK_Z = 0x41, 0x43, 0x58, 0x5A
VK_O, VK_T, VK_OEM_COMMA = 0x4F, 0x54, 0xBC
# keys that go to the iPhone as keys (live only). HID usages; what Ctrl does on Windows is Cmd or Option there
HID_SHIFT, HID_OPTION, HID_CMD = 0xE1, 0xE2, 0xE3
HID_KEYS = {
    Qt.Key_Left: (0x50,), Qt.Key_Right: (0x4F,), Qt.Key_Up: (0x52,), Qt.Key_Down: (0x51,), Qt.Key_Delete: (0x4C,),
    Qt.Key_Home: (HID_CMD, 0x50), Qt.Key_End: (HID_CMD, 0x4F), Qt.Key_Tab: (0x2B,), Qt.Key_Backtab: (0x2B,),
    Qt.Key_Escape: (0x29,),
}
HID_CTRL_KEYS = {
    Qt.Key_Left: (HID_OPTION, 0x50), Qt.Key_Right: (HID_OPTION, 0x4F), Qt.Key_Backspace: (HID_OPTION, 0x2A),
    Qt.Key_A: (HID_CMD, 0x04), Qt.Key_X: (HID_CMD, 0x1B), Qt.Key_Z: (HID_CMD, 0x1D),
}
HID_CTRL_VKS = {VK_A: Qt.Key_A, VK_X: Qt.Key_X, VK_Z: Qt.Key_Z}
PASTE_MAX = 2000  # characters typed by one Ctrl+V (WDA types ~60/s: about half a minute)
VK_OEM_PLUS, VK_OEM_MINUS, VK_ADD, VK_SUBTRACT = 0xBB, 0xBD, 0x6B, 0x6D

GREEN, ORANGE, RED = QColor("#30d158"), QColor("#ff9f0a"), QColor("#ff453a")
INK = QColor("#141824")  # on the glass
GLASS = 0.48  # how white it is. What is behind it is not blurred: Windows 10 only blurs whole rectangles
OPACITIES = (1.0, 0.9, 0.75, 0.5)
# stream quality presets: label -> requested (width, height); the iPhone scales its screen into it
QUALITIES = (("720p", 1280, 720), ("1080p", 1920, 1080), ("1440p", 2560, 1440))
FRAME_RATES = (30, 60)

# SetThreadExecutionState flags
ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x00000001, 0x00000002


def keep_awake(on: bool) -> bool:
    """Keep Windows (system and display) awake, or allow sleep again. The request belongs
    to the calling thread, so it is always made from the GUI thread."""
    try:
        flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED if on else 0)
        return bool(ctypes.windll.kernel32.SetThreadExecutionState(flags))
    except (AttributeError, OSError):  # not Windows
        return False


def translate(menu):
    for a in menu.actions():
        if not a.data():  # else it is the user's own text
            a.setText(t(a.text()))
        if a.menu() is not None:
            translate(a.menu())


class Bridge(QObject):
    """Carries callbacks from worker threads to the GUI thread (queued signals)."""

    frame = Signal(object, int, int)  # emitted on the GUI thread, see post_frame
    event = Signal(str, dict)
    control = Signal(str, str)  # Controller.on_state(state, message)
    _frame_posted = Signal()

    def __init__(self):
        super().__init__()
        self._latest = None  # newest frame the GUI thread has not taken yet
        self._lock = threading.Lock()
        self._frame_posted.connect(self._take_frame, Qt.QueuedConnection)

    def post_frame(self, arr, src_w, src_h):
        """Decoder thread. Only the newest frame is kept: when the GUI thread is busy it shows
        the latest picture next, instead of working through (and holding in memory) a backlog."""
        with self._lock:
            waiting = self._latest is not None
            self._latest = (arr, src_w, src_h)
        if not waiting:
            self._frame_posted.emit()

    def _take_frame(self):
        with self._lock:
            item, self._latest = self._latest, None
        if item is not None:
            self.frame.emit(*item)


@functools.lru_cache(maxsize=64)
def font(size: int, bold: bool = False) -> QFont:
    """Fonts and their metrics are cached: resolving a font (and measuring text with a new
    QFontMetrics) costs several milliseconds on Windows, far too much to do every frame."""
    return QFont("Segoe UI", size, QFont.DemiBold if bold else QFont.Normal)


@functools.lru_cache(maxsize=64)
def metrics(size: int, bold: bool = False) -> QFontMetrics:
    return QFontMetrics(font(size, bold))


@functools.lru_cache(maxsize=256)
def text_width(size: int, bold: bool, text: str) -> int:
    return metrics(size, bold).horizontalAdvance(text)


@functools.cache
def app_icon() -> QIcon:
    return QIcon(str(Path(__file__).with_name("icon.png")))


def ink(alpha: int) -> QColor:
    return QColor(INK.red(), INK.green(), INK.blue(), alpha)


def pill(p, rect, alpha=190):
    """A denser piece of glass, which keeps what is on it readable over anything."""
    p.setPen(QPen(QColor(255, 255, 255, 170), 1))
    p.setBrush(QColor(255, 255, 255, alpha))
    r = min(rect.width(), rect.height()) / 2
    p.drawRoundedRect(rect, r, r)


# ---------------------------------------------------------------- input helpers
def clamp01(v: float) -> float:
    return 0.0 if v < 0 else 1.0 if v > 1 else float(v)


def to_fraction(rect: QRectF, pos) -> tuple:
    """Window position -> (x, y) as fractions 0..1 of the phone screen rect, clamped."""
    w, h = rect.width() or 1.0, rect.height() or 1.0
    return clamp01((pos.x() - rect.x()) / w), clamp01((pos.y() - rect.y()) / h)


def swipe_seconds(held: float) -> float:
    return max(SWIPE_MIN_S, min(SWIPE_MAX_S, held))


def key_text(event) -> str:
    """Text a key press types on the iPhone: printable characters, '\\b' or '\\n' ('' = none)."""
    mods = event.modifiers()
    ctrl, alt = bool(mods & Qt.ControlModifier), bool(mods & Qt.AltModifier)
    if ctrl != alt:  # Ctrl+key / Alt+key are shortcuts; Ctrl+Alt is AltGr on Windows (still typing)
        return ""
    k = event.key()
    if k == Qt.Key_Backspace:
        return "\b"
    if k in (Qt.Key_Return, Qt.Key_Enter):
        return "\n"
    t = event.text()
    return t if t and all(c.isprintable() for c in t) else ""


def is_key(event, keys, vks=()) -> bool:
    return event.key() in keys or (bool(vks) and event.nativeVirtualKey() in vks)


def qr_image(text) -> QImage:
    import segno

    rows = [bytes(255 * (1 - bit) for bit in row) for row in segno.make(text, micro=False).matrix_iter(scale=6, border=4)]
    return QImage(b"".join(rows), len(rows[0]), len(rows), len(rows[0]), QImage.Format_Grayscale8).copy()


class PhoneWindow(QWidget):
    phone_notice = Signal(str, str)  # (app, text) of a notification on the iPhone, from the connection's thread
    camera_opened = Signal()  # on the iPhone, from the connection's thread
    notice = Signal(str, str)  # (title, text) from worker threads, shown as a notification
    clicked = Signal(object)  # what the click on a notification does, from a thread of Windows
    copied = Signal(str)  # text copied on the iPhone, from the control thread
    def __init__(self, settings, receiver_ref, controller=None):
        super().__init__()
        # on the PC's touch screen: Qt's id -> (number on the iPhone, x, y), fractions. First: event() is called early
        self._fingers = {}
        self.settings = settings
        self.rx = receiver_ref  # set later by main
        self.ctrl = controller  # control.Controller (optional)
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(app_icon())
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setAttribute(Qt.WA_AcceptTouchEvents)
        self._apply_flags()
        self.setWindowOpacity(max(0.3, min(1.0, float(settings.get("opacity") or 1.0))))
        self._awake = False  # keep_awake() requested

        self.image = None  # QImage of the current frame (device pixels)
        self._array = None  # keeps the ndarray behind self.image alive
        self.src_size = None
        self.aspect = DEFAULT_ASPECT
        self.state = "starting"
        self.info = {}
        self.client = None
        self.fullscreen = False
        self._normal_pos = None  # window position to return to after full screen
        self.hover = False
        self.drag_offset = None
        self.fps = 0.0
        self.kbps = 0.0
        self.show_stats = False  # Ctrl+I overlay
        self._bytes0 = 0
        self._frames = 0
        self._fps_t = time.time()
        self._hide_bar = QTimer(self, singleShot=True, interval=1200, timeout=self._bar_off)
        self._hover_btn = None
        self._hint_text = ""
        self._hint_until = 0.0
        self._zoom_acc = 0  # Ctrl+wheel delta not applied yet
        self._zoom_timer = QTimer(self, singleShot=True, interval=ZOOM_MS, timeout=self._apply_zoom)

        # iPhone control
        self.control_state = OFF  # controller state as of the last on_control (GUI thread)
        self.control_message = ""
        self._control_serial = 0  # Controller.snapshot() serial of the shown state
        self._error_serial = None  # serial of the last error shown in a message box
        self._error_box = None
        self._ask_box = None  # "Allow this iPhone?"
        self._pin_box = None
        self._refused = set()  # device IDs the user said no to, until the app is restarted
        self._g = None  # gesture in progress: dict(pos0, pos, t0, moved, done, double, pinch)
        self._long_timer = QTimer(self, singleShot=True, interval=int(LONG_PRESS_S * 1000), timeout=self._on_long_press)
        self._pending_tap = None  # (x, y) fractions of a click that may still become a double tap
        self._tap_timer = QTimer(self, singleShot=True, interval=DOUBLE_TAP_MS, timeout=self._flush_tap)
        self._wheel_acc = 0.0
        self._wheel_pos = (0.5, 0.5)
        self._wheel_timer = QTimer(self, singleShot=True, interval=WHEEL_BATCH_MS, timeout=self._flush_wheel)
        self._type_buf = ""
        self._type_timer = QTimer(self, singleShot=True, interval=TYPE_BATCH_MS, timeout=self._flush_type)
        self._preedit = ""  # text an input method is still composing
        self._ime_forced = None  # composing text sent by _commit_composition: skip it if the IME commits it too
        self._effects = []  # touch feedback: dict(kind, a, b, t, life), positions as fractions
        self._anim = QTimer(self, interval=16, timeout=self._tick)
        self._chrome_cache = None  # (key, pieces): see _chrome
        self._scaler = None  # av VideoReformatter of the GUI thread, see _rescale
        # after a resize: scale the last frame again (the iPhone sends none while its screen is still)
        self._handover = QTimer(self, singleShot=True, interval=5000, timeout=self._no_handover)
        self._rescale_timer = QTimer(self, singleShot=True, interval=RESCALE_MS, timeout=self._rescale)
        self._rec_timer = QTimer(self, interval=500, timeout=self._rec_tick)  # REC clock in the top bar
        self._saved_folder = None  # opened when the "saved" notification is clicked
        self._clicked = lambda: None  # what a click on a notification of the tray icon does: see _tell
        self._setup_win = None  # SetupWindow, created on first use
        self._settings_win = None  # SettingsDialog while it is open
        self._asked, self._asked_at = [], 0  # requests to the AI since the start; the one shown with Up and Down
        self._draft = ""  # what was being written before Up
        lang.use(settings.get("language"))
        self.setFocusPolicy(Qt.StrongFocus)
        self.copied.connect(self._copied)
        self.clicked.connect(lambda do: do())
        self.ai = ai.Assistant(APP_DIR / "ai", self)
        self.ai.step.connect(self._ai_step)
        self.ai.done.connect(self._ai_done)
        self._chat = QLineEdit(self)
        self._chat.setFocusPolicy(Qt.ClickFocus)  # the keyboard is the iPhone's until it is clicked
        self._chat.setMaxLength(2000)
        self._chat.setStyleSheet("QLineEdit { background: transparent; border: none; color: #141824; "
                                 "placeholder-text-color: rgba(20, 24, 36, 190); }")
        self._chat.setPlaceholderText(t(ASK))
        self._chat.setFont(font(9))
        self._chat.returnPressed.connect(self._ask_ai)
        self._chat.installEventFilter(self)
        self._chat.hide()
        self._answer = QLabel(self)
        self._answer.setTextFormat(Qt.PlainText)
        self._answer.setWordWrap(True)
        self._answer.setFont(font(9))
        self._answer.setStyleSheet("background: rgba(248, 250, 255, 240); color: #141824; border-radius: 14px; padding: 10px;")
        self._answer.setToolTip(t("Click to close"))
        self._answer.mousePressEvent = lambda _: self._answer.hide()
        self._answer.hide()
        self.notice.connect(self._show_message)
        self.phone_notice.connect(self._show_phone_notice)
        self.camera_opened.connect(self._let_go_for_camera)
        self._qr_box = None  # the window with a QR code
        self.remote = RemoteControl(self, self._remote_phone, lambda: self.rx.decoder, default_address, qr_image,
                                    self.notice.emit, lambda url: self.ctrl.open_url(url))
        self.files = FileShare(save_folder(settings, "Downloads"), self._file_received)
        if controller is not None:
            controller.in_use = lambda: bool((self.rx and self.rx.recorder) or self.ai.busy or self.remote.remote)

        screen = QApplication.primaryScreen().availableGeometry()
        ph = int(settings.get("phone_height") or 0) or int(screen.height() * 0.72)
        self.phone_h = max(320, min(ph, screen.height() - FRAME_H))
        self._relayout(keep_center=False)
        x, y = settings.get("x"), settings.get("y")
        if x is not None and y is not None:
            c = QPoint(int(x) + self.width() // 2, int(y) + self.height() // 2)
            at = QApplication.screenAt(c)
            if at is None:  # saved position is off-screen now
                x = y = None
            else:  # the buttons at the bottom must not start behind the taskbar
                area = at.availableGeometry()
                y = max(area.top(), min(int(y), area.bottom() + 1 - self.height()))
        if x is None or y is None:
            x = screen.right() - self.width() - 40
            y = screen.top() + (screen.height() - self.height()) // 2
        self.move(int(x), int(y))

        self._tray = None
        self._setup_tray()
        self.updates = Updates(self)

    # ------------------------------------------------------------ geometry
    def _apply_flags(self):
        flags = Qt.FramelessWindowHint | Qt.Window
        if self.settings.get("always_on_top", False):
            flags |= Qt.WindowStaysOnTopHint
        self.setWindowFlags(flags)

    def phone_size(self):
        if self.fullscreen:
            r = self.phone_rect()
            return round(r.width()), round(r.height())
        if self.aspect <= 1:  # portrait: height is the reference
            h = self.phone_h
            w = round(h * self.aspect)
        else:  # landscape: keep the same long side
            w = self.phone_h
            h = round(w / self.aspect)
        return w, h

    def phone_rect(self) -> QRectF:
        """Where the iPhone screen is drawn. Its edges lie on whole device pixels (they would
        not at 125% or 150% display scaling), so a frame scaled to this size is copied to the
        screen 1:1 instead of being resampled, which is both sharper and much faster."""
        if self.fullscreen:  # as big as the screen allows, centred
            sw, sh = self.width(), self.height()
            w = min(sw, sh * self.aspect)
            h = w / self.aspect
            x, y = (sw - w) / 2, (sh - h) / 2
        else:
            x, y = SHADOW, SHADOW + BAR
            w, h = self.phone_size()
        dpr = self.devicePixelRatioF()
        return QRectF(round(x * dpr) / dpr, round(y * dpr) / dpr, round(w * dpr) / dpr, round(h * dpr) / dpr)

    def corner_radius(self) -> float:
        w, h = self.phone_size()
        return min(w, h) * (0.04 if self.fullscreen else 0.135)

    def _relayout(self, keep_center=True):
        if self.fullscreen:  # the window covers the screen; only the phone area changes
            self._update_target()
            self._place_chat()
            self.update()
            return
        w, h = self.phone_size()
        center = self.geometry().center()
        self.setFixedSize(w + 2 * SHADOW + WING, h + FRAME_H)
        if keep_center:
            g = self.geometry()
            g.moveCenter(center)
            self.move(g.topLeft())
        self._update_target()
        self._place_chat()
        self.update()

    def _keep_in_sight(self):
        """The iPhone was turned: the buttons at the right and at the top stay on the screen."""
        screen = self.screen()
        if self.fullscreen or screen is None:
            return
        area = screen.availableGeometry()
        x = min(max(self.x(), area.left()), area.right() + 1 - self.width())
        y = max(area.top(), min(self.y(), area.bottom() + 1 - self.height()))
        self.move(x, y)

    def _target(self) -> tuple:
        """Size of the phone screen in device pixels: what frames are scaled to."""
        r, dpr = self.phone_rect(), self.devicePixelRatioF()
        return round(r.width() * dpr), round(r.height() * dpr)

    def _update_target(self):
        if self.rx is None:
            return
        target = self._target()
        if self.rx.decoder.target != target:
            self.rx.decoder.target = target
            self._rescale_timer.start()

    def _rescale(self):
        """Scale the last decoded frame to the window again. The iPhone sends a frame only when
        its screen changes, so without this a still screen stays blurry after the window grew,
        and stays empty after the window was hidden."""
        frame = getattr(self.rx.decoder, "last_frame", None) if self.rx else None
        if frame is None or self.state not in ("mirroring", "paused") or not self._on_screen():
            return
        from .video import to_bgra

        if self._scaler is None:
            from av.video.reformatter import VideoReformatter

            self._scaler = VideoReformatter()  # the decoder thread has its own
        try:
            self._set_image(to_bgra(frame, self._target(), self._scaler, getattr(self.rx.decoder, "turn", 0)))
        except Exception:
            log.exception("could not rescale the frame")
        self.update()

    def _on_screen(self) -> bool:
        return self.isVisible() and not self.isMinimized()

    def _update_visible(self):
        """Tell the decoder whether anyone can see the picture (it skips scaling if not)."""
        if self.rx is None:
            return
        shown = self._on_screen()
        was = getattr(self.rx.decoder, "visible", True)
        self.rx.decoder.visible = shown
        if shown and not was:
            self._rescale()  # frames that arrived meanwhile were not scaled

    def showEvent(self, e):
        self._update_visible()

    def hideEvent(self, e):
        self._update_visible()

    def changeEvent(self, e):
        if e.type() == QEvent.WindowStateChange:  # minimized or restored
            self._update_visible()
        super().changeEvent(e)

    def set_phone_height(self, h):
        if self.fullscreen:
            return
        screen = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        self.phone_h = int(max(320, min(h, screen.height() + 400)))
        self._relayout()
        self.settings["phone_height"] = self.phone_h

    def toggle_fullscreen(self):
        if self.fullscreen:
            self.fullscreen = False
            self.showNormal()
            self._relayout(keep_center=False)
            if self._normal_pos is not None:
                self.move(self._normal_pos)
        else:
            self._normal_pos = self.pos()
            self.fullscreen = True
            self.setMinimumSize(0, 0)
            self.setMaximumSize(16777215, 16777215)  # QWIDGETSIZE_MAX: undo setFixedSize
            self.showFullScreen()
            self.hover = False  # shown again when the mouse goes to the top
            self._hint("Full screen - Esc stops the AI, F11 leaves" if self.ai.busy else
                       "Full screen - press F11 or Esc to leave")
        self._update_target()
        self._place_chat()
        self.update()

    def resizeEvent(self, e):
        if self.fullscreen:
            self._update_target()
            self._place_chat()

    def _toggle_size(self):
        screen = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        target = int((screen.height() - FRAME_H) * (0.97 if self.aspect <= 1 else 0.55))
        if abs(self.phone_h - target) < 20:
            target = int(screen.height() * 0.6)
        self.set_phone_height(target)

    # ------------------------------------------------------------ data from receiver / controller
    def _set_image(self, arr):
        """arr: BGRA ndarray (h, w, 4). video.to_bgra returns a view whose rows are padded:
        QImage reads those in place (bytes per line = the row stride), nothing is copied."""
        h, w = arr.shape[:2]
        self._array = arr
        rows = arr if arr.flags.c_contiguous else arr.base
        self.image = QImage(rows.data, w, h, arr.strides[0], QImage.Format_RGB32)

    def on_frame(self, arr, src_w, src_h):
        """A decoded frame. arr is None while the window is hidden (see _update_visible)."""
        if src_w <= 0 or src_h <= 0:
            return
        # A frame normally repaints only the phone screen. The whole window is needed when the
        # first picture of a session arrives (the bezel changes), and while the stream info box
        # is shown (in a small window it reaches past the phone screen).
        everything = self.image is None or self.state != "mirroring" or self.show_stats
        if arr is not None:
            self._set_image(arr)
        aspect = src_w / src_h
        if self.src_size != (src_w, src_h):
            self.src_size = (src_w, src_h)
            if self.ctrl is not None:
                self.ctrl.screen_aspect = aspect  # lets the controller notice a rotation at once
            if abs(aspect - self.aspect) > 0.01:
                self.aspect = aspect
                self._relayout()
                self._keep_in_sight()
        if self.state != "mirroring":
            self._handover.stop()
            self.state = "mirroring"
            self._update_awake()
        if arr is None and self._on_screen():
            self._rescale()  # decoded while the window was still hidden, shown by now
        self._frames += 1
        now = time.time()
        if now - self._fps_t >= 1:
            self.fps = self._frames / (now - self._fps_t)
            total = getattr(self.rx.decoder, "bytes", 0) if self.rx else 0
            self.kbps = (total - self._bytes0) * 8 / 1000 / (now - self._fps_t)
            self._bytes0 = total
            self._frames, self._fps_t = 0, now
            everything = everything or self._bar_on()  # the fps in it
        if everything:
            self.update()
        else:  # the shadow and the top bar are not painted again
            self.update(self.phone_rect().toAlignedRect())

    def _no_handover(self):
        if self.state == "connecting":
            self.on_event("mirror_stopped", {})

    def on_event(self, event, info):
        log.debug("ui event %s %s", event, info)
        if event in ("connecting", "mirror_stopped"):
            self._handover.stop()
        if event == "listening":
            self.info = info
            if self.state in ("starting", "error"):
                self.state = "waiting"
        elif event == "connecting":
            # started in the tray (--tray): show up when the iPhone connects, but not when only the cable came or went
            if not self.isVisible() and getattr(self.ctrl, "message", "") not in (MSG_CABLE, MSG_NO_CABLE):
                self._show_front()
            self.client = info.get("name")
            self.state = "connecting"
            ip = info.get("ip")
            if self.ctrl is not None and ip:
                self.ctrl.device_ip = ip  # WebDriverAgent may already listen on the phone's Wi-Fi address
        elif event == "source":
            self.client = info.get("name")
        elif event == "format":
            if self.control_state == READY and self._other_phone():  # its picture replaces that of the controlled one
                self._drop_input()
                self._phone("")  # says why there is no control
            if self.state != "mirroring":
                self.state = "connecting"
        elif event == "paused":
            self.state = "paused"
            self.fps = self.kbps = 0.0  # no frames while the iPhone is locked
        elif event == "mirror_stopped" and info.get("live") and self.image is not None:
            self.state = "connecting"  # the last picture stays until that of the direct connection is here
            self.fps = self.kbps = 0.0
            self._drop_input()
            self._handover.start()
        elif event == "sound_back":
            self._hint("Sound on the iPhone. Ctrl+M: here too")
            return
        elif event == "mirror_stopped":
            self.state = "waiting"
            self.fps = self.kbps = 0.0
            self.image = None
            self._array = None
            self.src_size = None
            if self.ctrl is not None:
                self.ctrl.screen_aspect = None
            self._drop_input()  # the screen it was aimed at is gone
            if abs(self.aspect - DEFAULT_ASPECT) > 0.01:
                self.aspect = DEFAULT_ASPECT
                self._relayout()
                self._keep_in_sight()
        elif event == "device_denied":
            self._ask_device(info.get("id") or "", info.get("name") or "iPhone")
            return  # nothing about a running session changes
        elif event == "pin":
            self._show_pin(**info)
            return
        elif event == "decrypt_error":
            self.state = "decrypt_error"
        elif event == "error":
            self.state = "error"
            self.info = dict(self.info, message=info.get("message", ""))
        self._update_awake()  # only while frames arrive: not when paused (iPhone locked) or stopped
        self.update()

    def on_control(self, state, message):
        """Controller state change; connected through Bridge.control, so this runs on the GUI thread.

        Notifications from the control thread are queued, while stop() on the GUI thread
        notifies directly, so they can arrive out of order. The arguments are therefore only
        a wake-up call: the controller's current state is what gets shown."""
        if self.ctrl is not None:
            state, message, serial = self.ctrl.snapshot()
        else:
            serial = self._control_serial + 1
        message = message or ""
        changed = (state, message) != (self.control_state, self.control_message)
        became_ready = state == READY and self.control_state != READY
        new_error = state == ERROR and serial != self._error_serial  # each failure once, also a repeated one
        self.control_state, self.control_message = state, message
        self._control_serial = serial
        # input methods (e.g. Microsoft Vietnamese Telex, Chinese/Japanese IMEs) deliver their
        # composed text through inputMethodEvent, and only to widgets that accept it
        self.setAttribute(Qt.WA_InputMethodEnabled, state == READY)
        if state in (OFF, ERROR) and self.ai.busy:
            self.ai.stop()  # it has a connection of its own and would go on
        self._place_chat()
        if state != READY:
            self._drop_input()
        if new_error:
            self._error_serial = serial
            self._show_control_error(self.control_message or "iPhone control failed.")
        self._listen_for_notices()
        if became_ready and not self._live_connection():
            threading.Thread(target=self._check_expiry, name="wda-expiry", daemon=True).start()
        if changed or new_error:
            self._hint_text = ""  # the new control status replaces any older hint
            self._flash_bar()
        self._update_anim()
        self.update()

    def _update_awake(self):
        want = self.state == "mirroring" and bool(self.settings.get("keep_awake", True))
        if want != self._awake:
            self._awake = want
            keep_awake(want)

    def _set_opacity(self, value):
        self.settings["opacity"] = value
        self.settings.save()
        self.setWindowOpacity(value)

    def _toggle_autostart(self):
        on = autostart.set_enabled(not autostart.enabled())
        self._hint("Starts with Windows, in the tray" if on else "Does not start with Windows")

    def _toggle_keep_awake(self):
        self.settings["keep_awake"] = not self.settings.get("keep_awake", True)
        self.settings.save()
        self._update_awake()

    def _ask_device(self, device_id, name):
        """An iPhone that is not allowed tried to connect. It was refused already: waiting for an
        answer could run into a timeout on the iPhone, so the user allows it and connects again."""
        if not device_id or device_id in self._refused or self._ask_box is not None:
            return
        box = QMessageBox(QMessageBox.Question, t("New iPhone"), "", QMessageBox.NoButton, self)
        box.setTextFormat(Qt.PlainText)  # the name comes from the network
        box.setText(t(f'"{name}" wants to show its screen on this PC.'))
        box.setInformativeText(t(f"Device ID: {device_id}\n\nIf you allow it, choose this PC again in "
                                 "Screen Mirroring on the iPhone."))
        box.addButton(t("Allow"), QMessageBox.AcceptRole)
        no = box.addButton(t("Don't Allow"), QMessageBox.RejectRole)
        box.setDefaultButton(no)
        box.setEscapeButton(no)
        box.setWindowModality(Qt.NonModal)
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.finished.connect(lambda _: self._device_answer(device_id, name))
        self._ask_box = box
        box.show()

    def _device_answer(self, device_id, name):
        box, self._ask_box = self._ask_box, None
        if box.buttonRole(box.clickedButton()) == QMessageBox.AcceptRole and self.rx:
            self.rx.allow_device(device_id, name)
            self._hint(f"{name} is allowed - connect it again")
        else:
            self._refused.add(device_id)

    def _show_pin(self, code, seconds=0):
        """The code that an iPhone asks for the first time; "" once it was typed."""
        old, self._pin_box = self._pin_box, None
        if old is not None:
            old.blockSignals(True)
            old.close()
        if not code:
            return
        self._show_front()  # the iPhone waits, and the window may be in the tray
        box = QMessageBox(QMessageBox.NoIcon, t("New iPhone"), "", QMessageBox.NoButton, self)
        box.setTextFormat(Qt.RichText)
        box.setText(f'<p>{t("Type this code on the iPhone:")}</p><p align="center" style="font-size:32pt"><b>{code}</b></p>')
        box.setEscapeButton(box.addButton(t("Cancel"), QMessageBox.RejectRole))
        box.setWindowModality(Qt.NonModal)
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.finished.connect(self._pin_closed)
        QTimer.singleShot(seconds * 1000, box, box.close)
        self._pin_box = box
        box.show()

    def _pin_closed(self):
        self._pin_box = None
        self.rx.cancel_pin()

    def _toggle_only_allowed(self):
        on = not self.settings.get("only_allowed")
        self.rx.set_only_allowed(on)
        self._refused.clear()
        self._hint("Only allowed iPhones can connect" if on else "Any iPhone on this network can connect")

    def _forget_device(self, device_id):
        self.rx.forget_device(device_id)
        self._refused.discard(device_id)
        self._hint("Removed - it has to be allowed again")

    def _allowed_menu(self, parent):
        menu = parent.addMenu("Allowed iPhones")
        menu.setEnabled(self.rx is not None)
        only = QAction("Only Allowed iPhones Can Connect", menu, checkable=True,
                       checked=bool(self.settings.get("only_allowed")))
        only.triggered.connect(self._toggle_only_allowed)
        menu.addAction(only)
        devices = self.settings.get("allowed_devices")
        if isinstance(devices, dict) and devices:
            menu.addSeparator()
            for device_id, name in devices.items():
                label = f"Remove {name} ({device_id[-5:]})".replace("&", "&&")
                menu.addAction(label, lambda d=device_id: self._forget_device(d))
        return menu

    def _show_control_error(self, message):
        if self._error_box is not None:
            try:
                self._error_box.close()
            except RuntimeError:  # already deleted
                pass
        box = QMessageBox(QMessageBox.Warning, t("iPhone control"), t(message), QMessageBox.Ok, self)
        box.setWindowModality(Qt.NonModal)
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.setTextInteractionFlags(Qt.TextSelectableByMouse)
        guide = box.addButton(t("Setup Guide"), QMessageBox.HelpRole)
        guide.clicked.connect(self.open_setup)
        box.show()
        self._error_box = box

    def open_setup(self):
        """The 'Set Up iPhone Control' checklist window."""
        from .setup_window import SetupWindow

        if self._setup_win is None:
            self._setup_win = SetupWindow(self, start_control=self._start_control)
        self._setup_win.show()
        self._setup_win.raise_()
        self._setup_win.activateWindow()

    def _start_control(self):
        if self.ctrl is not None and not self.ctrl.active:
            self.ctrl.start()

    def _check_expiry(self):
        """Background check (worker thread), started when control becomes ready."""
        from .control import setup

        text = setup.expiry_warning()
        if text:
            try:
                self.notice.emit("iPhone control", text)
            except RuntimeError:  # window deleted meanwhile
                pass

    # ------------------------------------------------------------ painting
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        rect = self.phone_rect()
        r = self.corner_radius()
        showing = self.image is not None and self.state in ("mirroring", "paused", "connecting")
        chrome = self._chrome(rect, r, showing)

        if self.fullscreen:
            p.fillRect(self.rect(), Qt.black)
        else:
            for pos, shadow, _ in chrome:
                p.drawPixmap(pos, shadow)

        if showing:
            # a frame scaled to the window (the usual case) maps 1:1 to device pixels: see phone_rect
            brush = QBrush(self.image)
            t = QTransform()
            t.translate(rect.x(), rect.y())
            t.scale(rect.width() / self.image.width(), rect.height() / self.image.height())
            brush.setTransform(t)
            p.setPen(Qt.NoPen)
            p.setBrush(brush)
            p.drawRoundedRect(rect, r, r)
            if self.state == "paused":
                p.setBrush(QColor(0, 0, 0, 150))
                p.drawRoundedRect(rect, r, r)
                self._center_text(p, rect, "iPhone is locked", "Unlock your iPhone to continue")
        else:
            self._paint_placeholder(p, rect, r)

        self._paint_touches(p, rect, r)
        if self.show_stats:
            self._paint_stats(p, rect)

        for pos, _, bezel in chrome:
            p.drawPixmap(pos, bezel)

        if e.region().intersects(self._dock_rect().adjusted(0, -SHADOW, 0, 0).toAlignedRect()):
            self._paint_dock(p)
        if e.region().intersects(self._rail_rect().toAlignedRect()):
            self._paint_rail(p)
        if self._bar_on():
            # a new frame repaints only the phone screen; the bar above it is still on screen
            if e.region().intersects(self._bar_rect().toAlignedRect()):
                self._paint_bar(p)
        elif self.rx is not None and self.rx.recorder is not None:  # recording, bar hidden: red dot
            p.setPen(Qt.NoPen)
            p.setBrush(RED)
            p.drawEllipse(QPointF(rect.x() + r * 0.55, rect.y() + r * 0.55), 5, 5)
        p.end()

    def _chrome(self, rect, r, outline) -> list:
        """The glass with its drop shadow, and the bezel, drawn once per window size instead of every frame.

        Both show only in a frame around the phone screen (the picture covers the inside), so
        only that frame is kept: a band along the top and the bottom, which hold the rounded
        corners, and a strip down each side. Returns [(position, shadow, bezel)], one entry per
        piece (shadow is None in full screen). The pieces lie on whole device pixels, so
        drawing one is a plain copy. outline: with the black line that edges a mirrored picture."""
        dpr = self.devicePixelRatioF()
        key = (self.width(), self.height(), dpr, self.fullscreen, rect.x(), rect.y(), rect.width(), rect.height(), r,
               outline, self._dock_on())
        if self._chrome_cache is not None and self._chrome_cache[0] == key:
            return self._chrome_cache[1]

        def dev(v):
            return round(v * dpr)

        x0, y0, x1, y1 = dev(rect.left()), dev(rect.top()), dev(rect.right()), dev(rect.bottom())
        left, top, right, bottom = 0, 0, dev(self.width()), dev(self.height())
        if self.fullscreen:  # no shadow: only the bezel, which hugs the phone screen
            left, top, right, bottom = max(left, x0 - 2), max(top, y0 - 2), min(right, x1 + 2), min(bottom, y1 + 2)
        c = math.ceil(r * dpr) + 2  # height of a rounded corner
        edge = math.ceil(2 * dpr)  # how far the bezel reaches into the picture
        boxes = (
            QRect(left, top, right - left, y0 + c - top),
            QRect(left, y1 - c, right - left, bottom - (y1 - c)),
            QRect(left, y0 + c, x0 + edge - left, y1 - y0 - 2 * c),
            QRect(x1 - edge, y0 + c, right - (x1 - edge), y1 - y0 - 2 * c),
        )

        def shadow(sp):
            glass, gr = self._glass_rect(), min(r + 12, 32 if rect.height() < 300 else 46)
            sp.setPen(Qt.NoPen)
            for i in range(8, 0, -2):
                sp.setBrush(QColor(0, 0, 0, 22 - 2 * i))
                sp.drawRoundedRect(glass.adjusted(-i, -i + 2, i, i + 2), gr + i, gr + i)
            sp.setCompositionMode(QPainter.CompositionMode_Clear)  # none of it shows through the glass
            sp.drawRoundedRect(glass, gr, gr)
            sp.setCompositionMode(QPainter.CompositionMode_SourceOver)
            fill, rim = (QLinearGradient(glass.topLeft(), glass.bottomRight()) for _ in range(2))
            fill.setColorAt(0, QColor(255, 255, 255, round(255 * min(1, GLASS + 0.1))))
            fill.setColorAt(0.4, QColor(255, 255, 255, round(255 * GLASS)))
            rim.setColorAt(0, QColor(255, 255, 255, 235))
            rim.setColorAt(1, QColor(255, 255, 255, 117))
            sp.setBrush(fill)
            sp.setPen(QPen(QColor(10, 20, 50, 60), 1))
            sp.drawRoundedRect(glass, gr, gr)
            sp.setBrush(Qt.NoBrush)
            sp.setPen(QPen(QBrush(rim), 1.4))
            sp.drawRoundedRect(glass.adjusted(1, 1, -1, -1), gr - 1, gr - 1)

        def bezel(sp):
            sp.setBrush(Qt.NoBrush)
            if outline:
                sp.setPen(QPen(Qt.black, 1))
                sp.drawRoundedRect(rect, r, r)
            sp.setPen(QPen(QColor(255, 255, 255, 46), 1.2))
            sp.drawRoundedRect(rect.adjusted(0.6, 0.6, -0.6, -0.6), r, r)
            sp.setPen(QPen(QColor(0, 0, 0, 120), 1))
            sp.drawRoundedRect(rect.adjusted(-0.5, -0.5, 0.5, 0.5), r + 0.5, r + 0.5)

        def piece(box, paint):
            pm = QPixmap(box.size())
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.transparent)
            sp = QPainter(pm)
            sp.setRenderHint(QPainter.Antialiasing)
            sp.translate(-box.x() / dpr, -box.y() / dpr)
            paint(sp)
            sp.end()
            return pm

        pieces = [
            (QPointF(box.x() / dpr, box.y() / dpr), None if self.fullscreen else piece(box, shadow), piece(box, bezel))
            for box in boxes
            if not box.isEmpty()
        ]
        self._chrome_cache = (key, pieces)
        return pieces

    def _paint_placeholder(self, p, rect, r):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#05060b"))
        p.drawRoundedRect(rect, r, r)
        for x, y, color in ((0.1, 0.1, "#1c48c9"), (0.95, 0.2, "#5f27c4"), (0.8, 0.9, "#a3185a"), (0.05, 0.85, "#0b6e5a")):
            glow = QRadialGradient(rect.x() + x * rect.width(), rect.y() + y * rect.height(), rect.width() * 0.85)
            glow.setColorAt(0, QColor(color))
            glow.setColorAt(1, QColor("#00" + color[1:]))
            p.setBrush(glow)
            p.drawRoundedRect(rect, r, r)

        # dynamic island
        iw, ih = rect.width() * 0.32, rect.width() * 0.09
        p.setBrush(QColor("#000000"))
        p.drawRoundedRect(QRectF(rect.center().x() - iw / 2, rect.y() + rect.width() * 0.035, iw, ih), ih / 2, ih / 2)

        s = round(rect.width() * 0.34)
        app_icon().paint(p, QRect(round(rect.center().x() - s / 2), round(rect.y() + rect.height() * 0.36 - s / 2), s, s))
        name = self.info.get("name") or self.settings["name"]
        if self.state == "starting":
            title, sub = "Starting...", "Preparing the AirPlay receiver"
        elif self.state == "connecting":
            title, sub = "Connecting...", f"{self.client or 'iPhone'} is starting Screen Mirroring"
        elif self.state == "decrypt_error":
            title = "Could not decrypt the video"
            sub = (
                "Stop Screen Mirroring and connect again. If it keeps happening, "
                "send the log (right-click > Open Log)."
            )
        elif self.state == "error":
            title, sub = "Error", self.info.get("message", "")
        elif self.rx is not None and not self.rx.advertised:
            title = "Hidden"
            sub = "This PC is not shown in Screen Mirroring. Right-click > Visible in Screen Mirroring to show it."
        else:
            title = "Waiting for iPhone"
            sub = f'On your iPhone open Control Center > Screen Mirroring and choose "{name}"'
        self._center_text(p, rect, title, sub)

        addrs = self.info.get("addresses") or []
        if addrs:
            p.setFont(font(8))
            p.setPen(QColor(255, 255, 255, 90))
            p.drawText(
                QRectF(rect.x() + 20, rect.bottom() - rect.width() * 0.2, rect.width() - 40, 34),
                Qt.AlignHCenter | Qt.TextWordWrap,
                t("PC: " + ", ".join(addrs) + "  -  iPhone and PC must be on the same Wi-Fi"),
            )

    def _stats_lines(self) -> list:
        d = self.rx.decoder if self.rx else None
        lines = []
        if self.src_size:
            lines.append(f"Video  {self.src_size[0]}x{self.src_size[1]}")
        lines.append(f"Shown  {self.fps:.0f} fps")
        lines.append(f"Bitrate  {self.kbps / 1000:.1f} Mbit/s" if self.kbps >= 1000 else f"Bitrate  {self.kbps:.0f} kbit/s")
        if d is not None:
            lines.append(f"Decoded  {getattr(d, 'decoded', 0)}  dropped  {getattr(d, 'dropped', 0)}")
        q = self.settings
        lines.append(f"Requested  {q['height']}p {q['fps']} fps")
        return lines

    def _paint_stats(self, p, rect):
        lines = self._stats_lines()
        p.setFont(font(8))
        lh = metrics(8).height()
        w = max(text_width(8, False, line) for line in lines) + 16
        box = QRectF(rect.x() + 10, rect.bottom() - 14 - lh * len(lines) - 10, w, lh * len(lines) + 10)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 170))
        p.drawRoundedRect(box, 8, 8)
        p.setPen(QColor(255, 255, 255, 230))
        for i, line in enumerate(lines):
            p.drawText(QRectF(box.x() + 8, box.y() + 5 + i * lh, w, lh), Qt.AlignLeft | Qt.AlignVCenter, line)

    def _toggle_stats(self):
        self.show_stats = not self.show_stats
        self.update()

    def _set_quality(self, width=None, height=None, fps=None):
        if width:
            self.settings["width"], self.settings["height"] = width, height
        if fps:
            self.settings["fps"] = fps
        self.settings.save()
        self._hint("Applies the next time the iPhone connects")

    def _center_text(self, p, rect, title, sub):
        title, sub = t(title), t(sub)
        w = rect.width()
        p.setFont(font(max(11, int(w * 0.055)), True))
        p.setPen(QColor(255, 255, 255, 240))
        y = rect.y() + rect.height() * 0.5
        p.drawText(QRectF(rect.x() + w * 0.08, y, w * 0.84, w * 0.12), Qt.AlignHCenter | Qt.AlignTop, title)
        p.setFont(font(max(9, int(w * 0.034))))
        p.setPen(QColor(255, 255, 255, 170))
        p.drawText(
            QRectF(rect.x() + w * 0.1, y + w * 0.12, w * 0.8, rect.height() * 0.3),
            Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap,
            sub,
        )

    def _paint_touches(self, p, rect, r):
        """Touch feedback: ripples for taps / long presses, fading lines for swipes."""
        if not self._effects and self._g is None and not self._fingers:
            return
        now = time.monotonic()

        def pt(f):
            return QPointF(rect.x() + f[0] * rect.width(), rect.y() + f[1] * rect.height())

        p.save()
        clip = QPainterPath()
        clip.addRoundedRect(rect, r, r)
        p.setClipPath(clip)
        for fx in self._effects:
            k = (now - fx["t"]) / fx["life"]
            if not 0 <= k < 1:
                continue
            fade = 1 - k
            if fx["kind"] == "swipe":
                a, b = pt(fx["a"]), pt(fx["b"])
                p.setPen(QPen(QColor(255, 255, 255, int(170 * fade)), 3 + 4 * fade, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(a, b)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, int(210 * fade)))
                p.drawEllipse(b, 3 + 4 * fade, 3 + 4 * fade)
            else:
                big = fx["kind"] == "long"
                radius = 10 + (34 if big else 20) * k
                p.setPen(QPen(QColor(255, 255, 255, int(220 * fade)), 2.5 if big else 2))
                p.setBrush(QColor(255, 255, 255, int((80 if big else 60) * fade)))
                p.drawEllipse(pt(fx["a"]), radius, radius)
        g = self._g
        if g is not None:  # finger down
            if g["moved"] and not g["done"]:
                p.setPen(QPen(QColor(255, 255, 255, 110), 3, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(g["pos0"], g["pos"])
            p.setPen(QPen(QColor(255, 255, 255, 150), 1.5))
            p.setBrush(QColor(255, 255, 255, 60))
            at = g["pos"] if g["moved"] else g["pos0"]
            p.drawEllipse(at, 11, 11)
            if g["pinch"]:
                p.drawEllipse(2 * rect.center() - at, 11, 11)
        for _, *at in self._fingers.values():
            p.setPen(QPen(QColor(255, 255, 255, 150), 1.5))
            p.setBrush(QColor(255, 255, 255, 60))
            p.drawEllipse(pt(at), 11, 11)
        p.restore()

    # All on one piece of glass around the iPhone: the bar above it, the buttons to its right, Ask AI below it.
    # In full screen there is only the bar, with the mouse at the top.
    def _glass_rect(self) -> QRectF:
        return self.phone_rect().adjusted(-12, -BAR - 12, WING + 12, DOCK + 12 if self._dock_on() else 12)

    # bar: [label ............. (control  home)  pin  -  x]
    def _bar_on(self):
        return self.hover or not self.fullscreen

    def _bar_rect(self) -> QRectF:
        rect = self.phone_rect()
        top = rect.y() + 8 if self.fullscreen else SHADOW - 6
        return QRectF(rect.x() + 6, top, rect.width() - 12, BAR - 10)

    def _buttons(self):
        b = self._bar_rect()
        names = ("control", "home") * self.fullscreen + ("pin", "min", "close")
        s = min(b.height(), max(18.0, (b.width() - 40) / len(names)))
        y = b.center().y() - s / 2
        right = b.right() - max(0.0, (b.height() - s) / 2)
        return {n: QRectF(right - (len(names) - i) * s, y, s, s) for i, n in enumerate(names)}

    def _button_at(self, pos):
        for name, r in {**(self._buttons() if self._bar_on() else {}), **self._rail_buttons(), **self._dock_buttons()}.items():
            if r.contains(pos):
                return name
        return None

    def _rail_rect(self) -> QRectF:
        rect, glass = self.phone_rect(), self._glass_rect()
        if rect.height() < 300:  # a small one on its side: the buttons need all the height
            return QRectF(rect.right() + 16, glass.y() + 6, 34, glass.height() - 12)
        return QRectF(rect.right() + 16, rect.y(), 34, rect.height() - 6)

    def _rail_buttons(self):
        if self.fullscreen:
            return {}
        b = self._rail_rect()
        step = min(46.0, (b.height() - 8) / len(RAIL))
        s = min(32.0, step)
        top = b.center().y() - step * len(RAIL) / 2 + (step - s) / 2
        return {n: QRectF(b.center().x() - s / 2, top + i * step, s, s) for i, n in enumerate(RAIL)}

    def _dock_on(self):
        return (self._control_ready() or self.ai.busy) and not self.fullscreen

    def _dock_rect(self) -> QRectF:
        rect = self.phone_rect()
        return QRectF(rect.x() + 6, rect.bottom() + SHADOW, rect.width() - 12, 34)

    def _dock_buttons(self):
        b = self._dock_rect()
        return {"ai": QRectF(b.right() - 36, b.y(), 34, 34)} if self._dock_on() else {}

    def _writing(self):
        """The keyboard is the Ask AI line's."""
        return self.focusWidget() is self._chat

    def _place_chat(self):
        """Put the line and the answer of Ask AI where the window has room for them now."""
        self._place_answer()
        at = self._dock_buttons()
        self._chat.setVisible(bool(at))
        if not at:
            if self._writing():
                self.setFocus()
            self.update()  # the glass ends higher
            return
        left = self._dock_rect().x() + 12
        self._chat.setGeometry(QRectF(left, at["ai"].y(), max(0, at["ai"].x() - left), at["ai"].height()).toRect())
        self.update()

    def _place_answer(self):
        rect = self.phone_rect().adjusted(10, 0, -10, -12)
        w = int(rect.width())
        h = int(min(self._answer.heightForWidth(w), rect.height() * 0.6))
        self._answer.setGeometry(int(rect.x()), int(rect.bottom()) - h, w, h)

    def _paint_dock(self, p):
        at = self._dock_buttons()
        if not at:
            return
        pill(p, self._dock_rect())
        c = at["ai"].center()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#0a6cf0" if self._hover_btn == "ai" else "#007aff"))
        p.drawEllipse(c, 13, 13)
        if self.ai.busy:  # stop
            p.setBrush(Qt.white)
            p.drawRoundedRect(QRectF(c.x() - 4, c.y() - 4, 8, 8), 1.5, 1.5)
        else:  # send
            p.setPen(QPen(Qt.white, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)
            p.drawPolyline([c + QPointF(x, y) for x, y in ((-4.5, -0.5), (0, -5), (4.5, -0.5))])
            p.drawLine(c + QPointF(0, -5), c + QPointF(0, 5.5))
        # the handle of the bottom edge
        rect = self.phone_rect()
        lit = self._hover_btn == "edge"
        p.setPen(Qt.NoPen)
        p.setBrush(ink(200 if lit else 110))
        w, h = rect.width() * (0.42 if lit else 0.36), 5
        p.drawRoundedRect(QRectF(rect.center().x() - w / 2, rect.bottom() + SHADOW / 2 - h / 2 - 1, w, h), h / 2, h / 2)

    def _edge_at(self, pos):
        """The edge of the iPhone whose rim, just outside the picture, is at pos."""
        rect = self.phone_rect()
        if rect.contains(pos) or not rect.adjusted(-SHADOW, -SHADOW, SHADOW, SHADOW).contains(pos):
            return None
        if pos.y() >= rect.bottom():
            return "bottom"
        if pos.y() < rect.top():
            return None if not self.fullscreen and pos.y() <= self._bar_rect().bottom() else "top"
        return "side"

    # ---- Ask AI
    def _ask_ai(self):
        text = self._chat.text().strip()
        if not text or self.ai.busy:
            self._chat.setFocus()
            return
        model = self.settings.get("ai_model") or "haiku"
        who = ai.maker(model)
        if who.find() is None:
            self._ai_help(f"{who.name} needs {who.program}, which is not installed on this PC.\n\nInstall it from "
                          f"{who.get}, sign in with your {who.company} account, then ask again. Or choose another AI: "
                          "right-click, Ask AI With.")
            return
        if not self.settings.get(who.allowed):
            box = QMessageBox(QMessageBox.Question, t("Ask AI"), t(f"Let {who.name} see and operate your iPhone?"),
                              parent=self)
            box.setInformativeText(t(
                f"While it works on a request, what is on the iPhone's screen is sent to {who.company} under your own "
                f"account and counts towards your plan. {t(who.note)}It is told to ask before it sends, buys or deletes "
                "anything, but it can make mistakes: watch it, and press the stop button if needed."))
            allow = box.addButton(t("Allow"), QMessageBox.AcceptRole)
            box.addButton(t("Cancel"), QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is not allow:
                return
            self.settings[who.allowed] = True
            self.settings.save()
        self._asked = [a for a in self._asked if a != text][-29:] + [text]
        self._asked_at = len(self._asked)
        self._chat.clear()
        self._answer.hide()
        self.ai.ask(text, model)

    def _ai_step(self, text):
        self._chat.setPlaceholderText(t(text) + "...")
        self._chat.setReadOnly(True)
        self._place_chat()

    def _ai_done(self, text, ok):
        self._chat.setPlaceholderText(t(ASK))
        self._chat.setReadOnly(False)
        self._place_chat()
        who = next((w for w in (ai.CLAUDE, ai.GOOGLE) if text == ai.signed_out(w)), None)
        if who:
            self._ai_help(f"{text}\n\nSign in with your {who.company} account in the window that opens, then ask again.", who)
            return
        self._answer.setText(text if ok and text != "Done." else t(text))  # an answer is in the user's language
        self._place_answer()
        self._answer.show()
        self._answer.raise_()

    def _ai_help(self, text, sign_in=None):
        box = QMessageBox(QMessageBox.Information, t("Ask AI"), t(text), QMessageBox.Close, self)
        box.setTextFormat(Qt.PlainText)
        box.setAttribute(Qt.WA_DeleteOnClose)
        if sign_in:
            box.addButton(t("Sign In"), QMessageBox.AcceptRole).clicked.connect(lambda: ai.sign_in(sign_in))
        box.open()

    def _ask_saved(self, text):
        if self.ai.busy:
            self._hint("The AI is still busy")
        elif not self._control_ready():  # the AI has a connection of its own: off has to mean off
            self._phone("")  # says why not
        else:
            self._chat.setText(text)
            self._ask_ai()
            if self.fullscreen and self.ai.busy:  # there is no stop button
                self._hint("Full screen - Esc stops the AI, F11 leaves")

    def _set_saved(self, requests):
        self.settings["ai_saved"] = requests
        self.settings.save()

    def _saved_menu(self, parent):
        menu, saved = parent.addMenu("Saved AI Requests"), list(self.settings.get("ai_saved") or ())

        def add(to, text, form, do):
            short = text if len(text) < 60 else text[:57] + "..."
            to.addAction(t(form).format(short.replace("&", "&&").replace("\t", " ")), do).setData(True)

        for text in saved:
            add(menu, text, "{}", lambda text=text: self._ask_saved(text))
        menu.addSeparator()
        last = self._asked[-1] if self._asked else None
        if last and last not in saved:
            add(menu, last, 'Save "{}"', lambda: (self._set_saved(saved + [last]), self._hint("Saved")))
        elif not saved:
            menu.addAction("Ask something first, then save it here").setEnabled(False)
        if saved:
            remove = menu.addMenu("Remove")
            for text in saved:
                add(remove, text, "{}", lambda text=text: self._set_saved([s for s in saved if s != text]))
        return menu

    def _set_ai_model(self, model):
        self.settings["ai_model"] = model
        self.settings.save()

    def _control_status(self) -> str:
        st = self.control_state
        if self.ctrl is None or st == OFF:
            return ""
        if st == STARTING:
            return self.control_message.splitlines()[0] if self.control_message else "Starting control..."
        if st == READY:
            return "Control on"
        first = self.control_message.splitlines()[0] if self.control_message else ""
        return f"Control error: {t(first)}" if first else "Control error"

    def _bar_labels(self) -> list:
        """Top bar label, most detailed first; the painter uses the first one that fits."""
        if self._hint_text and time.monotonic() < self._hint_until:
            return [self._hint_text]
        name = self.client or "iPhone"
        fps = f"{self.fps:.0f} fps" if self.state == "mirroring" and self.fps else ""
        status = t(self._control_status())
        rec = self._rec_label()
        sep = "  ·  "
        labels = [sep.join(x for x in (rec, name, fps, status) if x)]
        if fps:
            labels.append(sep.join(x for x in (rec, name, status) if x))
        if status:
            labels.append(sep.join(x for x in (rec, status) if x))
        if rec:
            labels.append(rec)
        return labels

    def _rec_label(self) -> str:
        rec = self.rx.recorder if self.rx else None
        if rec is None:
            return ""
        s = int(rec.seconds)
        return f"● REC {s // 60}:{s % 60:02d}"

    def _bar_label(self) -> str:
        return self._bar_labels()[0]

    def _control_color(self) -> QColor:
        st = self.control_state
        if st == READY:
            return QColor(GREEN)
        if st == STARTING:
            c = QColor(ORANGE)
            if self.hover:  # it pulses only then: see _needs_anim
                c.setAlphaF(0.35 + 0.65 * (0.5 + 0.5 * math.sin(time.monotonic() * 2 * math.pi / 1.1)))
            return c
        if st == ERROR:
            return QColor(RED)
        return QColor(0, 0, 0, 0)

    def _paint_bar(self, p):
        b = self._bar_rect()
        pill(p, b, 215 if self.fullscreen else 190)
        btn = self._buttons()
        p.setPen(Qt.NoPen)
        p.setBrush(self._control_color() if self.control_state != OFF else ink(90))
        p.drawEllipse(QPointF(b.x() + 15, b.center().y()), 3.5, 3.5)

        bar_font = (9, True)
        p.setFont(font(*bar_font))
        left = b.x() + 25
        text_rect = QRectF(left, b.y(), max(0.0, next(iter(btn.values())).left() - left - 4), b.height())
        labels = self._bar_labels()
        label = next((t for t in labels if text_width(*bar_font, t) <= text_rect.width()), None)
        if label is None:
            label = metrics(*bar_font).elidedText(labels[-1], Qt.ElideRight, int(text_rect.width()))
        p.setPen(ink(235))
        p.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, label)
        for name, r in btn.items():
            self._paint_button(p, name, r)

    def _paint_rail(self, p):
        at = self._rail_buttons()
        if at:
            pill(p, self._rail_rect())
        for name, r in at.items():
            self._paint_button(p, name, r)

    def _paint_button(self, p, name, r):
        c, k = r.center(), r.width() / 32

        def at(x, y):
            return c + QPointF(x * k, y * k)

        def box(x, y, w, h, round_=2.0):
            p.drawRoundedRect(QRectF(at(x, y), at(x + w, y + h)), round_ * k, round_ * k)

        if name == self._hover_btn:
            p.setPen(Qt.NoPen)
            p.setBrush(ink(30))
            p.drawEllipse(c, 14 * k, 14 * k)
        usable = {"home": self._control_ready, "home2": self._control_ready, "back": self._control_ready,
                  "apps": self._control_ready, "remote": self._live, "shot": lambda: self.image is not None}.get(name)
        color = ink(225 if usable is None or usable() else 95)
        p.setPen(QPen(color, 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        if name == "control":
            p.setPen(Qt.NoPen)
            p.setBrush(self._control_color())
            p.drawEllipse(c, 13.5 * k, 13.5 * k)
            self._paint_hand(p, at(0.8, 0.4), k * 0.9, color)
        elif name in ("home", "home2"):
            p.drawEllipse(c, 5.6 * k, 5.6 * k)
        elif name == "back":
            p.drawPolygon([at(-5.5, 0), at(3.5, -5.5), at(3.5, 5.5)])
        elif name == "apps":
            box(-5, -5, 10, 10)
        elif name == "stats":
            if self.show_stats:
                p.setBrush(ink(45))
            p.drawEllipse(c, 7 * k, 7 * k)
            p.drawLine(at(0, -0.5), at(0, 3.4))
            p.drawPoint(at(0, -3.4))
        elif name == "rec":
            on = self.rx is not None and self.rx.recorder is not None
            p.drawEllipse(c, 7 * k, 7 * k)
            p.setPen(Qt.NoPen)
            p.setBrush(RED)
            if on:
                box(-3.2, -3.2, 6.4, 6.4, 1.2)
            else:
                p.drawEllipse(c, 4 * k, 4 * k)
        elif name == "shot":
            box(-7.5, -4.5, 15, 11, 2.5)
            p.drawPolyline([at(-3, -4.8), at(-1.8, -7), at(1.8, -7), at(3, -4.8)])
            p.drawEllipse(at(0, 1), 2.8 * k, 2.8 * k)
        elif name == "remote":  # a QR code
            for x, y in ((-6.5, -6.5), (1.5, -6.5), (-6.5, 1.5)):
                box(x, y, 5, 5, 1)
            for x, y in ((2, 2), (6, 2), (4, 4), (2, 6), (6, 6)):
                p.drawPoint(at(x, y))
        elif name == "files":  # up, out of a tray
            p.drawLine(at(0, -7), at(0, 2.5))
            p.drawPolyline([at(-3.5, -3.5), at(0, -7), at(3.5, -3.5)])
            p.drawPolyline([at(-6.5, 1), at(-6.5, 6), at(6.5, 6), at(6.5, 1)])
        elif name == "close":
            p.drawLine(at(-4.5, -4.5), at(4.5, 4.5))
            p.drawLine(at(-4.5, 4.5), at(4.5, -4.5))
        elif name == "min":
            p.drawLine(at(-4.5, 0), at(4.5, 0))
        elif name == "pin":
            if self.settings.get("always_on_top", False):
                p.setBrush(color)
            p.drawEllipse(at(0, -1.6), 3.6 * k, 3.6 * k)
            p.drawLine(at(0, 2), at(0, 6.4))

    @staticmethod
    def _paint_hand(p, c, k, color):
        """Hand with a raised index finger (the 'control the iPhone' glyph)."""

        def rr(x, y, w, h, r):
            q = QPainterPath()
            q.addRoundedRect(QRectF(c.x() + x * k, c.y() + y * k, w * k, h * k), r * k, r * k)
            return q

        path = rr(-2.0, -9.0, 3.6, 10.0, 1.8)  # index finger
        path = path.united(rr(-4.4, -2.6, 10.4, 10.6, 3.2))  # palm with folded fingers
        path = path.united(rr(-7.6, 0.4, 5.0, 3.6, 1.8))  # thumb
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawPath(path)
        p.setPen(QPen(QColor(255, 255, 255, 200), 1.0 * max(1.0, k)))
        for x in (1.8, 4.0):  # gaps between the folded fingers
            p.drawLine(QPointF(c.x() + x * k, c.y() - 2.2 * k), QPointF(c.x() + x * k, c.y() + 1.4 * k))

    def _bar_off(self):
        self.hover = False
        self._hover_btn = None
        self._update_anim()
        self.update()

    def _flash_bar(self, seconds=HINT_S):
        """Show the top bar for a moment (status changes, hints) even if the mouse is elsewhere."""
        self.hover = True
        if self.fullscreen or not self.underMouse():  # in full screen the mouse is always over us
            self._hide_bar.start(int(seconds * 1000))
        self._update_anim()
        self.update()

    def _hint(self, text):
        self._hint_text = t(text)
        self._hint_until = time.monotonic() + HINT_S
        self._flash_bar()
        QTimer.singleShot(int(HINT_S * 1000) + 50, self.update)

    # ------------------------------------------------------------ animation
    def _needs_anim(self):
        return bool(self._effects) or (self.hover and self.control_state == STARTING)

    def _update_anim(self):
        if self._needs_anim() and not self._anim.isActive():
            self._anim.start()

    def _tick(self):
        now = time.monotonic()
        self._effects = [fx for fx in self._effects if now - fx["t"] < fx["life"]]
        if not self._needs_anim():
            self._anim.stop()
        self.update()

    def _add_effect(self, kind, a, b=None):
        life = {"tap": 0.45, "long": 0.7, "swipe": 0.5}[kind]
        self._effects.append({"kind": kind, "a": a, "b": b, "t": time.monotonic(), "life": life})
        self._update_anim()
        self.update()

    # ------------------------------------------------------------ files and other devices (QR codes)
    def dragEnterEvent(self, e):
        if any(u.isLocalFile() or u.scheme() in ("http", "https") for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        urls = e.mimeData().urls()
        files = [u.toLocalFile() for u in urls if u.isLocalFile()]
        links = [u.toString(QUrl.FullyEncoded) for u in urls if u.scheme() in ("http", "https")]
        if files:
            self.send_files(files)
        elif links and self._needs_live():  # from the PC's browser
            self._phone("open_url", links[0])

    def choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, t("Send Files to the iPhone"))
        if paths:
            self.send_files(paths)

    def send_files(self, paths=()):
        """Offer files on a page for the iPhone; the same page sends files to this PC."""
        address = default_address()
        if address is None:
            self._hint("This PC is not connected to a network")
            return
        self.files.offer(paths)
        url = self.files.start(address)
        text = "Scan with the iPhone's camera to get the files, or to send some to this PC."
        if self._live():
            self.ctrl.open_url(url)
            self._hint("Opened on the iPhone")
            text = ("Opened on the iPhone, there is nothing to scan (iOS keeps its camera black while PocketPane "
                    "controls it).")
        self._show_qr("Files", url, text + "\n"
                      "Both have to be on the same Wi-Fi. Closing this window ends it.", self.files.stop)

    def copy_photos(self):
        """Photos and videos from the iPhone on the cable; control does not have to be on."""
        for w in self.findChildren(PhotosDialog):  # one at a time: two would write the same files
            w.show()  # Always on Top may have hidden it
            w.raise_()
            w.activateWindow()
            return
        PhotosDialog(self, save_folder(self.settings, "Pictures") / "From iPhone",
                     self.ctrl.wda.session.udid if self._live_connection() and not self.ctrl.wda.session.over_wifi else None,
                     self._photos_saved).show()

    def _photos_saved(self, folder, count):
        self._saved_folder = folder
        self._show_message("Photos copied", f"New on this PC: {count}")

    def open_settings(self):
        if self._settings_win is None:
            self._settings_win = SettingsDialog(self)
            self._settings_win.finished.connect(self._settings_closed)
        self._settings_win.show()
        self._settings_win.raise_()
        self._settings_win.activateWindow()

    def _settings_closed(self, _):
        self._settings_win = None

    def set_folder(self, folder):
        """Save everything there from now on; "": in Pictures, Videos and Downloads."""
        self.settings["folder"] = folder
        self.settings.save()
        self._saved_folder = None
        self.files.folder = save_folder(self.settings, "Downloads")

    def _remote_phone(self):
        return self.ctrl.wda if self._live() else None

    def _show_qr(self, title, url, text, on_close):
        old, self._qr_box = self._qr_box, None
        if old is not None:
            old.finished.disconnect()
            old.close()
        box = QDialog(self)
        box.setWindowTitle(t(title))
        box.setAttribute(Qt.WA_DeleteOnClose)
        code, link, note = QLabel(), QLineEdit(url, readOnly=True), QLabel(t(text), wordWrap=True)
        code.setPixmap(QPixmap.fromImage(qr_image(url)))
        code.setAlignment(Qt.AlignCenter)
        code.setAccessibleName("QR code of the address below")
        layout = QVBoxLayout(box)
        for w in (code, note, link):
            layout.addWidget(w)

        def closed(_):
            self._qr_box = None
            on_close()

        box.finished.connect(closed)
        self._qr_box = box
        box.show()

    def _file_received(self, path):
        """Called on a thread of the file page."""
        self._saved_folder = path.parent
        self.notice.emit("File received", f"Saved: {path.name}")

    def _toggle_auto_connect(self):
        self.settings["auto_connect"] = not self.settings.get("auto_connect", True)
        self.settings.save()

    def _toggle_notifications(self):
        self.settings["notifications"] = not self.settings.get("notifications", True)
        self.settings.save()
        self._listen_for_notices()

    def _listen_for_notices(self):
        if self._live_connection() and (iphone := self.ctrl.wda) is not None:
            iphone.notices = self.phone_notice.emit if self.settings.get("notifications", True) else None
            iphone.camera_opened = self.camera_opened.emit

    def _toggle_camera_lets_go(self):
        self.settings["camera_lets_go"] = not self.settings.get("camera_lets_go", True)
        self.settings.save()

    def _let_go_for_camera(self):
        """Not if it was opened from here: by the mouse, a remote device or the AI."""
        if (self.settings.get("camera_lets_go", True) and self._live_connection() and not self.ai.busy
                and time.monotonic() - self.ctrl.used > 3):
            self.ctrl.stop()
            self._hint("The Camera was opened on the iPhone, so control is off. Ctrl+U: on again")

    def _show_phone_notice(self, app, text):
        if self._tray and self.settings.get("notifications", True):
            self._tell(app, text, self._show_front)

    def _tell(self, title, text, click):
        try:
            toast.show(title, text, lambda: self.clicked.emit(click))
        except Exception as e:  # not installed yet, say: then with "Python" above it
            log.info("notification from the tray icon instead: %r", e)
            self._clicked = click  # Windows does not say on which one the click was: the last
            self._tray.showMessage(title, text, app_icon(), 6000)

    # ------------------------------------------------------------ iPhone control
    def _other_phone(self):
        """The name of the controlled iPhone, if the window shows another one: input must not go there unseen.
        ponytail: told apart by name, so not two iPhones with the same one; AirPlay and USB share no ID."""
        shown, controlled = getattr(self.rx, "mirror_name", None), getattr(self.ctrl, "phone_name", None)
        if not (isinstance(shown, str) and isinstance(controlled, str)):
            return None
        from .airplay import clean_name  # here: it loads the video libraries
        return controlled if clean_name(shown) != clean_name(controlled) else None

    def _control_ready(self):
        return self.ctrl is not None and self.control_state == READY and self._other_phone() is None

    def _gestures_on(self):
        """Mouse input goes to the iPhone only while control is ready and its screen is shown."""
        return self._control_ready() and self.image is not None

    def _live(self):
        """The finger on the iPhone follows the mouse as it moves (iOS 27+)."""
        return self._control_ready() and self._live_connection()

    def _live_connection(self):
        """The same, also while the window shows another iPhone."""
        return self.control_state == READY and getattr(self.ctrl, "live", False) is True

    def _toggle_control(self):
        if self.ctrl is None:
            self._hint("iPhone control is not available")
        elif self.ctrl.active:  # the controller's own state: the shown one may lag behind
            self.ctrl.stop()
        else:
            self.ctrl.start()

    def _phone(self, method, *args):
        """Send a command (home, app_switcher, button) to the iPhone, or explain why not."""
        if not self._control_ready():
            if self.ctrl is None:
                self._hint("iPhone control is not available")
            elif self.control_state == STARTING:
                self._hint("iPhone control is still starting...")
            elif self.control_state == READY and (other := self._other_phone()):
                self._hint(f"Control is off: it is connected to {other}, not to this iPhone")
            else:
                self._hint("Turn on iPhone control first (Ctrl+U)")
            return
        self._commit_composition()
        self._flush_tap()
        getattr(self.ctrl, method)(*args)

    def _keys(self, held, repeat):
        self._commit_composition()
        self._flush_tap()
        self.ctrl.keys(held, repeat)

    def _copy(self):
        """Copy on the iPhone, and bring what it has on its clipboard to the PC's."""
        if self._control_ready() and not self._live():
            self._hint("Copying needs iOS 27 or later")
            return
        self._phone("copy", self.copied.emit)

    def _copied(self, text):
        if text:
            QApplication.clipboard().setText(text)
            self._hint("Copied to the PC: " + " ".join(text.split())[:40])
        else:
            self._hint("No text was copied on the iPhone")

    def _needs_live(self):
        if self._live():
            return True
        if self._control_ready():
            self._hint("This needs iOS 27 or later")
        else:
            self._phone("")  # says why not
        return False

    def open_app(self):
        """Type a few letters of an app's name, or a web address: it opens on the iPhone."""
        if self._needs_live():
            OpenDialog(self, lambda got: self._phone("ask", "apps", got), self._open_on_iphone,
                       self.settings.get("recent_apps") or ()).show()

    def _open_on_iphone(self, kind, what):
        self._phone(kind, what)
        if kind == "launch":
            recent = [b for b in self.settings.get("recent_apps") or () if b != what]
            self.settings["recent_apps"] = [what, *recent][:8]
            self.settings.save()

    def screen_text(self):
        """The text on the iPhone's screen, to copy: also where an app does not let it be selected."""
        if self._needs_live():
            TextDialog(self, lambda got: self._phone("ask", "elements", got)).show()

    def _paste(self):
        """Type the PC clipboard's text into the focused field on the iPhone. A picture is pasted (live only)."""
        text = QApplication.clipboard().text()
        image = QApplication.clipboard().image()
        if not text and not image.isNull() and (self._live() or not self._control_ready()):
            data = QBuffer()
            data.open(QBuffer.WriteOnly)
            image.save(data, "PNG")
            self._flush_type()
            self._phone("paste_image", bytes(data.data()))
            return
        if not text:
            self._hint("The clipboard has no text")
            return
        if len(text) > PASTE_MAX:
            text = text[:PASTE_MAX]
            self._hint(f"Only the first {PASTE_MAX} characters are pasted")
        self._flush_type()  # characters typed before the paste go first
        self._phone("type_text", text)

    def _send_finger(self, pos, phase):
        """The mouse as a finger on the iPhone, or as two with Ctrl (live only). phase: down, move, up."""
        x, y = to_fraction(self.phone_rect(), pos)
        if self._g["pinch"]:
            down = phase != "up"
            self.ctrl.touches(((0, x, y, down), (1, 1 - x, 1 - y, down)), "move" if phase == "move" else "change")
        else:
            self.ctrl.touch(x, y, phase)

    def _gesture_begin(self, pos, double=False, pinch=False):
        edge = self._edge_at(pos)
        self.setFocus()  # typing goes to the iPhone again
        self._g = {
            "pos0": QPointF(pos),
            "pos": QPointF(pos),
            "t0": time.monotonic(),
            "moved": False,
            "done": False,
            "double": double,  # second press of a double-click whose first click is still held back
            "pinch": pinch and not edge,
            "edge": edge,
        }
        if edge:
            pass  # the finger comes down once it moves: a click beside the picture is no tap
        elif self._live():
            self._g["live"] = True
            self._send_finger(pos, "down")
        elif not pinch:
            self._long_timer.start()
        self.update()

    def _cancel_gesture(self):
        self._lift_fingers()
        if self._g is not None and "live" in self._g and self.ctrl is not None:
            self._send_finger(self._g["pos"], "up")
        self._g = None
        self._long_timer.stop()
        if self._pending_tap is not None and not self._tap_timer.isActive():
            self._flush_tap()  # its double-click will not complete now

    def _flush_tap(self):
        """Send the held-back click as a single tap (no second click came in time)."""
        self._tap_timer.stop()
        a, self._pending_tap = self._pending_tap, None
        if a is not None and self._control_ready():
            self.ctrl.tap(*a)

    def _drop_tap(self):
        self._tap_timer.stop()
        self._pending_tap = None

    def _drop_input(self):
        """Forget what was not sent yet: it was meant for the screen, or the connection, that is gone."""
        self._drop_tap()
        self._cancel_gesture()
        self._type_timer.stop()
        self._wheel_timer.stop()
        self._type_buf, self._wheel_acc = "", 0.0
        if self._preedit:
            self._ime_forced, self._preedit = self._preedit, ""
            QGuiApplication.inputMethod().reset()  # Windows may commit the word now: skipped

    def _on_long_press(self):
        g = self._g
        if g is None or g["moved"] or g["done"] or not self._control_ready():
            return
        g["done"] = True
        self._flush_tap()  # a click before this press stays a tap of its own
        a = to_fraction(self.phone_rect(), g["pos0"])
        self.ctrl.long_press(*a)
        self._add_effect("long", a)

    def _gesture_end(self, pos):
        g = self._g
        self._long_timer.stop()
        if "live" in g:
            self._send_finger(pos, "up")
        self._g = None
        if "live" in g:
            if not g["moved"]:
                self._add_effect("tap", to_fraction(self.phone_rect(), pos))
            self.update()
            return
        if not self._control_ready():
            self._drop_tap()
            self.update()
            return
        if g["done"]:
            self.update()
            return
        rect = self.phone_rect()
        a = to_fraction(rect, g["pos0"])
        held = time.monotonic() - g["t0"]
        if g["pinch"]:
            self._flush_tap()
            if g["moved"]:
                b = to_fraction(rect, pos)
                self.ctrl.pinch(*a, *b, swipe_seconds(held))
                self._add_effect("swipe", a, b)
                self._add_effect("swipe", (1 - a[0], 1 - a[1]), (1 - b[0], 1 - b[1]))
            self.update()
        elif g["moved"]:
            self._flush_tap()
            b = to_fraction(rect, pos)
            self.ctrl.swipe(a[0], a[1], b[0], b[1], swipe_seconds(held))
            self._add_effect("swipe", a, b)
        elif g["edge"]:
            self._flush_tap()
            if g["edge"] == "bottom":
                self.ctrl.home()
        elif held >= LONG_PRESS_S:  # the timer did not get to run (busy event loop)
            self._flush_tap()
            self.ctrl.long_press(*a)
            self._add_effect("long", a)
        elif g["double"] and self._pending_tap is not None:
            first = self._pending_tap
            self._drop_tap()
            self.ctrl.double_tap(*first)  # both taps in one go, at the first click's position
            self._add_effect("tap", first)
        else:
            # hold the tap back briefly: a second click turns it into a double tap
            self._flush_tap()
            self._pending_tap = a
            self._tap_timer.start()
            self._add_effect("tap", a)

    def _touch_event(self, e):
        """Fingers on the PC's touch screen go to the iPhone as they are. False: Qt makes a mouse out of
        the first one, for everything that is not the live screen of the iPhone."""
        if e.type() == QEvent.TouchCancel:
            self._lift_fingers()
            return True
        rect = self.phone_rect()
        if e.type() == QEvent.TouchBegin:
            pos = e.points()[0].position()
            if not (self._live() and self._gestures_on() and rect.contains(pos)) or (
                    self._button_at(pos) or self.childAt(pos.toPoint())):
                return False
            self.setFocus()
            self._commit_composition()
            self._cancel_gesture()  # also fingers whose end never came
        points, phase = [], "move"
        for p in e.points():
            at = None
            pos, down = p.position(), p.state() != QEventPoint.State.Released
            if p.state() == QEventPoint.State.Pressed:
                free = set(range(MAX_FINGERS)) - {f[0] for f in self._fingers.values()}
                if not (free and self._live() and self._gestures_on() and rect.contains(pos)):
                    continue
                number, phase = min(free), "change"
            elif p.id() in self._fingers:
                number, *at = self._fingers[p.id()]
            else:
                continue  # it came down beside the screen
            x, y = at if at and p.state() == QEventPoint.State.Stationary else to_fraction(rect, pos)
            self._fingers[p.id()] = (number, x, y)
            points.append((p.id(), (number, x, y, down)))
        for key, (_, x, y, down) in points:
            if not down:
                phase = "change"
                del self._fingers[key]
                self._add_effect("tap", (x, y))
        if points:
            self.ctrl.touches(tuple(f for _, f in points), phase)
            self.update()
        return True

    def _lift_fingers(self):
        fingers, self._fingers = self._fingers, {}
        if fingers and self.ctrl is not None:
            self.ctrl.touches(tuple((*f, False) for f in fingers.values()), "change")
            self.update()

    def _flush_wheel(self):
        n, self._wheel_acc = self._wheel_acc, 0.0
        if abs(n) >= 0.05 and self._control_ready():
            self._flush_tap()  # keep the order: a click made before the scroll goes first
            self.ctrl.scroll(self._wheel_pos[0], self._wheel_pos[1], n)

    def _type(self, text):
        self._type_buf += text
        if not self._type_timer.isActive():
            self._type_timer.start()

    def _flush_type(self):
        text, self._type_buf = self._type_buf, ""
        if text and self._control_ready():
            self._flush_tap()  # the click that focused a text field must arrive before the text
            self.ctrl.type_text(text)

    def _update_cursor(self, pos):
        touch = (
            self._gestures_on()
            and (self.phone_rect().contains(pos) or self._edge_at(pos))
            and not (QApplication.keyboardModifiers() & Qt.AltModifier)
        )
        want = Qt.PointingHandCursor if touch else Qt.ArrowCursor
        if self.cursor().shape() != want:
            self.setCursor(want)

    # ------------------------------------------------------------ input
    def enterEvent(self, e):
        if self.fullscreen:
            return  # the window covers the screen: the bar follows the mouse (mouseMoveEvent)
        self._hide_bar.stop()
        self.hover = True
        self._update_anim()
        self.update()

    def leaveEvent(self, e):
        self._hide_bar.start(1200)
        if self._hover_btn:
            self._hover_btn = None
            self.update()

    def event(self, e):
        if e.type() in (QEvent.TouchBegin, QEvent.TouchUpdate, QEvent.TouchEnd, QEvent.TouchCancel):
            took = self._touch_event(e)
            e.setAccepted(took)
            return took
        if self._fingers and e.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
            return True  # the mouse would be one more finger with the number of the first
        if e.type() == QEvent.ToolTip:
            name = self._button_at(QPointF(e.pos()))
            if name:
                QToolTip.showText(e.globalPos(), t(self._button_tip(name)), self)
            else:
                QToolTip.hideText()
                e.ignore()
            return True
        return super().event(e)

    def _button_tip(self, name):
        if name == "control":
            return {
                READY: "iPhone control is on - click to turn it off (Ctrl+U)",
                STARTING: "iPhone control is starting - click to cancel (Ctrl+U)",
                ERROR: "iPhone control failed - click to try again (Ctrl+U)",
            }.get(self.control_state, "Control iPhone (Ctrl+U)")
        return {"back": "Back (Ctrl+B)", "home2": "Home (Ctrl+H)", "apps": "App Switcher (Ctrl+J)",
                "ai": "Stop" if self.ai.busy else "Ask AI to do this on the iPhone", "home": "Home (Ctrl+H)",
                "stats": "Show Stream Info\tCtrl+I", "rec": "Record Screen\tCtrl+R", "shot": "Save Screenshot\tCtrl+S",
                "remote": "Control iPhone from Another Device...", "files": "Send Files to iPhone...", "pin": "Always on top", "min": "Minimize", "close": "Close"}[name]

    def mousePressEvent(self, e):
        if e.button() == Qt.MiddleButton:
            self._phone("home")
            return
        if e.button() == Qt.BackButton:
            self._phone("back")
            return
        if e.button() != Qt.LeftButton:
            return
        pos = e.position()
        name = self._button_at(pos)
        if name:
            self._button(name)
            return
        alt = bool(e.modifiers() & Qt.AltModifier)
        if self._gestures_on() and not alt and (self.phone_rect().contains(pos) or self._edge_at(pos)):
            self._commit_composition()
            self._gesture_begin(pos, pinch=bool(e.modifiers() & Qt.ControlModifier))
            return
        if not self.fullscreen:
            self.drag_offset = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        pos = e.position()
        g = self._g
        if g is not None:
            g["pos"] = QPointF(pos)
            if not g["moved"] and not g["done"]:
                d = pos - g["pos0"]
                if math.hypot(d.x(), d.y()) > TAP_SLOP:
                    g["moved"] = True
                    self._long_timer.stop()
                    if g["edge"] and self._live():
                        g["live"] = True
                        self._send_finger(g["pos0"], "down")
            if "live" in g:
                self._send_finger(pos, "move")
            self.update()
            return
        if self.drag_offset is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self.drag_offset)
            return
        if self.fullscreen:
            near = pos.y() <= self._bar_rect().bottom() + 24
            if near:
                self._hide_bar.stop()
            if near != self.hover:
                self.hover = near
                self._update_anim()
                self.update()
        name = self._button_at(pos)
        if name is None and self._gestures_on() and self._edge_at(pos) == "bottom":
            name = "edge"
        if name != self._hover_btn:
            self._hover_btn = name
            self.update()
        self._update_cursor(pos)

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        if self._g is not None:
            self._gesture_end(e.position())
            return
        if self.drag_offset is not None:
            self.drag_offset = None
            self._save_pos()

    def mouseDoubleClickEvent(self, e):
        if e.button() in (Qt.MiddleButton, Qt.BackButton):
            self.mousePressEvent(e)  # a quick second press is a press of its own
            return
        if e.button() != Qt.LeftButton:
            return
        pos = e.position()
        name = self._button_at(pos)
        if name:
            if name == "back":
                self._button(name)  # two pages back; for the others the first click was enough
            return
        alt = bool(e.modifiers() & Qt.AltModifier)
        if self._gestures_on() and not alt and (self.phone_rect().contains(pos) or self._edge_at(pos)):
            # second press of a double-click. If the first click is still held back, both are
            # sent together as a double tap on release; if it already went out, this is a tap.
            double = self._tap_timer.isActive()
            self._tap_timer.stop()  # keep the first click until this press ends
            self._gesture_begin(pos, double=double, pinch=bool(e.modifiers() & Qt.ControlModifier))
            return
        if self.fullscreen:
            self.toggle_fullscreen()
        else:
            self._toggle_size()

    def _apply_zoom(self):
        """Resize by the Ctrl+wheel delta collected so far, then wait ZOOM_MS before the next step."""
        dy, self._zoom_acc = self._zoom_acc, 0
        if dy:
            self.set_phone_height(round(self.phone_h * ZOOM_PER_NOTCH ** (dy / 120)))
            self._zoom_timer.start()

    def wheelEvent(self, e):
        dy = e.angleDelta().y()
        if e.modifiers() & Qt.ControlModifier:
            if dy:
                self._zoom_acc += dy  # proportional: a touchpad pinch sends many small deltas
                if not self._zoom_timer.isActive():
                    self._apply_zoom()
            return
        if dy and self._gestures_on() and self.phone_rect().contains(e.position()):
            self._commit_composition()
            if self._live():  # it is one smooth movement there, however many notches follow
                self.ctrl.scroll(*to_fraction(self.phone_rect(), e.position()), dy / 120)
                return
            if not self._wheel_timer.isActive():
                self._wheel_pos = to_fraction(self.phone_rect(), e.position())
                self._wheel_timer.start()
            self._wheel_acc += dy / 120  # > 0: wheel rotated away from the user

    def inputMethodEvent(self, e):
        """Text composed by an input method: type what it commits (the preview is not sent)."""
        text = e.commitString()
        forced, self._ime_forced = self._ime_forced, None
        if text and text != forced and self._control_ready():
            self._type(text)
        self._preedit = e.preeditString()
        e.accept()

    def _commit_composition(self):
        """Before a tap, scroll, shortcut or paste: send the word the IME is still composing, so it
        lands in the field it was typed for, ahead of the action."""
        if self._preedit and self._control_ready():
            self._type(self._preedit)
            self._ime_forced, self._preedit = self._preedit, ""
            QGuiApplication.inputMethod().reset()  # end the composition (Windows may commit it: skipped)
        if self._type_buf:
            self._flush_type()

    def inputMethodQuery(self, query):
        if query == Qt.ImEnabled:
            return self._control_ready()
        if query == Qt.ImCursorRectangle:  # where the IME shows its candidate window
            r = self.phone_rect()
            return QRectF(r.x() + r.width() * 0.1, r.bottom() - r.height() * 0.4, 1, 20).toRect()
        return super().inputMethodQuery(query)

    def eventFilter(self, watched, e):
        if e.type() == QEvent.KeyPress and e.key() in (Qt.Key_Up, Qt.Key_Down) and not self.ai.busy \
                and not e.modifiers() & Qt.ControlModifier:
            at = self._asked_at + (1 if e.key() == Qt.Key_Down else -1)  # earlier requests, as in a terminal
            at = max(0, min(len(self._asked), at))
            if at != self._asked_at:
                if self._asked_at == len(self._asked):
                    self._draft = self._chat.text()
                self._asked_at = at
                self._chat.setText([*self._asked, self._draft][at])
            return True
        return super().eventFilter(watched, e)

    def focusNextPrevChild(self, _next):
        return False  # Tab is a key for the iPhone

    def keyPressEvent(self, e):
        mods = e.modifiers()
        if self._writing():  # what the line has no use for
            if e.key() == Qt.Key_Escape:
                self.setFocus()
            if not mods & Qt.ControlModifier and e.key() != Qt.Key_F11:
                return
        if e.key() == Qt.Key_Escape and self.fullscreen and self.ai.busy:
            self.ai.stop()
            return
        if e.key() == Qt.Key_F11 or (e.key() == Qt.Key_Escape and self.fullscreen):
            if not e.isAutoRepeat():
                self.toggle_fullscreen()
            return
        if (mods & Qt.ControlModifier) and not (mods & Qt.AltModifier):
            rep = e.isAutoRepeat()
            if is_key(e, (Qt.Key_Plus, Qt.Key_Equal), (VK_OEM_PLUS, VK_ADD)):
                self.set_phone_height(self.phone_h * 1.1)
            elif is_key(e, (Qt.Key_Minus,), (VK_OEM_MINUS, VK_SUBTRACT)):
                self.set_phone_height(self.phone_h / 1.1)
            elif is_key(e, (Qt.Key_Up,)):
                self._phone("button", "volumeUp")
            elif is_key(e, (Qt.Key_Down,)):
                self._phone("button", "volumeDown")
            elif self._live() and not self._writing() and HID_CTRL_VKS.get(e.nativeVirtualKey(), e.key()) in HID_CTRL_KEYS:
                shift = (HID_SHIFT,) if mods & Qt.ShiftModifier else ()
                self._keys((*shift, *HID_CTRL_KEYS[HID_CTRL_VKS.get(e.nativeVirtualKey(), e.key())]), rep)
            elif rep:
                pass  # Home / App Switcher / toggles: once per key press
            elif is_key(e, (Qt.Key_H,), (VK_H,)):
                self._phone("home")
            elif is_key(e, (Qt.Key_J,), (VK_J,)):
                self._phone("app_switcher")
            elif is_key(e, (Qt.Key_M,), (VK_M,)):
                self._toggle_mute()
            elif is_key(e, (Qt.Key_N,), (VK_N,)) and mods & Qt.ShiftModifier:
                self._phone("control_center")
            elif is_key(e, (Qt.Key_N,), (VK_N,)):
                self._phone("notification_center")
            elif is_key(e, (Qt.Key_K,), (VK_K,)):
                self._phone("spotlight")
            elif is_key(e, (Qt.Key_L,), (VK_L,)):
                self._phone("lock")
            elif is_key(e, (Qt.Key_B,), (VK_B,)):
                self._phone("back")
            elif is_key(e, (Qt.Key_V,), (VK_V,)):
                self._paste()
            elif is_key(e, (Qt.Key_C,), (VK_C,)):
                self._copy()
            elif is_key(e, (Qt.Key_O,), (VK_O,)):
                self.open_app()
            elif is_key(e, (Qt.Key_T,), (VK_T,)):
                self.screen_text()
            elif is_key(e, (Qt.Key_Comma,), (VK_OEM_COMMA,)):
                self.open_settings()
            elif is_key(e, (Qt.Key_I,), (VK_I,)):
                self._toggle_stats()
            elif is_key(e, (Qt.Key_R,), (VK_R,)):
                self._toggle_recording()
            elif is_key(e, (Qt.Key_S,), (VK_S,)) and mods & Qt.ShiftModifier:
                self.copy_screenshot()
            elif is_key(e, (Qt.Key_S,), (VK_S,)):
                self.screenshot()
            elif is_key(e, (Qt.Key_U,), (VK_U,)):
                self._toggle_control()
            else:
                super().keyPressEvent(e)
            return
        if self._live() and e.key() in HID_KEYS and not mods & Qt.AltModifier:
            shift = mods & Qt.ShiftModifier or e.key() == Qt.Key_Backtab
            self._keys(((HID_SHIFT,) * bool(shift) + HID_KEYS[e.key()]), e.isAutoRepeat())
            return
        if self._control_ready():
            text = key_text(e)
            if text:
                self._type(text)
                return
        super().keyPressEvent(e)

    def contextMenuEvent(self, e):
        if self._fingers:
            return  # Windows takes a finger held still for a right click; here it is a long press
        self._cancel_gesture()
        m = QMenu(self)
        ready = self._control_ready()
        if self.updates.release:
            m.addAction(f"Update to {self.updates.release.version}...", self.updates.show)
            m.addSeparator()
        ctl = QAction(
            "Control iPhone\tCtrl+U", m, checkable=True, checked=self.control_state in (STARTING, READY)
        )
        ctl.setEnabled(self.ctrl is not None)
        ctl.triggered.connect(self._toggle_control)
        m.addAction(ctl)
        m.addAction("Set Up iPhone Control...", self.open_setup)
        m.addAction("Open App or Link...\tCtrl+O", self.open_app).setEnabled(self._live())
        for label, method, args in (
            ("Home\tCtrl+H", "home", ()),
            ("App Switcher\tCtrl+J", "app_switcher", ()),
            ("Back\tCtrl+B", "back", ()),
            ("Spotlight\tCtrl+K", "spotlight", ()),
            ("Notification Center\tCtrl+N", "notification_center", ()),
            ("Control Center\tCtrl+Shift+N", "control_center", ()),
            ("Lock Screen\tCtrl+L", "lock", ()),
            ("Volume Up\tCtrl+Up", "button", ("volumeUp",)),
            ("Volume Down\tCtrl+Down", "button", ("volumeDown",)),
        ):
            a = m.addAction(label, lambda method=method, args=args: self._phone(method, *args))
            a.setEnabled(ready)
        paste = m.addAction("Paste PC Clipboard\tCtrl+V", self._paste)
        paste.setEnabled(ready)
        m.addAction("Copy from iPhone\tCtrl+C", self._copy).setEnabled(self._live())
        m.addAction("Text on the Screen...\tCtrl+T", self.screen_text).setEnabled(self._live())
        models = m.addMenu("Ask AI With")
        for entry in ai.MODELS:
            if entry is None:
                models.addSeparator()
                continue
            label, model = entry
            a = models.addAction(label, lambda model=model: self._set_ai_model(model))
            a.setCheckable(True)
            a.setChecked(self.settings.get("ai_model") == model)
        models.addSeparator()
        models.addAction("New Conversation", self.ai.stop)
        self._saved_menu(m)
        m.addAction("Send Files to iPhone...", self.choose_files)
        m.addAction("Get Files from iPhone...", self.send_files)
        m.addAction("Copy Photos from iPhone (Cable)...", self.copy_photos)
        m.addAction("Control iPhone from Another Device...", lambda: self.remote.open("iphone")).setEnabled(self._live())
        m.addAction("Control This PC from Another Device...", lambda: self.remote.open("pc"))
        auto = QAction("Connect to My iPhone by Itself", m, checkable=True, checked=bool(self.settings.get("auto_connect", True)))
        auto.triggered.connect(self._toggle_auto_connect)
        m.addAction(auto)
        notes = QAction("Show iPhone Notifications on This PC", m, checkable=True,
                        checked=bool(self.settings.get("notifications", True)))
        notes.triggered.connect(self._toggle_notifications)
        m.addAction(notes)
        m.addSeparator()
        top = QAction("Always on Top", m, checkable=True, checked=self.settings.get("always_on_top", False))
        top.triggered.connect(lambda: self._button("pin"))
        m.addAction(top)
        snd = QAction("Sound\tCtrl+M", m, checkable=True, checked=not (self.rx and self.rx.muted))
        snd.triggered.connect(self._toggle_mute)
        m.addAction(snd)
        fs = QAction("Full Screen\tF11", m, checkable=True, checked=self.fullscreen)
        fs.triggered.connect(self.toggle_fullscreen)
        m.addAction(fs)
        size = m.addMenu("Size")
        size.setEnabled(not self.fullscreen)
        quality = m.addMenu("Stream Quality")
        for label, w, h in QUALITIES:
            a = quality.addAction(label, lambda w=w, h=h: self._set_quality(w, h))
            a.setCheckable(True)
            a.setChecked(int(self.settings["height"]) == h)
        quality.addSeparator()
        for fps in FRAME_RATES:
            a = quality.addAction(f"{fps} fps", lambda fps=fps: self._set_quality(fps=fps))
            a.setCheckable(True)
            a.setChecked(int(self.settings["fps"]) == fps)
        stats = QAction("Show Stream Info\tCtrl+I", m, checkable=True, checked=self.show_stats)
        stats.triggered.connect(self._toggle_stats)
        m.addAction(stats)
        opacity = m.addMenu("Opacity")
        current = self.settings.get("opacity") or 1.0
        for v in OPACITIES:
            a = opacity.addAction(f"{v:.0%}", lambda v=v: self._set_opacity(v))
            a.setCheckable(True)
            a.setChecked(abs(current - v) < 0.01)
        awake = QAction("Keep PC Awake While Mirroring", m, checkable=True,
                        checked=bool(self.settings.get("keep_awake", True)))
        awake.triggered.connect(self._toggle_keep_awake)
        m.addAction(awake)
        boot = QAction("Start with Windows", m, checkable=True, checked=autostart.enabled())
        boot.triggered.connect(self._toggle_autostart)
        m.addAction(boot)
        screen = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        for label, k in (("Small", 0.5), ("Medium", 0.72), ("Large", 0.92)):
            size.addAction(label, lambda k=k: self.set_phone_height(
                min(screen.height() * k, screen.height() - FRAME_H)))
        m.addSeparator()
        m.addAction("Save Screenshot\tCtrl+S", self.screenshot)
        m.addAction("Copy Screenshot\tCtrl+Shift+S", self.copy_screenshot)
        recording = bool(self.rx and self.rx.recorder)
        rec = QAction("Record Screen\tCtrl+R", m, checkable=True, checked=recording)
        rec.setEnabled(self.rx is not None)
        rec.triggered.connect(self._toggle_recording)
        m.addAction(rec)
        m.addAction("Rename PC...", self._rename)
        languages = m.addMenu("Language / Ngôn ngữ")
        for label, code in lang.LANGUAGES:
            a = languages.addAction(label, lambda code=code: self._set_language(code))
            a.setCheckable(True)
            a.setChecked(lang.current == code)
        vis = QAction("Visible in Screen Mirroring", m, checkable=True, checked=bool(self.rx and self.rx.advertised))
        vis.setEnabled(self.rx is not None)
        vis.triggered.connect(self._toggle_advertised)
        m.addAction(vis)
        self._allowed_menu(m)
        m.addAction("Open Media Folder", self._open_media_folder)
        m.addAction("Open Log", self._open_log)
        m.addAction("Settings...\tCtrl+,", self.open_settings)
        m.addAction("Check for Updates...", lambda: self.updates.look(asked=True))
        m.addSeparator()
        m.addAction("Quit", QApplication.quit)
        translate(m)
        m.exec(e.globalPos())

    def _button(self, name):
        if name == "close":
            QApplication.quit()
        elif name == "min":
            if self.fullscreen:
                self.toggle_fullscreen()
            self.showMinimized()
        elif name == "control":
            self._toggle_control()
        elif name in ("home", "home2"):
            self._phone("home")
        elif name == "back":
            self._phone("back")
        elif name == "apps":
            self._phone("app_switcher")
        elif name == "ai":
            self.ai.stop() if self.ai.busy else self._ask_ai()
        elif name == "stats":
            self._toggle_stats()
        elif name == "rec":
            self._toggle_recording()
        elif name == "shot":
            self.screenshot()
        elif name == "remote":
            if self._needs_live():
                self.remote.open("iphone")
        elif name == "files":
            self.choose_files()
        elif name == "pin":
            on = not self.settings.get("always_on_top", False)
            self.settings["always_on_top"] = on
            self.settings.save()
            pos = self.pos()
            self._apply_flags()
            self.move(pos)
            self.show()
        self.update()

    def _set_language(self, code):
        self.settings["language"] = code
        self.settings.save()
        lang.use(code)
        self._answer.setToolTip(t("Click to close"))
        if not self.ai.busy:
            self._chat.setPlaceholderText(t(ASK))
        self.update()

    def _rename(self):
        from PySide6.QtWidgets import QInputDialog

        name, ok = QInputDialog.getText(
            self, t("PC Name"), t("Name of this PC in Screen Mirroring on the iPhone:"), text=self.settings["name"]
        )
        if ok:
            self.set_name(name)

    def set_name(self, name):
        name = name.strip()
        if name and self.rx:
            self.rx.rename(name)
            self.info = dict(self.info, name=self.settings["name"])
            self.update()

    def _toggle_advertised(self):
        if self.rx:
            self.rx.set_advertised(not self.rx.advertised)
            self._hint("Shown in Screen Mirroring" if self.rx.advertised else "Hidden from Screen Mirroring")
            self.update()

    def _toggle_mute(self):
        if self.rx:
            self.rx.set_muted(not self.rx.muted)
            self._hint("Sound off" if self.rx.muted else "Sound on")

    def _open_log(self):
        from .config import LOG_FILE

        if LOG_FILE.exists():
            os.startfile(str(LOG_FILE))

    def _frame_image(self):
        """The current frame at full resolution as a QImage, or None (with a hint) if there is none."""
        import numpy as np

        frame = getattr(self.rx.decoder, "last_frame", None) if self.rx else None
        if frame is None or self.image is None:
            self._hint("Nothing to capture yet")
            return None
        arr = frame.to_ndarray(format="bgra")
        arr = np.rot90(arr, -(getattr(self.rx.decoder, "turn", 0) // 90))
        h, w = arr.shape[:2]
        # tobytes: newer PyAV returns a view with padded rows for most widths, QImage cannot take that
        return QImage(arr.tobytes(), w, h, w * 4, QImage.Format_RGB32).copy()

    def screenshot(self):
        try:
            img = self._frame_image()
            if img is None:
                return
            folder = save_folder(self.settings, "Pictures")
            folder.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y-%m-%d %H-%M-%S")
            path = folder / f"iPhone {stamp}.png"
            n = 1
            while path.exists():
                n += 1
                path = folder / f"iPhone {stamp} ({n}).png"
            if not img.save(str(path)):  # Qt reports a full disk or a denied folder only this way
                raise OSError(f"could not write {path}")
            self._notify_saved("Screenshot saved", path)
        except Exception:
            log.exception("screenshot failed")
            self._hint("Could not save the screenshot")

    def copy_screenshot(self):
        img = self._frame_image()
        if img is not None:
            QApplication.clipboard().setImage(img)
            self._hint("Screenshot copied to the clipboard")

    def _open_media_folder(self):
        for folder in (self._saved_folder, save_folder(self.settings, "Pictures")):
            if folder is not None:
                try:
                    folder.mkdir(parents=True, exist_ok=True)
                    os.startfile(str(folder))
                except OSError:  # e.g. on a drive that is not connected now
                    self._hint("Could not open the folder")
                return

    def _toggle_recording(self):
        if self.rx is None:
            return
        if self.rx.recorder is None:
            self.rx.start_recording(save_folder(self.settings, "Videos"))
            self._rec_timer.start()
            self._hint("Recording - press Ctrl+R to stop")
            return
        # ponytail: stops on the GUI thread; the encoder drains at most ~3 s of queued frames
        # (Recorder.stop never blocks on a dead encoder)
        rec = self.rx.recorder
        died = not rec.alive
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            paths = self.rx.stop_recording()
        finally:
            QApplication.restoreOverrideCursor()
        self._rec_timer.stop()
        error = rec.error or ("the encoder stopped" if died else None)
        if error:  # what was written until then may still be playable: a click opens the folder
            if paths:
                self._saved_folder = Path(paths[-1]).parent
            self._show_message("Recording stopped", f"Recording failed: {error}")
        elif paths:
            self._notify_saved("Recording saved", paths[-1])
        else:
            self._hint("Nothing was recorded")
        self.update()

    def _rec_tick(self):
        """REC clock; also notices an encoder that failed (disk full, folder not writable)."""
        rec = self.rx.recorder if self.rx else None
        if rec is not None and not rec.alive:
            self._toggle_recording()  # finishes what was written so far, and says what happened
        self.update()

    def _show_message(self, title, text):
        title, text = t(title), t(text)
        if self._tray:
            self._tell(title, text, self._open_saved_folder)
        else:
            self._hint(text)

    def _notify_saved(self, title, path):
        self._saved_folder = Path(path).parent
        if self._tray:
            self._tell(t(title), f"{path}\n" + t("Click to open the folder"), self._open_saved_folder)
        else:
            self._hint(title)

    def _open_saved_folder(self):
        if self._saved_folder and self._saved_folder.exists():
            with contextlib.suppress(OSError, AttributeError):
                os.startfile(str(self._saved_folder))

    def _save_pos(self):
        if self.fullscreen:
            return
        self.settings["x"], self.settings["y"] = self.x(), self.y()
        self.settings.save()

    def moveEvent(self, e):
        self._update_target()

    def closeEvent(self, e):
        self._save_pos()
        if self._awake:
            self._awake = False
            keep_awake(False)
        super().closeEvent(e)

    # ------------------------------------------------------------ tray
    def _setup_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(app_icon(), self)
        tray.setToolTip(APP_NAME)
        menu = QMenu()
        menu.addAction("Show Window", self._show_front)
        menu.addAction("Hide Window", self.hide)
        menu.addAction("Quit", QApplication.quit)
        texts = [(a, a.text()) for a in menu.actions()]
        menu.aboutToShow.connect(lambda: [a.setText(t(text)) for a, text in texts])
        tray.setContextMenu(menu)
        tray.activated.connect(lambda reason: self._show_front() if reason == QSystemTrayIcon.Trigger else None)
        tray.messageClicked.connect(lambda: self._clicked())
        tray.show()
        self._tray = tray
        self._tray_menu = menu  # the tray does not take ownership of the menu

    def _show_front(self):
        if self.fullscreen:
            self.showFullScreen()
        else:
            self.showNormal()
        self.raise_()
        self.activateWindow()
