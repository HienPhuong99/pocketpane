"""Copy photos and videos from the iPhone to this PC over the cable (AFC, the service iTunes uses for photos).
It needs no Developer Mode, no Wi-Fi and no control, and works on every iOS. The iPhone is only read, never changed."""
import asyncio
import contextlib
import datetime
import logging
import os
import posixpath
import re
import shutil
import threading
from typing import NamedTuple

from PySide6.QtCore import QStorageInfo, QItemSelection, QItemSelectionModel, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from .control import usb
from .lang import t
from .share import clean_name, size_text

log = logging.getLogger(__name__)

CHUNK = 4 << 20
ANSWER_S = 30  # longer than this the iPhone never needs for one answer
KEEP_FREE = 500 << 20  # what a copy leaves free on the PC's disk
EDITED = "/PhotoData/Mutations/DCIM"  # what Photos made of the originals in /DCIM
VIDEOS = (".mov", ".mp4", ".m4v")
NEW, ALL = "new", "all"
PERIODS = (("Not on this PC yet", NEW), ("Last 7 days", 7), ("Last 30 days", 30), ("All", ALL))


class Photo(NamedTuple):
    path: str  # on the iPhone
    size: int
    taken: datetime.datetime  # local time
    name: str


class Stopped(Exception):
    pass


class Trouble(Exception):
    """With a text for the user."""


def _on_fat(folder):
    """FAT keeps times only to 2 s. ponytail: there, two photos of the same name and size within 2 s count as one."""
    return bytes(QStorageInfo(str(folder)).fileSystemType()).upper().startswith(b"FAT")


def target(folder, photo):
    """(where the copy goes, whether it is there already). A folder for each month: the iPhone's own numbers start
    again after IMG_9999. A different file with the same name is kept.
    ponytail: months of this PC's time zone; after moving to another one, those of the first or last day of a month
    are copied once more."""
    name = clean_name(photo.name)
    stem, ext = os.path.splitext(name)
    month, n = folder / photo.taken.strftime("%Y-%m"), 1
    while True:
        path = month / (name if n == 1 else f"{stem} ({n}){ext}")
        try:
            there = path.stat()
        except OSError:
            return path, False
        # under 1 s: a cloud drive may cut the time to whole seconds. Two photos may have the same name and size
        apart = abs(there.st_mtime - photo.taken.timestamp())
        if there.st_size == photo.size and (apart < 1 or apart <= 2 and _on_fat(month)):
            return path, True
        n += 1


@contextlib.asynccontextmanager
async def _open(udid):
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.afc import AfcService

    async with await create_using_usbmux(serial=udid, connection_type="USB") as lockdown, AfcService(lockdown) as afc:
        yield afc


async def _edited(afc):
    """{path: (path of the original without its ending, name)}. The names are those that Windows shows for them."""
    from pymobiledevice3.exceptions import AfcException

    found = {}
    with contextlib.suppress(AfcException):  # nothing was ever edited
        for album in await afc.listdir(EDITED):
            for item in await afc.listdir(f"{EDITED}/{album}"):
                folder = f"{EDITED}/{album}/{item}/Adjustments"
                with contextlib.suppress(AfcException):
                    for f in await afc.listdir(folder):
                        stem, ext = posixpath.splitext(f)
                        if stem == "FullSizeRender":
                            name = item.replace("IMG_", "IMG_E", 1) if item.startswith("IMG_") else item + "_E"
                            found[f"{folder}/{f}"] = (f"/DCIM/{album}/{item}", name + ext.upper())
    return found


async def read_list(afc):
    """Every photo and video that is on the iPhone itself, the newest first. An edited one is there twice, as it was
    taken and as it is now."""
    from pymobiledevice3.exceptions import AfcFileNotFoundError

    paths = []
    for album in await afc.listdir("/DCIM"):
        if not album.startswith(".") and await afc.isdir(f"/DCIM/{album}"):
            # .AAE: the steps of an edit, of no use without Apple's Photos
            paths += [f"/DCIM/{album}/{f}" for f in await afc.listdir(f"/DCIM/{album}")
                      if not f.startswith(".") and not f.lower().endswith(".aae")]
    edited = await _edited(afc)
    paths += edited
    photos, taken = [], {}
    for i in range(0, len(paths), 200):
        about = await asyncio.wait_for(asyncio.gather(*map(afc.stat, paths[i:i + 200]), return_exceptions=True), ANSWER_S)
        for path, s in zip(paths[i:i + 200], about):
            if isinstance(s, AfcFileNotFoundError):  # deleted just now
                continue
            if isinstance(s, BaseException):  # an incomplete list would look as if all was copied
                raise s
            if s["st_ifmt"] == "S_IFREG":
                original, name = edited.get(path, (None, posixpath.basename(path)))
                when = taken.get(original) or s["st_mtime"].astimezone()
                taken[posixpath.splitext(path)[0]] = when
                photos.append(Photo(path, s["st_size"], when, name))
    return sorted(photos, key=lambda p: (p.taken, p.path), reverse=True)


@contextlib.contextmanager
def _on_this_pc():
    """What fails here is not the iPhone's fault."""
    try:
        yield
    except OSError as e:
        raise Trouble(f"Could not save: {e.strerror or e}") from e


async def copy(afc, photos, folder, progress=lambda done: None, stopped=lambda: False):
    """Copy what is not there yet; returns the new files. progress(bytes so far). Raises Stopped, with nothing half
    copied left behind; what was finished stays, and is skipped the next time. One that the iPhone does not hand out
    does not hold up the others: Trouble at the end."""
    from pymobiledevice3.exceptions import AfcException

    todo = [(p, *target(folder, p)) for p in photos]
    done, new = sum(p.size for p, _, there in todo if there), []
    progress(done)
    with _on_this_pc():
        folder.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(folder).free - KEEP_FREE
    if sum(p.size for p, _, there in todo if not there) > free:
        raise Trouble("There is not enough space on this PC.")
    missed = 0
    for photo, _, there in todo:
        if there:
            continue
        path, there = target(folder, photo)  # again: another one with this name may have been copied just now
        if there:
            done += photo.size
            continue
        with _on_this_pc():
            path.parent.mkdir(exist_ok=True)
        part = path.with_name(f".{path.name}.part")
        try:
            handle = await afc.fopen(photo.path)
            try:
                with _on_this_pc():
                    f = part.open("wb")
                with f:
                    left = photo.size
                    while left:
                        if stopped():
                            raise Stopped
                        data = await asyncio.wait_for(afc.fread(handle, min(CHUNK, left)), ANSWER_S)
                        if not data:
                            raise AfcException("shorter than it was", None)
                        with _on_this_pc():
                            f.write(data)
                            f.flush()  # else closing it would fail instead
                        left -= len(data)
                        done += len(data)
                        progress(done)
            finally:
                with contextlib.suppress(Exception):  # the cable may be out
                    await asyncio.wait_for(afc.fclose(handle), 5)
            with _on_this_pc():
                os.utime(part, (photo.taken.timestamp(),) * 2)
                part.rename(path)  # on Windows this never replaces a file
            new.append(path)
        except AfcException as e:
            log.info("a photo could not be read: %r", e)
            missed += 1
        finally:
            with contextlib.suppress(OSError):  # the disk is out
                part.unlink(missing_ok=True)
    if missed:
        raise Trouble(f"{missed} could not be read from the iPhone, the others are copied. Click Read Again.")
    return new


def explain(error):
    """What went wrong, in words for the user."""
    if isinstance(error, (Trouble, usb.UsbError)):
        return str(error)
    if not usb.connected_udids():
        return usb.MSG_NO_DEVICE
    kind = type(error).__name__
    if "Password" in kind:
        return usb.MSG_LOCKED
    if "Pair" in kind:
        return usb.MSG_NOT_TRUSTED
    return usb.explain(str(error)) or f"The iPhone did not answer. Try again.\n{kind}"


class PhotosDialog(QDialog):
    """Choose, copy, done. ``saved(folder, count)`` is called on the GUI thread after new files arrived."""
    listed = Signal(object, str)  # photos or None, error
    moved = Signal(object)  # bytes so far; object: an int of Qt has 32 bits
    ended = Signal(int, str)  # new files, error

    def __init__(self, parent, folder, udid=None, saved=lambda folder, count: None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(t("Copy Photos from iPhone"))
        self.folder, self.udid, self.saved = folder, udid, saved
        self.photos, self.total, self.stop = [], 0, threading.Event()
        self.period = QComboBox()
        for label, value in PERIODS:
            self.period.addItem(t(label), value)
        self.period.activated.connect(self.choose)
        self.list = QListWidget(selectionMode=QAbstractItemView.ExtendedSelection, uniformItemSizes=True)
        self.list.itemSelectionChanged.connect(self.count)
        self.note = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        self.bar = QProgressBar(maximum=1000, visible=False)
        self.again, self.go = QPushButton(t("Read Again"), autoDefault=False), QPushButton(t("Copy"), default=True)
        self.again.clicked.connect(self.read)
        self.go.clicked.connect(self.start)
        row = QHBoxLayout()
        row.addWidget(self.again)
        row.addStretch(1)
        row.addWidget(self.go)
        layout = QVBoxLayout(self)
        for w in (self.period, self.list, self.bar, self.note):
            layout.addWidget(w)
        layout.addLayout(row)
        self.resize(440, 520)
        self.listed.connect(self.fill)
        self.moved.connect(lambda done: self.bar.setValue(round(done / max(self.total, 1) * 1000)))
        self.ended.connect(self.finish)
        self.finished.connect(lambda _: self.stop.set())
        self.read()

    # ---- on a thread of their own
    def _emit(self, signal, *args):
        with contextlib.suppress(RuntimeError):  # the window is gone
            signal.emit(*args)

    def _run(self, work):
        udid = self.udid or next(iter(sorted(usb.connected_udids())), None)
        if udid is None:
            raise usb.UsbError(usb.MSG_NO_DEVICE)

        async def go():
            async with _open(udid) as afc:
                return await work(afc)
        return asyncio.run(go())

    def _read(self):
        try:
            self._emit(self.listed, self._run(read_list), "")
        except Exception as e:
            log.info("photos could not be listed: %r", e)
            self._emit(self.listed, None, explain(e))

    def _copy(self, photos):
        before = sum(target(self.folder, p)[1] for p in photos)
        error = ""
        try:
            self._run(lambda afc: copy(afc, photos, self.folder, lambda done: self._emit(self.moved, done), self.stop.is_set))
        except Stopped:
            pass
        except Exception as e:
            log.info("copying photos ended: %r", e)
            error = explain(e)
        self._emit(self.ended, sum(target(self.folder, p)[1] for p in photos) - before, error)

    # ---- the window
    def read(self):
        self.photos = []
        self.list.clear()
        self.busy(True)
        self.note.setText(t("Reading..."))
        threading.Thread(target=self._read, name="photos-list", daemon=True).start()

    def busy(self, on):
        for w in (self.period, self.list, self.again):
            w.setEnabled(not on)
        self.go.setEnabled(not on)

    def fill(self, photos, error):
        self.busy(False)
        self.photos = photos or []
        self.list.clear()
        for p in self.photos:
            there = target(self.folder, p)[1]
            kind = "Video" if p.name.lower().endswith(VIDEOS) else "Photo"
            item = QListWidgetItem("  ·  ".join([p.taken.strftime("%d/%m/%Y %H:%M"), t(kind), p.name, size_text(p.size)]
                                                + [t("edited")] * p.path.startswith(EDITED) + [t("on this PC")] * there))
            item.setData(Qt.UserRole, there)
            self.list.addItem(item)
        if error:
            self.go.setEnabled(False)
            self.note.setText(t(error))
        else:
            self.choose()

    def choose(self):
        value, now = self.period.currentData(), datetime.datetime.now().astimezone()
        model, rows, start = self.list.model(), QItemSelection(), None
        for i, p in enumerate([*self.photos, None]):  # in ranges: one by one takes minutes for a large library
            wanted = p is not None and (value == ALL or (not self.list.item(i).data(Qt.UserRole) if value == NEW
                                                         else now - p.taken < datetime.timedelta(days=value)))
            if wanted and start is None:
                start = i
            elif not wanted and start is not None:
                rows.select(model.index(start, 0), model.index(i - 1, 0))
                start = None
        self.list.selectionModel().select(rows, QItemSelectionModel.ClearAndSelect)
        self.count()

    def chosen(self):
        return [self.photos[i.row()] for i in self.list.selectedIndexes()]

    def count(self):
        chosen = self.chosen()
        self.go.setEnabled(bool(chosen))
        text = t("{} chosen, {}. They are copied to {}").format(len(chosen), size_text(sum(p.size for p in chosen)), self.folder)
        if not self.photos:
            text = t("There are no photos on this iPhone.")
        elif not chosen and self.period.currentData() == NEW:
            text = t("Everything is on this PC already.")
        self.note.setText(text + "\n" + t("Photos that are only in iCloud are not listed: open them on the iPhone first."))

    def start(self):
        if self.bar.isVisible():  # it says Stop meanwhile
            self.stop.set()
            self.go.setEnabled(False)
            return
        photos = self.chosen()
        self.total = sum(p.size for p in photos)
        self.stop.clear()
        self.busy(True)
        self.bar.setValue(0)
        self.bar.show()
        self.go.setText(t("Stop"))
        self.go.setEnabled(True)
        self.note.setText(t("Copying. Leave the cable in."))
        threading.Thread(target=self._copy, args=(photos,), name="photos-copy", daemon=True).start()

    def finish(self, count, error):
        self.bar.hide()
        self.go.setText(t("Copy"))
        self.fill(self.photos, error)
        if count:
            self.saved(self.folder, count)
