"""PocketPane: AirPlay screen-mirroring receiver in an iPhone-shaped window."""
import argparse
import ctypes
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QInputDialog

from . import autostart, lang, license, net, toast, update
from .config import APP_DIR, APP_NAME, LOG_FILE, SETTINGS_FILE, Settings, migrate_old_settings
from .control import OFF, Controller, usb
from .ui import Bridge, PhoneWindow

INSTANCE_KEY = "PocketPane-single-instance"
LOCAL_PORT = 7100  # --local self-tests must not collide with a normal instance on port 7000
LOCAL_SETTINGS = APP_DIR / "settings-local.json"  # ... nor overwrite its settings


def setup_logging():
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    fh = RotatingFileHandler(LOG_FILE, maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    fh.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(fh)
    if sys.stderr:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)
    logging.getLogger("zeroconf").setLevel(logging.WARNING)


def parse_args():
    p = argparse.ArgumentParser(prog="iphone_mirror")
    p.add_argument(
        "--local",
        action="store_true",
        help=f"self-test: listen on 127.0.0.1:{LOCAL_PORT} only, no mDNS, no single-instance check, "
        f"separate settings file",
    )
    p.add_argument("--port", type=int, help=f"RTSP port (default {net.PORT}, or {LOCAL_PORT} with --local)")
    p.add_argument("--control", action="store_true", help="start iPhone control (USB / WebDriverAgent) at launch")
    p.add_argument("--tray", action="store_true",
                   help="start hidden in the notification area; the window shows when an iPhone connects")
    p.add_argument("--record", action="store_true", help="start recording to Videos\\PocketPane at launch")
    p.add_argument("--grab", metavar="DIR", help="self-test: save a PNG of the window every 2 s")
    p.add_argument("--replace", nargs=2, metavar=("FOLDER", "PID"), help=argparse.SUPPRESS)  # see update.py
    p.add_argument("--quit-after", type=float, default=0, help="self-test: exit after N seconds")
    return p.parse_args()


def ensure_license(settings) -> bool:
    """Ask for a license key until a valid one is stored. False if the user gives up."""
    text = "Enter your license key:"
    while not license.check(settings.get("license")):
        key, ok = QInputDialog.getText(None, APP_NAME, lang.t(text))
        if not ok:
            return False
        settings["license"] = key.strip()
        settings.save()
        text = "That key is not valid or has expired.\nEnter your license key:"
    return True


def main():
    args = parse_args()
    if args.local:
        net.BIND_HOST = "127.0.0.1"
        net.ADVERTISE = False
        net.PORT = LOCAL_PORT
    if args.port:
        net.PORT = args.port
    setup_logging()
    if args.replace:
        update.replace(*args.replace)
        return 0
    # else the taskbar puts the window with Python's, under Python's icon
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(toast.APP_ID)
    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)

    instance = None
    if not args.local:
        # one instance only: a second start just brings the window to the front
        probe = QLocalSocket()
        probe.connectToServer(INSTANCE_KEY)
        if probe.waitForConnected(300):
            probe.write(b"show")
            probe.waitForBytesWritten(300)
            return 0
        QLocalServer.removeServer(INSTANCE_KEY)
        instance = QLocalServer()
        instance.listen(INSTANCE_KEY)

    if not args.local:
        migrate_old_settings()
        autostart.refresh()
    settings = Settings(LOCAL_SETTINGS if args.local else SETTINGS_FILE)
    lang.use(settings.get("language"))
    # --local (loopback-only self-test) needs no key: it cannot mirror a real iPhone
    if not args.local and not ensure_license(settings):
        return 0
    logging.info(
        "starting, name=%r, port=%d, local=%s, pid=%d", settings["name"], net.PORT, args.local, os.getpid()
    )
    bridge = Bridge()
    # Controller.on_state runs on the control thread: hand it to the GUI thread via a queued signal
    def native(on_lost):
        from .control.live import open_device  # here: it loads most of pymobiledevice3

        return open_device(win.rx, on_lost)

    ctrl = Controller(on_state=lambda state, message: bridge.control.emit(state, message),
                      native=None if args.local else native)
    win = PhoneWindow(settings, None, ctrl)
    bridge.frame.connect(win.on_frame)
    bridge.event.connect(win.on_event)
    bridge.control.connect(win.on_control)
    if instance is not None:
        instance.newConnection.connect(lambda: (instance.nextPendingConnection(), win._show_front()))
    if not (args.tray and win._tray is not None):
        win.show()
        app.processEvents()  # the window is on screen before the receiver's libraries load
    # imported here, not at the top: PyAV, numpy and asyncio take most of the start-up time
    from .airplay import Receiver

    rx = Receiver(settings, on_frame=bridge.post_frame, on_event=lambda e, info: bridge.event.emit(e, info))
    win.rx = rx
    if args.local:
        rx.muted = True  # self-test: decode audio but keep the speakers silent
    win._update_target()
    win._update_visible()
    rx.start()
    win.ai.erase_last()
    if not args.local:
        win.updates.start()
    if args.control or (not args.local and settings.get("auto_connect", True) and usb.wifi_udids()):
        ctrl.start()  # an iPhone that was connected before is found again by itself
    if args.record:
        win._toggle_recording()
    if args.grab:
        grab_dir = Path(args.grab)
        grab_dir.mkdir(parents=True, exist_ok=True)
        counter = [0]

        def grab():
            counter[0] += 1
            win.grab().save(str(grab_dir / f"window_{counter[0]:02d}.png"))

        timer = QTimer(win, interval=2000, timeout=grab)
        timer.start()
    if args.quit_after:
        QTimer.singleShot(int(args.quit_after * 1000), app.quit)
    code = app.exec()
    settings.save()
    win.ai.forget()
    win.remote.stop(wait=True)
    try:
        bridge.control.disconnect(win.on_control)  # the window is going away
    except (RuntimeError, TypeError):
        pass
    if ctrl.state != OFF:
        ctrl.stop()
        ctrl.wait_stopped(8)
    win.files.stop()
    rx.stop()
    logging.info("exit")
    return code


if __name__ == "__main__":
    sys.exit(main())
