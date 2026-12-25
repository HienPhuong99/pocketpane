"""Try PocketPane on the real iPhone the way Playwright tries a web page: find by text or id, wait, click, type.

    python tools/try_iphone.py              every check
    python tools/try_iphone.py wheel type   only the checks with one of these words in their name
    python tools/try_iphone.py --list       names of the checks
    python tools/try_iphone.py --screen     what is on the iPhone now (type, id, label), to write a check from

It is the real window with the real connection, only not shown on the PC's screen: clicks, wheel and keys go in
as Qt events. One line per check; a failed one adds what the iPhone showed and a picture of the window.
Only Settings is opened, and nothing is changed there. Close PocketPane and leave the iPhone alone meanwhile (half
a minute); a failed check's picture may show what else was open. Needs iOS 27+, unlocked, connected before; use the Python of
%LOCALAPPDATA%\\PocketPane\\venv. The lock check runs only when it is named: somebody has to unlock the iPhone after it.
"""
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

os.environ.setdefault("QT_QPA_FONTDIR", os.path.expandvars(r"%WINDIR%\Fonts"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")  # no window, no sound of clicks, and a clipboard of its own
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

from PySide6.QtCore import QPoint, QPointF, Qt, qInstallMessageHandler  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from iphone_mirror import launcher, ui  # noqa: E402
from iphone_mirror.airplay import Receiver  # noqa: E402
from iphone_mirror.config import Settings  # noqa: E402
from iphone_mirror.control import Controller  # noqa: E402
from iphone_mirror.control.live import open_device  # noqa: E402
from iphone_mirror.control.native import match_element  # noqa: E402

qInstallMessageHandler(lambda *_: None)  # what Qt says about having no screen
OUT = Path(tempfile.gettempdir()) / "pocketpane-try"


class Phone:
    """The window and what is on the iPhone. Everything waits by itself, up to ``WAIT`` seconds."""
    WAIT = 12

    def __init__(self):
        self.app = QApplication.instance() or QApplication([])
        settings = Settings(Path(tempfile.mkdtemp()) / "settings.json")  # never the user's own
        settings["language"], settings["notifications"] = "en", False
        bridge = self.bridge = ui.Bridge()
        self.ctrl = Controller(on_state=lambda state, message: bridge.control.emit(state, message),
                               native=lambda lost: open_device(self.win.rx, lost))
        self.win = ui.PhoneWindow(settings, None, self.ctrl)
        self.win.rx = Receiver(settings, on_frame=bridge.post_frame, on_event=lambda e, info: bridge.event.emit(e, info))
        self.win.rx.muted = True
        self.win.rx.decoder.start()  # only that: nothing listens on the network
        bridge.frame.connect(self.win.on_frame)
        bridge.event.connect(self.win.on_event)
        bridge.control.connect(self.win.on_control)
        self.win._show_control_error = lambda text: None  # a message box would wait for a click; until() reports it
        self.win.show()
        self.seen = []
        self.ctrl.start()
        self.until(self.win._live, "a connection to the iPhone", 40)
        self.until(lambda: self.win.image is not None, "a picture")

    def close(self):
        self.ctrl.home()
        self.pause(0.8)
        self.ctrl.stop()
        self.ctrl.wait_stopped(8)

    def pause(self, seconds):
        end = time.monotonic() + seconds  # not QTest.qWait: no other Python thread runs during it
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.01)

    def until(self, ready, what, seconds=WAIT):
        """``ready()``'s first true answer."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            got = ready()
            if got:
                return got
            if self.win.control_state == ui.ERROR:
                raise AssertionError(self.win.control_message)
            self.pause(0.05)
        raise AssertionError(f"no {what} within {seconds} s (control: {self.win.control_state} {self.win.control_message})")

    def screen(self):
        """The elements on the iPhone now; [] if it did not answer."""
        got = []
        self.ctrl.ask("elements", got.append)
        self.until(lambda: got, "answer about the screen", 20)
        self.seen = got[0] or []
        return self.seen

    def find(self, text="", **how):
        """The element with this text, or ``element_id=``, ``kind=``, once it is there and has stopped moving."""
        last = [None]

        def still():
            hit, before = match_element(self.screen(), text=text, **how), last[0]
            last[0] = hit and hit.get("point")
            return hit if last[0] and last[0] == before else None

        return self.until(still, f"{text or how} on the screen")

    def at(self, element):
        """Where it is in the window."""
        rect, (width, height) = self.win.phone_rect(), self.ctrl.wda.session._ensure_point_size()
        x, y = element["point"]
        return QPoint(round(rect.left() + x / width * rect.width()), round(rect.top() + y / height * rect.height()))

    def click(self, text="", **how):
        QTest.mouseClick(self.win, Qt.LeftButton, Qt.NoModifier, self.at(self.find(text, **how)))

    def key(self, key, held=Qt.NoModifier):
        QTest.keyClick(self.win, key, held)

    def wheel(self, notches):
        rect = self.win.phone_rect()
        pos = QPointF(rect.center())
        for _ in range(abs(notches)):
            QApplication.sendEvent(self.win, QWheelEvent(
                pos, pos, QPoint(), QPoint(0, 120 if notches > 0 else -120), Qt.NoButton, Qt.NoModifier,
                Qt.NoScrollPhase, False))
            self.pause(0.05)

    def settings(self):
        """Settings, on its first page."""
        self.ctrl.wda.session.terminate_app("com.apple.Preferences")
        self.ctrl.launch("com.apple.Preferences")
        self.find(element_id=GENERAL)


GENERAL = "com.apple.settings.general"


def picture(p):
    colors = {p.win.image.pixel(x * p.win.image.width() // 20, y * p.win.image.height() // 20)
              for x in range(20) for y in range(20)}
    assert len(colors) > 3, "the picture is one colour"


def open_app(p):
    p.ctrl.wda.session.terminate_app("com.apple.Preferences")
    p.key(Qt.Key_O, Qt.ControlModifier)
    dialog = p.win.findChildren(launcher.OpenDialog)[-1]
    p.until(lambda: dialog.apps, "list of apps")
    QTest.keyClicks(dialog.line, "settings")
    QTest.keyClick(dialog.line, Qt.Key_Return)
    p.find(element_id=GENERAL)


def click_and_back(p):
    p.settings()
    p.click(element_id=GENERAL)
    p.until(lambda: not match_element(p.screen(), element_id=GENERAL), "page General")
    p.win._button("back")
    p.find(element_id=GENERAL)


def wheel(p):
    p.settings()
    before = p.find(element_id=GENERAL)["point"][1]
    p.wheel(-3)
    p.until(lambda: (lambda e: not e or e["point"][1] < before - 40)(match_element(p.screen(), element_id=GENERAL)),
            "scrolling")


def type_text(p):
    p.settings()
    p.click(kind="SearchField")
    p.pause(1)
    QTest.keyClicks(p.win, "wifi")
    p.until(lambda: "wifi" in str((match_element(p.screen(), kind="SearchField") or {}).get("value", "")).lower(),
            "text in the search field")


def text_on_screen(p):
    p.settings()
    p.key(Qt.Key_T, Qt.ControlModifier)
    dialog = p.win.findChildren(launcher.TextDialog)[-1]
    p.until(dialog.copy.isEnabled, "text")
    assert len(dialog.box.toPlainText().splitlines()) > 3, "hardly any text was read"
    dialog.close()


def home(p):
    p.settings()
    QTest.mouseClick(p.win, Qt.MiddleButton, Qt.NoModifier, p.win.phone_rect().center().toPoint())
    p.until(lambda: match_element(p.screen(), kind="Icon"), "Home Screen")


def lock(p):
    p.key(Qt.Key_L, Qt.ControlModifier)
    p.until(lambda: p.ctrl.wda.session.status()["locked"], "lock")


CHECKS = [picture, open_app, click_and_back, wheel, type_text, text_on_screen, home, lock]


def main(words):
    if "--list" in words:
        return print(*(c.__name__ for c in CHECKS)) or 0
    chosen = [c for c in CHECKS if any(w in c.__name__ for w in words) or (not words and c is not lock)]
    start = time.monotonic()
    try:
        p = Phone()
    except AssertionError as e:
        return print("NOT CONNECTED:", e) or 1
    if "--screen" in words:
        for e in p.screen():
            print(e["type"], e.get("id") or "-", repr(e["label"][:60]), sep=" | ")
        p.ctrl.stop()
        p.ctrl.wait_stopped(8)
        return 0
    failed = 0
    for check in chosen:
        t = time.monotonic()
        try:
            check(p)
            print(f"ok    {check.__name__}  {time.monotonic() - t:.1f} s")
        except Exception as e:
            failed += 1
            OUT.mkdir(exist_ok=True)
            p.win.grab().save(str(OUT / f"{check.__name__}.png"))
            line = traceback.extract_tb(e.__traceback__)[1].lineno
            print(f"FAIL  {check.__name__}  line {line}: {type(e).__name__}: {str(e)[:200]}")
            print("      on the iPhone:", ", ".join((e.get("id") or e["label"])[:30] for e in p.seen[:12]) or "nothing read")
            print("      picture:", OUT / f"{check.__name__}.png")
    p.close()
    print(f"{len(chosen) - failed} of {len(chosen)} ok, {time.monotonic() - start:.0f} s")
    return 1 if failed or not chosen else 0


if __name__ == "__main__":
    code = main(sys.argv[1:])
    sys.stdout.flush()
    os._exit(code)  # threads of the connection may still be saying goodbye
