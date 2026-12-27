"""Smaller bugs that testers reported (December 2026). No iPhone needed. Run:  python -m pytest tests"""
import json
import os
import queue
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import av  # noqa: E402
import numpy as np  # noqa: E402
from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QInputMethodEvent, QWheelEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from iphone_mirror import ai, airplay, config, discovery, record, ui, video  # noqa: E402
from iphone_mirror.control import READY, backend, usb  # noqa: E402
from iphone_mirror.control.wda import WDAError  # noqa: E402
from iphone_mirror.remote import server, targets  # noqa: E402

app = QApplication.instance() or QApplication([])
WINDOWS = []  # see test_ui.py


def h264(count=1, size=(64, 128)):
    enc = av.CodecContext.create("libx264", "w")
    enc.width, enc.height, enc.pix_fmt, enc.framerate = *size, "yuv420p", 30
    enc.options = {"preset": "ultrafast", "tune": "zerolatency"}
    out = []
    for i in range(count):
        f = av.VideoFrame.from_ndarray(np.full((size[1], size[0], 3), 9 * i, np.uint8), format="rgb24").reformat(format="yuv420p")
        f.pts = i
        out += [bytes(p) for p in enc.encode(f)]
    return out


def wait_for(what, timeout=5):
    end = time.monotonic() + timeout
    while not what() and time.monotonic() < end:
        time.sleep(0.01)
    return what()


class AfterTheStreamTest(unittest.TestCase):
    def test_the_last_picture_does_not_come_back(self):
        """A frame that is being scaled when mirroring stops must not be shown after that."""
        shown, scaling, go_on = [], threading.Event(), threading.Event()
        real = video.to_bgra

        def slow(*args):
            scaling.set()
            go_on.wait(5)
            return real(*args)

        rx = airplay.Receiver(config.Settings(Path(tempfile.mkdtemp()) / "s.json"),
                              lambda *a: shown.append("picture"), lambda e, info: shown.append(e))
        conn = rx._mirror_owner = SimpleNamespace(mirror=None)
        rx.decoder.start()
        self.addCleanup(rx.decoder.stop)
        rx.decoder.reset()
        with mock.patch.object(video, "to_bgra", slow):
            rx.decoder.submit(h264()[0])
            self.assertTrue(scaling.wait(5))
            self.assertTrue(rx.release_mirror(conn))
            rx.emit("mirror_stopped")
            go_on.set()
            time.sleep(0.2)
            self.assertEqual(shown, ["mirror_stopped"])
            self.assertIsNone(rx.decoder.last_frame)
            rx.decoder.reset()
            rx.decoder.submit(h264()[0])  # the next one is shown
            self.assertTrue(wait_for(lambda: shown[-1] == "picture"))

    def test_a_new_stream_is_noticed_when_the_queue_is_full(self):
        d = video.VideoDecoder(lambda *a: None)
        for _ in range(d.q.maxsize + 5):
            d.submit(b"old")
        d.reset("hevc")
        self.assertEqual(d.q.get_nowait()[1], "hevc")
        self.assertRaises(queue.Empty, d.q.get_nowait)  # nothing of the old one is worked through first


class WindowTest(unittest.TestCase):
    def setUp(self):
        settings = config.Settings(Path(tempfile.mkdtemp()) / "s.json")
        settings["language"] = "en"
        win = self.win = ui.PhoneWindow(settings, None)
        WINDOWS.append(win)
        win.rx = mock.Mock(recorder=None, muted=False, mirror_name=None)
        win.rx.decoder = SimpleNamespace(last_frame=None, target=None)
        win.ctrl = mock.Mock(live=False, phone_name=None, screen_aspect=None)
        win.control_state = READY
        self.show(60, 128)

    def show(self, w, h):
        self.win.on_frame(np.zeros((h, w, 4), dtype=np.uint8), w, h)

    def test_what_was_not_sent_is_forgotten_when_mirroring_stops(self):
        win = self.win
        at = win.phone_rect().center()
        win.wheelEvent(QWheelEvent(at, QPointF(win.mapToGlobal(at.toPoint())), QPoint(), QPoint(0, 120), Qt.NoButton,
                                   Qt.NoModifier, Qt.NoScrollPhase, False))
        win.inputMethodEvent(QInputMethodEvent("Phường", []))
        win._type("a")
        self.assertTrue(win._wheel_timer.isActive() and win._type_timer.isActive() and win._preedit)
        win.on_event("mirror_stopped", {})
        end = time.monotonic() + 0.4
        while time.monotonic() < end:
            app.processEvents()
        self.show(60, 128)  # the next session: its first touch sends what is being written
        win._commit_composition()
        win.ctrl.scroll.assert_not_called()
        win.ctrl.type_text.assert_not_called()

    def test_the_picture_stays_when_the_direct_connection_takes_over(self):
        win = self.win
        win.on_event("mirror_stopped", {"live": True})
        self.assertIsNotNone(win.image)
        self.assertTrue(win._handover.isActive())
        self.show(60, 128)
        self.assertEqual((win.state, win._handover.isActive()), ("mirroring", False))
        win.on_event("mirror_stopped", {"live": True})
        win._no_handover()  # nothing came
        self.assertEqual((win.state, win.image), ("waiting", None))

    def test_the_buttons_stay_on_the_screen_when_the_iphone_is_turned(self):
        area = self.win.screen().availableGeometry()
        self.win.set_phone_height(400)
        self.win.move(area.right() - self.win.width(), area.bottom() - self.win.height())
        for size in ((128, 60), (60, 128), (128, 60)):
            self.show(*size)
            self.assertTrue(area.contains(self.win.geometry()), (size, self.win.geometry(), area))


class RecordingTest(unittest.TestCase):
    def test_a_turned_picture_is_recorded_turned(self):
        img = np.zeros((96, 192, 3), np.uint8)
        img[:, :96] = 255  # white on the left
        frame = av.VideoFrame.from_ndarray(img, format="rgb24")
        for turn, size, white in ((0, (192, 96), (48, 20)), (90, (96, 192), (48, 20)), (180, (192, 96), (48, 170)),
                                  (270, (96, 192), (48, 170))):
            with self.subTest(turn), tempfile.TemporaryDirectory() as d:
                rec = record.Recorder(Path(d), audio=False)
                rec.video(frame, turn)
                with av.open(str(rec.stop()[0])) as f:
                    got = next(f.decode(video=0)).to_ndarray(format="gray")
                self.assertEqual(got.shape[::-1], size)
                # clockwise: what was on the left is at the top after 90, on the right after 180, at the bottom after 270
                self.assertGreater(got[white[0] if turn % 180 == 0 else white[1], white[1] if turn % 180 == 0 else white[0]], 200)
                self.assertLess(got.mean(), 160)

    def test_30_fps_that_come_a_little_early_are_all_kept(self):
        with mock.patch.object(record.threading.Thread, "start"), mock.patch.object(record.time, "perf_counter") as clock:
            clock.return_value = 100.0
            for ms, frames, least, most in ((33.3, 60, 57, 60), (1000 / 60, 120, 58, 61), (40, 50, 50, 50), (1, 1000, 29, 32)):
                rec = record.Recorder(Path("."), audio=False)
                for i in range(frames):
                    clock.return_value = 100 + i * ms / 1000
                    rec.video(object())
                self.assertTrue(least <= rec._q.qsize() + rec.dropped <= most, (ms, rec._q.qsize(), rec.dropped))


class NameAndSettingsTest(unittest.TestCase):
    LONG = "Phòng họp kỹ thuật tại Thành phố Hồ Chí Minh"

    def test_a_long_name_is_cut_so_that_the_iphone_finds_the_pc(self):
        from zeroconf import ServiceInfo
        short = discovery.fit_name(self.LONG)
        self.assertTrue(self.LONG.startswith(short) and len(short) > 30, short)
        for service in (short, "AABBCCDDEEFF@" + short):
            self.assertLessEqual(len(service.encode()), 63)
        ServiceInfo("_raop._tcp.local.", f"AABBCCDDEEFF@{short}._raop._tcp.local.", port=1)
        self.assertEqual(discovery.fit_name("PC Phòng họp"), "PC Phòng họp")
        rx = airplay.Receiver(config.Settings(Path(tempfile.mkdtemp()) / "s.json"), None, None)
        rx.rename(self.LONG)
        self.assertEqual(rx.settings["name"], short)  # the user sees what the iPhone shows

    def test_one_wrong_value_does_not_cost_the_others(self):
        path = Path(tempfile.mkdtemp()) / "s.json"
        good = config.Settings(path, "PC").data
        text = json.dumps({**good, "license": "KEY", "fps": "sixty", "width": True, "allowed_devices": [], "opacity": 1,
                           "x": 5, "from_a_newer_version": 7})
        path.write_text(text, "utf-8")
        s = config.Settings(path, "PC")
        self.assertEqual((s["license"], s["fps"], s["width"], s["allowed_devices"], s["opacity"], s["x"]),
                         ("KEY", 60, 1920, {}, 1, 5))
        self.assertEqual((s["ed25519_seed"], s["mac"], s["from_a_newer_version"]), (good["ed25519_seed"], good["mac"], 7))
        self.assertEqual(path.with_name("s.json.broken").read_text("utf-8"), text)
        path.write_text(json.dumps({**good, "mac": "xyz"}), "utf-8")
        self.assertEqual(len(config.Settings(path, "PC").mac_bytes), 6)


def source(count, last="Loading"):
    rows = "".join(f'<XCUIElementTypeCell label="Row {i}" x="0" y="{i}" width="9" height="9"/>' for i in range(count))
    return f'<A>{rows}<XCUIElementTypeButton label="{last}" x="0" y="0" width="9" height="9"/></A>'


class WebDriverAgentTest(unittest.TestCase):
    def setUp(self):
        self.s = backend.WdaBackendSession("U")
        self.s._wda = mock.Mock(lost=False, base="http://127.0.0.1:1")

    def screen(self, xml):
        self.s._wda._request.return_value = {"value": xml}

    def test_a_button_far_down_has_not_disappeared(self):
        self.screen(source(250))
        self.assertTrue(self.s.wait_for(text="Loading")["ok"])
        for xml in (source(250), "<broken", ""):
            self.screen(xml)
            with self.assertRaises(WDAError):
                self.s.wait_for(text="Loading", state="disappeared", timeout=0.5)
        self.screen(source(250, "Done"))
        self.assertTrue(self.s.wait_for(text="Loading", state="disappeared")["ok"])
        self.assertEqual(self.s.list_elements(limit=9).truncated, "limit")
        self.assertIsNone(self.s.list_elements(limit=251).truncated)

    def test_it_connects_again_after_webdriveragent_has_ended(self):
        old = self.s._wda
        with mock.patch.object(usb, "wda_ready", return_value=True) as ready:
            self.s.connect()
            self.assertFalse(ready.called)  # all is well: nothing is asked
            old.lost = True
            self.s.connect()  # it answers again
        self.assertIs(self.s._wda, old)
        with mock.patch.object(usb, "wda_ready", return_value=False), \
                mock.patch.object(usb, "list_devices", return_value=[{"Identifier": "U"}]), \
                mock.patch.object(usb, "UsbSession") as session, mock.patch.object(backend, "WDA") as new:
            session.return_value.udid, session.return_value.device = "U", {}
            self.s.connect()
            self.assertIs(self.s._wda, new.return_value)
            new.return_value.lost = False
            session.return_value.check.side_effect = usb.UsbError("WebDriverAgent stopped")  # its process has ended
            self.s.connect()
            self.assertEqual(session.call_count, 2)
        old.close.assert_called_once()


class SmallThingsTest(unittest.TestCase):
    def test_not_every_auth_means_signed_out(self):
        for text, out in (("The author of this note is unknown", False), ("No such authority", False),
                          ("Invalid API key · Please run /login", True), ("authentication_error", True),
                          ("OAuth token has expired", True), ("401 Unauthorized", True), ("auth", True)):
            a = ai.Assistant(Path(tempfile.mkdtemp()))
            a.busy, a._model, said = True, "haiku", []
            a.done.connect(lambda words, ok: said.append(words))
            a._result(text, False)
            self.assertEqual(said[0] == ai.signed_out(ai.CLAUDE), out, text)

    def test_a_long_drag_while_the_iphone_is_busy_does_not_end_the_session(self):
        r = server.Remote(targets.Phone(lambda: None, None), None)
        me, other = object(), object()
        r._wait_turn(me, ["pd", 0, 0])
        for i in range(server.MAX_WAITING * 4):
            r._wait_turn(me, ["pm", i, 0])
        r._wait_turn(me, ["pu", 1, 1])
        r._wait_turn(other, ["pm", 5, 5])
        r._cut += 1
        r._wait_turn(other, ["pm", 6, 6])
        self.assertEqual([i[1] for i in r._inputs.queue],
                         [["pd", 0, 0], ["pm", server.MAX_WAITING * 4 - 1, 0], ["pu", 1, 1], ["pm", 5, 5], ["pm", 6, 6]])

    def test_the_built_app_has_the_licenses(self):
        spec = (Path(__file__).resolve().parent.parent / "pocketpane.spec").read_text("utf-8")
        self.assertIn('("LICENSE", "."), ("licenses", "licenses")', spec)


if __name__ == "__main__":
    unittest.main()
