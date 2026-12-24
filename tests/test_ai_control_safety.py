"""An AI that drives the iPhone must not tap the wrong thing or do something twice."""
import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iphone_mirror.control import backend, native  # noqa: E402
from iphone_mirror.mcp_server.tools import IphoneMcpToolkit  # noqa: E402

SCREEN = (
    '<A><XCUIElementTypeButton label="Delete account" x="0" y="100" width="100" height="44"/>'
    '<XCUIElementTypeButton label="Cancel" x="0" y="300" width="100" height="44"/></A>'
)


class ToolTest(unittest.TestCase):
    def setUp(self):
        self.sess = backend.WdaBackendSession(udid="A")
        self.wda = self.sess._wda = mock.Mock()
        self.wda.window_size.return_value = (390, 844)
        self.wda._request.side_effect = self.request
        manager = backend.DeviceManager()
        manager.get_session = lambda: self.sess
        self.kit = IphoneMcpToolkit(manager)
        p = mock.patch.object(time, "sleep")
        p.start()
        self.addCleanup(p.stop)

    def request(self, method, path, *a, **k):
        if path == "/screenshot":
            raise backend.WDAError("no picture")
        return {"value": SCREEN}

    def call(self, name, **args):
        res = self.kit.call_tool(name, args)
        return res["isError"], json.loads(res["content"][0]["text"])

    def test_a_failed_observation_does_not_look_like_a_failed_action(self):
        batch = {"steps": [{"action": "tap", "x": 1, "y": 2}]}
        for name, args in (("iphone_tap", {"x": 1, "y": 2}), ("iphone_batch", batch)):
            self.wda.tap.reset_mock()
            error, res = self.call(name, then="screenshot", **args)
            self.assertFalse(error)
            self.assertTrue(res["action"]["ok"])
            self.assertIn("do not repeat", res["note"])
            self.assertEqual(res["observation_error"], "no picture")
            self.wda.tap.assert_called_once()

    def test_bad_parameters_are_refused_before_anything_happens(self):
        self.assertTrue(self.call("iphone_tap", x=1, y=2, then="picture")[0])
        error, res = self.call("iphone_tap_element", label="Cancel")  # it is called "text"
        self.assertTrue(error)
        self.assertIn("label", res["error"])
        self.assertTrue(self.call("iphone_tap_element")[0])
        self.assertTrue(self.call("iphone_wait_for", state="disappeared")[0])
        self.wda.tap.assert_not_called()
        self.assertFalse(self.call("iphone_tap_element", text="Cancel")[0])
        self.wda.tap.assert_called_once_with(50.0, 322.0)

    def test_batch_checks_every_step_first(self):
        tap = {"action": "tap", "x": 1, "y": 2}
        for bad in (
            {"action": "type_text"},
            {"action": "swipe", "x1": 1},
            {"action": "tap_element", "label": "Cancel"},
            {"action": "tap_element", "text": "   "},
            {"action": "tap_element", "text": "Cancel", "scroll": "left"},
            {"action": "tap", "x": "oops", "y": 2},
            {"action": "wait_for", "text": "Cancel", "timeout": "soon"},
            {"action": "launch_app", "bundle_id": " "},
        ):
            error, res = self.call("iphone_batch", steps=[tap, bad])
            self.assertTrue(error)
            self.assertIn("step 1", res["error"])
        self.wda.tap.assert_not_called()
        self.assertFalse(self.call("iphone_batch", steps=[{**tap, "count": None}])[0])


class ScrollCollectTest(unittest.TestCase):
    """40 rows, each with an "Edit" button, below a title that does not scroll."""

    def collect(self, direction, row, **args):
        end = 40 * row - 730
        start = 0 if direction == "down" else end
        offset = [start]

        def elements(**_):
            out = [{"label": "Title", "point": [195, 60]}]
            for i in range(40):
                y = 100 + i * row - offset[0]
                if 90 < y < 830:
                    frame = {"height": row}
                    out += [{"label": f"Row {i}", "point": [195, y], "frame": frame},
                            {"label": "Edit", "point": [350, y], "frame": frame}]
            return out

        def swipe(x1, y1, x2, y2, **_):
            offset[0] = max(0, min(end, offset[0] + y1 - y2))

        wda = backend.WdaBackendSession(udid="A")
        wda._wda = mock.Mock()
        wda._wda.window_size.return_value = (390, 844)
        nat = native.NativeSession(udid="A", hid_idle_secs=0)
        nat._rsd, nat.point_size = object(), (390, 844)
        nat.connect = mock.Mock()
        for sess in (wda, nat):
            offset[0] = start
            sess.list_elements, sess.swipe = elements, swipe
            with mock.patch.object(time, "sleep"):
                yield sess.scroll_collect(scroll=direction, max_scrolls=15, **args)

    def test_every_row_exactly_once(self):
        # 312.28 pt is one scroll: rows of a quarter of that land exactly where another row was
        for direction, row in (("down", 44), ("up", 44), ("down", 312.28 / 4), ("up", 312.28 / 4)):
            for res in self.collect(direction, row):
                labels = [e["label"] for e in res["elements"]]
                self.assertEqual(res["reason"], "end")
                self.assertEqual(labels.count("Edit"), 40)
                self.assertEqual(sorted(labels), sorted(["Title"] + ["Edit"] * 40 + [f"Row {i}" for i in range(40)]))


    def test_filter(self):
        for text, want in (("edit", 40), ("row 39", 1)):  # row 39 is several screens away
            for res in self.collect("down", 44, filter_text=text):
                self.assertEqual((res["count"], res["reason"]), (want, "end"))

    def test_bounce_and_incomplete_frames(self):
        def page(y, **more):
            return [{"label": f"Row {i}", "point": [195, y + i * 44], **more} for i in range(2)]

        self.assertEqual(len(native.dedupe_elements(page(200), page(205))), 2)
        self.assertEqual(len(native.dedupe_elements(page(200), page(150, frame={"height": None}))), 2)


class TimeoutTest(unittest.TestCase):
    def test_a_command_that_timed_out_stops_and_releases_the_keys(self):
        sent = []

        class Hid:
            async def create_keyboard_service(self):
                return 1

            async def send_keyboard(self, kb, keys):
                sent.append(tuple(keys))

        sess = native.NativeSession(udid="A", hid_idle_secs=0)
        sess._runner = runner = native._AsyncLoop("test-timeout")
        self.addCleanup(runner.stop)

        async def hid():
            return Hid()

        sess._async_ensure_hid = hid
        # the first import takes longer than the timeout below
        import pymobiledevice3.remote.core_device.hid_service  # noqa: F401
        import pymobiledevice3.remote.core_device.pasteboard_service  # noqa: F401

        with self.assertRaisesRegex(native.NativeError, "did not finish"):
            runner.call(sess._async_type_text("\b" * 200), timeout=0.3)
        n = len(sent)
        self.assertEqual(sent[-1], ())  # already now, before the next command can start
        time.sleep(0.2)
        self.assertEqual(len(sent), n)  # nothing goes on in the background

    def test_long_text_gets_more_time(self):
        sess = native.NativeSession(udid="A", hid_idle_secs=0)
        sess.connect, sess._runner = mock.Mock(), mock.Mock()
        sess._async_type_text = mock.Mock()
        sess.type_text("a\n" * 100)
        self.assertGreater(sess._runner.call.call_args.kwargs["timeout"], 60)

    def test_a_timeout_inside_the_command_is_passed_on(self):
        runner = native._AsyncLoop("test-inner")
        self.addCleanup(runner.stop)

        async def fails():
            raise TimeoutError("from the iPhone")

        with self.assertRaisesRegex(TimeoutError, "from the iPhone"):
            runner.call(fails(), timeout=5)


if __name__ == "__main__":
    unittest.main()
