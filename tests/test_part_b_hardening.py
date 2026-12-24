"""Hardening tests for Season 3 Part B (control/, mcp_server/, setup_window.py).

All tests are offline and use mocks/fakes (chua thu tren may that / not tested on a real iPhone).
"""
from __future__ import annotations

import datetime
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from iphone_mirror import setup_window  # noqa: E402
from iphone_mirror.control import backend, native, setup, usb  # noqa: E402
from iphone_mirror.mcp_server.protocol import McpStdioServer  # noqa: E402
from iphone_mirror.mcp_server.tools import TOOL_DEFINITIONS, IphoneMcpToolkit  # noqa: E402

_APP = QApplication.instance() or QApplication([])
UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 12, 24, 10, 0, tzinfo=UTC)


def _make_png(w: int = 1290, h: int = 2796) -> bytes:
    img = Image.new("RGB", (w, h), (10, 20, 30))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        _APP.processEvents()
        time.sleep(0.02)
    _APP.processEvents()
    return predicate()


class NativeHardeningTest(unittest.TestCase):
    def test_match_app_processes_avoids_display_name_collisions_and_handles_urls(self):
        apps = [
            {
                "bundleIdentifier": "com.example.x",
                "name": "App",
                "bundleURL": "file:///var/containers/Bundle/Application/UUID-1/My%20App.app/",
                "executableURL": {"relative": "file:///var/containers/Bundle/Application/UUID-1/My%20App.app/MyAppExec"},
            }
        ]
        procs = [
            {"processIdentifier": 100, "executableURL": "/System/Library/CoreServices/SpringBoard.app/SpringBoard"},
            {"processIdentifier": 101, "executableURL": "/usr/libexec/xpcproxy"},
            {"processIdentifier": 102, "executableURL": {"relative": "/var/containers/Bundle/Application/UUID-2/OtherApp.app/OtherApp"}},
            {"processIdentifier": 201, "executableURL": {"relative": "file:///var/containers/Bundle/Application/UUID-1/My%20App.app/MyAppExec"}},
            {"processIdentifier": 201, "executableURL": "file:///var/containers/Bundle/Application/UUID-1/My%20App.app/MyAppExec"},
            {"processIdentifier": 202, "executableURL": "file:///var/containers/Bundle/Application/UUID-1/My%20App.app/PlugIns/Widget.appex/Widget"},
            {"processIdentifier": True, "executableURL": "file:///var/containers/Bundle/Application/UUID-1/My%20App.app/MyAppExec"},
            {"processIdentifier": 203, "executableURL": "/var/containers/Bundle/Application/UUID-3/com.example.x.app/Runner"},
        ]
        self.assertEqual(native._match_app_processes(apps, procs, "com.example.x"), [201, 202, 203])

    def test_match_app_processes_flutter_runner_and_private_prefix(self):
        apps = [
            {
                "bundleIdentifier": "com.a.shop",
                "name": "Shop",
                "bundleURL": "file:///private/var/containers/Bundle/Application/UUID-A/Runner.app/",
                "executableURL": "/private/var/containers/Bundle/Application/UUID-A/Runner.app/Runner",
            },
            {
                "bundleIdentifier": "com.b.chat",
                "name": "Chat",
                "bundleURL": "file:///var/containers/Bundle/Application/UUID-B/Runner.app/",
                "executableURL": "/var/containers/Bundle/Application/UUID-B/Runner.app/Runner",
            },
        ]
        procs = [
            {"processIdentifier": 11, "executableURL": "/var/containers/Bundle/Application/UUID-A/Runner.app/Runner"},
            {"processIdentifier": 22, "executableURL": "/private/var/containers/Bundle/Application/UUID-B/Runner.app/Runner"},
        ]
        self.assertEqual(native._match_app_processes(apps, procs, "com.a.shop"), [11])
        self.assertEqual(native._match_app_processes(apps, procs, "com.b.chat"), [22])

        # Basename fallback still works when app metadata has no path/bundleURL
        no_path_apps = [{"bundleIdentifier": "com.c.tool", "executableURL": "ToolBinary"}]
        no_path_procs = [{"processIdentifier": 33, "executableURL": "/var/containers/Bundle/Application/UUID-C/Tool.app/ToolBinary"}]
        self.assertEqual(native._match_app_processes(no_path_apps, no_path_procs, "com.c.tool"), [33])

    def test_pt_to_hid_and_process_screenshot_reject_non_finite_and_bool(self):
        for bad in (float("nan"), float("inf"), float("-inf"), True, False, "bad"):
            with self.assertRaises(ValueError):
                native.pt_to_hid(bad, 10, 430, 932)
            with self.assertRaises(ValueError):
                native.pt_to_hid(10, bad, 430, 932)
        raw = _make_png(1290, 2796)
        for bad in (float("nan"), float("inf"), True):
            with self.assertRaises(ValueError):
                native.process_screenshot_png(raw, "iPhone16,2", region=(bad, 0, 50, 50))
            with self.assertRaises(ValueError):
                native.process_screenshot_png(raw, "iPhone16,2", region=(0, 0, bad, 50))

    def test_connect_switching_udid_resets_cached_screen_and_ddi(self):
        sess = native.NativeSession(udid="UDID-1", hid_idle_secs=0)
        sess._rsd = object()
        sess.point_size = (390, 844)
        sess.scale = 2.0
        sess._ddi_checked = True

        devs = [
            {"Identifier": "UDID-2", "DeviceName": "iPhone 2", "ProductType": "iPhone16,2", "ProductVersion": "27.3"}
        ]
        with mock.patch.object(usb, "list_devices", return_value=devs), \
                mock.patch.object(usb, "developer_mode_enabled", return_value=True), \
                mock.patch.object(usb, "pmd3", return_value=(0, "", "")) as pmd3_mock, \
                mock.patch.object(sess, "_async_open_tunnel", new=mock.AsyncMock(return_value=object())):
            try:
                info = sess.connect(udid="UDID-2")
                self.assertEqual(info["udid"], "UDID-2")
                self.assertIsNone(sess.point_size)
                self.assertEqual(sess.scale, 3.0)
                self.assertTrue(sess._ddi_checked)
                pmd3_mock.assert_called_once_with("mounter", "auto-mount", "--udid", "UDID-2", timeout=180)
            finally:
                sess.close()
        self.assertIsNone(sess.point_size)
        self.assertFalse(sess._ddi_checked)

    def test_type_text_normalizes_crlf_and_validation_guards(self):
        sess = native.NativeSession(udid="UDID-27", hid_idle_secs=0)
        sess.point_size = (430, 932)
        sess._rsd = object()
        sess._runner = native._AsyncLoop("test-native-hardening")
        sess.connect = mock.MagicMock(return_value={"udid": "UDID-27"})
        captured = []

        async def fake_async_type(text):
            captured.append(text)

        sess._async_type_text = fake_async_type
        try:
            res = sess.type_text("a\r\nb\rc")
            self.assertEqual(captured, ["a\nb\nc"])
            self.assertEqual(res["length"], 5)

            for fn in (
                lambda: sess.launch_app("   "),
                lambda: sess.terminate_app(""),
                lambda: sess.open_url("  "),
            ):
                with self.assertRaises(ValueError):
                    fn()

            sess.list_elements = mock.MagicMock()
            with self.assertRaises(ValueError):
                sess.tap_element(text="Next", scroll="sideways")
            with self.assertRaises(ValueError):
                sess.scroll_collect(scroll="left")
            with self.assertRaises(ValueError):
                sess.scroll_collect(scroll="down", x=float("nan"))
            sess.list_elements.assert_not_called()

            # AX press fallback handles bytes directly and raises NativeError on bad hex
            pressed = []

            async def fake_press(ident):
                pressed.append(ident)

            sess._async_press_ax = fake_press
            sess.list_elements = mock.MagicMock(
                return_value=[{"label": "OK", "platform_identifier": b"\xaa\xbb"}]
            )
            ok_res = sess.tap_element(text="OK")
            self.assertEqual(ok_res["method"], "ax_press")
            self.assertEqual(pressed, [b"\xaa\xbb"])

            sess.list_elements = mock.MagicMock(
                return_value=[{"label": "Bad", "platform_identifier": "not-hex!"}]
            )
            with self.assertRaises(native.NativeError):
                sess.tap_element(text="Bad")
        finally:
            sess.close()


class UsbAndWdaHardeningTest(unittest.TestCase):
    def test_usb_session_selects_requested_udid_and_errors_if_missing(self):
        devs = [
            {"Identifier": "UDID-1", "DeviceName": "First", "ProductVersion": "18.1"},
            {"Identifier": "UDID-2", "DeviceName": "Second", "ProductVersion": "18.2"},
        ]
        calls = []
        spawned = []

        def fake_pmd3(*args, timeout=60, cancel=None):
            calls.append(list(args))
            if args[0] == "amfi":
                return 0, "true\n", ""
            if args[0] == "apps":
                return 0, json.dumps({"com.example.WebDriverAgentRunner.xctrunner": {}}), ""
            return 0, "", ""

        with mock.patch.object(usb, "list_devices", return_value=devs), \
                mock.patch.object(usb, "pmd3", side_effect=fake_pmd3), \
                mock.patch.object(usb, "free_port", return_value=18102), \
                mock.patch.object(usb, "wda_ready", return_value=True), \
                mock.patch.object(usb.UsbSession, "_spawn", lambda self, name, args: spawned.append((name, list(args)))):
            sess = usb.UsbSession(udid="UDID-2")
            url = sess.bring_up()
            self.assertEqual(url, "http://127.0.0.1:18102")
            self.assertEqual(sess.udid, "UDID-2")
            for c in calls:
                self.assertIn("UDID-2", c)
            self.assertIn("UDID-2", spawned[0][1])
            self.assertIn("UDID-2", spawned[1][1])

        with mock.patch.object(usb, "list_devices", return_value=devs):
            with self.assertRaises(usb.UsbError):
                usb.UsbSession(udid="UDID-MISSING").bring_up()

    def test_usb_session_closes_processes_when_bring_up_fails_or_times_out(self):
        devs = [{"Identifier": "UDID-1", "DeviceName": "iPhone", "ProductVersion": "18.1"}]

        def fake_pmd3(*args, timeout=60, cancel=None):
            if args[0] == "amfi":
                return 0, "true\n", ""
            if args[0] == "apps":
                return 0, json.dumps({"com.example.WebDriverAgentRunner.xctrunner": {}}), ""
            return 0, "", ""

        sess = usb.UsbSession()
        closed_calls = []
        orig_close = sess.close

        def spy_close():
            closed_calls.append(1)
            orig_close()

        spawn_count = [0]

        def fail_second_spawn(name, args):
            spawn_count[0] += 1
            if spawn_count[0] == 2:
                raise usb.UsbError("forward failed")

        with mock.patch.object(usb, "list_devices", return_value=devs), \
                mock.patch.object(usb, "pmd3", side_effect=fake_pmd3), \
                mock.patch.object(usb, "free_port", return_value=18100), \
                mock.patch.object(sess, "_spawn", side_effect=fail_second_spawn), \
                mock.patch.object(sess, "close", side_effect=spy_close):
            with self.assertRaises(usb.UsbError):
                sess.bring_up()
        self.assertEqual(len(closed_calls), 1)

        # Timeout case also closes processes
        sess2 = usb.UsbSession()
        closed2 = []
        with mock.patch.object(usb, "list_devices", return_value=devs), \
                mock.patch.object(usb, "pmd3", side_effect=fake_pmd3), \
                mock.patch.object(usb, "free_port", return_value=18100), \
                mock.patch.object(usb, "wda_ready", return_value=False), \
                mock.patch.object(sess2, "_spawn"), \
                mock.patch.object(sess2, "check"), \
                mock.patch.object(sess2, "read_log", return_value=""), \
                mock.patch.object(sess2, "close", side_effect=lambda: closed2.append(1)):
            with self.assertRaises(usb.UsbError):
                sess2.bring_up(wait=-1)
        self.assertEqual(len(closed2), 1)

    def test_wda_backend_skips_shared_local_port_for_non_first_device_and_cleans_up(self):
        devs = [
            {"Identifier": "UDID-1", "DeviceName": "First", "ProductVersion": "18.1"},
            {"Identifier": "UDID-2", "DeviceName": "Second", "ProductVersion": "18.2"},
        ]
        fake_usb_sess = mock.MagicMock()
        fake_usb_sess.bring_up.return_value = "http://127.0.0.1:18200"
        fake_usb_sess.udid = "UDID-2"
        fake_usb_sess.device = devs[1]

        fake_wda = mock.MagicMock()

        with mock.patch.object(usb, "list_devices", return_value=devs), \
                mock.patch.object(usb, "wda_ready", return_value=True) as ready_mock, \
                mock.patch.object(usb, "UsbSession", return_value=fake_usb_sess) as usb_cls, \
                mock.patch.object(backend, "WDA", return_value=fake_wda):
            sess = backend.WdaBackendSession(udid="UDID-2")
            info = sess.connect()
            self.assertEqual(info["udid"], "UDID-2")
            ready_mock.assert_not_called()
            usb_cls.assert_called_once_with(udid="UDID-2")
            fake_usb_sess.bring_up.assert_called_once_with(udid="UDID-2")

        # Cleanup if WDA.new_session() fails after bring_up()
        fake_usb_sess2 = mock.MagicMock()
        fake_usb_sess2.bring_up.return_value = "http://127.0.0.1:18201"
        bad_wda = mock.MagicMock()
        bad_wda.new_session.side_effect = backend.WDAError("boom")
        with mock.patch.object(usb, "list_devices", return_value=devs), \
                mock.patch.object(usb, "wda_ready", return_value=False), \
                mock.patch.object(usb, "UsbSession", return_value=fake_usb_sess2), \
                mock.patch.object(backend, "WDA", return_value=bad_wda):
            sess2 = backend.WdaBackendSession(udid="UDID-2")
            with self.assertRaises(backend.WDAError):
                sess2.connect()
        bad_wda.close.assert_called_once()
        fake_usb_sess2.close.assert_called_once()

    def test_wda_backend_validation_and_clamping(self):
        sess = backend.WdaBackendSession()
        sess._wda = mock.MagicMock()
        sess._wda.window_size.return_value = (390.0, 844.0)
        sess.udid = None

        with self.assertRaises(usb.UsbError):
            sess.list_apps()

        self.assertEqual(sess.long_press(10, 20, seconds=0.01)["seconds"], 0.2)
        self.assertEqual(sess.long_press(10, 20, seconds=99.0)["seconds"], 10.0)
        self.assertEqual(sess.swipe(1, 2, 3, 4, duration=0.001)["duration"], 0.05)
        self.assertEqual(sess.swipe(1, 2, 3, 4, duration=99.0)["duration"], 5.0)
        sess.type_text("hi\r\nthere\r!")
        sess._wda.type_text.assert_called_with("hi\nthere\n!")

        for fn in (
            lambda: sess.press_button("  "),
            lambda: sess.launch_app(""),
            lambda: sess.terminate_app(" "),
            lambda: sess.open_url(""),
            lambda: sess.wait_for(text="x", state="invalid"),
            lambda: sess.tap_element(text="x", scroll="diag"),
            lambda: sess.scroll_collect(scroll="diag"),
            lambda: sess.scroll_collect(scroll="down", x=float("inf")),
        ):
            with self.assertRaises(ValueError):
                fn()

    def test_wda_tap_element_scrolls_past_zero_size_match(self):
        sess = backend.WdaBackendSession()
        sess._wda = mock.MagicMock()
        sess._wda.window_size.return_value = (390.0, 844.0)
        sess.connect = mock.MagicMock(return_value={"udid": "U1"})
        sess.swipe = mock.MagicMock()
        sess.tap = mock.MagicMock()
        sess.list_elements = mock.MagicMock(side_effect=[
            [{"label": "Target", "id": "Target"}],
            [{"label": "Target", "id": "Target", "point": [195.0, 422.0]}],
        ])
        with mock.patch.object(backend.time, "sleep"):
            res = sess.tap_element(text="Target", scroll="down", max_scrolls=3)
        self.assertTrue(res["ok"])
        self.assertEqual(res["scrolls"], 1)
        sess.swipe.assert_called_once()
        sess.tap.assert_called_once_with(195.0, 422.0)

        # Exhausting scrolls still raises clear "no coordinates" error
        sess.list_elements = mock.MagicMock(return_value=[{"label": "Target", "id": "Target"}])
        with mock.patch.object(backend.time, "sleep"):
            with self.assertRaisesRegex(backend.WDAError, "no coordinates"):
                sess.tap_element(text="Target", scroll="down", max_scrolls=1)


class DeviceManagerHardeningTest(unittest.TestCase):
    def test_get_session_keeps_active_device_and_raises_once_on_unplug(self):
        dev_a = {"Identifier": "U-A", "DeviceName": "A", "ProductVersion": "27.3"}
        dev_b = {"Identifier": "U-B", "DeviceName": "B", "ProductVersion": "27.3"}
        mgr = backend.DeviceManager()

        def make_fake_native(udid):
            s = mock.MagicMock()
            s.udid = udid
            return s

        with mock.patch.object(backend, "NativeSession", side_effect=make_fake_native) as n_cls:
            with mock.patch.object(usb, "list_devices", return_value=[dev_a]):
                s1 = mgr.get_session()
            self.assertEqual(s1.udid, "U-A")
            self.assertIsNone(mgr.selected_udid)

            # Plugging B at index 0 must NOT silently switch away from active device A
            with mock.patch.object(usb, "list_devices", return_value=[dev_b, dev_a]):
                s_same = mgr.get_session()
            self.assertIs(s_same, s1)
            self.assertEqual(n_cls.call_count, 1)

            # list_devices and doctor must also report/check active session A (not index-0 B)
            with mock.patch.object(usb, "usbmuxd_reachable", return_value=True), \
                    mock.patch.object(usb, "list_devices", return_value=[dev_b, dev_a]):
                listing = mgr.list_devices()
                self.assertEqual(listing["selected_udid"], "U-A")
                with mock.patch.object(usb, "developer_mode_enabled", return_value=True), \
                        mock.patch.object(usb, "find_wda_bundle", return_value=None):
                    doc = mgr.doctor()
                self.assertEqual(doc["udid"], "U-A")

            # Unplugging A closes session and raises once; next call switches to B
            with mock.patch.object(usb, "list_devices", return_value=[dev_b]):
                with self.assertRaisesRegex(usb.UsbError, "U-A"):
                    mgr.get_session()
            s1.close.assert_called_once()

            with mock.patch.object(usb, "list_devices", return_value=[dev_b]):
                s2 = mgr.get_session()
            self.assertEqual(s2.udid, "U-B")
            self.assertEqual(n_cls.call_count, 2)

            # Explicit select_device pins target and keeps raising if disconnected
            with mock.patch.object(usb, "usbmuxd_reachable", return_value=True), \
                    mock.patch.object(usb, "list_devices", return_value=[dev_a, dev_b]):
                mgr.select_device("U-B")
            with mock.patch.object(usb, "list_devices", return_value=[dev_a]):
                with self.assertRaises(usb.UsbError):
                    mgr.get_session()
                with self.assertRaises(usb.UsbError):
                    mgr.get_session()

    def test_doctor_skips_wda_on_ios27_and_requires_it_on_ios18(self):
        dev27 = {"Identifier": "U27", "DeviceName": "iPhone 16", "ProductType": "iPhone17,1", "ProductVersion": "27.3"}
        dev18 = {"Identifier": "U18", "DeviceName": "iPhone 14", "ProductType": "iPhone14,7", "ProductVersion": "18.2"}
        mgr = backend.DeviceManager()
        mgr.selected_udid = "U27"

        with mock.patch.object(usb, "usbmuxd_reachable", return_value=True), \
                mock.patch.object(usb, "list_devices", return_value=[dev27]), \
                mock.patch.object(usb, "developer_mode_enabled", return_value=True), \
                mock.patch.object(usb, "find_wda_bundle", return_value=None):
            rep27 = mgr.doctor()
        self.assertTrue(rep27["ready"])
        self.assertEqual(rep27["recommended_backend"], "native")
        by_key = {st["key"]: st for st in rep27["steps"]}
        self.assertEqual(by_key["wda"]["state"], setup.SKIP)
        self.assertEqual(by_key["signature"]["state"], setup.SKIP)

        mgr.selected_udid = "U18"
        with mock.patch.object(usb, "usbmuxd_reachable", return_value=True), \
                mock.patch.object(usb, "list_devices", return_value=[dev18]), \
                mock.patch.object(usb, "developer_mode_enabled", return_value=True), \
                mock.patch.object(usb, "find_wda_bundle", return_value=None):
            rep18 = mgr.doctor()
        self.assertFalse(rep18["ready"])
        self.assertEqual(rep18["recommended_backend"], "wda")
        self.assertEqual({st["key"]: st for st in rep18["steps"]}["wda"]["state"], setup.FAIL)

    def test_batch_prevalidates_all_steps_and_supports_terminate_and_open_url(self):
        mgr = backend.DeviceManager()
        fake_sess = mock.MagicMock()
        fake_sess.terminate_app.return_value = {"ok": True}
        fake_sess.open_url.return_value = {"ok": True}
        mgr.get_session = mock.MagicMock(return_value=fake_sess)

        with self.assertRaises(ValueError):
            mgr.batch([
                {"action": "tap", "x": 10, "y": 20},
                {"action": "typo_action"},
            ])
        fake_sess.tap.assert_not_called()

        with self.assertRaises(ValueError):
            mgr.batch([{"action": "sleep", "seconds": float("nan")}])

        res = mgr.batch([
            {"action": "terminate_app", "bundle_id": "com.apple.mobilesafari"},
            {"action": "open_url", "url": "https://example.com"},
        ])
        self.assertTrue(res["ok"])
        self.assertEqual(res["completed"], 2)
        fake_sess.terminate_app.assert_called_once_with("com.apple.mobilesafari")
        fake_sess.open_url.assert_called_once_with("https://example.com")


class McpHardeningTest(unittest.TestCase):
    def setUp(self):
        self.manager = mock.MagicMock()
        self.sess = mock.MagicMock()
        self.manager.get_session.return_value = self.sess
        self.toolkit = IphoneMcpToolkit(self.manager)
        self.server = McpStdioServer(self.toolkit.list_tools, self.toolkit.call_tool)

    def test_falsy_non_dict_arguments_and_bad_initialize_params_rejected(self):
        for bad_args in ([], "", 0, False):
            resp = self.server.handle_message({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "iphone_status", "arguments": bad_args},
            })
            self.assertEqual(resp["error"]["code"], -32602, bad_args)

        init_resp = self.server.handle_message({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "initialize",
            "params": ["bad"],
        })
        self.assertEqual(init_resp["error"]["code"], -32602)

    def test_serve_rejects_nan_json_constant_without_crashing(self):
        inp = io.StringIO(
            '{"id": NaN, "method": "ping"}\n'
            '{"id": 1e999, "method": "ping"}\n'
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}) + "\n"
        )
        out = io.StringIO()
        self.server.serve(stdin=inp, stdout=out)
        lines = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0]["error"]["code"], -32700)
        self.assertEqual(lines[1]["error"]["code"], -32603)
        self.assertIsNone(lines[1]["id"])
        self.assertEqual(lines[2], {"jsonrpc": "2.0", "id": 2, "result": {}})

    def test_serve_handles_broken_pipe_and_oserror_cleanly(self):
        inp = io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) + "\n")

        class BrokenOut:
            def __init__(self, exc):
                self.exc = exc

            def write(self, _s):
                raise self.exc

            def flush(self):
                pass

        self.server.serve(stdin=inp, stdout=BrokenOut(BrokenPipeError()))
        inp2 = io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) + "\n")
        self.server.serve(stdin=inp2, stdout=BrokenOut(OSError(22, "Invalid argument")))

    def test_mcp_subprocess_exits_zero_when_stdout_pipe_closed(self):
        repo_root = str(Path(__file__).resolve().parent.parent)
        proc = subprocess.Popen(
            [sys.executable, "-m", "iphone_mirror.mcp_server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=repo_root,
        )
        proc.stdout.close()
        req = (json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n") * 10
        try:
            proc.stdin.write(req.encode("utf-8"))
            proc.stdin.flush()
            proc.stdin.close()
        except OSError:
            pass
        code = proc.wait(timeout=15)
        proc.stderr.close()
        self.assertEqual(code, 0)

    def test_toolkit_validates_partial_region_nan_bool_and_keeps_19_tools(self):
        self.assertEqual(len(TOOL_DEFINITIONS), 19)
        for bad in (
            ("iphone_screenshot", {"x": 10, "y": 20}),
            ("iphone_screenshot", {"x": 0, "y": 0, "width": 0, "height": 10}),
            ("iphone_tap", {"x": float("nan"), "y": 10}),
            ("iphone_tap", {"x": True, "y": 10}),
            ("iphone_tap", {"x": 10}),
            ("iphone_select_device", {"udid": "   "}),
            ("iphone_launch_app", {}),
            ("iphone_batch", {}),
        ):
            res = self.toolkit.call_tool(bad[0], bad[1])
            self.assertTrue(res["isError"], bad)
        self.sess.screenshot.assert_not_called()
        self.sess.tap.assert_not_called()


class SetupAndSetupWindowHardeningTest(unittest.TestCase):
    def test_setup_check_targets_requested_udid(self):
        devs = [
            {"Identifier": "UDID-1", "DeviceName": "One", "ProductType": "iPhone14,7", "ProductVersion": "18.1"},
            {"Identifier": "UDID-2", "DeviceName": "Two", "ProductType": "iPhone16,2", "ProductVersion": "18.2"},
        ]
        with mock.patch.object(usb, "usbmuxd_reachable", return_value=True), \
                mock.patch.object(usb, "list_devices", return_value=devs), \
                mock.patch.object(usb, "developer_mode_enabled", return_value=True), \
                mock.patch.object(usb, "find_wda_bundle", return_value="com.example.WebDriverAgentRunner.xctrunner"), \
                mock.patch.object(setup, "wda_expiry", return_value=NOW + datetime.timedelta(days=5)):
            rep = setup.check(now=NOW, udid="UDID-2")
            self.assertTrue(rep.ready)
            self.assertEqual(rep.udid, "UDID-2")
            self.assertNotIn("several iPhones", rep.step("device").detail)

            missing = setup.check(now=NOW, udid="UDID-NOPE")
            self.assertFalse(missing.ready)
            self.assertEqual(missing.step("device").state, setup.FAIL)
            self.assertIn("UDID-NOPE", missing.step("device").detail)

    def test_setup_window_plain_text_no_udid_cancel_and_hide_guard(self):
        steps = [setup.Step(k, setup.OK, "<b>iPhone</b>") for k in setup.TITLES]
        rep = setup.Report(steps, device={"ProductVersion": "18.1"}, udid=None, bundle="b")
        rep.step("dev_mode").state = setup.FAIL
        rep.step("dev_mode").actions = [setup.A_REVEAL_DEV_MODE]

        with mock.patch.object(setup_window.setup, "check", return_value=rep) as check_mock:
            w = setup_window.SetupWindow()
            w.show()
            self.assertTrue(_wait_until(lambda: w.report is not None))
            self.assertEqual(w.rows[0].detail.textFormat(), Qt.PlainText)
            self.assertEqual(w.status.textFormat(), Qt.PlainText)
            self.assertEqual(w.note.textFormat(), Qt.PlainText)

            # Reveal developer mode with udid=None shows friendly message without invoking pmd3
            with mock.patch.object(setup_window.usb, "pmd3") as pmd3_mock:
                w._action(setup.A_REVEAL_DEV_MODE)
                self.assertTrue(_wait_until(lambda: w._busy is None))
                pmd3_mock.assert_not_called()
            self.assertEqual(w.note.text(), usb.MSG_NO_DEVICE)

            # Reveal developer mode with udid passes cancel=w._stop
            w.report.udid = "UDID-2"
            with mock.patch.object(setup_window.usb, "pmd3", return_value=(0, "", "")) as pmd3_mock:
                w._action(setup.A_REVEAL_DEV_MODE)
                self.assertTrue(_wait_until(lambda: w._busy is None))
                self.assertIs(pmd3_mock.call_args.kwargs["cancel"], w._stop)

            # After hiding, recheck() must not start another check
            calls_before = check_mock.call_count
            w.hide()
            w.recheck()
            self.assertEqual(check_mock.call_count, calls_before)
            w.close()

    def test_show_in_explorer_handles_failures_and_non_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "WDA.ipa"
            p.write_bytes(b"zip")
            with mock.patch.object(setup_window.sys, "platform", "linux"), \
                    mock.patch.object(setup_window.subprocess, "Popen") as popen_mock:
                setup_window._show_in_explorer(p)
                popen_mock.assert_not_called()
            with mock.patch.object(setup_window.sys, "platform", "win32"), \
                    mock.patch.object(setup_window.subprocess, "Popen", side_effect=OSError("no explorer")), \
                    mock.patch.object(setup_window.os, "startfile", side_effect=OSError("no shell"), create=True):
                setup_window._show_in_explorer(p)


if __name__ == "__main__":
    unittest.main()
