"""Window tests (offscreen Qt, no iPhone). Run:  python -m pytest tests"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import av  # noqa: E402
import numpy as np  # noqa: E402
from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QMenu  # noqa: E402

from iphone_mirror import ui  # noqa: E402
from iphone_mirror.config import Settings  # noqa: E402

app = QApplication.instance() or QApplication([])


class FakeReceiver:
    def __init__(self):
        img = np.zeros((128, 60, 3), dtype=np.uint8)
        img[:, :, 0] = 200
        self.decoder = SimpleNamespace(last_frame=av.VideoFrame.from_ndarray(img, format="rgb24"), target=None)
        self.recorder = None
        self.muted = False


class AskDeviceTest(unittest.TestCase):
    def setUp(self):
        self.win = make_window()
        self.win.rx = mock.Mock()

    def tearDown(self):
        # the closed box deletes itself from the event loop; let it, before the window goes away
        app.sendPostedEvents(None, QEvent.DeferredDelete)
        app.processEvents()

    def deny(self, device_id="AA:01", name="<b>Bad</b>"):
        self.win.on_event("device_denied", {"id": device_id, "name": name})
        return self.win._ask_box

    def click(self, box, text):
        next(b for b in box.buttons() if b.text() == text).click()

    def test_allow(self):
        state = self.win.state
        box = self.deny()
        self.assertEqual(box.textFormat(), Qt.PlainText)
        self.assertIn("<b>Bad</b>", box.text())
        self.assertIsNone(self.win.rx.allow_device.call_args)
        self.click(box, "Allow")
        self.win.rx.allow_device.assert_called_once_with("AA:01", "<b>Bad</b>")
        self.assertIsNone(self.win._ask_box)
        self.assertEqual(self.win.state, state)

    def test_refuse_once_is_enough(self):
        box = self.deny()
        self.assertIs(self.deny("AA:02"), box)  # one question at a time
        self.click(box, "Don't Allow")
        self.assertIsNone(self.deny())
        self.win.rx.allow_device.assert_not_called()
        box = self.deny("AA:02")
        box.close()  # closing the box is a no
        self.assertIsNone(self.deny("AA:02"))
        self.win.rx.allow_device.assert_not_called()
        self.assertIsNone(self.deny(""))  # without an ID there is nothing to allow

    def test_menu(self):
        self.win.settings["allowed_devices"] = {"AA:BB:CC:00:00:01": "Me & You"}
        menu = QMenu()
        actions = self.win._allowed_menu(menu).actions()
        self.assertEqual(actions[-1].text(), "Remove Me && You (00:01)")
        actions[-1].trigger()
        self.win.rx.forget_device.assert_called_once_with("AA:BB:CC:00:00:01")
        actions[0].trigger()
        self.win.rx.set_only_allowed.assert_called_once_with(True)


def make_window():
    tmp = tempfile.mkdtemp()
    win = ui.PhoneWindow(Settings(Path(tmp) / "s.json"), None)
    win.rx = FakeReceiver()
    win.on_frame(np.zeros((128, 60, 4), dtype=np.uint8), 60, 128)
    return win


class SendFilesTest(unittest.TestCase):
    def test_a_controlled_iphone_is_not_asked_to_scan(self):
        for live, words in ((False, "Scan with"), (True, "nothing to scan")):
            win = make_window()
            win.files, win.ctrl = mock.Mock(start=lambda address: "https://h/x"), mock.Mock()
            with mock.patch.object(ui, "default_address", lambda: "127.0.0.1"), \
                    mock.patch.object(win, "_live", lambda: live), mock.patch.object(win, "_show_qr") as qr:
                win.send_files()
            self.assertIn(words, qr.call_args.args[2])
            self.assertEqual(win.ctrl.open_url.called, live)


class ScreenshotTest(unittest.TestCase):
    def test_copy_to_clipboard(self):
        win = make_window()
        QApplication.clipboard().clear()
        QTest.keyClick(win, Qt.Key_S, Qt.ControlModifier | Qt.ShiftModifier)
        img = QApplication.clipboard().image()
        self.assertEqual((img.width(), img.height()), (60, 128))  # full-resolution frame, not the window

    def test_save_file(self):
        win = make_window()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ui.Path, "home", return_value=Path(d)):
            QTest.keyClick(win, Qt.Key_S, Qt.ControlModifier)
            files = list((Path(d) / "Pictures" / ui.APP_NAME).glob("*.png"))
        self.assertEqual(len(files), 1)

    def test_pixels_survive_padded_rows(self):
        """Widths whose rows ffmpeg pads (60, and iPhone sizes such as 886 and 1179) and one it does not (64)."""
        for w in (60, 64, 886, 1179):
            img = np.zeros((40, w, 3), dtype=np.uint8)
            img[:, -1] = (10, 200, 30)  # the last column shifts first when the row length is wrong
            img[-1, 0] = (250, 20, 40)
            win = make_window()
            win.rx.decoder.last_frame = av.VideoFrame.from_ndarray(img, format="rgb24")
            shot = win._frame_image()
            self.assertEqual((shot.width(), shot.height()), (w, 40))
            for x, y in ((w - 1, 0), (w - 1, 38), (0, 39), (0, 0)):
                got = shot.pixelColor(x, y)
                self.assertEqual((got.red(), got.green(), got.blue()), tuple(img[y, x]), (w, x, y))

    def test_failed_save_is_not_reported_as_saved(self):
        win = make_window()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ui.Path, "home", return_value=Path(d)), \
                mock.patch.object(ui.QImage, "save", return_value=False), \
                mock.patch.object(win, "_notify_saved") as saved, mock.patch.object(win, "_hint") as hint, \
                self.assertLogs("iphone_mirror.ui", "ERROR"):
            win.screenshot()
        saved.assert_not_called()
        hint.assert_called_once_with("Could not save the screenshot")

    def test_nothing_to_capture_without_a_frame(self):
        win = make_window()
        win.on_event("mirror_stopped", {})
        QApplication.clipboard().clear()
        win.copy_screenshot()
        self.assertTrue(QApplication.clipboard().image().isNull())
        self.assertIn("Nothing", win._bar_label())


class RecordingFailureTest(unittest.TestCase):
    def test_failed_encoder_stops_recording_and_tells_the_user(self):
        win = make_window()
        win._tray = None
        rx = win.rx
        rx.recorder = SimpleNamespace(alive=False, error="disk full", seconds=3.0)

        def stop_recording():
            rx.recorder = None
            return []

        rx.stop_recording = stop_recording
        win._rec_timer.start()
        win._rec_tick()
        self.assertIsNone(rx.recorder)
        self.assertFalse(win._rec_timer.isActive())
        self.assertIn("Recording failed: disk full", win._bar_label())


class FullScreenTest(unittest.TestCase):
    def test_f11_and_esc(self):
        win = make_window()
        win.show()
        normal = win.size()
        QTest.keyClick(win, Qt.Key_F11)
        app.processEvents()
        self.assertTrue(win.fullscreen)
        r = win.phone_rect()
        self.assertAlmostEqual(r.width() / r.height(), win.aspect, places=3)
        self.assertTrue(r.right() <= win.width() + 0.5 and r.bottom() <= win.height() + 0.5)
        self.assertEqual(win.rx.decoder.target, (round(r.width() * win.devicePixelRatioF()),
                                                 round(r.height() * win.devicePixelRatioF())))
        win.set_phone_height(400)  # ignored in full screen
        QTest.mouseMove(win, r.center().toPoint())
        self.assertFalse(win.hover)  # the bar is hidden away from the top...
        close = win._buttons()["close"].center().toPoint()
        with mock.patch.object(ui.QApplication, "quit") as quit_:
            QTest.mouseClick(win, Qt.LeftButton, pos=close)  # ...so its Close button is not there
            quit_.assert_not_called()
        QTest.mouseMove(win, close)
        self.assertTrue(win.hover)  # mouse at the top: bar shown
        win._show_front()  # e.g. from the tray: stays in full screen
        app.processEvents()
        self.assertTrue(win.isFullScreen())
        QTest.keyClick(win, Qt.Key_Escape)
        app.processEvents()
        self.assertFalse(win.fullscreen)
        self.assertEqual(win.size(), normal)
        win.close()


class WindowOptionsTest(unittest.TestCase):
    def test_keep_awake_only_while_mirroring(self):
        with mock.patch.object(ui, "keep_awake") as awake:
            win = make_window()  # make_window delivers a first frame: mirroring
            awake.assert_called_once_with(True)
            win.on_event("paused", {})  # iPhone locked: no frames, let the PC sleep
            awake.assert_called_with(False)
            win.on_frame(np.zeros((128, 60, 4), dtype=np.uint8), 60, 128)  # unlocked again
            awake.assert_called_with(True)
            win.on_event("mirror_stopped", {})
            awake.assert_called_with(False)
            awake.reset_mock()
            win.settings["keep_awake"] = False
            win.on_frame(np.zeros((128, 60, 4), dtype=np.uint8), 60, 128)
            awake.assert_not_called()  # disabled: no new request

    def test_opacity_is_applied_and_saved(self):
        win = make_window()
        win._set_opacity(0.5)
        self.assertAlmostEqual(win.windowOpacity(), 0.5, places=2)
        self.assertEqual(Settings(win.settings.path)["opacity"], 0.5)


class StreamInfoTest(unittest.TestCase):
    def test_ctrl_i_toggles_the_overlay(self):
        win = make_window()
        win.rx.decoder.decoded, win.rx.decoder.dropped = 42, 1
        QTest.keyClick(win, Qt.Key_I, Qt.ControlModifier)
        self.assertTrue(win.show_stats)
        lines = win._stats_lines()
        self.assertIn("Video  60x128", lines)
        self.assertIn("Decoded  42  dropped  1", lines)
        win.grab()  # paints the overlay without errors
        QTest.keyClick(win, Qt.Key_I, Qt.ControlModifier)
        self.assertFalse(win.show_stats)

    def test_quality_is_saved_for_the_next_connection(self):
        win = make_window()
        win._set_quality(1280, 720)
        win._set_quality(fps=30)
        s = Settings(win.settings.path)
        self.assertEqual((s["width"], s["height"], s["fps"]), (1280, 720, 30))
        self.assertIn("next time", win._bar_label())


class FrameDisplayTest(unittest.TestCase):
    def test_scaled_frame_is_shown_in_place(self):
        from av.video.reformatter import VideoReformatter

        from iphone_mirror.video import to_bgra

        win = make_window()
        # 61 px wide: ffmpeg pads the rows, so the array is a strided view, not a packed copy
        arr = to_bgra(win.rx.decoder.last_frame, (61, 130), VideoReformatter())
        self.assertEqual(arr.shape, (130, 61, 4))
        win.on_frame(arr, 60, 128)
        self.assertEqual((win.image.width(), win.image.height()), (61, 130))
        for x, y in ((0, 0), (60, 0), (0, 129), (60, 129)):  # a wrong row length would skew these
            c = win.image.pixelColor(x, y)
            self.assertEqual((c.red(), c.green(), c.blue()), (200, 0, 0), (x, y))

    def test_only_the_newest_frame_reaches_a_busy_window(self):
        bridge, got = ui.Bridge(), []
        bridge.frame.connect(lambda arr, w, h: got.append(arr))
        for i in range(3):  # three frames while the GUI thread is busy
            bridge.post_frame(i, 60, 128)
        app.processEvents()
        self.assertEqual(got, [2])
        bridge.post_frame(3, 60, 128)
        app.processEvents()
        self.assertEqual(got, [2, 3])

    def test_hidden_window_skips_scaling_and_catches_up_when_shown(self):
        win = make_window()
        win.show()
        self.assertTrue(win.rx.decoder.visible)
        win.hide()
        self.assertFalse(win.rx.decoder.visible)
        win.image = None
        win.on_frame(None, 60, 128)  # decoded while hidden: no pixels
        self.assertEqual(win.state, "mirroring")
        win.show()  # the last frame is scaled now
        self.assertEqual((win.image.width(), win.image.height()), win._target())
        win.close()

    def test_frame_decoded_just_before_the_window_showed_is_still_drawn(self):
        win = make_window()
        win.show()
        win.hide()
        win.on_event("mirror_stopped", {})
        win.on_event("connecting", {"name": "Test iPhone"})  # shows the window; nothing to scale yet
        self.assertTrue(win.isVisible())
        win.on_frame(None, 60, 128)  # the decoder still saw a hidden window for this frame
        self.assertEqual((win.image.width(), win.image.height()), win._target())
        win.close()

    def test_first_picture_and_stream_info_repaint_the_whole_window(self):
        win = make_window()
        frame = np.full((128, 60, 4), 255, dtype=np.uint8)
        with mock.patch.object(win, "update") as update:
            win.on_frame(frame, 60, 128)  # mirroring already: only the phone screen
            update.assert_called_once_with(win.phone_rect().toAlignedRect())
            update.reset_mock()
            win.on_event("paused", {})
            update.reset_mock()
            win.on_frame(frame, 60, 128)  # the state changes: everything
            update.assert_called_once_with()
            update.reset_mock()
            win.show_stats = True
            win.on_frame(frame, 60, 128)
            update.assert_called_once_with()

    def test_resize_scales_the_still_frame_again(self):
        win = make_window()
        win.show()
        win.set_phone_height(win.phone_h + 100)
        self.assertTrue(win._rescale_timer.isActive())
        win._rescale()
        self.assertEqual((win.image.width(), win.image.height()), win._target())
        win.close()

    def test_shadow_and_bezel_go_all_the_way_round(self):
        win = make_window()
        win.on_frame(np.full((128, 60, 4), 255, dtype=np.uint8), 60, 128)  # opaque, like a real frame
        img = win.grab().toImage()
        r = win.phone_rect().toAlignedRect()
        mid = r.center()
        for x, y in ((r.left() + 3, r.bottom() + 4), (r.right() - 3, r.bottom() + 4), (mid.x(), r.bottom() + 4),
                     (r.left() - 3, mid.y()), (r.right() + 3, mid.y()), (mid.x(), r.top() - 3)):
            self.assertGreater(img.pixelColor(x, y).alpha(), 0, (x, y))  # shadow
        self.assertLess(img.pixelColor(r.left() + 1, r.top() + 1).alpha(), 60)  # rounded corner: only shadow
        self.assertEqual(img.pixelColor(mid).alpha(), 255)


class FakeController:
    """Records the commands the window sends; always READY."""

    def __init__(self):
        self.calls = []
        self.active = True
        self.screen_aspect = None

    def snapshot(self):
        return ui.READY, "ready", 1

    def __getattr__(self, name):
        return lambda *a: self.calls.append((name, *a))


class ControlShortcutsTest(unittest.TestCase):
    def window(self):
        win = make_window()
        win.ctrl = FakeController()
        win.on_control(ui.READY, "ready")
        return win

    def test_keys_and_mouse_buttons(self):
        win = self.window()
        for key, mods in ((Qt.Key_N, Qt.ControlModifier), (Qt.Key_N, Qt.ControlModifier | Qt.ShiftModifier),
                          (Qt.Key_K, Qt.ControlModifier), (Qt.Key_L, Qt.ControlModifier),
                          (Qt.Key_B, Qt.ControlModifier)):
            QTest.keyClick(win, key, mods)
        QTest.mouseClick(win, Qt.MiddleButton, pos=win.phone_rect().center().toPoint())
        names = [c[0] for c in win.ctrl.calls]
        self.assertEqual(names, ["notification_center", "control_center", "spotlight", "lock", "back", "home"])

    def test_quick_middle_clicks_are_two_home_presses(self):
        win = self.window()
        pos = win.phone_rect().center().toPoint()
        QTest.mouseClick(win, Qt.MiddleButton, pos=pos)  # Windows: press, release,
        QTest.mouseDClick(win, Qt.MiddleButton, pos=pos)  # then a double-click event for the 2nd press
        self.assertEqual([c[0] for c in win.ctrl.calls], ["home", "home"])

    def test_input_method_text_is_typed(self):
        from PySide6.QtGui import QInputMethodEvent

        win = self.window()
        self.assertTrue(win.testAttribute(Qt.WA_InputMethodEnabled))
        self.assertTrue(win.inputMethodQuery(Qt.ImEnabled))
        preview = QInputMethodEvent("vie", [])  # still composing: nothing is sent
        QApplication.sendEvent(win, preview)
        commit = QInputMethodEvent()
        commit.setCommitString("Việt Nam")
        QApplication.sendEvent(win, commit)
        win._flush_type()
        self.assertEqual(win.ctrl.calls, [("type_text", "Việt Nam")])
        win.ctrl.snapshot = lambda: (ui.OFF, "", 2)  # control off: the IME is not used for the window
        win.on_control(ui.OFF, "")
        self.assertFalse(win.testAttribute(Qt.WA_InputMethodEnabled))

    def test_composing_word_goes_out_before_a_tap(self):
        from PySide6.QtGui import QInputMethodEvent

        win = self.window()
        QApplication.sendEvent(win, QInputMethodEvent("xin", []))  # still composing
        with mock.patch.object(ui.QGuiApplication, "inputMethod") as im:
            QTest.mousePress(win, Qt.LeftButton, pos=win.phone_rect().center().toPoint())
            im.return_value.reset.assert_called_once()
        self.assertEqual(win.ctrl.calls, [("type_text", "xin")])  # sent before the tap
        commit = QInputMethodEvent()
        commit.setCommitString("xin")  # Windows commits the reset composition: not typed twice
        QApplication.sendEvent(win, commit)
        win._flush_type()
        self.assertEqual(win.ctrl.calls, [("type_text", "xin")])
        QTest.mouseRelease(win, Qt.LeftButton, pos=win.phone_rect().center().toPoint())
        win._flush_tap()
        self.assertEqual([c[0] for c in win.ctrl.calls], ["type_text", "tap"])

    def test_unikey_style_unicode_keys_and_backspace(self):
        win = self.window()
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QKeyEvent

        QTest.keyClicks(win, "vie")  # Unikey: plain keys, then Backspace + the composed letter
        QTest.keyClick(win, Qt.Key_Backspace)
        # (QTest.keyClicks crashes the interpreter on characters outside Latin-1: send the event)
        QApplication.sendEvent(win, QKeyEvent(QEvent.KeyPress, 0, Qt.NoModifier, "ệ"))
        win._flush_type()
        self.assertEqual(win.ctrl.calls, [("type_text", "vie\bệ")])

    def test_paste_types_the_clipboard(self):
        win = self.window()
        QApplication.clipboard().setText("xin chào")
        QTest.keyClick(win, Qt.Key_V, Qt.ControlModifier)
        self.assertIn(("type_text", "xin chào"), win.ctrl.calls)

    def test_paste_is_limited(self):
        win = self.window()
        QApplication.clipboard().setText("a" * (ui.PASTE_MAX + 50))
        win._paste()
        self.assertEqual(len(win.ctrl.calls[-1][1]), ui.PASTE_MAX)


class FingersTest(unittest.TestCase):
    def window(self, live=True):
        win = make_window()
        win.ctrl = FakeController()
        win.ctrl.live = live
        win.on_control(ui.READY, "ready")
        win.show()
        self.addCleanup(win.hide)
        return win

    def at(self, win, x, y):
        r = win.phone_rect()
        return ui.QPointF(r.x() + x * r.width(), r.y() + y * r.height()).toPoint()

    def sent(self, win):
        return [([(n, round(x, 1), round(y, 1), down) for n, x, y, down in points], phase)
                for name, points, phase in win.ctrl.calls if name == "touches"]

    def drag(self, win, a, b, mods):
        QTest.mousePress(win, Qt.LeftButton, mods, self.at(win, *a))
        QTest.mouseMove(win, self.at(win, *b))
        win.grab()  # both fingers are drawn
        QTest.mouseRelease(win, Qt.LeftButton, mods, self.at(win, *b))

    def test_ctrl_drag_is_two_fingers(self):
        win = self.window()
        self.drag(win, (0.4, 0.4), (0.1, 0.2), Qt.ControlModifier)
        self.assertEqual(self.sent(win), [
            ([(0, 0.4, 0.4, True), (1, 0.6, 0.6, True)], "change"),
            ([(0, 0.1, 0.2, True), (1, 0.9, 0.8, True)], "move"),
            ([(0, 0.1, 0.2, False), (1, 0.9, 0.8, False)], "change"),
        ])
        self.assertEqual(len(win.ctrl.calls), 3)
        win.ctrl.calls.clear()
        self.drag(win, (0.4, 0.4), (0.1, 0.2), Qt.NoModifier)
        self.assertEqual([(c[0], c[-1]) for c in win.ctrl.calls], [("touch", "down"), ("touch", "move"), ("touch", "up")])

    def test_ctrl_drag_goes_out_whole_without_a_live_screen(self):
        win = self.window(live=False)
        self.drag(win, (0.4, 0.4), (0.1, 0.2), Qt.ControlModifier)
        (name, *way, _), = win.ctrl.calls
        self.assertEqual((name, [round(v, 1) for v in way]), ("pinch", [0.4, 0.4, 0.1, 0.2]))
        self.assertIsNone(win._g)

    def test_fingers_on_the_touch_screen_go_to_the_iphone(self):
        win, screen = self.window(), QTest.createTouchDevice()
        QTest.touchEvent(win, screen).press(7, self.at(win, 0.3, 0.3), win).commit()
        QTest.touchEvent(win, screen).stationary(7).press(8, self.at(win, 0.7, 0.7), win).commit()
        QTest.touchEvent(win, screen).move(7, self.at(win, 0.2, 0.2), win).move(8, self.at(win, 0.8, 0.8), win).commit()
        win.grab()
        QTest.touchEvent(win, screen).release(7, self.at(win, 0.2, 0.2), win).stationary(8).commit()
        QTest.touchEvent(win, screen).press(9, self.at(win, 0.5, 0.5), win).stationary(8).commit()
        QTest.touchEvent(win, screen).release(8, self.at(win, 0.8, 0.8), win).release(9, self.at(win, 0.5, 0.5), win).commit()
        sent = [(sorted(points), phase) for points, phase in self.sent(win)]
        self.assertEqual(sent, [
            ([(0, 0.3, 0.3, True)], "change"),
            ([(0, 0.3, 0.3, True), (1, 0.7, 0.7, True)], "change"),
            ([(0, 0.2, 0.2, True), (1, 0.8, 0.8, True)], "move"),
            ([(0, 0.2, 0.2, False), (1, 0.8, 0.8, True)], "change"),
            ([(0, 0.5, 0.5, True), (1, 0.8, 0.8, True)], "change"),  # the free number is used again
            ([(0, 0.5, 0.5, False), (1, 0.8, 0.8, False)], "change"),
        ])
        self.assertEqual({c[0] for c in win.ctrl.calls}, {"touches"})  # and no mouse besides
        self.assertEqual(win._fingers, {})

    def test_fingers_are_lifted_when_the_picture_ends(self):
        win, screen = self.window(), QTest.createTouchDevice()
        win.rx.advertised = True
        QTest.touchEvent(win, screen).press(1, self.at(win, 0.3, 0.3), win).commit()
        win.on_event("mirror_stopped", {})
        self.assertEqual(self.sent(win)[-1], ([(0, 0.3, 0.3, False)], "change"))
        n = len(win.ctrl.calls)
        QTest.touchEvent(win, screen).release(1, self.at(win, 0.3, 0.3), win).commit()
        self.assertEqual(len(win.ctrl.calls), n)

    def test_a_finger_is_the_mouse_where_nothing_is_live(self):
        win, screen = self.window(live=False), QTest.createTouchDevice()
        QTest.touchEvent(win, screen).press(1, self.at(win, 0.3, 0.3), win).commit()
        QTest.touchEvent(win, screen).move(1, self.at(win, 0.3, 0.7), win).commit()
        QTest.touchEvent(win, screen).release(1, self.at(win, 0.3, 0.7), win).commit()
        self.assertEqual([c[0] for c in win.ctrl.calls], ["swipe"])


def wait_until(predicate, timeout=10.0):
    import time

    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()
    return predicate()


class SetupWindowTest(unittest.TestCase):
    def report(self, failing=None):
        from iphone_mirror.control import setup

        steps = [setup.Step(k, setup.OK, "fine") for k in setup.TITLES]
        r = setup.Report(steps, device={"ProductVersion": "18.1"}, udid="U1", bundle="b")
        r.step("start").state = setup.TODO
        if failing:
            key, action = failing
            r.step(key).state, r.step(key).actions = setup.FAIL, [action]
            for later in list(setup.TITLES)[list(setup.TITLES).index(key) + 1:]:
                r.step(later).state = setup.TODO
        r.step("start").actions = [setup.A_START] if r.ready else []
        return r

    def open(self, report, **kw):
        from iphone_mirror import setup_window

        p = mock.patch.object(setup_window.setup, "check", return_value=report)
        p.start()
        self.addCleanup(p.stop)
        w = setup_window.SetupWindow(**kw)
        w.show()
        self.assertTrue(wait_until(lambda: w.report is not None))
        self.addCleanup(w.close)
        return w

    def buttons(self, w):
        from PySide6.QtWidgets import QPushButton

        return {b.text(): b for b in w.findChildren(QPushButton) if b.isVisibleTo(w)}

    def test_ready_offers_turn_on_control(self):
        started = []
        w = self.open(self.report(), start_control=lambda: started.append(1))
        self.assertIn("Everything is set up", w.status.text())
        self.buttons(w)["Turn on control"].click()
        self.assertEqual(started, [1])
        self.assertFalse(w.isVisible())

    def test_failed_step_shows_its_fix_and_runs_it_in_the_background(self):
        from iphone_mirror import setup_window
        from iphone_mirror.control import setup

        w = self.open(self.report(("wda", setup.A_GET_WDA)))
        self.assertIn("Next: WebDriverAgent installed", w.status.text())
        self.assertNotIn("Turn on control", self.buttons(w))
        with mock.patch.object(setup_window.usb, "download_wda_ipa", return_value=Path("C:/x/WDA.ipa")), \
                mock.patch.object(setup_window, "_show_in_explorer") as explorer:
            self.buttons(w)["Download WebDriverAgent"].click()
            self.assertTrue(wait_until(lambda: "Saved" in w.note.text()))
        explorer.assert_called_once()
        self.assertIsNone(w._busy)

    def test_an_unexpected_action_error_is_reported_and_kept(self):
        from iphone_mirror import setup_window
        from iphone_mirror.control import setup

        w = self.open(self.report(("wda", setup.A_GET_WDA)))
        with mock.patch.object(setup_window.usb, "download_wda_ipa", side_effect=ValueError("Bad CRC-32")):
            self.buttons(w)["Download WebDriverAgent"].click()
            self.assertTrue(wait_until(lambda: w._busy is None))
        self.assertIn("Bad CRC-32", w.note.text())
        w._on_checked(self.report(("wda", setup.A_GET_WDA)))  # later checks keep the message
        self.assertTrue(w.note.isVisible())
        self.assertIn("Bad CRC-32", w.note.text())

    def test_esc_stops_the_periodic_checks(self):
        from PySide6.QtCore import Qt as QtNS

        w = self.open(self.report())
        self.assertTrue(w._timer.isActive())
        QTest.keyClick(w, QtNS.Key_Escape)
        self.assertFalse(w.isVisible())
        self.assertFalse(w._timer.isActive())
        self.assertTrue(w._stop.is_set())

    def test_control_ready_warns_about_expiry(self):
        win = make_window()
        win._tray = None
        win.ctrl = FakeController()
        with mock.patch("iphone_mirror.control.setup.expiry_warning", return_value="WebDriverAgent expires in about 5 hours."):
            win.on_control(ui.READY, "ready")
            self.assertTrue(wait_until(lambda: "expires" in win._bar_label()))


class TrayStartTest(unittest.TestCase):
    def test_hidden_window_shows_when_an_iphone_connects(self):
        win = make_window()
        self.assertFalse(win.isVisible())
        win.on_event("connecting", {"name": "Test iPhone", "ip": "192.168.1.5"})
        self.assertTrue(win.isVisible())
        win.close()

    def test_autostart_registry_round_trip_with_a_unicode_path(self):
        from iphone_mirror import autostart

        name = "PocketPane-test"
        moved = Path("C:/Users/Phương/Ứng dụng/pocketpane")
        try:
            with mock.patch.object(autostart, "ROOT", moved):
                self.assertTrue(autostart.set_enabled(True, name))
                self.assertIn("Phương\\Ứng dụng\\pocketpane\\pocketpane.pyw", autostart.current(name))
            autostart.refresh(name)  # the folder "moved" back: the command follows it
            self.assertEqual(autostart.current(name), autostart.command())
            self.assertFalse(autostart.set_enabled(False, name))
            self.assertIsNone(autostart.current(name))
        finally:
            autostart.set_enabled(False, name)

    def test_launcher_runs_from_another_folder(self):
        import subprocess

        root = Path(__file__).resolve().parent.parent
        out = subprocess.run([sys.executable, str(root / "pocketpane.pyw"), "--help"], cwd=tempfile.gettempdir(),
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("--tray", out.stdout)


if __name__ == "__main__":
    unittest.main()
