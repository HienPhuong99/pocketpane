"""The user is asked before the AI sends, buys or deletes. No iPhone needed. Run:  python -m pytest tests"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iphone_mirror import lang  # noqa: E402
from iphone_mirror.control.backend import DeviceManager, WdaBackendSession  # noqa: E402
from iphone_mirror.control.native import ElementList  # noqa: E402
from iphone_mirror.mcp_server import consent, routines  # noqa: E402
from iphone_mirror.mcp_server.tools import IphoneMcpToolkit  # noqa: E402

REAL_ASK = consent.ask


def element(label, x=10, y=10, w=100, h=40, kind="Button", **more):
    return {"type": kind, "label": label, "frame": {"x": x, "y": y, "width": w, "height": h},
            "point": [x + w / 2, y + h / 2], **more}


class ConsentTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(lang.use, lang.current)
        lang.use("en")
        self.session = WdaBackendSession("U")
        self.session.connect = lambda *a: {}
        self.wda = self.session._wda = mock.Mock(lost=False)
        self.wda.window_size.return_value = (400, 800)
        self.screen = []
        self.session.list_elements = lambda **k: ElementList(self.screen)
        self.questions, self.answer = [], False
        for patcher in (mock.patch.object(DeviceManager, "get_session", lambda _: self.session),
                        mock.patch.object(consent, "ask", lambda q: self.questions.append(q) or self.answer)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.tools = IphoneMcpToolkit(consent.AskingManager())

    def call(self, tool, **args):
        return not self.tools.call_tool("iphone_" + tool, args)["isError"]

    def test_the_words(self):
        for word in ("Send", "GỬI", "Đăng", "Xóa", "Xoá tin nhắn", "Thanh toán 120.000 đ", "Đặt hàng", "Pay with Passcode",
                     "Gọi", "Cho phép", "Log Out", "Đăng xuất", "Mua ngay"):
            self.assertTrue(consent.WORDS.search(consent.name_of({"label": word})), word)
        for word in ("Đăng nhập", "Cuộc gọi", "Posts", "Sender", "Mưa", "Settings", "Cài đặt", "Tìm kiếm", "Orders", "Back"):
            self.assertFalse(consent.WORDS.search(consent.name_of({"label": word})), word)
        self.assertTrue(consent.WORDS.search(consent.name_of({"label": "", "id": "sendButton"})))

    def test_every_way_to_tap_asks(self):
        self.screen = [element("Gửi")]
        ways = (("tap", {"x": 60, "y": 30}), ("tap_element", {"text": "Gửi"}), ("long_press", {"x": 60, "y": 30}),
                ("batch", {"steps": [{"action": "tap_element", "text": "Gửi"}]}),
                ("batch", {"steps": [{"action": "tap", "x": 60, "y": 30}]}))
        for n, (name, args) in enumerate(ways, 1):
            self.assertFalse(self.call(name, **args), name)
            self.assertEqual(len(self.questions), n)
            self.assertIn('"Gửi"', self.questions[-1])
        self.assertFalse(self.wda.tap.called or self.wda.long_press.called)
        self.answer = True
        for name, args in ways:
            self.assertTrue(self.call(name, **args), name)
        self.assertEqual((self.wda.tap.call_count, self.wda.long_press.call_count), (4, 1))

    def test_harmless_taps_do_not_ask(self):
        self.screen = [element("Buy online - shop", h=700, w=400, kind="WebView"), element("Wi-Fi"),
                       element("Delete", y=300, kind="Key")]
        self.assertTrue(self.call("tap", x=60, y=30) and self.call("tap", x=60, y=320))
        self.assertEqual(self.questions, [])

    def test_a_place_without_a_name_asks(self):
        self.screen = [element("Wi-Fi")]
        self.assertFalse(self.call("tap", x=300, y=600))
        self.assertIn("no name", self.questions[0])

    def test_a_screen_that_changed_meanwhile_is_not_tapped(self):
        self.screen, self.answer = [element("Allow")], True
        with mock.patch.object(consent, "ask", lambda q: self.screen.__setitem__(0, element("Delete")) or True):
            self.assertFalse(self.call("tap", x=60, y=30))
        self.wda.tap.assert_not_called()

    def test_enter_asks_only_where_it_may_send(self):
        self.assertTrue(self.call("type_text", text="weather\n"))
        self.screen = [element("Send")]
        self.wda.type_text.reset_mock()
        self.assertFalse(self.call("type_text", text="hello\nthere"))
        self.assertEqual([c.args for c in self.wda.type_text.call_args_list], [("hello",)])
        self.assertEqual(len(self.questions), 1)
        self.assertTrue(self.call("type_text", text="no enter"))

    def test_links(self):
        self.assertFalse(self.call("open_url", url="https://a.test/x"))
        self.answer = True
        for url in ("https://a.test/x", "https://a.test/y", "https://b.test", "tel:123", "tel:123"):
            self.assertTrue(self.call("open_url", url=url))
        self.assertEqual([q.split("\n")[1] for q in self.questions],
                         ["https://a.test/x", "https://a.test/x", "https://b.test", "tel:123", "tel:123"])

    def test_a_routine_is_only_saved_with_consent_and_still_asks_when_it_runs(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patcher = mock.patch.object(routines.config, "APP_DIR", Path(folder.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        steps = [{"action": "press_button", "button": "home"}, {"action": "tap_element", "text": "Gửi"}]
        self.screen = [element("Gửi")]
        self.assertFalse(self.call("routine", name="báo cáo", steps=steps))
        self.assertIn("báo cáo\nhome > Gửi", self.questions[-1])
        self.assertEqual(routines.load(), {})
        self.answer = True
        self.assertTrue(self.call("routine", name="báo cáo", steps=steps))
        self.assertFalse(self.wda.tap.called)  # saving does nothing on the iPhone
        self.assertIn('["báo cáo"]', next(x for x in self.tools.list_tools() if x["name"] == "iphone_routine")["description"])
        self.answer = False
        self.assertFalse(self.call("routine", name="báo cáo"))
        self.assertIn('"Gửi"', self.questions[-1])
        self.answer = True
        self.assertTrue(self.call("routine", name="báo cáo"))
        self.assertEqual(self.wda.tap.call_count, 1)
        self.screen = [element("Wi-Fi")]
        with mock.patch.object(self.session, "wait_for", side_effect=RuntimeError("Timed out")):
            self.assertFalse(self.call("routine", name="báo cáo"))  # another screen: nothing is tapped
        self.assertEqual(self.wda.tap.call_count, 1)
        for bad in ([{"action": "tap", "x": 1, "y": 1}], [{"action": "tap_element", "text": "A"}, {"action": "type_text", "text": "x"}],
                    [{"action": "wait_for", "text": "A"}], [{"action": "fly"}], [], "home"):
            self.assertFalse(self.call("routine", name="b", steps=bad), bad)
        self.assertTrue(self.call("routine", name="b", steps=[{"action": "wait_for", "text": "A"}, {"action": "tap", "x": 1, "y": 1}]))
        self.assertTrue(self.call("routine", name="báo cáo", forget=True) and not self.call("routine", name="báo cáo"))
        self.assertEqual(list(routines.load()), ["b"])

    def test_a_batch_waits_for_a_screen_that_is_still_opening(self):
        def later(**k):
            self.screen = [element("Wi-Fi")]
        with mock.patch.object(self.session, "wait_for", side_effect=later) as wait:
            self.assertTrue(self.call("batch", steps=[{"action": "tap_element", "text": "Wi-Fi"}] * 2))
        wait.assert_called_once()

    @unittest.skipUnless(sys.platform == "win32", "a window of Windows")
    def test_typing_is_no_consent(self):
        """In a Yes/No window the letter Y alone means Yes: the user may be typing when it opens."""
        with mock.patch.object(consent.ctypes, "windll") as dll:
            box = dll.user32.MessageBoxTimeoutW
            for answer, allowed in ((1, True), (2, False), (32000, False), (0, False)):  # OK, Cancel, no answer, no window
                box.return_value = answer
                self.assertIs(REAL_ASK("?"), allowed)
        flags = box.call_args.args[3]
        self.assertEqual((flags & 0xF, flags & 0xF00), (1, 0x100))  # OK/Cancel, and Cancel is the default

    def test_the_assistant_turns_it_on(self):
        from iphone_mirror import ai

        a = ai.Assistant(Path(self.enterContext(__import__("tempfile").TemporaryDirectory())))
        a._model = "haiku"
        with mock.patch.object(ai, "find_claude", return_value="claude.exe"):
            a._command()
        self.assertIn('"POCKETPANE_ASK": "en"', (a.folder / "mcp.json").read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()
