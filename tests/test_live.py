"""The iPhone's own stream in the window, live touch, the file page and the browser remote."""
import asyncio
import http.client
import json
import os
import ssl
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import av  # noqa: E402
import numpy as np  # noqa: E402

from iphone_mirror import control, share  # noqa: E402
from iphone_mirror.control import live, native, usb  # noqa: E402
from iphone_mirror.control.wda import WDAError  # noqa: E402
from iphone_mirror.video import to_bgra  # noqa: E402


class FakeHid:
    def __init__(self):
        self.sent = []
        self.reports = []  # all the fingers of each report

    async def send_multitouch(self, contacts):
        c = contacts[0]
        self.sent.append((c.x / live.HID_MAX, c.y / live.HID_MAX, c.touching))
        self.reports.append([(c.identity, round(c.x / live.HID_MAX, 2), round(c.y / live.HID_MAX, 2), c.touching)
                             for c in contacts])


def device(turn=0):
    sess = native.NativeSession(udid="A", hid_idle_secs=0)
    sess._ensure_runner()
    sess._hid = FakeHid()
    d = live.NativeDevice(mock.Mock(), mock.Mock(), sess)
    d._server = mock.Mock(_display_rotation=turn, _display_size=(1320, 2868))
    return d, sess._hid


class CameraTest(unittest.TestCase):
    CAMERA, OTHER = 7, 1

    def opened(self, *steps, locked=False):
        """steps: what iOS tells ("Running", "Suspended"), or the app in front from then on. How often it was opened."""
        d, _ = device()
        self.addCleanup(d.session.close)
        d.camera_opened, front = mock.Mock(), [self.OTHER]

        async def in_front(pid):
            return None if front[0] is None else front[0] == pid

        async def go():
            events = asyncio.Queue()
            task = asyncio.create_task(d._camera_news(events))
            await asyncio.sleep(0.02)
            for step in steps:
                if isinstance(step, str):
                    for name in ("Maps", "Camera"):
                        events.put_nowait(("applicationStateNotification:", [
                            {"execName": f"/x/{name}.app", "pid": self.CAMERA, "state_description": step}]))
                    events.put_nowait(("memory", 5))
                else:
                    front[0] = step[0]
                await asyncio.sleep(0.08)
            self.assertFalse(task.done())
            task.cancel()

        wait_for = asyncio.wait_for
        with mock.patch.object(d, "_in_front", in_front), mock.patch.object(live, "FIRST_NEWS_S", 0.05), \
                mock.patch.object(d.session, "_async_is_locked", mock.AsyncMock(return_value=locked)), \
                mock.patch.object(live.asyncio, "wait_for", lambda what, s: wait_for(what, s and 0.01)):
            asyncio.run(go())
        return d.camera_opened.call_count

    def test_opened(self):
        camera, other, silent = (self.CAMERA,), (self.OTHER,), (None,)
        self.assertEqual(self.opened(other, "Running", camera, camera), 1)  # it comes to the front a moment later
        self.assertEqual(self.opened(other, "Running", camera, other, camera), 2)  # iOS says nothing the second time
        self.assertEqual(self.opened(other, "Running", "Suspended", other), 0)  # only got ready by iOS
        self.assertEqual(self.opened(camera, "Running", other, camera), 1 + 1)
        self.assertEqual(self.opened(silent, silent, "Running", silent), 1)
        self.assertEqual(self.opened(silent, silent, "Running", silent, locked=True), 0)

    def test_open_before_the_connection_was_made(self):
        with mock.patch.object(live, "time", mock.Mock(monotonic=lambda: 0.0)):
            self.assertEqual(self.opened((self.CAMERA,), "Running", (self.CAMERA,)), 0)


class NoticeTest(unittest.TestCase):
    SAID = {"processName": "SpringBoard", "data": "ZALO, now, An, xin chao, ban"}

    def test_only_a_banner_counts(self):
        self.assertEqual(live.banner(self.SAID), ("ZALO", "An, xin chao, ban"))
        for other in ({**self.SAID, "processName": "Maps"}, {**self.SAID, "data": "Silent mode, on"},
                      {**self.SAID, "data": None}, {}):
            self.assertIsNone(live.banner(other))

    def test_shown_once_while_wanted_and_again_after_the_connection_was_lost(self):
        d, _ = device()
        self.addCleanup(d.session.close)
        trees, got = [], []

        async def tree(rsd):
            trees.append(mock.Mock(closed=False, close=mock.AsyncMock(), frontmost_app=mock.AsyncMock()))
            return trees[-1]

        async def run():
            real = asyncio.sleep
            with mock.patch.object(live.axtree.AXTree, "open", tree), \
                    mock.patch.object(live.asyncio, "sleep", lambda s: real(0)):
                task = asyncio.create_task(d._listen())
                for _ in range(10):
                    await real(0)
                self.assertEqual(trees, [])  # nobody wants them: the iPhone is left alone
                d.notices = lambda *a: got.append(a)
                for _ in range(10):
                    await real(0)
                for said in (self.SAID, self.SAID, {**self.SAID, "data": "ZALO, now, An, alo"}):
                    trees[0].on_notice(said)
                trees[0].closed = True
                for _ in range(20):
                    await real(0)
                self.assertEqual(len(trees), 2)
                d.notices = None
                for _ in range(10):
                    await real(0)
                trees[1].on_notice(self.SAID)
                task.cancel()
                await asyncio.wait({task})
            for t in trees:
                t.close.assert_awaited_once()

        asyncio.run(run())
        self.assertEqual(got, [("ZALO", "An, xin chao, ban"), ("ZALO", "An, alo")])

    def test_only_a_service_silent_twice_is_ended(self):
        no, locked = live.axtree.NoAnswer("hung"), live.axtree.AXTreeError("locked")
        for answers, opened, ended in (
                ([None, no, None, no, locked, no, None], 1, 0),  # slow now and then, as while the iPhone is locked
                ([None, no, no, None], 2, 1)):
            with self.subTest(answers=answers):
                d, _ = device()
                self.addCleanup(d.session.close)
                d.notices = mock.Mock()
                front = mock.AsyncMock(side_effect=answers + [None] * 1000)
                trees = []

                async def tree(rsd):
                    trees.append(mock.Mock(closed=False, close=mock.AsyncMock(), frontmost_app=front))
                    return trees[-1]

                async def run():
                    real = asyncio.sleep
                    with mock.patch.object(live.axtree.AXTree, "open", tree), mock.patch.object(live, "LISTEN_S", 0), \
                            mock.patch.object(live.asyncio, "sleep", lambda s: real(0)), \
                            mock.patch.object(d.session, "_async_restart_ax_service", mock.AsyncMock()) as restart:
                        task = asyncio.create_task(d._listen())
                        while front.await_count < len(answers) + 2:
                            await real(0)
                        task.cancel()
                        await asyncio.wait({task})
                        self.assertEqual((len(trees), restart.await_count), (opened, ended))

                asyncio.run(asyncio.wait_for(run(), 10))
                for t in trees:
                    t.close.assert_awaited_once()

    def test_closing_a_connection_can_be_cancelled(self):
        async def run():
            tree = live.axtree.AXTree(mock.Mock(close=mock.AsyncMock()))
            tree._reader = asyncio.create_task(asyncio.sleep(9))
            await asyncio.sleep(0)
            task = asyncio.create_task(tree.close())
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.wait({task})
            self.assertTrue(task.cancelled())  # else a cancelled _listen would go on for ever
            tree._connection.close.assert_awaited_once()

        asyncio.run(run())

    def test_the_lock_button_is_only_tapped(self):
        self.assertLess(native.BUTTON_MAP["lock"][2], 0.3)  # held longer it opens Siri


class RestartTest(unittest.TestCase):
    def test_the_sound_comes_back_with_the_picture(self):
        async def run(silent_for, force, audio_error=None):
            done = []
            server = live._Server(mock.MagicMock(), mock.AsyncMock())
            server._last_packet_t = asyncio.get_running_loop().time() - silent_for
            server._stop_audio_stream = mock.AsyncMock(side_effect=lambda: done.append("stop sound"))
            server._ensure_audio_stream = mock.AsyncMock(side_effect=audio_error or (lambda: done.append("sound")))
            with mock.patch.object(live.ScreenStreamServer, "_ensure_fresh_stream",
                                   mock.AsyncMock(side_effect=lambda force: done.append("picture"))):
                await server._ensure_fresh_stream(force)
            return done

        self.assertEqual(asyncio.run(run(6, True)), ["stop sound", "sound", "picture"])
        self.assertEqual(asyncio.run(run(6, True, OSError("gone"))), ["stop sound", "picture"])
        self.assertEqual(asyncio.run(run(0, True)), ["picture"])  # only the picture was restarted: the sound goes on
        self.assertEqual(asyncio.run(run(6, False)), ["picture"])


class TouchTest(unittest.TestCase):
    def test_a_turned_screen_is_touched_where_the_picture_shows_it(self):
        marked = np.zeros((40, 20), np.uint8)
        marked[4, 15] = 1  # on the iPhone: x 15/20, y 4/40
        for turn in (0, 90, 180, 270, -90):
            shown = np.rot90(marked, -(turn // 90))
            y, x = np.argwhere(shown)[0]
            back = live.turn_back((x + 0.5) / shown.shape[1], (y + 0.5) / shown.shape[0], turn)
            self.assertAlmostEqual(back[0], 15.5 / 20)
            self.assertAlmostEqual(back[1], 4.5 / 40)

    def test_picture_is_turned_like_the_touches(self):
        img = np.zeros((40, 20, 3), np.uint8)
        img[:10, 10:] = 255  # white at the top right
        frame = av.VideoFrame.from_ndarray(img, format="rgb24")
        out = to_bgra(frame, (40, 20), av.video.reformatter.VideoReformatter(), 90)
        self.assertEqual(out.shape, (20, 40, 4))
        self.assertGreater(out[15, 35, 0], 200)  # top right turned clockwise: bottom right
        self.assertLess(out[3, 35, 0], 60)

    def test_the_wheel_moves_one_finger_and_always_lifts_it(self):
        d, hid = device()
        self.addCleanup(d.session.close)
        d.glide(0.5, 0.5, -0.01)
        time.sleep(0.05)
        self.assertEqual(hid.sent, [])  # so little would be a tap
        for _ in range(5):
            d.glide(0.5, 0.5, -0.12)
        for _ in range(300):
            if d._roll.done():
                break
            time.sleep(0.01)
        moved = held = 0
        for a, b in zip(hid.sent, hid.sent[1:]):
            self.assertLessEqual(abs(b[1] - a[1]), 0.15 if a[2] else 1)
            if a[2] and b[2]:
                moved += b[1] - a[1]
            held += not a[2]
        self.assertFalse(hid.sent[-1][2])
        holds = sum(not s[2] for s in hid.sent)
        self.assertAlmostEqual(moved, -0.61 - holds * live.GLIDE_START, delta=live.GLIDE_MIN)
        self.assertTrue(all(0.1 < y < 0.9 for _, y, _ in hid.sent))

    def test_a_press_stops_the_wheel(self):
        d, hid = device()
        self.addCleanup(d.session.close)
        d.glide(0.5, 0.5, -0.5)
        time.sleep(0.04)
        d.touch(0.2, 0.3, True)
        self.assertFalse(hid.sent[-2][2])  # the wheel's finger is lifted first
        self.assertEqual([round(v, 2) for v in hid.sent[-1]], [0.2, 0.3, 1])
        time.sleep(0.05)
        self.assertEqual(round(hid.sent[-1][0], 2), 0.2)

    def test_several_fingers_go_out_in_one_report(self):
        d, hid = device(turn=180)
        self.addCleanup(d.session.close)
        d.touches(((0, 0.2, 0.3, True),))
        d.touches(((0, 0.2, 0.3, True), (1, 0.8, 0.7, True)))
        d.touches(((0, 0.2, 0.3, False), (1, 0.8, 0.7, True)))
        d.touches(((1, 0.9, 0.7, True),))  # the one left keeps its number
        d.touches(((1, 0.9, 0.7, False),))
        self.assertEqual(hid.reports, [
            [(0, 0.8, 0.7, True)],
            [(0, 0.8, 0.7, True), (1, 0.2, 0.3, True)],
            [(0, 0.8, 0.7, False), (1, 0.2, 0.3, True)],
            [(1, 0.1, 0.3, True)],
            [(1, 0.1, 0.3, False)],
        ])
        self.assertFalse(d._pressed or d._several)

    def test_a_swipe_from_the_bottom_edge_has_one_finger(self):
        d, hid = device()
        self.addCleanup(d.session.close)
        edge = mock.AsyncMock()
        with mock.patch.object(live, "IndigoHIDService", return_value=edge):
            d.touches(((0, 0.5, 0.99, True),))
            d.touches(((0, 0.5, 0.8, True), (1, 0.2, 0.5, True)))
            d.touches(((0, 0.5, 0.7, False), (1, 0.2, 0.5, True)))
            d.touches(((1, 0.2, 0.4, True),))
        self.assertEqual([c.args[1] for c in edge.send_digitizer.call_args_list], [0.99, 0.8, 0.7])
        edge.close.assert_awaited_once()
        self.assertEqual(hid.reports, [])  # the second finger must not press anything by itself
        d.touches(((0, 0.3, 0.3, True), (1, 0.2, 0.4, False)))
        d.touches(((0, 0.3, 0.3, True), (1, 0.6, 0.6, True)))
        self.assertEqual([len(r) for r in hid.reports], [1, 2])

    def test_home_leaves_the_app_switcher(self):
        d, _ = device()
        self.addCleanup(d.session.close)
        edge = mock.AsyncMock()
        edge.__aenter__.return_value = edge
        with mock.patch.object(live, "IndigoHIDService", return_value=edge), \
                mock.patch.object(d, "press_button") as press:
            d.home()
            edge.send_digitizer.assert_not_called()
            d.app_switcher()
            d.home()
            swipe = edge.send_digitizer.call_args_list
            self.assertEqual((swipe[0].args[1], swipe[-1].args[2]), (1, live.DIGITIZER_EVENT_END))
            d.home()
            self.assertEqual(len(edge.send_digitizer.call_args_list), len(swipe))  # only once
            self.assertEqual(press.call_count, 3)


class NamesTest(unittest.TestCase):
    def test_who_is_shown_and_who_is_controlled(self):
        from iphone_mirror import airplay
        from iphone_mirror.config import Settings

        events = []
        rx = airplay.Receiver(Settings(Path(tempfile.mkdtemp()) / "s.json"), None, lambda e, i: events.append((e, i)))
        rx.live_start("A")
        rx._mirror_owner = mock.Mock(sent_name="B")
        self.assertEqual(rx.mirror_name, "B")
        rx.live_video(b"x", True, 0)
        rx._mirror_owner = None
        self.assertIsNone(rx.mirror_name)
        events.clear()
        rx.live_video(b"x", True, 0)
        self.assertEqual(events, [("source", {"name": "A"})])

        ctrl = control.Controller()
        self.assertIsNone(ctrl.phone_name)
        ctrl.wda = mock.Mock(live=True)
        ctrl.wda.session.own_name = "A"
        self.assertEqual(ctrl.phone_name, "A")
        ctrl.wda, ctrl._run = mock.Mock(live=False), mock.Mock()
        ctrl._run.usb.device = {"DeviceName": "C"}
        self.assertEqual(ctrl.phone_name, "C")


class SoundTest(unittest.TestCase):
    """An iPhone that is connected directly also sends its sound over AirPlay, or takes it back."""

    def setUp(self):
        from iphone_mirror import airplay
        from iphone_mirror.config import Settings

        self.events = []
        self.rx = airplay.Receiver(Settings(Path(tempfile.mkdtemp()) / "s.json"), None,
                                   lambda e, i: self.events.append((e, i)))
        self.rx.player = mock.Mock()
        self.rx.live_start("A")
        self.rx.live_video(b"x", True, 0)

    def conn(self, name="A"):
        return mock.Mock(client_name=name, volume_db=0.0, mirror=None)

    def heard(self):
        self.rx.player.write.reset_mock()
        self.rx.live_audio(b"pcm")
        return self.rx.player.write.called and not self.rx.player.muted

    def test_never_both_at_once_and_none_once_the_iphone_plays_itself(self):
        self.rx.set_muted(False)
        self.assertTrue(self.heard())
        phone = self.conn()
        self.rx.claim_audio(phone)
        self.assertFalse(self.heard())  # it comes over AirPlay: twice would be a mess
        self.assertFalse(self.rx.player.muted)
        self.rx.release_audio(phone)  # "iPhone Speaker"
        self.assertFalse(self.heard())
        self.assertIn(("sound_back", {}), self.events)
        self.rx.claim_audio(phone)  # and this PC again
        self.assertFalse(self.rx.player.muted)
        self.rx.release_audio(phone)
        self.rx.set_muted(False)  # Ctrl+M
        self.assertTrue(self.heard())

    def test_the_users_own_mute_and_other_iphones(self):
        other, phone = self.conn("B"), self.conn()
        self.rx.claim_audio(other)
        self.rx.release_audio(other)
        self.assertFalse(self.rx.muted)
        self.rx.set_muted(True)
        self.rx.claim_audio(phone)
        self.rx.release_audio(phone)
        self.rx.claim_audio(phone)
        self.assertTrue(self.rx.muted)

    def test_the_sound_stops_for_a_moment_while_it_mirrors(self):
        phone = self.conn()
        self.rx._mirror_owner = phone
        self.rx.claim_audio(phone)
        self.rx.release_audio(phone)
        self.assertFalse(self.rx.muted)
        self.rx.release_mirror(phone)
        self.assertTrue(self.rx.muted)
        self.rx.live_start("A")  # connected anew
        self.assertFalse(self.rx.muted)

    def test_the_window_is_told_whether_a_picture_follows(self):
        self.rx.emit("mirror_stopped")
        self.assertEqual(self.events[-1], ("mirror_stopped", {"live": True}))
        self.rx.live_stop()
        self.assertEqual(self.events[-1], ("mirror_stopped", {"live": False}))


class SharedStreamTest(unittest.TestCase):
    def test_touches_use_the_stream_of_the_window_while_it_is_open(self):
        opened = []

        def service(kind):
            def make(rsd):
                opened.append(kind)
                return mock.AsyncMock()
            return make

        hid = "pymobiledevice3.remote.core_device.hid_service."
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(native.config, "APP_DIR", Path(folder)), \
                mock.patch(hid + "touch_session", service("own")), \
                mock.patch(hid + "UniversalHIDServiceService", service("shared")):
            sess = native.NativeSession(udid="A")
            other = native.claim_live("B")  # another iPhone's window does not count
            asyncio.run(sess._async_ensure_hid())
            window = native.claim_live("A")
            asyncio.run(sess._async_ensure_hid())
            asyncio.run(sess._async_ensure_hid())
            window.close()
            asyncio.run(sess._async_ensure_hid())
            other.close()
        self.assertEqual(opened, ["own", "shared", "own"])


@unittest.skipUnless(sys.platform == "win32", "Windows pipes")
class PictureTest(unittest.TestCase):
    """The AI's tools take the picture from the window: from the iPhone it is 8 MB."""

    def setUp(self):
        dir = tempfile.TemporaryDirectory()
        self.addCleanup(dir.cleanup)
        patch = mock.patch.object(native.config, "APP_DIR", Path(dir.name))
        patch.start()
        self.addCleanup(patch.stop)
        self.d, _ = device()
        self.addCleanup(self.d.session.close)
        frame = av.VideoFrame.from_ndarray(np.full((2868, 1320, 3), 200, np.uint8), format="rgb24")
        self.d.screen.decoder = mock.Mock(last_frame=frame, turn=0, q=mock.Mock(empty=lambda: True))
        self.d.screen.live_shown = True
        self.d._server._last_packet_t = time.monotonic()

    def test_the_window_hands_it_over_and_the_iphone_is_not_asked(self):
        p = native.Picture("A", self.d._grab)
        ai = native.NativeSession(udid="A")
        ai.connect, ai._runner = mock.Mock(), mock.Mock()
        for _ in range(2):
            png, about = ai.screenshot()
            self.assertEqual((png[:4], about["width"], about["height"]), (b"\x89PNG", 440, 956))
        self.assertGreaterEqual(ai.screenshot(region=(0, 0, 100, 100))[1]["width"], 300)
        ai._runner.call.assert_not_called()
        self.assertIsNone(native.picture_elsewhere("B"))  # another iPhone
        key = native._live_file("A").with_suffix(".key")
        pipe, right = json.loads(key.read_text())
        key.write_text(json.dumps([pipe, "00" * 32]))
        self.assertIsNone(native.picture_elsewhere("A"))  # a wrong key
        key.write_text(json.dumps([pipe, right]))
        self.assertTrue(native.picture_elsewhere("A"))  # which does not stop it
        p.close()
        self.assertFalse(key.exists())
        self.assertIsNone(native.picture_elsewhere("A"))

    def test_a_picture_that_may_be_old_is_not_given(self):
        self.assertTrue(self.d._grab())
        for change in (lambda: setattr(self.d.screen, "live_shown", False),  # AirPlay, or nothing
                       lambda: setattr(self.d.screen.decoder, "turn", 90),
                       lambda: setattr(self.d.screen.decoder, "last_frame", None),
                       lambda: setattr(self.d.screen.decoder.q, "empty", lambda: False),
                       lambda: setattr(self.d._server, "_last_packet_t", time.monotonic() - 3)):
            self.setUp()
            change()
            self.assertIsNone(self.d._grab())
        self.setUp()
        self.d.screen.decoder.q.empty = mock.Mock(side_effect=[False, True])
        self.assertTrue(self.d._grab())  # just being decoded


class NativeControllerTest(unittest.TestCase):
    def controller(self, **kw):
        ctrl = control.Controller(**kw)
        self.addCleanup(ctrl.wait_stopped, 5)
        self.addCleanup(ctrl.stop)
        return ctrl

    def until(self, check):
        for _ in range(400):
            if check():
                return
            time.sleep(0.01)
        self.fail("timed out")

    def test_moves_are_merged_but_never_the_press_or_the_release(self):
        one = [("touch", 0.1, 0, "down"), ("touch", 0.2, 0, "move"), ("touch", 0.3, 0, "move"), ("touch", 0.3, 0, "up")]
        several = [("touches", ((0, x, 0, down), (1, 1 - x, 1, down)), phase) for x, down, phase in (
            (0.1, True, "change"), (0.2, True, "move"), (0.3, True, "move"), (0.3, False, "change"))]
        for touches in (one, several):
            q = control.queue.Queue()
            for t in touches:
                q.put(t)
            held, out = control.collections.deque(), []
            while held or not q.empty():
                out.append(control.Controller._coalesce(q, held.popleft() if held else q.get(), held))
            self.assertEqual(out, [touches[0], touches[2], touches[3]])

    def test_finds_the_iphone_again_after_it_was_lost(self):
        lost, devices = [], []

        def native_device(on_lost):
            lost.append(on_lost)
            if len(lost) == 2:
                raise usb.UsbError("out of reach")
            d = mock.Mock(live=True)
            d.session.over_wifi = len(lost) > 1
            devices.append(d)
            return d

        ctrl = self.controller(native=native_device)
        with mock.patch.object(control, "RETRY_S", 0.01), mock.patch.object(usb, "connected_udids", return_value=set()):
            ctrl.start()
            self.until(lambda: ctrl.state == control.READY)
            self.assertTrue(ctrl.live)
            lost[0]()
            self.until(lambda: len(devices) == 2 and ctrl.state == control.READY)
            devices[0].close.assert_called_once()
            self.assertIn("Wi-Fi", ctrl.message)
            ctrl.touch(0.5, 0.5, "down")
            self.until(lambda: devices[1].touch.called)
            ctrl.stop()
            ctrl.wait_stopped(5)
        devices[1].close.assert_called_once()
        self.assertFalse(ctrl.live)

    def test_goes_over_to_the_cable_when_nothing_is_going_on(self):
        devices, asked, closing = [], [], []

        def native_device(on_lost):
            d = mock.Mock(live=True, touched=not devices)
            d.session.over_wifi, d.session.udid = not devices, "A"
            d.window_size.return_value = (400, 800)
            if not devices:
                d.close.side_effect = lambda: closing.append((ctrl.state, ctrl.message))
            devices.append(d)
            return d

        def ready(udid):
            asked.append(udid)
            if len(asked) == 1:
                ctrl.home()
            return True

        ctrl = self.controller(native=native_device)
        busy = [True]
        ctrl.in_use = lambda: busy[0]
        with mock.patch.object(control, "CABLE_S", 0.01), mock.patch.object(ctrl, "IDLE_CHECK", 0.02), \
                mock.patch.object(usb, "cable_ready", ready):
            ctrl.start()
            self.until(lambda: ctrl.state == control.READY)
            for change in (lambda: setattr(devices[0], "touched", False), lambda: busy.clear() or busy.append(False)):
                time.sleep(0.6)  # a finger is down; then something is being recorded
                self.assertEqual((len(devices), asked), (1, []))
                change()
            self.until(lambda: len(devices) == 2 and ctrl.state == control.READY)
            self.assertIn("USB", ctrl.message)
            devices[0].close.assert_called_once()
            time.sleep(0.6)
        self.assertEqual((len(devices), asked), (2, ["A", "A"]))  # on the cable it stays there
        devices[0].home.assert_called_once()  # asked for while the cable was being looked at
        self.assertEqual(closing, [(control.STARTING, control.MSG_CABLE)])

    def test_goes_over_to_wifi_as_soon_as_the_cable_is_out(self):
        devices, on_usb, seen = [], [{"A"}], []

        def native_device(on_lost):
            d = mock.Mock(live=True)
            d.session.over_wifi, d.session.udid = not on_usb[0], "A"
            devices.append(d)
            return d

        def look():
            seen.append(1)
            return set() if len(seen) == 3 else on_usb[0]  # one look that fails is not a pulled cable

        ctrl = self.controller(native=native_device)
        with mock.patch.object(control, "CABLE_S", 0.02), mock.patch.object(control, "RETRY_S", 60), \
                mock.patch.object(usb, "connected_udids", look):
            ctrl.start()
            self.until(lambda: len(seen) > 8)
            self.assertEqual((len(devices), ctrl.message), (1, "Connected over USB"))
            on_usb[0] = set()
            self.until(lambda: len(devices) == 2 and ctrl.state == control.READY)
            self.assertEqual(ctrl.message, "Connected over Wi-Fi")
            devices[0].close.assert_called_once()

    def test_an_iphone_on_the_cable_that_cannot_start_says_why(self):
        ctrl = self.controller(native=mock.Mock(side_effect=usb.UsbError("Turn on Developer Mode")))
        with mock.patch.object(usb, "connected_udids", return_value={"A"}):
            ctrl.start()
            self.until(lambda: ctrl.state == control.ERROR)
        self.assertEqual(ctrl.message, "Turn on Developer Mode")

    def test_older_iphones_still_use_webdriveragent(self):
        ctrl = self.controller(native=lambda on_lost: None)
        with mock.patch.object(ctrl, "_find_running", side_effect=WDAError("the old way")):
            ctrl.start()
            self.until(lambda: ctrl.state == control.ERROR)
        self.assertEqual(ctrl.message, "the old way")


class FilePageTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.inbox, self.got = Path(self.dir.name) / "in", []
        self.share = share.FileShare(self.inbox, self.got.append)
        self.url = urllib.parse.urlsplit(self.share.start("127.0.0.1"))
        self.addCleanup(self.share.stop)

    def ask(self, method, path, body=None):
        c = http.client.HTTPConnection(self.url.netloc, timeout=5)
        c.request(method, path, body)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data, r.headers

    def test_send_and_receive(self):
        file = Path(self.dir.name) / "Ảnh <1>.txt".replace("<1>", "&1")
        file.write_bytes(b"x" * 3_000_000)
        self.share.offer([file, self.dir.name])  # a folder is not offered
        status, page, _ = self.ask("GET", self.url.path)
        self.assertEqual((status, page.count(b'href="f/')), (200, 1))
        self.assertIn("Ảnh &amp;1.txt".encode(), page)
        status, data, headers = self.ask("GET", self.url.path + "f/0")
        self.assertEqual((status, data), (200, file.read_bytes()))
        self.assertIn(urllib.parse.quote("Ảnh &1.txt"), headers["Content-Disposition"])
        for _ in range(2):  # the same name twice: nothing is replaced
            self.assertEqual(self.ask("POST", self.url.path + "up?name=" + urllib.parse.quote("a b.jpg"), b"photo")[0], 200)
        for _ in range(100):
            if len(self.got) == 2:
                break
            time.sleep(0.01)
        self.assertEqual(sorted(p.name for p in self.inbox.iterdir()), ["a b (2).jpg", "a b.jpg"])

    @unittest.skipUnless(sys.platform == "win32", "a mark of Windows")
    def test_received_files_are_marked_as_from_elsewhere(self):
        self.ask("POST", self.url.path + "up?name=game.exe", b"MZ")
        self.assertIn("ZoneId=3", Path(f"{self.inbox / 'game.exe'}:Zone.Identifier").read_text())

    def test_a_stopped_page_takes_nothing_more(self):
        c = http.client.HTTPConnection(self.url.netloc, timeout=5)
        self.addCleanup(c.close)
        c.connect()
        time.sleep(0.2)  # accepted before the end
        self.share.stop()
        try:  # refused before the body is read: the answer may get lost
            c.request("POST", self.url.path + "up?name=late.txt", b"x")
            self.assertEqual(c.getresponse().status, 404)
        except ConnectionError:
            pass
        self.assertFalse(self.inbox.exists())

    def test_nobody_gets_in_without_the_address_or_out_of_the_folder(self):
        secret = Path(self.dir.name) / "secret.txt"
        secret.write_text("no")
        base = self.url.path
        for path in ("/", "/x/", base[:-1], base + "f/0", base + "f/../secret.txt", base + "f/-1", base + "f/%C2%B2"):
            self.assertEqual(self.ask("GET", path)[0], 404, path)
        self.assertEqual(self.ask("POST", "/up?name=a", b"x")[0], 404)
        self.ask("POST", base + "up?name=" + urllib.parse.quote("..\\..\\evil.txt"), b"x")
        self.ask("POST", base + "up?name=" + urllib.parse.quote("CON.txt"), b"x")
        self.assertEqual(sorted(p.name for p in Path(self.dir.name).iterdir()), ["in", "secret.txt"])
        self.assertEqual(sorted(p.name for p in self.inbox.iterdir()), ["_.._evil.txt", "_CON.txt"])
        for bad in ("a:b", "", ".", "nul", "x" * 400, "a\0b"):
            self.assertRegex(share.clean_name(bad), r'^[^\x00-\x1f<>:"/\\|?*]{1,150}$')
        self.assertEqual(share.clean_name("A\u0309nh.jpg"), "Ảnh.jpg")


if __name__ == "__main__":
    unittest.main()
