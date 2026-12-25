"""The PC side of remote control: the dialog with the QR code, the question whether a device may come in, and the
bar that says who is controlling."""
import contextlib
import ctypes
import logging
import secrets
import threading
import time
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from ..config import APP_DIR
from ..lang import t
from . import tunnel

log = logging.getLogger(__name__)

HOTKEY = "Ctrl+Alt+End"


class _Hotkey(QAbstractNativeEventFilter):
    ID = 0x5050

    def __init__(self, pressed):
        super().__init__()
        self.pressed = pressed
        # ctrl+alt, no repeat; End. Also with shift and win: the device may be holding those
        self.works = [bool(ctypes.windll.user32.RegisterHotKey(None, self.ID + n, 0x4003 | n << 2, 0x23))
                      for n in range(4)][0]
        QCoreApplication.instance().installNativeEventFilter(self)

    def nativeEventFilter(self, kind, message):
        if kind == b"windows_generic_MSG":
            m = wintypes.MSG.from_address(int(message))
            if m.message == 0x0312 and self.ID <= m.wParam < self.ID + 4:
                self.pressed()
        return False, 0

    def end(self):
        for n in range(4):
            ctypes.windll.user32.UnregisterHotKey(None, self.ID + n)
        QCoreApplication.instance().removeNativeEventFilter(self)


class Question(QDialog):
    """No by default: Enter, Escape and closing it refuse, and Allow cannot be hit by a click meant for
    something else that was there a moment ago."""

    def __init__(self, name, what, code, answer):
        super().__init__(None, Qt.WindowStaysOnTopHint)
        self.setWindowTitle("PocketPane")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setAttribute(Qt.WA_QuitOnClose, False)  # the app may be in the tray, with no other window
        text = QLabel("<p>" + t(f"A device ({name}) wants to see and control {what}.") + "</p><p>"
                      + t("Allow it only if it shows this number:") + f"</p><h1 align=center>{code}</h1>", wordWrap=True)
        no, self.yes = QPushButton(t("Refuse"), default=True), QPushButton(t("Allow"), autoDefault=False, enabled=False)
        no.clicked.connect(self.reject)
        self.yes.clicked.connect(self.accept)
        QTimer.singleShot(1000, self, lambda: self.yes.setEnabled(True))
        self.finished.connect(lambda result: answer(result == QDialog.Accepted))
        row = QHBoxLayout()
        row.addWidget(no)
        row.addWidget(self.yes)
        layout = QVBoxLayout(self)
        layout.addWidget(text)
        layout.addLayout(row)


class Bar(QWidget):
    """Always visible while a device is in."""

    def __init__(self, text, end):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus)
        self.end = end
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setStyleSheet("Bar{background:#b3261e}QLabel{color:white;font-weight:600}")
        self.setAttribute(Qt.WA_StyledBackground)
        button = QPushButton(t("End"))
        button.clicked.connect(end)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 6, 6, 6)
        self.label = QLabel()
        layout.addWidget(self.label)
        layout.addWidget(button)
        self.say(text)

    def say(self, text):
        self.label.setText(text)
        self.adjustSize()
        area = QApplication.primaryScreen().availableGeometry()
        self.move(area.center().x() - self.width() // 2, area.top())

    def closeEvent(self, e):
        self.end()  # whoever closes it: nobody is in without it


class RemoteControl(QObject):
    """One at a time. phone: () -> the iPhone's NativeDevice or None; decoder: () -> the window's VideoDecoder."""
    _ask = Signal(object, str, str, object)
    _asked = Signal(object)
    _change = Signal(object, str, object)
    _ready = Signal(object, str)
    _failed = Signal(object, str)

    def __init__(self, parent, phone, decoder, address, qr_image, notify, open_on_phone):
        super().__init__(parent)
        self.phone, self.decoder, self.address = phone, decoder, address
        self.qr_image, self.notify, self.open_on_phone = qr_image, notify, open_on_phone
        self.remote = self.box = self.bar = self.question = self._keys = self._ending = None
        self._ask.connect(self._on_ask)
        self._asked.connect(self._on_asked)
        self._change.connect(self._on_change)
        self._ready.connect(self._on_ready)
        self._failed.connect(self._on_failed)

    # ---- the dialog
    def open(self, what):
        """what: "pc" or "iphone"."""
        if self.box is not None or self.remote is not None:
            if self.box is not None:
                self.box.raise_()
                self.box.activateWindow()
            else:
                self.notify("Remote control", f"It is on already. End it first ({HOTKEY}).")
            return
        self.what = what
        self.what_name = t("this PC" if what == "pc" else "the iPhone")
        box = self.box = QDialog(self.parent(), Qt.WindowStaysOnTopHint)
        box.setWindowTitle(t(f"Control {self.what_name} from another device"))
        box.setAttribute(Qt.WA_DeleteOnClose)
        self.far = QRadioButton(t("From anywhere, over the Internet"), checked=True)
        self.near = QRadioButton(t("On the same Wi-Fi (fastest; the browser warns once about the certificate)"))
        self.away = QCheckBox(t("I will not be at this PC: ask for a PIN instead of asking me"))
        self.note = QLabel(wordWrap=True)
        self.code, self.link = QLabel(alignment=Qt.AlignCenter, visible=False), QLineEdit(readOnly=True, visible=False)
        self.code.setAccessibleName(t("QR code of the address below"))
        self.go = QPushButton(t("Start"), default=True)
        self.go.clicked.connect(self._start)
        self.far.toggled.connect(self._explain)
        layout = QVBoxLayout(box)
        for w in (self.far, self.near, self.away, self.code, self.link, self.note, self.go):
            layout.addWidget(w)
        self._explain()
        box.finished.connect(self._box_closed)
        box.show()

    def _note(self, text):
        self.note.setText(t(text))

    def _explain(self):
        if self.near.isChecked():
            self._note("Both devices have to be on the same network, and it should be one where you trust every "
                       "device: another one there could pretend to be this PC. Elsewhere use the Internet.")
            return
        text = ("The way there is a free Cloudflare tunnel (trycloudflare.com), under Cloudflare's terms. Picture and "
                "input are encrypted from this PC to the browser; Cloudflare only delivers the page.")
        if not tunnel.installed(APP_DIR / "bin"):
            text += (f"\n\nStart downloads Cloudflare's program once: cloudflared {tunnel.VERSION}, {tunnel.SIZE_MB} MB, "
                     "from github.com/cloudflare/cloudflared.")
        self._note(text)

    def _start(self):
        from . import server, targets  # here: they load the video libraries

        near, address = self.near.isChecked(), self.address()
        if address is None:
            self._note("This PC is not connected to a network.")
            return
        if self.what == "iphone" and self.phone() is None:
            self._note("Turn on iPhone control first (Ctrl+U).")
            return
        self.pin = None
        if self.away.isChecked():
            if self.what == "pc" and ctypes.windll.shell32.IsUserAnAdmin():
                self._note("Not while PocketPane runs as administrator: start it normally first.")
                return
            self.pin = f"{secrets.randbelow(10**6):06d}"
        target = targets.Pc() if self.what == "pc" else targets.Phone(self.phone, self.decoder())

        def ask(*a):
            self._ask.emit(remote, *a)
            return lambda: self._asked.emit(remote)

        def changed(*a):
            with contextlib.suppress(RuntimeError):  # the window is gone already: the tunnel still has to be stopped
                self._change.emit(remote, *a)
        remote = server.Remote(target, pin=self.pin, bitrate=8_000_000 if near else 4_000_000, ask=ask,
                               on_change=changed)
        self.remote = remote
        self.near.setEnabled(False)
        self.far.setEnabled(False)
        self.away.setEnabled(False)
        self.go.hide()
        self._note("Preparing...")
        threading.Thread(target=self._open_way, args=(remote, near, address), name="remote-start", daemon=True).start()

    def _open_way(self, remote, near, address):
        try:
            if near:
                from pymobiledevice3.remote.core_device.screen_stream import _build_self_signed_ssl_context

                remote.start(address, _build_self_signed_ssl_context(address))
                host = f"{address}:{remote.port}"
            else:
                exe = tunnel.program(APP_DIR / "bin", cancelled=lambda: remote.ended)
                remote.start()
                way = tunnel.Tunnel(exe, remote.port, APP_DIR / "bin" / "tunnel.yml",
                                    on_lost=lambda: self._failed.emit(remote, "The tunnel was lost."))
                remote.way = way
                if remote.ended:  # closed meanwhile: _finish() saw no tunnel
                    way.stop()
                    return
                host = way.wait()
                remote.hosts.add(host)
            self._ready.emit(remote, remote.link(host))
        except Exception as e:
            if not remote.ended:
                log.warning("remote control did not start: %s", e)
                self._failed.emit(remote, f"It did not work: {e}")

    def _on_ready(self, remote, url):
        if remote is not self.remote or self.box is None:
            return
        self.code.setPixmap(QPixmap.fromImage(self.qr_image(url)))
        self.link.setText(url)
        self.code.show()
        self.link.show()
        here = self.what == "pc" and self.phone() is not None
        text = f"Scan this with the device that is to control {self.what_name}.\nIt works once, for 10 minutes."
        if here:
            text = ("The connected iPhone opens this by itself, there is nothing to scan (iOS keeps its camera black "
                    "while PocketPane controls it).\nIt works once, for 10 minutes.")
        elif self.what == "iphone":
            text = ("Open this on ANOTHER device: a second phone, a tablet or a computer. Not on this iPhone: it is the "
                    "one being controlled, and iOS keeps its camera black meanwhile.\nIt works once, for 10 minutes.")
        text += (f"\nPIN: {self.pin} - do not send it together with the link." if self.pin
                 else "\nYou are asked here before anything is shown.")
        self._note(text + "\nClosing this window ends it.")
        self.box.adjustSize()
        if here:
            self.open_on_phone(url)

    def _on_failed(self, remote, text):
        if remote is not self.remote:
            return
        self.stop()
        if self.box is not None:
            self._say(text)
        else:
            self.notify("Remote control ended", text)

    def _box_closed(self):
        self.box = None
        if self.bar is None:
            self.stop()

    # ---- a device
    def _on_ask(self, remote, name, code, answer):
        if remote is not self.remote or remote.ended:
            answer(False)
            return
        self.question = Question(name, self.what_name, code, answer)
        self.question.finished.connect(self._no_question)
        self.question.show()
        self.question.raise_()

    def _no_question(self, _):
        self.question = None

    def _on_asked(self, remote):
        if remote is self.remote and self.question is not None:
            self.question.reject()

    def _on_change(self, remote, what, name):
        if remote is not self.remote:
            return
        if what == "in":
            text = t(f"{name} is controlling {self.what_name}")
            if self.bar is not None:
                self.bar.say(text)
            else:
                self._keys = _Hotkey(self.stop)
                self.bar = Bar(text + (f"   {HOTKEY}" if self._keys.works else ""), self.stop)
                self.bar.show()
                self.notify("Remote control", f"{name} is controlling {self.what_name}.")
                if self.box is not None:
                    self.box.close()  # it would be in the way, and the link is used up
        elif what == "out":
            if self.bar is not None:
                self.bar.say(t(f"{name} is away and can come back to {self.what_name} for 10 minutes"))
            left = time.monotonic()
            QTimer.singleShot(610_000, self, lambda: self._forget(remote, left))
        else:  # by itself: refused, or too many wrong PINs
            self.stop()
            if self.box is not None:
                self._say("It has ended, and this code does not work any more. Close this window and start again.")

    def _say(self, text):
        self.code.hide()
        self.link.hide()
        self._note(text)

    def _forget(self, remote, left):
        at = remote.gate.left_at
        if remote is self.remote and at is not None and at <= left + 1:
            self.stop()

    # ---- the end
    def stop(self, wait=False):
        """No input any more at once; a moment later nothing listens."""
        remote, self.remote = self.remote, None
        if remote is not None:
            def end():
                remote.stop()
                remote.wait_stopped(2)  # the page is told before the tunnel is gone
                if (way := getattr(remote, "way", None)) is not None:
                    way.stop()
            self._ending = threading.Thread(target=end, name="remote-stop")
            self._ending.start()  # before anything on the screen can go wrong
            self._clear()
        if wait and self._ending is not None:
            self._ending.join(8)

    def _clear(self):
        if self.question is not None:
            self.question.reject()
        bar, self.bar = self.bar, None
        if bar is not None:
            bar.hide()
            bar.deleteLater()
            self.notify("Remote control", f"Nobody controls {self.what_name} from outside any more.")
        keys, self._keys = self._keys, None
        if keys is not None:
            keys.end()
