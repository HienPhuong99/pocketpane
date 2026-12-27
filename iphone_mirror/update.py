"""New versions: looks for one on GitHub, tells the user, and puts it in the place of this one.

A running program cannot be overwritten, so the new version does it: it is unpacked next to this one, into
.update, and started from there with --replace. That waits for this one to end, exchanges the files and starts
the app again. Whatever goes wrong, the old files are put back."""
# ponytail: trusts GitHub (HTTPS, and the SHA-256 it gives for the file). Sign the zip with the key of
# tools/make_key.py if releases ever come from anywhere else.
import contextlib
import ctypes
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import NamedTuple

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog

from . import __version__
from .config import APP_NAME
from .lang import t

log = logging.getLogger(__name__)

LATEST = "https://api.github.com/repos/HienPhuong99/pocketpane/releases/latest"
ZIP = "PocketPane.zip"  # made by .github/workflows/release.yml; holds one folder, PocketPane
EXE = "PocketPane.exe"
PARTS = "_internal", "pocketpane-control.exe", EXE  # all that the folder of the app holds
MAX_BYTES = 500 << 20
LOOK_MS = 6 * 3600 * 1000


class Release(NamedTuple):
    version: str
    notes: str
    page: str
    link: str
    size: int
    sha256: str


class UpdateError(Exception):
    pass


def built() -> bool:
    """Whether this is PocketPane.exe; else it runs from the source code, which is not replaced."""
    return bool(getattr(sys, "frozen", False))


def home() -> Path:
    return Path(sys.executable).parent


def number(version) -> tuple:
    if not re.fullmatch(r"v?\d+(\.\d+){1,3}", version):
        raise ValueError(f"not a version: {version!r}")
    return tuple(map(int, version.lstrip("v").split(".")))


def latest() -> Release | None:
    """The newest version, if it is newer than this one. OSError or ValueError if that cannot be found out."""
    request = urllib.request.Request(LATEST, headers={"User-Agent": APP_NAME, "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as r:
            found = json.loads(r.read(1 << 20))
    except urllib.error.HTTPError as e:
        if e.code == 404:  # nothing was released yet
            return None
        raise
    try:
        version = found["tag_name"].lstrip("v")
        if number(version) <= number(__version__):
            return None
        file = next(a for a in found["assets"] if a["name"] == ZIP)
        kind, _, digest = file["digest"].partition(":")
        links = found["html_url"], file["browser_download_url"]
        if kind != "sha256" or not all(link.startswith("https://github.com/") for link in links):
            raise ValueError("unexpected answer")
        return Release(version, (found.get("body") or "").strip(), *links, int(file["size"]), digest)
    except (KeyError, TypeError, AttributeError, StopIteration) as e:
        raise ValueError(f"unexpected answer: {e!r}") from e


def download(release, folder, report=lambda percent: None, cancelled=lambda: False) -> Path:
    """The new version, checked and unpacked in `folder`: the path of its program."""
    shutil.rmtree(folder, ignore_errors=True)
    try:
        folder.mkdir()
        file, sha = folder / ZIP, hashlib.sha256()
        with urllib.request.urlopen(release.link, timeout=30) as r, file.open("wb") as f:
            while data := r.read(1 << 20):
                if cancelled():
                    raise UpdateError("cancelled")
                f.write(data)
                sha.update(data)
                if f.tell() > MAX_BYTES:
                    raise UpdateError("the file is too big")
                report(min(99, f.tell() * 100 // max(1, release.size)))
        if sha.hexdigest() != release.sha256:
            raise UpdateError("the file is damaged")
        with zipfile.ZipFile(file) as z:
            z.extractall(folder)
        file.unlink()
        program = folder / APP_NAME / EXE
        if not all((program.parent / name).exists() for name in PARTS):
            raise UpdateError("the file is not the app")
        return program
    except (OSError, zipfile.BadZipFile) as e:
        shutil.rmtree(folder, ignore_errors=True)
        raise UpdateError(str(e)) from e
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def _start(program, folder, *args):
    # a program made by PyInstaller hands its own folder down to what it starts, unless told not to
    subprocess.Popen([str(program), *args], cwd=folder,
                     env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}, close_fds=True)


def _wait_for_end(pid, ms=60_000):
    SYNCHRONIZE = 0x100000
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype, k.WaitForSingleObject.argtypes, k.CloseHandle.argtypes = (
        ctypes.c_void_p, (ctypes.c_void_p, ctypes.c_uint32), (ctypes.c_void_p,))
    if handle := k.OpenProcess(SYNCHRONIZE, False, int(pid)):
        k.WaitForSingleObject(handle, ms)
        k.CloseHandle(handle)


def _remove(path):
    shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)


def exchange(new, old, patience=20.0):
    """Put the files of the folder `new` in the place of those in `old`, all or none of them."""
    done = []
    try:
        for name in PARTS:  # the slow part first: the app is whole until all is there
            for rest in (".old", ".new"):
                _remove(old / (name + rest))
            (shutil.copytree if (new / name).is_dir() else shutil.copy2)(new / name, old / (name + ".new"))
        end = time.monotonic() + patience
        for name in PARTS:
            while True:
                try:
                    (old / name).rename(old / (name + ".old"))
                    break
                except PermissionError:  # its helpers are still ending, or a virus scanner looks at it
                    if time.monotonic() > end:
                        raise
                    time.sleep(0.5)
            done.append(name)
            (old / (name + ".new")).rename(old / name)
    except OSError:
        for name in PARTS:
            if name in done:
                with contextlib.suppress(OSError):
                    _remove(old / name)
                (old / (name + ".old")).rename(old / name)
            with contextlib.suppress(OSError):
                _remove(old / (name + ".new"))
        raise


def replace(folder, pid):
    """The new version's part, see above. `folder`: where the app is; `pid`: the one that has to end first."""
    folder, error = Path(folder), ""
    _wait_for_end(pid)
    try:
        exchange(home(), folder)
        log.info("updated to %s", __version__)
    except OSError as e:
        log.exception("could not update to %s", __version__)
        error = str(e)
    (folder / ".update" / "result.txt").write_text(error, encoding="utf-8")
    _start(folder / EXE, folder)


def finish(folder=None) -> str | None:
    """After an update: clears what it left. Returns what went wrong, "" if nothing did, None if there was no update."""
    folder = folder or home()
    try:
        error = (folder / ".update" / "result.txt").read_text(encoding="utf-8")
    except OSError:
        return None
    rest = [folder / ".update", *(folder / (name + ".old") for name in PARTS)]
    for _ in range(40):  # the program in .update is still ending
        for path in rest:
            with contextlib.suppress(OSError):
                _remove(path)
        if not any(path.exists() for path in rest):
            break
        time.sleep(0.5)
    return error


class Updates(QObject):
    """The part that the user sees."""
    _back = Signal(object)  # what a thread wants done on the window's

    def __init__(self, win):
        super().__init__(win)
        self.win, self.release, self._box, self._busy = win, None, None, False
        self._back.connect(self._run)

    def _run(self, do):
        do()

    def _thread(self, work):
        def run():
            with contextlib.suppress(RuntimeError):  # the window is gone
                work()

        threading.Thread(target=run, name="update", daemon=True).start()

    def start(self):
        QTimer(self, interval=LOOK_MS, timeout=self.look).start()
        QTimer.singleShot(10_000, self, self.look)
        if built():
            self._thread(lambda: (error := finish()) is None or self._back.emit(lambda: self._updated(error)))

    def _updated(self, error):
        if error:
            self._say(QMessageBox.Warning, t("The update did not work. The version that you had is still there."), error)
        else:
            self.win._hint(t("PocketPane {} is installed").format(__version__))

    def toggle(self):
        self.win.settings["updates"] = not self.win.settings.get("updates", True)
        self.win.settings.save()

    def look(self, asked=False):
        """asked: by the user, who then gets an answer in any case."""
        if not asked and not self.win.settings.get("updates", True):
            return

        def work():
            try:
                release, error = latest(), None
            except (OSError, ValueError) as e:
                log.info("could not look for a new version: %s", e)
                release, error = None, e
            self._back.emit(lambda: self._looked(release, error, asked))

        self._thread(work)

    def _looked(self, release, error, asked):
        if error is None:
            self.release = release
        if asked:
            if error is not None:
                self._say(QMessageBox.Warning, t("Could not look for a new version."), str(error))
            elif release is None:
                self._say(QMessageBox.Information, t("You have the newest version, {}.").format(__version__))
            else:
                self.show()
        elif release and self.win.settings.get("update_told") != release.version:  # once for each version
            self.win.settings["update_told"] = release.version
            self.win.settings.save()
            title = t("PocketPane {} is out").format(release.version)
            if self.win._tray:
                self.win._tell(title, t("Click to see what is new and to update"), self.show)
            else:
                self.win._hint(title)

    def _say(self, icon, text, more="", button=None, do=None):
        if self._box is not None:
            self._box.close()
        box = self._box = QMessageBox(icon, APP_NAME, text, QMessageBox.Close, self.win)
        box.setTextFormat(Qt.PlainText)
        box.setInformativeText(more)
        box.button(QMessageBox.Close).setText(t("Later") if button else t("Close"))
        if button:
            yes = box.addButton(button, QMessageBox.AcceptRole)
            yes.clicked.connect(do)
            box.setDefaultButton(yes)
        if not self.win.isVisible():
            self.win._show_front()
        box.open()

    def show(self):
        r = self.release
        if r is None or self._busy:
            return
        notes = r.notes if len(r.notes) < 1200 else r.notes[:1200] + "…"
        more = t("You have {}.").format(__version__) + (f"\n\n{notes}" if notes else "")
        self._say(QMessageBox.Information, t("PocketPane {} is out").format(r.version), more,
                  t("Update Now") if built() else t("Open Download Page"), self.install)

    def install(self):
        r = self.release
        if not built():
            QDesktopServices.openUrl(QUrl(r.page))
            return
        self._busy, stop = True, threading.Event()
        bar = QProgressDialog(t("Downloading PocketPane {}. The app then closes and opens again.").format(r.version),
                              t("Cancel"), 0, 100, self.win)
        bar.setWindowTitle(APP_NAME)
        bar.setAutoClose(False)
        bar.setMinimumDuration(0)
        bar.setValue(0)
        bar.canceled.connect(stop.set)

        def work():
            program, error = None, ""
            try:
                program = download(r, home() / ".update", lambda n: self._back.emit(
                    lambda: stop.is_set() or bar.setValue(n)), stop.is_set)
            except UpdateError as e:
                error = str(e)
            self._back.emit(lambda: self._downloaded(program, error, stop.is_set(), bar))

        self._thread(work)

    def _downloaded(self, program, error, cancelled, bar):
        self._busy = False
        bar.deleteLater()
        if cancelled:
            shutil.rmtree(home() / ".update", ignore_errors=True)
        elif error:
            log.warning("no update: %s", error)
            self._say(QMessageBox.Warning, t("The update did not work. The version that you had is still there."), error,
                      t("Open Download Page"), lambda: QDesktopServices.openUrl(QUrl(self.release.page)))
        else:
            _start(program, home(), "--replace", str(home()), str(os.getpid()))
            QApplication.quit()
