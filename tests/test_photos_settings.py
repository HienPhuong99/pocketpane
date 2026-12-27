"""Copying photos over the cable (with a made-up iPhone) and the Settings window."""
import asyncio
import contextlib
import datetime
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QLabel, QPushButton  # noqa: E402

app = QApplication.instance() or QApplication([])

from pymobiledevice3.exceptions import AfcFileNotFoundError  # noqa: E402

from iphone_mirror import lang, photos, setup_window, ui, update  # noqa: E402
from iphone_mirror.config import Settings, save_folder  # noqa: E402
from iphone_mirror.control import setup, usb  # noqa: E402

DAY = datetime.datetime(2026, 5, 6, 7, 8, 9)
OLD, RECENT = DAY, datetime.datetime.now() - datetime.timedelta(days=2)


class FakeAfc:
    def __init__(self, files):
        self.files = files  # path -> (data, time)
        self.broken, self.open, self.lost, self.gone = None, set(), None, set()

    async def listdir(self, folder):
        depth = folder.count("/") + 1
        return sorted({p.split("/")[depth] for p in self.files if p.startswith(folder + "/")})

    async def isdir(self, path):
        return any(p.startswith(path + "/") for p in self.files)

    async def stat(self, path):
        data, when = self.files[path]
        if path == self.lost:
            raise ConnectionResetError
        if path in self.gone:
            raise AfcFileNotFoundError("gone", None)
        return {"st_size": len(data), "st_mtime": when, "st_ifmt": "S_IFREG"}

    async def fopen(self, path):
        if path in self.gone:
            raise AfcFileNotFoundError("gone", None)
        self.open.add(path)
        self.at = {path: 0}
        return path

    async def fread(self, path, size):
        if path == self.broken:
            raise ConnectionResetError
        at = self.at[path]
        self.at[path] += size
        return self.files[path][0][at:at + size]

    async def fclose(self, path):
        self.open.discard(path)


def wait_until(check, seconds=5):
    end = time.monotonic() + seconds
    while not check() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    return bool(check())


class CopyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "to"
        self.afc = FakeAfc({
            "/DCIM/100APPLE/IMG_0001.HEIC": (b"one", OLD),
            "/DCIM/101APPLE/IMG_0001.HEIC": (b"other", OLD),
            "/DCIM/101APPLE/IMG_0002.MOV": (b"film" * 9, RECENT),
            "/DCIM/101APPLE/IMG_0002.AAE": (b"edit", RECENT),
            "/DCIM/.MISC/x.bin": (b"no", OLD),
        })
        patch = mock.patch.object(photos, "CHUNK", 8)
        patch.start()
        self.addCleanup(patch.stop)

    def list(self):
        return asyncio.run(photos.read_list(self.afc))

    def copy(self, *a):
        return asyncio.run(photos.copy(self.afc, self.list(), self.folder, *a))

    def files(self):
        return {p.relative_to(self.folder).as_posix(): p.read_bytes() for p in self.folder.rglob("*") if p.is_file()}

    def test_copies_each_once(self):
        self.assertEqual([p.name for p in self.list()], ["IMG_0002.MOV", "IMG_0001.HEIC", "IMG_0001.HEIC"])
        done = []
        self.assertEqual(len(self.copy(done.append)), 3)
        self.assertEqual((done[-1], done), (44, sorted(done)))
        files = self.files()
        self.assertEqual(sorted(files.values()), [b"film" * 9, b"one", b"other"])  # the same name twice: both kept
        self.assertIn("2026-05/IMG_0001 (2).HEIC", files)
        self.assertEqual((self.folder / "2026-05/IMG_0001.HEIC").stat().st_mtime, DAY.timestamp())
        self.assertEqual(self.copy(), [])
        self.assertEqual(self.files(), files)

    def test_same_name_and_size_a_second_apart_are_two_photos(self):
        second = datetime.timedelta(seconds=1)
        self.afc.files = {"/DCIM/100APPLE/IMG_1.JPG": (b"red", DAY), "/DCIM/101APPLE/IMG_1.JPG": (b"blu", DAY + second)}
        self.assertEqual(len(self.copy()), 2)
        self.assertEqual(sorted(self.files().values()), [b"blu", b"red"])
        self.assertEqual(self.copy(), [])
        with mock.patch.object(photos, "_on_fat", return_value=True):  # the time there may be 2 s off
            self.assertTrue(photos.target(self.folder, self.list()[0]._replace(taken=(DAY + 2 * second).astimezone()))[1])

    def test_nothing_half_copied_is_left(self):
        seen = []
        with self.assertRaises(photos.Stopped):
            self.copy(seen.append, lambda: len(seen) > 2)
        self.assertEqual(self.files(), {})
        self.afc.broken = "/DCIM/100APPLE/IMG_0001.HEIC"
        with self.assertRaises(ConnectionResetError):
            self.copy()
        self.assertEqual((len(self.files()), self.afc.open), (2, set()))  # those before it stay
        self.afc.broken = None
        self.assertEqual(len(self.copy()), 1)

    def test_edited_ones_are_copied_too(self):
        folder = photos.EDITED + "/101APPLE/IMG_0002/Adjustments/"
        self.afc.files |= {folder + "FullSizeRender.mov": (b"cut", datetime.datetime.now()), folder + "x.plist": (b"", OLD)}
        self.assertEqual(len(self.copy()), 4)
        self.assertEqual(self.files()[f"{RECENT:%Y-%m}/IMG_E0002.MOV"], b"cut")
        self.assertEqual(self.copy(), [])

    def test_a_missing_one_does_not_hold_up_the_others_but_is_told(self):
        listed = self.list()
        self.afc.gone = {"/DCIM/101APPLE/IMG_0002.MOV"}  # the first one
        with self.assertRaises(photos.Trouble) as told:
            asyncio.run(photos.copy(self.afc, listed, self.folder))
        self.assertTrue(str(told.exception).startswith("1 could not"))
        self.assertEqual(len(self.files()), 2)
        self.assertEqual(len(self.list()), 2)
        self.afc.lost = "/DCIM/100APPLE/IMG_0001.HEIC"
        with self.assertRaises(ConnectionResetError):  # never "everything is on this PC"
            self.list()

    def test_the_disk_of_the_pc_is_to_blame(self):
        with mock.patch.object(Path, "open", side_effect=OSError(28, "No space left")), \
                self.assertRaises(photos.Trouble) as told:
            self.copy()
        self.assertIn("No space left", str(told.exception))
        self.assertEqual(self.afc.open, set())

    def test_a_large_library_does_not_freeze_the_window(self):
        with mock.patch.object(photos.PhotosDialog, "read"):
            w = photos.PhotosDialog(None, self.folder)
        self.addCleanup(w.close)
        w.fill([photos.Photo(f"/DCIM/1/{i}.JPG", 1, DAY.astimezone(), f"{i}.JPG") for i in range(8000)], "")
        start = time.monotonic()
        w.choose()
        self.assertLess(time.monotonic() - start, 1)  # one by one: 6 s
        self.assertEqual(len(w.chosen()), 8000)

    def test_a_full_disk_is_told_before_anything_is_copied(self):
        with mock.patch.object(photos.shutil, "disk_usage", return_value=mock.Mock(free=photos.KEEP_FREE + 43)), \
                self.assertRaises(photos.Trouble):
            self.copy()
        self.assertEqual(self.files(), {})

    def test_the_window(self):
        @contextlib.asynccontextmanager
        async def opened(udid):
            yield self.afc

        saved = mock.Mock()
        with mock.patch.object(photos, "_open", opened):
            w = photos.PhotosDialog(None, self.folder, "A", saved)
            self.addCleanup(w.close)
            self.assertTrue(wait_until(lambda: w.photos))
            self.assertEqual(len(w.chosen()), 3)
            w.period.setCurrentIndex(1)  # the last 7 days
            w.choose()
            self.assertEqual([p.name for p in w.chosen()], ["IMG_0002.MOV"])
            w.start()
            self.assertTrue(wait_until(lambda: saved.called))
            saved.assert_called_once_with(self.folder, 1)
            w.period.setCurrentIndex(0)
            w.choose()
            self.assertEqual(len(w.chosen()), 2)
            self.afc.broken = "/DCIM/101APPLE/IMG_0001.HEIC"
            w.start()  # nobody is on USB any more
            self.assertTrue(wait_until(lambda: usb.MSG_NO_DEVICE in w.note.text()))
            self.assertTrue(w.again.isEnabled())


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(lang.use, "en")
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        settings = Settings(Path(self.dir.name) / "s.json")
        settings["language"] = "en"
        self.win = ui.PhoneWindow(settings, None)
        self.win.rx = mock.Mock(muted=False, advertised=True, recorder=None)
        self.win.rx.set_muted.side_effect = lambda on: setattr(self.win.rx, "muted", on)
        self.addCleanup(self.win.close)

    def open(self):
        self.win.open_settings()
        return self.win._settings_win

    def test_shows_and_changes_what_the_menu_does(self):
        w = self.open()
        boxes = {b.text(): b for b in w.findChildren(QCheckBox)}
        self.assertTrue(boxes["Sound"].isChecked())
        boxes["Sound"].click()
        self.assertTrue(self.win.rx.muted)
        self.assertFalse(boxes["Sound"].isChecked())
        self.win._toggle_mute()
        w.refresh()  # as when the window is clicked again
        self.assertTrue(boxes["Sound"].isChecked())
        boxes["Keep PC Awake While Mirroring"].click()
        self.assertFalse(self.win.settings["keep_awake"])
        fps = next(b for b in w.findChildren(QComboBox) if b.findText("30 fps") >= 0)
        fps.setCurrentIndex(fps.findText("30 fps"))
        fps.activated.emit(fps.currentIndex())
        self.assertEqual(self.win.settings["fps"], 30)
        w.name.setText("  Desk ")
        w.rename()
        self.win.rx.rename.assert_called_once_with("Desk")
        w.name.setText(" ")
        w.rename()  # a PC without a name could not be found
        w.name.setText(self.win.settings["name"])
        w.rename()  # only looked at: the PC stays announced
        self.assertEqual((self.win.rx.rename.call_count, w.name.text()), (1, self.win.settings["name"]))

    def test_speaker(self):
        self.win.settings["speaker"] = "Gone"
        with mock.patch("iphone_mirror.audio.speakers", return_value=["Desk", "Headphones"]):
            w = self.open()
        box = next(b for b in w.findChildren(QComboBox) if b.findText("Headphones") >= 0)
        self.assertEqual(box.currentText(), "Gone (not connected)")
        box.activated.emit(box.findText("Headphones"))
        self.win.rx.set_speaker.assert_called_once_with("Headphones")
        box.activated.emit(box.findText("Same as Windows"))
        self.win.rx.set_speaker.assert_called_with("")

    def test_one_folder_for_everything(self):
        w = self.open()
        self.assertEqual(save_folder(self.win.settings, "Videos"), Path.home() / "Videos" / "PocketPane")
        w.set_folder(self.dir.name)
        for kind in ("Pictures", "Videos", "Downloads"):
            self.assertEqual(save_folder(self.win.settings, kind), Path(self.dir.name))
        self.assertEqual((self.win.files.folder, w.folder.text()), (Path(self.dir.name), self.dir.name))
        w.set_folder("")
        self.assertEqual(self.win.files.folder, Path.home() / "Downloads" / "PocketPane")

    def test_every_window_is_in_vietnamese(self):
        same = {update.__version__, "OK", "PocketPane", "Loa", "Language / Ngôn ngữ", "iPhone", "", "✖", "•", "–", "✔", "!"}
        w = self.open()
        w.set_language("vi")
        steps = [setup.Step(k, setup.FAIL, detail, list(setup_window.BUTTONS)) for k, detail in zip(setup.TITLES, (
            usb.MSG_NO_PMD3, "Apple's USB service is not running.", "x  (several iPhones connected: the first one is used)",
            setup.DEV_MODE_OFF, setup.NO_WDA, "Valid until 2026-12-30 10:00 (1.5 days left).",
            "Not needed: this iPhone is controlled directly."))]
        checklist = setup_window.SetupWindow()
        checklist._on_checked(setup.Report(steps))
        with mock.patch.object(photos.PhotosDialog, "read"):
            copying = photos.PhotosDialog(None, Path("x"))
        copying.fill([], "")
        with mock.patch.object(self.win, "_live", return_value=False):
            self.win.remote.open("pc")
        for window in (self.win._settings_win, checklist, copying, self.win.remote.box):
            texts = {window.windowTitle()} | {x.text() for kind in (QLabel, QPushButton, QCheckBox) for x in window.findChildren(kind)}
            for text in texts - same:
                with self.subTest(text=text):
                    self.assertRegex(text, "[à-ỹđÀ-ỸĐ]|^Cho |^PC |^Sao ")
            window.close()
        for name in dir(usb):
            if name.startswith("MSG_"):
                for line in getattr(usb, name).split("\n"):
                    self.assertNotEqual(lang.t(line), line)


if __name__ == "__main__":
    unittest.main()
