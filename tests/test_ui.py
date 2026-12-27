"""Window tests (offscreen Qt, no iPhone). Run:  python -m pytest tests"""
import json
import os
import sys
import tempfile
import time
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
WINDOWS = []  # kept, as in the app: Qt crashes when a window is garbage collected at a bad moment, or on another thread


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

    def test_the_code_for_a_new_iphone(self):
        self.win.on_event("pin", {"code": "0427", "seconds": 120})
        self.assertIn("0427", self.win._pin_box.text())
        self.win.on_event("pin", {"code": ""})  # it was typed
        self.assertIsNone(self.win._pin_box)
        self.win.rx.cancel_pin.assert_not_called()
        self.win.on_event("pin", {"code": "1111", "seconds": 120})
        self.click(self.win._pin_box, "Cancel")
        self.win.rx.cancel_pin.assert_called_once()
        self.assertIsNone(self.win._pin_box)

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
    settings = Settings(Path(tmp) / "s.json")
    settings["language"] = "en"
    win = ui.PhoneWindow(settings, None)
    WINDOWS.append(win)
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


class PhoneNoticeTest(unittest.TestCase):
    def test_the_menu_turns_them_on_and_off_and_a_click_shows_the_window(self):
        win = make_window()
        win._tray = mock.Mock()
        win.ctrl = mock.Mock(live=True)
        win.ctrl.snapshot.return_value = (ui.READY, "", 1)
        win.on_control(ui.READY, "")
        with mock.patch.object(ui.toast, "show") as show, mock.patch.object(win, "_show_front") as front, \
                mock.patch.object(win, "_open_saved_folder") as folder:
            win.ctrl.wda.notices("ZALO", "Done.")  # not translated: it is not a text of this app
            QApplication.processEvents()
            self.assertEqual(show.call_args.args[:2], ("ZALO", "Done."))
            win._notify_saved("Saved", "C:/x/y.png")
            show.call_args_list[0].args[2]()  # each notification does its own
            self.assertEqual((front.call_count, folder.call_count), (1, 0))
            show.call_args_list[1].args[2]()
            self.assertEqual((front.call_count, folder.call_count), (1, 1))
            win._tray.showMessage.assert_not_called()
            show.side_effect = ImportError
            win.ctrl.wda.notices("ZALO", "Hi")
            QApplication.processEvents()
            self.assertEqual(win._tray.showMessage.call_args.args[:2], ("ZALO", "Hi"))
            win._clicked()
            self.assertEqual(front.call_count, 2)
        with mock.patch.object(win.settings, "save", create=True):
            win._toggle_notifications()
            self.assertIsNone(win.ctrl.wda.notices)
            win._toggle_notifications()
        self.assertIsNotNone(win.ctrl.wda.notices)


class CameraOpenedTest(unittest.TestCase):
    def test_the_control_ends_unless_it_was_opened_from_here(self):
        win = make_window()
        win.ctrl = mock.Mock(live=True, used=0.0)
        win.ctrl.snapshot.return_value = (ui.READY, "", 1)
        win.on_control(ui.READY, "")
        opened = win.ctrl.wda.camera_opened
        with mock.patch.object(win.settings, "save", create=True):
            win._toggle_camera_lets_go()
            opened()
            win._toggle_camera_lets_go()
        win.ctrl.used = time.monotonic()  # a click on this PC opened it
        opened()
        win.ctrl.stop.assert_not_called()
        win.ctrl.used = 0.0
        opened()
        win.ctrl.stop.assert_called_once()
        self.assertIn("Camera", win._bar_label())


class OtherPhoneTest(unittest.TestCase):
    """The window shows one iPhone over AirPlay while another one is controlled."""

    def window(self, shown, controlled):
        win = make_window()
        win.rx.mirror_name = shown
        win.ctrl = mock.Mock(live=True, phone_name=controlled, message="")
        win.ctrl.snapshot.return_value = (ui.READY, "", 1)
        win.on_control(ui.READY, "")
        return win

    def click(self, win):
        QTest.mouseClick(win, Qt.LeftButton, pos=win.phone_rect().center().toPoint())
        QTest.keyClick(win, Qt.Key_Left)
        win._phone("home")
        return win.ctrl.touch.called, win.ctrl.keys.called, win.ctrl.home.called

    def test_input_only_goes_to_the_iphone_that_is_shown(self):
        for shown, controlled, goes in (("B", "A", False), ("A", "A", True), (None, "A", True), ("B", None, True),
                                        ("Phương  X", "Phu\u031bo\u031bng X", True)):
            with self.subTest(shown=shown, controlled=controlled):
                self.assertEqual(self.click(self.window(shown, controlled)), (goes,) * 3)

    def test_says_why_and_lifts_the_finger(self):
        win = self.window(None, "A")
        win._gesture_begin(win.phone_rect().center())
        win.rx.mirror_name = "B"
        win.on_event("format", {"width": 60, "height": 128})
        self.assertEqual(win.ctrl.touch.call_args.args[2], "up")
        self.assertIsNone(win._g)
        self.assertIn("connected to A", win._bar_label())

    def test_the_name_changes_back(self):
        win = self.window(None, "A")
        win.client = "B"
        win.on_event("source", {"name": "A"})
        self.assertEqual(win.client, "A")


class RecordingFailureTest(unittest.TestCase):
    def test_an_unfinished_file_is_not_called_saved(self):
        win = make_window()
        win._tray = None
        win.rx.recorder = rec = SimpleNamespace(alive=True, error=None, seconds=3.0)

        def stop_recording():
            win.rx.recorder, rec.error = None, "disk full"  # it shows only at the end
            return [Path(tempfile.gettempdir()) / "x.mp4"]

        win.rx.stop_recording = stop_recording
        win._toggle_recording()
        self.assertIn("Recording failed: disk full", win._bar_label())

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
        self.assertLess(img.pixelColor(r.left() + 1, r.top() + 1).alpha(), 180)  # rounded corner: only glass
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


class DockTest(unittest.TestCase):
    window, at = FingersTest.window, FingersTest.at

    def test_a_drag_from_the_rim_starts_on_the_edge(self):
        for live in (True, False):
            win = self.window(live)
            r = win.phone_rect()
            for start, end, first in (
                (ui.QPointF(r.center().x(), r.bottom() + 12), (0.5, 0.4), (0.5, 1.0)),
                (ui.QPointF(r.left() - 12, r.center().y()), (0.6, 0.5), (0.0, 0.5)),
                (ui.QPointF(r.right() + 12, r.center().y()), (0.4, 0.5), (1.0, 0.5)),
            ):
                win.ctrl.calls.clear()
                pos = win.pos()
                QTest.mousePress(win, Qt.LeftButton, Qt.NoModifier, start.toPoint())
                self.assertEqual(win.ctrl.calls, [])  # not before it moves
                QTest.mouseMove(win, self.at(win, *end))
                QTest.mouseRelease(win, Qt.LeftButton, Qt.NoModifier, self.at(win, *end))
                name, x, y, *_ = win.ctrl.calls[0]
                self.assertEqual((name, round(x, 1), round(y, 1)), ("touch" if live else "swipe", *first))
                self.assertEqual(len(win.ctrl.calls), 3 if live else 1)
                self.assertEqual(win.pos(), pos)

    def test_a_click_on_the_handle_is_home_and_beside_the_screen_nothing(self):
        for live in (True, False):
            win = self.window(live)
            r = win.phone_rect()
            QTest.mouseClick(win, Qt.LeftButton, pos=ui.QPointF(r.left() - 12, r.center().y()).toPoint())
            win._flush_tap()
            self.assertEqual(win.ctrl.calls, [])
            QTest.mouseClick(win, Qt.LeftButton, pos=ui.QPointF(r.center().x(), r.bottom() + 12).toPoint())
            self.assertEqual(win.ctrl.calls, [("home",)])

    def test_the_buttons_do_not_start_behind_the_taskbar(self):
        area = ui.QApplication.primaryScreen().availableGeometry()
        win = ui.PhoneWindow({"x": 10, "y": area.bottom() - 500, "phone_height": 420}, None)
        WINDOWS.append(win)
        self.assertLessEqual(win.geometry().bottom(), area.bottom())

    def test_buttons(self):
        win = self.window()
        win.hover = False  # they do not wait for the mouse to come over the window
        for name in ("back", "home2", "apps"):
            QTest.mouseClick(win, Qt.LeftButton, pos=win._rail_buttons()[name].center().toPoint())
        self.assertEqual(win.ctrl.calls, [("back",), ("home",), ("app_switcher",)])
        win.ctrl.snapshot = lambda: (ui.OFF, "", 2)
        win.on_control(ui.OFF, "")
        self.assertEqual((win._dock_buttons(), win._chat.isVisible()), ({}, False))

    def test_keys_go_to_the_iphone_unless_the_line_is_being_written(self):
        win = self.window()
        win.activateWindow()
        for key, mods in ((Qt.Key_Left, Qt.NoModifier), (Qt.Key_Tab, Qt.NoModifier), (Qt.Key_Right, Qt.ShiftModifier),
                          (Qt.Key_A, Qt.ControlModifier), (Qt.Key_Left, Qt.ControlModifier | Qt.ShiftModifier)):
            QTest.keyClick(win, key, mods)
        self.assertEqual(win.ctrl.calls, [("keys", held, False) for held in (
            (0x50,), (0x2B,), (0xE1, 0x4F), (0xE3, 0x04), (0xE1, 0xE2, 0x50))])
        win.ctrl.calls.clear()
        win._chat.setFocus()
        QTest.keyClicks(win._chat, "open Maps")
        for key in (Qt.Key_Left, Qt.Key_Up, Qt.Key_Tab):
            QTest.keyClick(win._chat, key)
        win._flush_type()
        self.assertEqual((win._chat.text(), win.ctrl.calls), ("open Maps", []))
        QTest.keyClick(win._chat, Qt.Key_Escape)
        self.assertFalse(win._chat.hasFocus())

    def test_copy_and_paste_of_a_picture(self):
        win = self.window()
        win.ctrl.copy = lambda got: got("mã 1234")
        QTest.keyClick(win, Qt.Key_C, Qt.ControlModifier)
        self.assertEqual(QApplication.clipboard().text(), "mã 1234")
        QApplication.clipboard().setImage(ui.app_icon().pixmap(16, 16).toImage())
        QTest.keyClick(win, Qt.Key_V, Qt.ControlModifier)
        name, png = win.ctrl.calls[-1]
        self.assertEqual((name, png[:4]), ("paste_image", b"\x89PNG"))

    def test_ask_ai(self):
        win = self.window()
        win.settings["ai_allowed"] = True
        with mock.patch.object(ui.ai.CLAUDE, "find", lambda: "claude.exe"), mock.patch.object(win.ai, "ask") as ask:
            win._chat.setText(" mở Bản đồ ")
            QTest.keyClick(win._chat, Qt.Key_Return)
        ask.assert_called_once_with("mở Bản đồ", "haiku")
        self.assertEqual(win._chat.text(), "")
        win.ai.step.emit("Typing")
        self.assertEqual(win._chat.placeholderText(), "Typing...")
        win.ai.done.emit("<b>Xong</b>", True)
        self.assertTrue(win._answer.isVisible())
        self.assertTrue(win.phone_rect().contains(ui.QRectF(win._answer.geometry())))
        self.assertEqual(win._answer.textFormat(), Qt.PlainText)
        win.grab()
        screen = QTest.createTouchDevice()
        where, win.ctrl.calls = win._answer.geometry().center(), []
        QTest.touchEvent(win, screen).press(1, where, win).commit()
        QTest.touchEvent(win, screen).release(1, where, win).commit()
        self.assertEqual((win.ctrl.calls, win._answer.isVisible()), ([], False))  # the finger closes it

    def test_the_ai_can_always_be_stopped(self):
        win = self.window()
        for state, stopped in ((ui.STARTING, 0), (ui.ERROR, 1), (ui.OFF, 1)):
            win.ai.busy = True
            win.ctrl.snapshot = lambda state=state: (state, "", 5)
            with mock.patch.object(win.ai, "stop") as stop, mock.patch.object(win, "_show_control_error"):
                win.on_control(state, "")
            self.assertEqual((stop.call_count, "ai" in win._dock_buttons()), (stopped, True), state)
        win.toggle_fullscreen()
        with mock.patch.object(win.ai, "stop") as stop:
            QTest.keyClick(win, Qt.Key_Escape)
        stop.assert_called_once()
        self.assertTrue(win.fullscreen)
        win.ai.busy = False

    def test_a_small_window_has_room_for_the_line(self):
        win = self.window()
        win.set_phone_height(340)
        QTest.mouseClick(win, Qt.LeftButton, pos=win._dock_buttons()["ai"].center().toPoint())
        self.assertGreater(win._chat.width(), 80)
        win.grab()
        QTest.keyClick(win._chat, Qt.Key_F11)
        self.assertTrue(win.fullscreen)

    def test_all_the_buttons_are_on_the_glass_and_none_covers_another(self):
        win = self.window()
        for aspect in (0.46, 2.17):
            for height in (320, 720):
                win.aspect = aspect
                win.set_phone_height(height)
                rects = [*win._buttons().values(), *win._rail_buttons().values(), *win._dock_buttons().values()]
                for i, r in enumerate(rects):
                    self.assertTrue(win._glass_rect().contains(r) and win.rect().contains(r.toAlignedRect()), (aspect, height))
                    self.assertFalse(r.intersects(win.phone_rect()) or any(r.intersects(o) for o in rects[:i]))
                self.assertGreater(min(r.width() for r in rects), 18)
                win.grab()

    def test_two_quick_clicks_on_back_are_two_pages(self):
        win = self.window()
        pos = win._rail_buttons()["back"].center().toPoint()
        QTest.mouseClick(win, Qt.LeftButton, pos=pos)
        QTest.mouseDClick(win, Qt.LeftButton, pos=pos)
        self.assertEqual(win.ctrl.calls, [("back",), ("back",)])


FAKE_CLAUDE = """
import json, os, sys
def say(**m): print(json.dumps(m), flush=True)
for line in sys.stdin:
    text = json.loads(line)["message"]["content"]
    say(type="system", subtype="init", apiKeySource="ANTHROPIC_API_KEY" if text == "key" else "none")
    if text == "die": sys.exit(3)
    if text == "over": say(type="rate_limit_event", rate_limit_info={"isUsingOverage": True})
    for _ in range(99 if text == "loop" else 1):
        say(type="assistant", message={"content": [{"type": "tool_use", "name": "mcp__iphone__iphone_tap", "input": {}}]})
    if text == "wait": continue
    if text == "login": say(type="result", is_error=True, result="Failed to authenticate: sign in")
    else: say(type="result", is_error=False, result=text + " " + str("ANTHROPIC_API_KEY" in os.environ) + " " + str(os.getpid()))
"""


FAKE_AGY = """
import json, os, sys
def say(event, **m): print(json.dumps({"event": event, "conversation_id": "c1", event: m}), flush=True)
def tool(**info):
    for state in ("ACTIVE", "DONE"): say("step_update", state=state, step_type="tool", tool_info=info)
say("init")
for line in sys.stdin:
    text = json.loads(line)["message"]["content"]
    for _ in range(99 if text == "loop" else 1):
        tool(name="mcp_pocketpane_iphone_tap", parameters={})
        tool(name="call_mcp_tool", parameters={"ToolName": "iphone_screenshot"})
    if text == "denied": say("result", status="SUCCESS", response="", denied_actions=[{"action": "mcp"}])
    elif text in ("recovered", "silent"):
        say("result", status="SUCCESS", response=text * (text == "recovered"), denied_actions=[{"action": "mcp"}])
    elif text == "full": say("result", status="ERROR", error="quota exceeded")
    elif text == "login": print("Authentication required. Please visit the URL to log in:", file=sys.stderr, flush=True)
    else: say("result", status="SUCCESS", response=text + " " + str("GEMINI_API_KEY" in os.environ or "AGY_LLM_GATEWAY_URL" in os.environ))
"""


class AssistantTest(unittest.TestCase):
    def setUp(self):
        self.ai = ai = ui.ai.Assistant(tempfile.mkdtemp())
        self.addCleanup(ai.forget)
        self.args = ai._command.__func__
        ai._command = lambda: (sys.executable, ["-c", FAKE_CLAUDE])
        self.steps, self.got = [], []
        ai.step.connect(self.steps.append)
        ai.done.connect(lambda text, ok: self.got.append((text, ok)))
        patch = mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "x"})
        patch.start()
        self.addCleanup(patch.stop)

    def ask(self, text):
        self.got.clear()
        self.ai.ask(text, "haiku")
        self.assertTrue(wait_until(lambda: self.got))
        self.assertFalse(self.ai.busy)
        return self.got[0]

    def test_a_conversation_without_the_paid_api(self):
        (one, ok), (two, _) = self.ask("**ă**"), self.ask("b")
        self.assertTrue(ok)
        self.assertEqual((one.split()[:2], two.split()[:2]), (["ă", "False"], ["b", "False"]))  # no key was passed on
        self.assertEqual(one.split()[2], two.split()[2])  # the same process: it remembers
        self.assertEqual(self.steps[:2], ["Thinking", "Tapping"])

    def test_it_ends_instead_of_costing_money_or_going_on_for_ever(self):
        for text, words in (("key", "paid API"), ("over", "used up"), ("loop", "40 steps"), ("login", "not signed in"),
                            ("die", "unexpectedly")):
            with self.subTest(text):
                got, ok = self.ask(text)
                self.assertIn(words, got)
                self.assertFalse(ok)
                self.assertIsNone(self.ai._p)
        self.assertTrue(self.ask("again")[1])

    def test_a_program_that_does_not_start(self):
        bad = Path(tempfile.mkdtemp()) / "claude.exe"
        bad.write_text("not a program")
        self.ai._command = lambda: (str(bad), [])
        self.assertIn("unexpectedly", self.ask("a")[0])

    def test_stop(self):
        self.ai.ask("wait", "haiku")
        self.assertTrue(wait_until(lambda: "Tapping" in self.steps))
        p = self.ai._p
        self.ai.stop()
        self.assertEqual((self.got, p.state().value), ([("Stopped.", False)], 0))

    def test_gemini(self):
        self.ai._command = lambda: (self.ai._google_command({}), (sys.executable, ["-c", FAKE_AGY]))[1]
        erased = []
        with mock.patch.object(self.ai, "_erase", lambda: erased.append(self.ai._id)), \
                mock.patch.dict(os.environ, {"GEMINI_API_KEY": "x", "AGY_LLM_GATEWAY_URL": "x"}):
            for text, want, ok in (("**ă**", "ă False", True), ("denied", "could not finish", False),
                                   ("full", "quota", False), ("login", "Antigravity CLI is not signed in", False),
                                   ("loop", "40 steps", False), ("recovered", "recovered", True),
                                   ("silent", "Done.", True)):  # an old refusal is no failure of a later request
                with self.subTest(text):
                    self.got.clear()
                    self.ai.ask(text, "gemini-x")
                    self.assertTrue(wait_until(lambda: self.got))
                    self.assertIn(want, self.got[0][0])
                    self.assertEqual((self.got[0][1], self.ai._p is None), (ok, not ok))
        self.assertEqual(self.steps[:3], ["Thinking", "Tapping", "Looking"])
        self.assertEqual(erased, ["c1"] * 4)  # after each conversation that ended

    def test_gemini_conversations_do_not_stay_on_the_disk(self):
        home, chat = Path(tempfile.mkdtemp()), "05640616-2075-4ff5-9249-71daa386d251"
        kept = home / ".gemini/antigravity-cli/brain" / chat
        (self.ai.folder / "google").mkdir()
        with mock.patch.object(ui.ai.Path, "home", return_value=home), \
                mock.patch.object(ui.ai.subprocess, "Popen") as run, \
                mock.patch.object(ui.ai, "find_agy", return_value="agy.exe"):
            for text, erased in ((chat, True), ("..", False)):
                kept.mkdir(parents=True, exist_ok=True)
                run.reset_mock()
                (self.ai.folder / "google/last").write_text(text)
                self.ai.erase_last()
                self.assertEqual((kept.exists(), run.called), (not erased, erased))
            run.side_effect = OSError  # not a reason to fail
            self.ai._id = chat
            self.ai._erase()

    def test_gemini_gets_the_iphone_tools_and_no_others(self):
        self.ai._model = "gemini-x"
        home = Path(tempfile.mkdtemp())
        config = home / ".gemini/config"
        config.mkdir(parents=True)
        (config / "mcp_config.json").write_text('{"mcpServers": {"word": {}}}')
        (config / "config.json").write_text('{"userSettings": {"x": {"allow": ["mcp(github/get_me)", "read_url(a)"]}}}')
        with mock.patch.object(ui.ai.Path, "home", return_value=home):
            _, args = self.args(self.ai)
            (config / "mcp_config.json").write_text("{broken")
            self.assertRaises(ValueError, self.args, self.ai)
        here = self.ai.folder / "google"
        rules = json.loads(Path(args[args.index("--settings") + 1]).read_text("utf-8"))
        self.assertEqual(rules["permissions"]["allow"], ["mcp(pocketpane/*)"])
        self.assertLessEqual({"command(*)", "mcp(word/*)", "mcp(github/*)"}, set(rules["permissions"]["deny"]))
        self.assertEqual((rules["toolPermission"], rules["useG1Credits"]), ("request-review", False))
        self.assertNotIn("--dangerously-skip-permissions", args)
        self.assertIn("excludeDefaultComponents: true", (here / ".agents/agents/pocketpane.md").read_text("utf-8"))
        tools = json.loads((here / ".agents/mcp_config.json").read_text("utf-8"))["mcpServers"]
        self.assertEqual(list(tools), ["pocketpane"])
        self.assertIn("iphone_tap", tools["pocketpane"]["tools"])

    def test_it_gets_the_iphone_tools_and_no_others(self):
        self.ai._model = "haiku"
        _, args = self.args(self.ai)
        self.assertEqual(args[args.index("--tools") + 1], "")
        self.assertEqual(args[args.index("--allowedTools") + 1], "mcp__iphone")
        self.assertIn("--strict-mcp-config", args)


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
    def test_the_cable_does_not_bring_up_a_hidden_window(self):
        win = make_window()
        win.hide()
        for message, shown in ((ui.MSG_CABLE, False), (ui.MSG_NO_CABLE, False), ("Looking for the iPhone", True)):
            win.ctrl = SimpleNamespace(message=message)
            win.on_event("connecting", {"name": "Test iPhone"})
            self.assertEqual(win.isVisible(), shown)
        win.ctrl = None
        win.hide()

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
