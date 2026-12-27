"""Finding a new version, downloading it, and exchanging the files of the app (no network)."""
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

from test_ui import QApplication, QMenu, make_window, ui

from iphone_mirror import update

PAGE = "https://github.com/x/y/releases/tag/v9.1.0"


def answer(tag="v9.1.0", link="https://github.com/x/y/PocketPane.zip", digest="sha256:ab"):
    return {"tag_name": tag, "html_url": PAGE, "body": "- Faster\n",
            "assets": [{"name": "other"}, {"name": update.ZIP, "browser_download_url": link, "size": 5, "digest": digest}]}


def fill(folder, text):
    (folder / "_internal" / "a").mkdir(parents=True)
    for name in ("_internal/a/lib.dll", *update.PARTS[1:]):
        (folder / name).write_text(text)
    return folder


def texts(folder):
    return {p.relative_to(folder).as_posix(): p.read_text() for p in folder.rglob("*") if p.is_file()}


class UpdateTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def latest(self, found):
        with mock.patch.object(update.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(found).encode())):
            return update.latest()

    def test_looking(self):
        self.assertEqual(self.latest(answer()), ("9.1.0", "- Faster", PAGE, "https://github.com/x/y/PocketPane.zip", 5, "ab"))
        for tag in ("v" + update.__version__, "v0.9.9"):
            self.assertIsNone(self.latest(answer(tag)))
        self.assertGreater(update.number("1.10.0"), update.number("v1.9.9"))
        for bad in (answer("nightly"), answer(link="http://github.com/x"), answer(link="https://evil.example/x"),
                    answer(digest=None), answer(digest="md5:1"), {**answer(), "assets": []}, [], {}):
            with self.assertRaises(ValueError):
                self.latest(bad)
        with mock.patch.object(update.urllib.request, "urlopen", side_effect=urllib.error.HTTPError("", 404, "", {}, None)):
            self.assertIsNone(update.latest())  # nothing released yet

    def release(self, whole=True, sha=None):
        new = fill(self.dir / "made" / "PocketPane", "new")
        if not whole:
            (new / update.EXE).unlink()
        file = self.dir / "made.zip"
        with zipfile.ZipFile(file, "w") as z:
            for p in new.rglob("*"):
                z.write(p, p.relative_to(new.parent))
        data = file.read_bytes()
        return update.Release("9.1.0", "", PAGE, file.as_uri(), len(data), sha or hashlib.sha256(data).hexdigest())

    def test_download(self):
        folder, seen = self.dir / ".update", []
        program = update.download(self.release(), folder, seen.append)
        self.assertEqual((program, seen), (folder / "PocketPane" / update.EXE, [99]))
        self.assertFalse((folder / update.ZIP).exists())

    def test_download_that_is_not_right_leaves_nothing(self):
        folder = self.dir / ".update"
        for kind in ({"sha": "0" * 64}, {"whole": False}, {}):
            with self.subTest(kind), self.assertRaises(update.UpdateError):
                update.download(self.release(**kind), folder, cancelled=lambda: not kind)
            self.assertFalse(folder.exists())
            update.shutil.rmtree(self.dir / "made")

    def test_exchange(self):
        old, new = fill(self.dir / "old", "old"), fill(self.dir / "new", "new")
        (old / "mine.txt").write_text("the user's")
        (old / "_internal.new").mkdir()  # of an update that was cut off
        update.exchange(new, old)
        found = texts(old)
        self.assertEqual({k for k, v in found.items() if v == "new"}, set(texts(new)))
        self.assertEqual(found["mine.txt"], "the user's")
        (old / ".update").mkdir()
        self.assertIsNone(update.finish(old))  # it is still being downloaded
        (old / ".update" / "result.txt").write_text("")
        self.assertEqual(update.finish(old), "")
        self.assertEqual(texts(old), {**texts(new), "mine.txt": "the user's"})

    def test_a_file_in_use_puts_everything_back(self):
        old, new = fill(self.dir / "old", "old"), fill(self.dir / "new", "new")
        before = texts(old)
        with open(old / update.EXE), self.assertRaises(PermissionError):  # the last one: two are exchanged by then
            update.exchange(new, old, patience=0)
        self.assertEqual(texts(old), before)

    def test_it_waits_for_the_old_one(self):
        with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1)"]) as p:
            update._wait_for_end(p.pid)
            self.assertIsNotNone(p.poll())

    def test_told_once_then_in_the_menu(self):
        win = make_window()
        win.rx.advertised = True
        told = []
        win._tray, win._tell = True, lambda title, text, click: told.append((title, click))
        r = update.Release("9.1.0", "- Faster", PAGE, "", 5, "")
        for _ in range(2):
            win.updates._looked(r, None, False)
        self.assertEqual([title for title, _ in told], ["PocketPane 9.1.0 is out"])

        class Menu(QMenu):
            def exec(self, *_):
                told.append(self.actions()[0].text())

        with mock.patch.object(ui, "QMenu", Menu):
            win.contextMenuEvent(mock.Mock())
        self.assertEqual(told[-1], "Update to 9.1.0...")
        told[0][1]()
        self.assertIn("- Faster", win.updates._box.informativeText())
        with mock.patch.object(update.QDesktopServices, "openUrl") as opened:
            win.updates._box.defaultButton().click()  # from the source code: only the page
        self.assertEqual(opened.call_args[0][0].toString(), PAGE)
        win.updates._looked(None, OSError("no network"), True)
        self.assertEqual(win.updates._box.informativeText(), "no network")
        self.assertIs(win.updates.release, r)
        win.updates.toggle()
        with mock.patch.object(update, "latest") as latest:
            win.updates.look()
            time.sleep(0.05)
        latest.assert_not_called()

    def test_install(self):
        win, folder = make_window(), fill(self.dir / "old", "old")
        win.updates.release = self.release()
        with mock.patch.object(update, "built", return_value=True), mock.patch.object(update, "home", return_value=folder), \
                mock.patch.object(update, "_start") as start, mock.patch.object(QApplication, "quit") as end:
            win.updates.install()
            until = time.monotonic() + 10
            while not end.called and time.monotonic() < until:
                QApplication.processEvents()
                time.sleep(0.01)
        self.assertEqual(start.call_args[0], (folder / ".update" / "PocketPane" / update.EXE, folder, "--replace",
                                              str(folder), str(os.getpid())))


if __name__ == "__main__":
    unittest.main()
