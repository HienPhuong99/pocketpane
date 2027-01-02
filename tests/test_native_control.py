"""Tests for iOS 27+ native CoreDevice helpers, NativeSession, and DeviceManager routing."""
import asyncio
import io
import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iphone_mirror.control import backend, native, usb  # noqa: E402
from iphone_mirror.mcp_server import tools  # noqa: E402


def _make_png(w: int, h: int, color=(10, 20, 30)) -> bytes:
    img = Image.new("RGB", (w, h), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class NativeHelpersTest(unittest.TestCase):
    def test_accents_of_file_names_are_joined(self):
        element = native.axtree.Element((1, 1, False), None, "A\u0309nh thu\u031b\u0309.jpg", "", "", "Cell", 0, True, False, None, [])
        entry = native.element_entry(element, 440, 956)
        self.assertTrue(native.element_contains(entry, "Ảnh thử"))

    def test_open_url_hands_the_address_to_safari_itself(self):
        service = mock.AsyncMock()
        service.__aenter__.return_value = service
        with mock.patch("pymobiledevice3.remote.core_device.app_service.AppServiceService", return_value=service):
            asyncio.run(native.NativeSession(udid="A")._async_launch_url("http://10.0.0.2/x"))
        feature, request = service.invoke.await_args.args
        self.assertEqual(feature, "com.apple.coredevice.feature.launchapplication")
        self.assertEqual(request["options"]["payloadURL"], {"relative": "http://10.0.0.2/x"})
        self.assertFalse(request["options"]["terminateExisting"])  # keeps the user's tabs as they are

    def test_list_apps_asks_for_all_and_leaves_out_apples_own(self):
        found = [{"bundleIdentifier": "com.apple.mobilesafari", "name": "Safari", "isFirstParty": True},
                 {"bundleIdentifier": "org.example.game", "name": "Game", "isFirstParty": False}]
        service = mock.AsyncMock()
        service.__aenter__.return_value = service
        # as iOS 27.3 does it: nothing at all without the "default" apps
        service.list_apps.side_effect = lambda **k: found if k["include_default_apps"] else []
        with mock.patch("pymobiledevice3.remote.core_device.app_service.AppServiceService", return_value=service):
            for system, names in ((False, ["Game"]), (True, ["Game", "Safari"])):
                apps = asyncio.run(native.NativeSession(udid="A")._async_list_apps(system))
                self.assertEqual([a["name"] for a in apps], names)

    def test_a_hung_accessibility_service_is_started_again(self):
        """Ended only when it answers nobody: another program of the PC may be reading through it."""
        tree, service = mock.AsyncMock(closed=False), mock.AsyncMock()
        tree.frontmost_app.return_value, tree.walk.return_value = (1, 1, True), ([mock.Mock(ref=(1, 1, True))] * 2, None)
        path = "file:///System/Library/PrivateFrameworks/AccessibilityAudit.framework/Support/axauditd"
        service.list_processes.return_value = [{"processIdentifier": 7, "executableURL": {"relative": path}},
                                               {"processIdentifier": 8, "executableURL": {"relative": "file:///usr/libexec/SpringBoard"}}]
        service.__aenter__.return_value = service
        for error, locked, ended in ((native.axtree.NoAnswer("x"), False, [mock.call(7, 9)]),
                                     (native.axtree.NoAnswer("x"), True, []),  # only slow
                                     (native.axtree.AXTreeError("closed"), False, [])):
            service.send_signal_to_process.reset_mock()
            with mock.patch("pymobiledevice3.remote.core_device.app_service.AppServiceService", return_value=service), \
                    mock.patch.object(native.axtree.AXTree, "open", mock.AsyncMock(side_effect=[error, tree])), \
                    mock.patch.object(native.NativeSession, "_async_is_locked", mock.AsyncMock(return_value=locked)), \
                    mock.patch.object(native.axtree, "place"):
                elements, _ = asyncio.run(native.NativeSession(udid="A")._async_read_screen(1.0))
            self.assertEqual((len(elements) >= 2, service.send_signal_to_process.mock_calls), (True, ended))

    def test_a_touch_outside_the_screen_is_refused(self):
        sizes = {False: (430, 932), True: (932, 430)}  # turned since the size was last read
        self.assertEqual(native.require_on_screen(430, 0, lambda refresh: sizes[False]), (430, 932))
        self.assertEqual(native.require_on_screen(800, 200, sizes.get), (932, 430))
        for x, y in ((5000, 10), (-1, 10), (10, 933)):
            with self.assertRaisesRegex(ValueError, "outside the screen"):
                native.require_on_screen(x, y, sizes.get)
        from iphone_mirror.control.backend import WdaBackendSession

        for sess in (native.NativeSession(udid="A"), WdaBackendSession()):
            sess.connect, sess._ensure_point_size, sess._runner, sess._wda = mock.Mock(), lambda refresh=False: (430, 932), mock.Mock(), mock.Mock()
            sess._wda.window_size.return_value = (430, 932)
            for touch in (lambda: sess.tap(5000, 10), lambda: sess.long_press(10, -5), lambda: sess.swipe(10, 2000, 10, 10)):
                with self.assertRaises(ValueError):
                    touch()
            sess._runner.call.assert_not_called()
            self.assertEqual([c[0] for c in sess._wda.method_calls if c[0] != "window_size"], [])

    def test_infer_screen_points_known_and_fallback(self):
        self.assertEqual(native.infer_screen_points(1290, 2796, "iPhone16,2"), (430, 932, 3.0))
        self.assertEqual(native.infer_screen_points(2796, 1290, "iPhone16,2"), (932, 430, 3.0))
        self.assertEqual(native.infer_screen_points(1179, 2556, "iPhone15,3"), (393, 852, 3.0))
        self.assertEqual(native.infer_screen_points(1640, 2360, "iPad13,18"), (820, 1180, 2.0))

    def test_pt_to_hid_clamps_and_scales(self):
        self.assertEqual(native.pt_to_hid(0, 0, 430, 932), (0, 0))
        self.assertEqual(native.pt_to_hid(430, 932, 430, 932), (65535, 65535))
        self.assertEqual(native.pt_to_hid(-10, 1200, 430, 932), (0, 65535))
        nx, ny = native.pt_to_hid(215, 466, 430, 932)
        self.assertEqual((nx, ny), (32768, 32768))

    def test_process_screenshot_full_and_region(self):
        raw = _make_png(1290, 2796)
        full_png, full_meta = native.process_screenshot_png(raw, "iPhone16,2")
        with Image.open(io.BytesIO(full_png)) as out_img:
            self.assertEqual(out_img.size, (430, 932))
        self.assertEqual(full_meta["point_width"], 430)
        self.assertEqual(full_meta["point_height"], 932)
        self.assertEqual(full_meta["coordinate_scale"], 1.0)
        self.assertIsNone(full_meta["region"])

        # Small 50x50 pt region -> 150x150 px -> zoomed to long side 600
        zoom_png, zoom_meta = native.process_screenshot_png(raw, "iPhone16,2", region=(10, 20, 50, 50))
        with Image.open(io.BytesIO(zoom_png)) as z_img:
            self.assertEqual(z_img.size, (600, 600))
        self.assertEqual(zoom_meta["width"], 600)
        self.assertEqual(zoom_meta["region"]["x"], 10.0)
        self.assertEqual(zoom_meta["coordinate_scale"], 12.0)

    def test_match_element_exact_before_contains_and_filters(self):
        elements = [
            {"type": "Button", "label": "Wi-Fi Settings", "id": "wifi_row", "point": [100, 200]},
            {"type": "Button", "label": "Wi-Fi", "id": "wifi_exact", "point": [100, 120]},
            {"type": "TextField", "label": "Search", "id": "search_box", "point": [200, 80]},
        ]
        self.assertEqual(native.match_element(elements, text="Wi-Fi")["id"], "wifi_exact")
        self.assertEqual(native.match_element(elements, text="Settings", match="contains")["id"], "wifi_row")
        self.assertIsNone(native.match_element(elements, text="Settings", match="exact"))
        self.assertEqual(native.match_element(elements, kind="TextField")["id"], "search_box")
        self.assertEqual(native.match_element(elements, element_id="wifi_row")["label"], "Wi-Fi Settings")

    def test_element_to_tap_asks_which_one(self):
        def el(kind, label, x, y, w, h):
            return {"type": kind, "label": label, "id": "", "frame": {"x": x, "y": y, "width": w, "height": h},
                    "point": [x + w / 2, y + h / 2]}

        def tap(*elements, index=None, text="Delete", **what):
            return native.element_to_tap(list(elements), index, text=text, **what)

        first, second = el("Button", "Delete", 300, 100, 80, 40), el("Button", "Delete", 300, 200, 80, 40)
        with self.assertRaisesRegex(ValueError, "^2 elements match, nothing was tapped.*index 0: Button 'Delete' @340,120; "
                                                "index 1: Button 'Delete' @340,220$"):
            tap(first, second)
        self.assertIs(tap(first, second, index=0), first)
        self.assertIs(tap(first, second, index=1), second)
        self.assertIsNone(tap(first, second, index=2))
        self.assertIsNone(tap(first, text="Send"))
        self.assertIs(tap(el("Button", "Delete all", 0, 300, 80, 40), first), first)  # the exact name wins
        with self.assertRaises(ValueError):
            tap(first, second, text="", kind="Button")

        # one control in several elements is no question
        row, words = el("Cell", "Delete", 0, 100, 440, 50), el("StaticText", "Delete", 20, 110, 80, 30)
        self.assertIs(tap(row, words), words)
        self.assertIs(tap(first, dict(first)), first)
        nowhere = {"type": "Button", "label": "Delete", "id": ""}  # iOS does not say where
        self.assertIs(tap(nowhere, first), first)
        self.assertIs(tap(nowhere), nowhere)
        page = el("Other", "Delete, Keep", 0, 0, 440, 956)
        self.assertIs(tap(page, first, text="del"), first)

        # but a switch in a row is another thing than the row, and so are two texts in one container
        with self.assertRaises(ValueError):
            tap(row, el("Switch", "Delete", 370, 110, 50, 30))
        with self.assertRaises(ValueError):
            tap(page, words, el("StaticText", "Delete", 20, 210, 80, 30), text="del")

    def test_batch_stops_where_several_elements_match(self):
        source = '<X>' + ''.join(f'<XCUIElementTypeButton label="Delete" x="300" y="{y}" width="80" height="40"/>'
                                 for y in (100, 200)) + '</X>'
        sess = backend.WdaBackendSession()
        sess._wda = mock.MagicMock(lost=False)
        sess._wda.window_size.return_value = (390.0, 844.0)
        sess._wda._request.return_value = {"value": source}
        sess.connect, sess.tap = mock.MagicMock(), mock.MagicMock()
        manager = backend.DeviceManager()
        manager.get_session = lambda: sess
        res = manager.batch([{"action": "tap_element", "text": "Delete"}, {"action": "tap", "x": 1, "y": 1}])
        self.assertFalse(res["ok"])
        self.assertIn("2 elements match", str(res))
        sess.tap.assert_not_called()
        self.assertTrue(manager.batch([{"action": "tap_element", "text": "Delete", "index": 1}])["ok"])
        sess.tap.assert_called_once_with(340.0, 220.0)

        toolkit = tools.IphoneMcpToolkit(manager)
        self.assertTrue(toolkit.call_tool("iphone_tap_element", {"text": "Delete"})["isError"])
        self.assertFalse(toolkit.call_tool("iphone_tap_element", {"text": "Delete", "index": 0})["isError"])
        self.assertEqual(sess.tap.call_args_list[1:], [mock.call(340.0, 120.0)])

    def test_dedupe_elements(self):
        a = [{"platform_identifier": "AA", "label": "One", "point": [1, 2]}]
        b = [
            {"platform_identifier": "AA", "label": "One", "point": [1, 2]},
            {"platform_identifier": "BB", "label": "Two", "point": [3, 4]},
        ]
        merged = native.dedupe_elements(a, b)
        self.assertEqual([x["label"] for x in merged], ["One", "Two"])

    def test_button_map_contains_expected_buttons(self):
        for name in ("home", "lock", "volume_up", "volume_down", "mute", "siri"):
            self.assertIn(name, native.BUTTON_MAP)


class NativeSessionMockTest(unittest.TestCase):
    def _make_fake_session(self):
        sess = native.NativeSession(udid="UDID-27", hid_idle_secs=0)
        sess.product_type = "iPhone16,2"
        sess.ios_version = "27.3"
        sess.device_name = "My iPhone"
        sess.point_size = (430, 932)
        sess.scale = 3.0
        sess._rsd = object()
        sess._runner = native._AsyncLoop("test-native")
        sess.connect = mock.MagicMock(return_value={
            "udid": "UDID-27",
            "name": "My iPhone",
            "model": "iPhone16,2",
            "ios_version": "27.3",
        })
        return sess

    def test_tap_swipe_long_press_and_type_text_clipboard_restore(self):
        sess = self._make_fake_session()
        try:
            events = []

            class FakeHid:
                async def multi_tap(self, positions, hold=0.05):
                    events.append(("multi_tap", positions, round(hold, 2)))

                async def send_multitouch(self, contacts):
                    events.append(("touch", *contacts[0]))

                async def create_keyboard_service(self):
                    events.append(("create_kb",))
                    return 42

                async def send_keyboard(self, kb_id, usages=()):
                    events.append(("send_keyboard", kb_id, tuple(usages)))

            fake_hid = FakeHid()

            async def fake_ensure_hid():
                sess._hid = fake_hid
                return fake_hid

            sess._async_ensure_hid = fake_ensure_hid

            pb_log = []

            class FakePasteboard:
                def __init__(self, _rsd):
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *exc):
                    return None

                async def get(self, data_policy=None):
                    return {"items": [pasteboard_service.text_item("OLD_CLIP")]}

                async def set_text(self, value):
                    pb_log.append(value)
                    return {}

            from pymobiledevice3.remote.core_device import pasteboard_service

            with mock.patch.object(pasteboard_service, "PasteboardService", FakePasteboard):
                sess.tap(215, 466, count=2)
                sess.long_press(100, 100, seconds=1.2)
                sess.swipe(50, 500, 50, 200, duration=0.4)
                sess.type_text("Xin chào\n")

            self.assertTrue(any(e[0] == "multi_tap" and e[1] == [(32768, 32768)] for e in events))
            self.assertTrue(any(e[0] == "multi_tap" and e[2] == 1.2 for e in events))
            ys = [e[3] for e in events if e[0] == "touch"]
            self.assertEqual((ys[0], ys[-1]), (native.pt_to_hid(50, 500, 430, 932)[1], native.pt_to_hid(50, 200, 430, 932)[1]))
            self.assertEqual(ys, sorted(ys, reverse=True))
            self.assertGreater(len(ys), 20)  # smooth
            self.assertGreater(ys[-4] - ys[-3], ys[1] - ys[2])  # a flick is fastest when the finger lifts
            self.assertEqual([e[4] for e in events if e[0] == "touch"], [True] * (len(ys) - 1) + [False])
            # Clipboard set to Vietnamese text then restored to OLD_CLIP
            self.assertEqual(pb_log, ["Xin chào", "OLD_CLIP"])
            # Cmd+V followed by release and Enter
            self.assertIn(("send_keyboard", 42, (227, 25)), events)
            sent = [e[2] for e in events if e[0] == "send_keyboard"]
            self.assertEqual(sent[sent.index((227, 25)) - 1], (227,))  # Cmd is down before V
            self.assertIn(("send_keyboard", 42, (40,)), events)
        finally:
            sess.close()


class LockScreenEditorTest(unittest.TestCase):
    """Its elements are PosterBoard's, straight under SpringBoard, and their frames are screen points already."""

    @staticmethod
    def tree(process, size=(440.0, 956.0)):
        axtree = native.axtree
        make = lambda pid, n, parent, label, frame: axtree.Element(  # noqa: E731
            (pid, n, False), parent, label, "", "", "Button", 1, True, False, frame, [])
        root = make(37, 1, None, "", (0.0, 0.0, *size))
        sess = native.NativeSession(udid="A")
        sess._processes = {37: "SpringBoard", 5: process}
        sess._ax = mock.Mock(closed=False)
        sess._ax.frontmost_app = mock.AsyncMock(return_value=root.ref)
        sess._ax.walk = mock.AsyncMock(return_value=([root, make(5, 2, root, "Customize", (117.0, 862.0, 206.0, 52.0))], None))
        sess._runner = native._AsyncLoop("test-editor")
        sess.connect = mock.Mock()
        return sess

    def test_positions(self):
        for process, point in (("PosterBoard", [220.0, 888.0]), ("PhotosPosterProvider", [220.0, 888.0]),
                               ("WidgetConfigurationExtension", [220.0, 888.0]), ("Widget", None)):
            sess = self.tree(process)
            self.addCleanup(sess._runner.stop)
            self.assertEqual(sess.list_elements()[0].get("point"), point, process)

    def test_what_covers_a_button(self):
        entry = {"label": "Claude", "point": [220, 483], "frame": {"x": 8, "y": 449, "width": 424, "height": 69}}
        for frame, covered in (((0.0, 0.0, 440.0, 956.0), None), ((8.0, 418.0, 424.0, 71.0), "Button")):
            sess = self.tree("PosterBoard")
            self.addCleanup(sess._runner.stop)
            sess.point_size = (440, 956)
            sess._ax.at = mock.AsyncMock(return_value=(5, 9, False))
            sess._ax.walk.return_value = ([mock.Mock(label="", kind="Button", frame=frame)], None)
            self.assertEqual(sess._runner.call(sess._async_covering(entry)), covered)

    def test_waiting_ends_when_the_element_stands_still(self):
        sess = native.NativeSession(udid="A")
        at = lambda y: [{"type": "Button", "label": "OK", "point": [1, y]}]  # noqa: E731
        sess.list_elements = mock.Mock(side_effect=[[], at(9), at(5), at(4), at(4)])
        self.assertEqual(sess.wait_for(text="OK")["element"]["point"], [1, 4])
        sess.list_elements = mock.Mock(side_effect=map(at, range(99)))
        self.assertTrue(sess.wait_for(text="OK", timeout=0.5)["ok"])  # it never does: it is there all the same

    def test_the_screen_size_needs_no_picture(self):
        for size, pictures in (((440.0, 956.0), 0), ((956.0, 440.0), 1), ((414.0, 896.0), 1), ((300.0, 956.0), 1)):
            sess = self.tree("PosterBoard", size)
            self.addCleanup(sess._runner.stop)
            sess.screenshot = mock.Mock(return_value=(b"", {"point_width": 1, "point_height": 2, "scale": 3}))
            self.assertEqual(sess._ensure_point_size(), (440, 956) if not pictures else (1, 2))
            self.assertEqual(sess.screenshot.call_count, pictures)
            sess._ensure_point_size(True)  # it may have been turned
            self.assertEqual(sess.screenshot.call_count, pictures + 1)


class TypingTest(unittest.TestCase):
    """Against a text field that treats keys and pastes as iOS 27.3 was seen to."""

    def setUp(self):
        self.field = field = {"text": "", "selected": 0, "clip": "OLD", "held": ()}

        class Hid:
            async def create_keyboard_service(self):
                return 1

            async def send_keyboard(self, _id, held=()):
                new, before = set(held) - set(field["held"]), field["held"]
                field["held"] = tuple(held)
                kept = field["text"][:len(field["text"]) - field["selected"]]
                for key in new - {0xE1, 0xE3}:
                    if key == 0x50:
                        field["selected"] += 0xE1 in before
                        continue
                    if key == 0x19 and 0xE3 in before:
                        gap = kept and not re.search(r"""[\s'"/#@(…-]$""", kept) and field["clip"][0].isalnum()
                        field["text"] = kept + " " * bool(gap) + field["clip"]
                    elif key == 0x06 and 0xE3 in before:
                        field["clip"] = field["copies"]
                        continue
                    elif key == 0x2A:
                        whole = field["selected"] and kept.endswith(" ")
                        field["text"] = kept[:-1] if whole or not field["selected"] else kept
                    else:
                        field["text"] = kept + ({0x19: "v", 0x28: "\n", 0x62: "0"}.get(key) or chr(key - 0x59 + 49))
                    field["selected"] = 0

        class Pasteboard:
            def __init__(self, _rsd):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return None

            async def get(self, data_policy=None):
                item = pasteboard_service.text_item(field["clip"])
                return {"pasteboard": {"items": [item], "metadata": {"changeCount": field["clip"]}}}

            async def set_text(self, value):
                field["clip"] = value

            async def set(self, items):
                field["items"] = items

        self.sess = sess = native.NativeSession(udid="A", hid_idle_secs=0)

        async def ensure():
            sess._word = ""
            return Hid()

        sess._async_ensure_hid = ensure
        from pymobiledevice3.remote.core_device import pasteboard_service

        patch = mock.patch.object(pasteboard_service, "PasteboardService", Pasteboard)
        patch.start()
        self.addCleanup(patch.stop)
        real = asyncio.sleep
        patch = mock.patch.object(native.asyncio, "sleep", lambda _s: real(0))
        patch.start()
        self.addCleanup(patch.stop)

    def typed(self, *pieces):
        self.field.update(text="", selected=0)
        self.sess._word = ""

        async def go():
            for piece in pieces:
                await self.sess._async_type_text(piece)

        asyncio.run(go())
        self.assertEqual((self.field["clip"], self.field["held"]), ("OLD", ()))
        return self.field["text"]

    def test_pieces_come_out_as_typed(self):
        for pieces, want in (
            ("xin chào", "xin chào"),
            (("v", "i", "e", "\bê", "t", "\b\bệt", " ", "n", "am"), "việt nam"),  # Unikey
            (("mo", "o", "n", " ", "a", ".", "b", "@", "c", ",", "d"), "moon a.b@c,d"),
            (("1", "2", "3", "a", "b"), "123ab"),
            (("hello", "\b\b", "p", " ok", "\b", "\b", "\b", "\b"), "hel"),
            (("a", "\n", "b\nc"), "a\nb\nc"),
        ):
            with self.subTest(want=want):
                self.assertEqual(self.typed(*pieces), want)

    def test_only_what_is_safe_to_select_is_typed_again(self):
        for first, then, selected in (("moon", "a", 4), ("❤️", "a", 0), ("a👍🏽", "b", 0), ("x" * 31, "b", 0), ("a/b", "c", 1)):
            with self.subTest(first):
                self.typed(first)
                self.assertEqual(len(self.sess._word), selected)
        self.typed("moon")
        with mock.patch.object(self.sess, "connect"), mock.patch.object(self.sess, "_runner"), \
                mock.patch.object(self.sess, "_async_press_button", mock.Mock()):
            self.sess.press_button("home")
        self.assertEqual(self.sess._word, "")  # another field may be in front now

    def test_copy_and_paste_of_a_picture(self):
        self.field.update(text="", copies="mã 1")
        runner = types.SimpleNamespace(call=lambda coro, timeout: asyncio.run(coro))
        with mock.patch.object(self.sess, "connect"), mock.patch.object(self.sess, "_runner", runner), \
                mock.patch.object(self.sess, "_arm_hid_timer"):
            self.assertEqual(self.sess.copy_text(), "mã 1")
            self.assertEqual(self.sess.copy_text(), "")  # nothing new: not what was copied long ago
            self.sess.paste_image(b"PNG")
        self.assertEqual(self.field["items"], [{"types": ["public.png"], "data": {"public.png": {"data": b"PNG"}}}])

    def test_a_word_is_not_selected_again_after_a_touch_or_a_while(self):
        self.typed("ab")
        self.sess._word_at -= native.WORD_KEPT_S
        asyncio.run(self.sess._async_type_text("c"))
        self.assertEqual(self.field["text"], "ab c")  # rather a space too many than text overwritten


class DeviceManagerRoutingTest(unittest.TestCase):
    def test_list_devices_recommends_native_on_ios27_and_wda_on_ios18(self):
        devs = [
            {"Identifier": "U27", "DeviceName": "iPhone 15 PM", "ProductType": "iPhone16,2", "ProductVersion": "27.3"},
            {"Identifier": "U18", "DeviceName": "iPhone 14", "ProductType": "iPhone14,7", "ProductVersion": "18.2"},
        ]
        mgr = backend.DeviceManager()
        with mock.patch.object(usb, "usbmuxd_reachable", return_value=True), \
             mock.patch.object(usb, "list_devices", return_value=devs):
            out = mgr.list_devices()
        self.assertTrue(out["usbmuxd_reachable"])
        self.assertEqual(out["devices"][0]["recommended_backend"], "native")
        self.assertEqual(out["devices"][1]["recommended_backend"], "wda")

    def test_batch_validates_limit_and_stops_on_error(self):
        mgr = backend.DeviceManager()
        with self.assertRaises(ValueError):
            mgr.batch([{"action": "sleep", "seconds": 0}] * 31)

        fake_sess = mock.MagicMock()
        fake_sess.tap.return_value = {"ok": True}
        fake_sess.type_text.side_effect = RuntimeError("boom")
        mgr.get_session = mock.MagicMock(return_value=fake_sess)

        res = mgr.batch([
            {"action": "tap", "x": 10, "y": 20},
            {"action": "type_text", "text": "abc"},
            {"action": "tap", "x": 30, "y": 40},
        ])
        self.assertFalse(res["ok"])
        self.assertEqual(res["completed"], 1)
        self.assertEqual(res["total"], 3)
        self.assertEqual(fake_sess.tap.call_count, 1)

    def test_parse_wda_source_xml(self):
        xml = (
            '<XCUIElementTypeApplication name="Settings">'
            '<XCUIElementTypeCell name="Wi-Fi" label="Wi-Fi" value="HomeNet" visible="true" x="0" y="100" width="390" height="44" />'
            '<XCUIElementTypeStaticText name="Hidden" visible="false" x="0" y="0" width="10" height="10" />'
            '</XCUIElementTypeApplication>'
        )
        items = backend.parse_wda_source_xml(xml)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["label"], "Wi-Fi")
        self.assertEqual(items[0]["point"], [195.0, 122.0])


if __name__ == "__main__":
    unittest.main()
