"""An AI that drives the iPhone must not tap the wrong thing or do something twice."""
import asyncio
import json
import plistlib
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iphone_mirror.control import axtree, backend, native, usb  # noqa: E402
from iphone_mirror.mcp_server import tools  # noqa: E402
from iphone_mirror.mcp_server.tools import IphoneMcpToolkit  # noqa: E402

SCREEN = (
    '<A><XCUIElementTypeButton label="Delete account" x="0" y="100" width="100" height="44"/>'
    '<XCUIElementTypeButton label="Cancel" x="0" y="300" width="100" height="44"/></A>'
)


class ToolTest(unittest.TestCase):
    def setUp(self):
        self.sess = backend.WdaBackendSession(udid="A")
        self.wda = self.sess._wda = mock.Mock(lost=False)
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
        wda._wda = mock.Mock(lost=False)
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


class FakeAxService:
    """The iPhone's end of the accessibility service: answers as iOS 27.3.1 does (without saying which
    element an answer is about). ``nodes``: id -> attributes; children are ids or (pid, id)."""

    def __init__(self, nodes, app=(7, 1)):
        self.nodes = {k if isinstance(k, tuple) else (7, k): v for k, v in nodes.items()}
        self.app, self.out, self.requests, self.replies = app, asyncio.Queue(), [], []
        self.buffer, self.silent = b"", False

    def send(self, ident, kind, payload=b"", args=(), conversation=0, reply=False):
        self.out.put_nowait(axtree.message(ident, kind, payload, args, conversation, reply=reply))

    async def recvall(self, n):
        while len(self.buffer) < n:
            self.buffer += await self.out.get()
        data, self.buffer = self.buffer[:n], self.buffer[n:]
        return data

    async def close(self):
        pass

    async def sendall(self, data):
        while data:
            size = 32 + int.from_bytes(data[12:16], "little")
            one, data = data[:size], data[size:]

            async def read(n, part=[one]):
                head, part[0] = part[0][:n], part[0][n:]
                return head

            f = await axtree.read_message(read)
            if f.kind != 2:
                self.replies.append((f.ident, f.kind, f.conversation, f.data and axtree.unarchive(f.data)))
                continue
            selector = axtree.unarchive(f.data)
            if selector == "deviceAPIVersion":
                self.send(9, 2, axtree.archive("hostAPIVersion"), reply=True)
                self.send(f.ident, 3, axtree.archive(1), conversation=1)
            elif selector == "processDataFromHost:" and not self.silent:
                self.answer(axtree.unarchive(axtree.unarchive(axtree._first_argument(f.aux))))

    def answer(self, request):
        self.requests.append(request)
        a, null, kind, error = axtree._Archive(), plistlib.UID(0), request["requestType"], 0

        def ref(child):
            pid, ident = child if isinstance(child, tuple) else (7, child)
            return a.instance("AXPTranslationObject", pid=pid, objectID=a.add(ident), isApplicationElement=False)

        if kind == 5:
            about = request["translation"]
            attrs = self.nodes.get((about["pid"], about["objectID"]))
            error, result = (0, attrs) if attrs is not None else (3, {})
            keys, values = [], []
            for k, v in result.items():
                keys.append(a.add(k))
                if k == 8:
                    v = a.instance("NSArray", **{"NS.objects": [ref(c) for c in v]})
                elif k == 21:
                    v = a.instance("NSValue", **{"NS.rectval": a.add("{{%s, %s}, {%s, %s}}" % v), "NS.special": 3})
                values.append(v if isinstance(v, plistlib.UID) else a.add(v))
            result = a.instance("NSDictionary", **{"NS.keys": keys, "NS.objects": values})
        elif kind == 6:
            self.point = request["parameters"]["point"]["NS.pointval"]
            result = ref(self.top)
        else:
            result = ref(self.app)
        root = a.instance("AXPTranslatorResponse", associatedRequestType=kind, notification=0, error=error,
                          associatedTranslationObject=null, resultData=result)
        self.send(50, 2, axtree.archive("processDataFromRemoteDevice:"), (axtree.archive(a.finish(root)),), reply=True)


def node(label="", kind=9, frame=None, children=(), traits=0, **more):
    return {33: label, 61: kind, 77: traits, 8: list(children), **({21: frame} if frame else {}), **more}


class AxTreeTest(unittest.TestCase):
    NODES = {
        1: node("App", 2, (0, 0, 440, 956), [2, 3, 4, 5, 99]),  # 99 is gone by the time it is read
        2: node("Wi-Fi", frame=(20, 400, 400, 54), **{"id": 0}) | {25: "wifi", 53: "On"},
        3: node("", 1, (0, 0, 440, 956), [6]),                   # a container: nothing to see
        4: node("Further down", frame=(20, 1000, 400, 54)),
        5: node("Host", 1, (0, 600, 440, 300), [(8, 1)], axtree.REMOTE_HOST),
        6: node("Bold", 40, (20, 500, 400, 54)) | {53: False, 27: False},
        (8, 1): node("q", 20, (10, 20, 30, 40)),                 # a key, relative to its host
    }

    def setUp(self):
        self.nodes = {k: {a: v for a, v in n.items() if a != "id"} for k, n in self.NODES.items()}
        self.phone = FakeAxService(self.nodes)
        self.sess = sess = native.NativeSession(udid="A", hid_idle_secs=0)
        sess.connect, sess.point_size = mock.Mock(), (440, 956)
        sess._processes = {7: "App", 8: "Keyboard", 3: "SpringBoard"}
        sess._runner = native._AsyncLoop("test-ax")
        self.addCleanup(sess.close)
        sess._rsd = mock.Mock(start_lockdown_developer_service=mock.AsyncMock(return_value=self.phone))
        self.springboard = mock.patch.object(axtree.AXTree, "app", new=mock.AsyncMock(side_effect=axtree.AXTreeError))
        self.springboard.start()
        self.addCleanup(self.springboard.stop)

    def test_reads_the_screen_as_it_is(self):
        found = {e["label"]: e for e in self.sess.list_elements()}
        self.assertEqual(list(found), ["Wi-Fi", "Bold", "Host", "q"])  # reading order; not what is off the screen
        self.assertEqual(found["Wi-Fi"]["point"], [220, 427])
        self.assertEqual((found["Wi-Fi"]["type"], found["Wi-Fi"]["id"], found["Wi-Fi"]["value"]), ("Button", "wifi", "On"))
        self.assertEqual((found["Bold"]["type"], found["Bold"]["value"], found["Bold"]["enabled"]), ("Switch", "0", False))
        self.assertEqual(found["q"]["frame"], {"x": 10, "y": 620, "width": 30, "height": 40})
        # the phone stops talking to a host that does not answer it
        self.assertEqual(self.phone.replies[0], (9, 3, 1, 7))
        self.assertGreaterEqual(len(self.phone.replies), len(self.phone.nodes))

    def test_alerts_over_the_app(self):
        self.nodes[(3, 1)] = node("SpringBoard", 2, (0, 0, 440, 956), [(3, 2), (3, 3)])
        self.nodes[(3, 2)] = node("19:00", 48, (30, 20, 60, 20), traits=axtree.STATUS_BAR)
        self.nodes[(3, 3)] = node("Allow", 9, (100, 500, 200, 44))
        self.phone.nodes.update(self.nodes)
        axtree.AXTree.app.side_effect, axtree.AXTree.app.return_value = None, (3, 1, True)
        labels = [e["label"] for e in self.sess.list_elements()]
        self.assertIn("Allow", labels)
        self.assertNotIn("19:00", labels)

    def test_cut_off_lists_say_so(self):
        self.assertEqual(self.sess.list_elements(limit=4).truncated, None)
        self.assertEqual(self.sess.list_elements(limit=3).truncated, "limit")
        toolkit = tools.IphoneMcpToolkit(mock.Mock(get_session=lambda: self.sess))
        res = json.loads(toolkit.call_tool("iphone_list_elements", {"limit": 3})["content"][0]["text"].split("\n")[0])
        self.assertEqual((res["count"], res["truncated"]), (3, "limit"))

    def test_tap_element_does_not_tap_what_covers_it(self):
        taps, swipes = [], []
        self.sess.tap = lambda x, y: taps.append((x, y))
        self.sess.swipe = lambda *a, **k: swipes.append(a)
        with mock.patch.object(time, "sleep"):
            self.phone.top = 2
            self.assertTrue(self.sess.tap_element(text="wi-fi", match="exact")["ok"])
            self.assertEqual((taps, self.phone.point), ([(220, 427)], "{220.0, 427.0}"))
            self.phone.top = 6  # something else is there
            with self.assertRaisesRegex(native.NativeError, "covered by 'Bold'"):
                self.sess.tap_element(text="wi-fi", match="exact")
            self.assertEqual((len(taps), len(swipes)), (1, 2))
            with self.assertRaisesRegex(native.NativeError, "not found.*scroll"):
                self.sess.tap_element(text="Further down")

    def test_tap_element_asks_which_of_two(self):
        self.phone.nodes[7, 1] = node("App", 2, (0, 0, 440, 956), [2, 7])
        self.phone.nodes[7, 7] = node("Wi-Fi", frame=(20, 700, 400, 54))
        self.sess.tap = mock.Mock()
        with mock.patch.object(time, "sleep"):
            with self.assertRaisesRegex(ValueError, "2 elements match"):
                self.sess.tap_element(text="Wi-Fi")
            self.sess.tap.assert_not_called()
            self.phone.top = 7
            self.assertTrue(self.sess.tap_element(text="Wi-Fi", index=1)["ok"])
        self.sess.tap.assert_called_once_with(220, 727)

    def test_a_lost_connection_is_opened_again(self):
        self.nodes[(3, 1)] = self.phone.nodes[(3, 1)] = node("SpringBoard", 2, (0, 0, 440, 956))
        axtree.AXTree.app.side_effect, axtree.AXTree.app.return_value = None, (3, 1, True)
        self.sess.list_elements()
        self.sess._runner.call(self.sess._ax.close())
        self.assertEqual(len(self.sess.list_elements()), 4)

    def test_no_answer_is_an_error_not_an_empty_screen(self):
        self.phone.silent = True
        frontmost = axtree.AXTree.frontmost_app
        with mock.patch.object(axtree.AXTree, "frontmost_app", lambda tree: frontmost(tree, timeout=0.1)):
            with self.assertRaisesRegex(native.NativeError, "did not answer"):
                self.sess.list_elements()

    def test_archives_from_the_phone_cannot_hang_or_flood(self):
        a = axtree._Archive()
        a.objects.append({"$class": plistlib.UID(2), "NS.objects": [plistlib.UID(1)]})  # holds itself
        a.objects.append({"$classname": "NSArray"})
        self.assertEqual(axtree.unarchive(a.finish(plistlib.UID(1))), [None])
        a = axtree._Archive()
        a.objects.append({"$classname": "NSArray"})
        for i in range(2, 40):  # doubles 38 times
            a.objects.append({"$class": plistlib.UID(1), "NS.objects": [plistlib.UID(i - 1 if i > 2 else 0)] * 2})
        with self.assertRaises(axtree.AXTreeError):
            axtree.unarchive(a.finish(plistlib.UID(39)))

        async def read(n):
            return b"\xff" * n

        with self.assertRaises(axtree.AXTreeError):
            asyncio.run(axtree.read_message(read))


class WirelessTest(unittest.TestCase):
    def manager(self, usb_devices, paired):
        for name, value in (("list_devices", usb_devices), ("connected_udids", {d["Identifier"] for d in usb_devices}),
                            ("wifi_udids", paired)):
            patch = mock.patch.object(usb, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)
        return backend.DeviceManager()

    def test_wifi_only_for_an_iphone_that_was_connected_before(self):
        with mock.patch.object(backend, "NativeSession", side_effect=lambda udid: mock.Mock(udid=udid)) as cls:
            with self.assertRaises(usb.UsbError):
                self.manager([], set()).get_session()
            cls.assert_not_called()
            manager = self.manager([], {"A"})
            sess = manager.get_session()
            self.assertEqual(sess.udid, "A")
            self.assertIs(manager.get_session(), sess)
            manager.selected_udid = "B"  # asked for another one: do not touch this one
            with self.assertRaises(usb.UsbError):
                manager.get_session()
            with self.assertRaises(usb.UsbError):  # which one?
                self.manager([], {"A", "B"}).get_session()

    def test_the_cable_comes_first_and_a_lost_tunnel_is_reopened(self):
        self.manager([{"Identifier": "A"}], {"A"})
        sess = native.NativeSession(udid="A", hid_idle_secs=0)
        self.addCleanup(sess.close)
        opened = []

        async def open_tunnel():
            opened.append(sess.over_wifi)
            sess._tunnel, sess._rsd = mock.Mock(rsd=1, aclose=mock.AsyncMock()), mock.Mock()
            sess._rsd.peer_info = {"Services": {axtree.SERVICE: {}}, "Properties": {"OSVersion": "27.3"}}

        sess._async_open_tunnel, sess._async_pair_for_wifi = open_tunnel, mock.AsyncMock()
        self.assertEqual(sess.connect()["connection"], "usb")
        sess._async_pair_for_wifi.assert_awaited_once()  # although this PC has a record: the iPhone may have lost its own
        sess.connect()
        usb.connected_udids.return_value = set()  # cable pulled
        sess._tunnel.rsd = None
        self.assertEqual(sess.connect()["connection"], "wifi")
        self.assertEqual(opened, [False, True])
        sess._async_pair_for_wifi.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
