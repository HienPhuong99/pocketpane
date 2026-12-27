"""Open App or Link, Text on the Screen, saved AI requests, the Vietnamese texts (offscreen Qt, no iPhone)."""
import re
import unittest
from pathlib import Path
from unittest import mock

from test_ui import ControlShortcutsTest, QApplication, QMenu, QTest, Qt, ui

from iphone_mirror import lang, launcher
from iphone_mirror.control import Controller

RAW = [{"name": n, "bundleIdentifier": b, "isFirstParty": b.startswith("com.apple.")} for n, b in (
    ("Settings", "com.apple.Preferences"), ("HangHUD", "com.apple.HangHUD"), ("Zalo", "vn.com.vng.zingalo"),
    ("Clock", "com.apple.mobiletimer"), ("Đi Chợ", "vn.dicho"), ("My Clock", "x.clock"))]


class LauncherTest(unittest.TestCase):
    def window(self):
        win = ControlShortcutsTest.window(self)
        win.ctrl.live = True
        QApplication.clipboard().setText("")
        return win

    def names(self, dialog):
        return [dialog.list.item(i).text() for i in range(dialog.list.count())]

    def test_open_an_app(self):
        win = self.window()
        QTest.keyClick(win, Qt.Key_O, Qt.ControlModifier)
        dialog = win.findChild(launcher.OpenDialog)
        ask, what, got = win.ctrl.calls.pop()
        self.assertEqual((ask, what), ("ask", "apps"))
        got(RAW)
        self.assertEqual(self.names(dialog),
                         ["Clock  ·  Đồng hồ", "Đi Chợ", "My Clock", "Settings  ·  Cài đặt", "Zalo"])
        for typed, found in (("cai dat", ["Settings  ·  Cài đặt"]), ("di c", ["Đi Chợ"]), ("xyz", []),
                             ("clock", ["Clock  ·  Đồng hồ", "My Clock"])):
            dialog.line.setText(typed)
            self.assertEqual(self.names(dialog), found)
        QTest.keyClick(dialog.line, Qt.Key_Down)
        QTest.keyClick(dialog.line, Qt.Key_Return)
        self.assertEqual(win.ctrl.calls, [("launch", "x.clock")])
        self.assertEqual(win.settings["recent_apps"], ["x.clock"])
        self.assertEqual(launcher.matching(launcher.shown_apps(RAW), "", ["x.clock"])[0][2], "x.clock")

    def test_open_a_link(self):
        for text, address in (("zalo.me/pc", "https://zalo.me/pc"), ("http://192.168.1.1/a", "http://192.168.1.1/a"),
                              ("Zalo", None), ("javascript:alert(1)", None), ("file:///c:/x", None), ("a b.com", None)):
            self.assertEqual(launcher.link(text), address, text)
        win = self.window()
        QApplication.clipboard().setText("https://example.com/x")
        win.open_app()
        QTest.keyClick(win.findChild(launcher.OpenDialog).line, Qt.Key_Return)
        self.assertEqual(win.ctrl.calls[-1], ("open_url", "https://example.com/x"))

    def test_text_of_the_screen(self):
        win = self.window()
        QTest.keyClick(win, Qt.Key_T, Qt.ControlModifier)
        dialog = win.findChild(launcher.TextDialog)
        self.assertEqual(win.ctrl.calls[-1][:2], ("ask", "elements"))
        dialog.fill([{"label": "Tên", "value": "Hiền"}, {"label": "Tên"}, {"label": ""}])
        dialog.copy.click()
        self.assertEqual(QApplication.clipboard().text(), "Tên\nHiền")
        for nothing in ([], None):
            dialog.fill(nothing)
            self.assertFalse(dialog.copy.isEnabled())

    def test_an_iphone_that_fails_is_told_too(self):
        got, wda = mock.Mock(), mock.Mock()
        wda.apps.side_effect = OSError
        with self.assertRaises(OSError):
            Controller()._execute(wda, "ask", "apps", got)
        got.assert_called_once_with(None)

    def test_not_without_control_of_ios_27(self):
        win = self.window()
        win.ctrl.live = False
        win.open_app()
        win.screen_text()
        self.assertEqual((win.ctrl.calls, win._hint_text), ([], "This needs iOS 27 or later"))

    def test_earlier_and_saved_requests(self):
        win = self.window()
        win._asked, win._asked_at = ["one", "two"], 2
        win._chat.setText("draft")
        seen = []
        for key in (Qt.Key_Up, Qt.Key_Up, Qt.Key_Up, Qt.Key_Down, Qt.Key_Down):
            QTest.keyClick(win._chat, key)
            seen.append(win._chat.text())
        self.assertEqual(seen, ["two", "one", "one", "two", "draft"])
        menu = win._saved_menu(QMenu(win))
        menu.actions()[-1].trigger()
        self.assertEqual(win.settings["ai_saved"], ["two"])
        with mock.patch.object(win, "_ask_ai"):
            win._saved_menu(QMenu(win)).actions()[0].trigger()
        self.assertEqual(win._chat.text(), "two")
        win._chat.clear()
        with mock.patch.object(win, "_ask_ai") as asked, mock.patch.object(win, "control_state", ui.OFF):
            win._ask_saved("two")  # control is off: nothing may operate the iPhone
        self.assertEqual((asked.called, win._chat.text()), (False, ""))
        win._saved_menu(QMenu(win)).actions()[-1].menu().actions()[0].trigger()
        self.assertEqual(win.settings["ai_saved"], [])


class VietnameseTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(lang.use, "en")
        lang.use("vi")

    def test_texts(self):
        for text, vi in (("Quit", "Thoát"), ("Open App or Link...\tCtrl+O", "Mở ứng dụng hoặc link...\tCtrl+O"),
                         ('On your iPhone open Control Center > Screen Mirroring and choose "Home"',
                          'Trên iPhone, mở Trung tâm điều khiển > Phản chiếu màn hình rồi chọn "Home"'), ("Home\tCtrl+H", "Màn hình chính\tCtrl+H"), ("720p", "720p"), ("", ""),
                         ("An {x} is allowed - connect it again", "Đã cho phép An {x} - hãy kết nối lại"),
                         ("Device ID: a\n\nCancel", "Mã thiết bị: a\n\nHủy")):
            self.assertEqual(lang.t(text), vi)
        menu = QMenu()
        menu.addAction("Open Zalo").setData(True)  # a saved request
        ui.translate(menu)
        self.assertEqual(menu.actions()[0].text(), "Open Zalo")
        lang.use("en")
        self.assertEqual(lang.t("Quit"), "Quit")

    def test_every_text_is_still_in_the_code(self):
        """A text that was changed in the code only would silently be English again."""
        folder = Path(ui.__file__).parent
        code = "".join((folder / f).read_text(encoding="utf-8") for f in (
            "ui.py", "ai.py", "launcher.py", "control/__init__.py", "control/usb.py", "control/native.py",
            "control/setup.py", "mcp_server/consent.py", "setup_window.py", "settings_window.py", "photos.py", "remote/window.py", "update.py", "__main__.py"))
        code = re.sub(r'"\s*\n?\s*f?"', "", code)  # texts written in several pieces
        code = re.sub(r"\{[^{}\n\"]*\}", "{}", code).replace("\\n", "\n").replace('\\"', '"')
        missing = [k for k in lang.VI if not all(part in code for part in k.removesuffix("...").removesuffix(":").split("{}"))]
        self.assertEqual(missing, [])
        for k, v in lang.VI.items():
            self.assertEqual(k.count("{}"), v.count("{}"), k)


if __name__ == "__main__":
    unittest.main()
