"""Tests for the PocketPane additions that do not need an iPhone. Run:  python -m pytest tests"""
import io
import json
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import av  # noqa: E402
import numpy as np  # noqa: E402

from iphone_mirror import airplay, config, discovery, record  # noqa: E402


class MigrateSettingsTest(unittest.TestCase):
    def test_copies_old_settings_once(self):
        with tempfile.TemporaryDirectory() as d:
            old, new = Path(d) / "old" / "settings.json", Path(d) / "new" / "settings.json"
            old.parent.mkdir()
            old.write_text(json.dumps({"name": "Desk", "mac": "021122334455"}), encoding="utf-8")
            self.assertTrue(config.migrate_old_settings(new, old))
            self.assertEqual(json.loads(new.read_text(encoding="utf-8"))["mac"], "021122334455")
            old.write_text(json.dumps({"name": "Other"}), encoding="utf-8")
            self.assertFalse(config.migrate_old_settings(new, old))  # never overwrites
            self.assertEqual(json.loads(new.read_text(encoding="utf-8"))["name"], "Desk")

    def test_nothing_to_migrate(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(config.migrate_old_settings(Path(d) / "a.json", Path(d) / "missing.json"))


def _frame(w, h, i):
    img = np.full((h, w, 3), (i * 7) % 256, dtype=np.uint8)
    return av.VideoFrame.from_ndarray(img, format="rgb24").reformat(format="yuv420p")


class SettingsFileTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "s.json"
        self.settings = config.Settings(self.path, "PC")
        self.settings["license"] = "KEY"
        self.settings.save()

    def test_a_save_that_fails_keeps_the_old_file(self):
        before = self.path.read_bytes()
        self.settings["license"] = "NEW"
        with mock.patch.object(config.os, "fsync", side_effect=OSError("disk full")):
            self.settings.save()
        self.assertEqual(self.path.read_bytes(), before)
        self.settings.save()
        self.assertEqual(config.Settings(self.path)["license"], "NEW")

    def test_a_broken_file_is_kept(self):
        broken = self.path.read_bytes()[:100]
        self.path.write_bytes(broken)
        config.Settings(self.path, "PC")
        self.assertEqual(self.path.with_name("s.json.broken").read_bytes(), broken)


class PythonVersionTest(unittest.TestCase):
    def test_the_installer_wants_what_pyav_needs(self):
        """Remote control needs PyAV 19, and that needs Python 3.12."""
        root = Path(__file__).resolve().parent.parent
        self.assertRegex((root / "requirements.txt").read_text("utf-8"), r"(?m)^av>=19")
        probe = re.search(r'"PROBE=(.*)"', (root / "install.bat").read_text("utf-8")).group(1)
        for version, bad in (((3, 11, 9), True), ((3, 12, 0), False)):
            with mock.patch.object(sys, "version_info", version), self.assertRaises(SystemExit) as end:
                exec(probe, {})
            self.assertEqual(bool(end.exception.code), bad)


class FullDisk(io.BytesIO):
    room = 0

    def write(self, data):
        if self.tell() + len(data) > self.room:
            raise OSError(28, "No space left on device")
        return super().write(data)


class RecorderTest(unittest.TestCase):
    def test_a_file_that_could_not_be_finished_is_an_error(self):
        real, disk = av.open, FullDisk()
        disk.room = 4096
        with tempfile.TemporaryDirectory() as d, mock.patch.object(
                record.av, "open", lambda path, mode, options: real(disk, mode, format="mp4", options=options)):
            rec = record.Recorder(Path(d), audio=False, stamp="full")
            for i in range(10):
                rec._next_video = 0
                rec.video(_frame(320, 640, i))
            rec.stop()
        self.assertTrue(rec.error)

    def test_records_video_and_audio(self):
        with tempfile.TemporaryDirectory() as d:
            rec = record.Recorder(Path(d), audio=True, stamp="test")
            for i in range(12):
                rec._next_video = 0  # bypass the frame-rate cap: frames come faster than real time here
                rec.video(_frame(321, 641, i))  # odd sizes are cropped to even ones
                rec.audio(np.zeros((1024, 2), dtype=np.int16))
                time.sleep(0.01)
            paths = rec.stop()
            self.assertEqual([p.name for p in paths], ["iPhone test.mp4"])
            with av.open(str(paths[0])) as f:
                v = f.streams.video[0]
                self.assertEqual((v.width, v.height), (320, 640))
                self.assertEqual(len(f.streams.audio), 1)
                self.assertGreaterEqual(sum(1 for _ in f.decode(video=0)), 10)

    def test_rotation_starts_a_new_part(self):
        with tempfile.TemporaryDirectory() as d:
            rec = record.Recorder(Path(d), audio=False, stamp="rot")
            for i, size in enumerate([(200, 400)] * 3 + [(400, 200)] * 3):
                rec._next_video = 0
                rec.video(_frame(*size, i))
            paths = rec.stop()
            self.assertEqual([p.name for p in paths], ["iPhone rot.mp4", "iPhone rot (2).mp4"])
            with av.open(str(paths[1])) as f:
                self.assertEqual(f.streams.video[0].width, 400)

    def test_stop_does_not_hang_when_the_encoder_died(self):
        with tempfile.TemporaryDirectory() as d:
            blocker = Path(d) / "file"
            blocker.write_text("x")
            rec = record.Recorder(blocker, audio=True, stamp="dead")  # folder is a file: mkdir fails
            for i in range(record.QUEUE + 50):
                rec._next_video = 0
                rec.video(_frame(64, 64, i))
                rec.audio(np.zeros((1024, 2), dtype=np.int16))
            t = time.monotonic()
            self.assertEqual(rec.stop(), [])
            self.assertLess(time.monotonic() - t, 3)
            self.assertFalse(rec.alive)
            self.assertTrue(rec.error)

    def test_audio_is_never_dropped(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(record, "QUEUE", 2):
            rec = record.Recorder(Path(d), audio=True, stamp="aud")
            rec._next_video = 0
            rec.video(_frame(64, 64, 0))
            for _ in range(40):
                rec.audio(np.full((1024, 2), 1000, dtype=np.int16))
                rec._next_video = 0
                rec.video(_frame(64, 64, 1))  # mostly dropped: the queue is tiny
            paths = rec.stop()
            with av.open(str(paths[0])) as f:
                samples = sum(fr.samples for fr in f.decode(audio=0))
        self.assertGreater(rec.dropped, 0)
        self.assertGreaterEqual(samples, 39 * 1024)

    def test_a_killed_recording_is_still_playable(self):
        with tempfile.TemporaryDirectory() as d:
            code = (
                "import sys, time, os, av, numpy as np\n"
                f"sys.path.insert(0, {str(Path(__file__).resolve().parent.parent)!r})\n"
                "from iphone_mirror import record\n"
                f"rec = record.Recorder({d!r}, audio=True, stamp='kill')\n"
                "for i in range(150):\n"
                "    img = np.full((64, 64, 3), i % 256, np.uint8)\n"
                "    rec.video(av.VideoFrame.from_ndarray(img, format='rgb24'))\n"
                "    rec.audio(np.zeros((1024, 2), np.int16))\n"
                "    time.sleep(0.034)\n"
                "time.sleep(0.5)\n"
                "os._exit(1)\n"
            )
            subprocess.run([sys.executable, "-c", code], timeout=60)
            path = Path(d) / "iPhone kill.mp4"
            with av.open(str(path)) as f:  # not finished, yet readable
                frames = sum(1 for _ in f.decode(video=0))
        self.assertGreater(frames, 30)  # all but the last fragment (key frame every 2 s)

    def test_static_screen_records_the_frame_already_shown(self):
        from iphone_mirror.airplay import Receiver

        rx = Receiver(config.Settings(Path(tempfile.mkdtemp()) / "s.json"), lambda *a: None, lambda *a: None)
        rx.decoder.last_frame = _frame(64, 128, 1)
        rx._mirror_owner = object()  # a session is mirroring, but the screen does not change
        with tempfile.TemporaryDirectory() as d:
            rx.start_recording(Path(d))
            paths = rx.stop_recording()
            self.assertEqual(len(paths), 1)
            with av.open(str(paths[0])) as f:
                self.assertEqual(sum(1 for _ in f.decode(video=0)), 1)

    def test_still_screen_keeps_the_real_length(self):
        with tempfile.TemporaryDirectory() as d:
            rec = record.Recorder(Path(d), audio=False, stamp="still")
            for i in (0, 255):  # the cap skips the second one, but it is what the iPhone still shows
                img = np.full((128, 64, 3), i, np.uint8)
                rec.video(av.VideoFrame.from_ndarray(img, format="rgb24").reformat(format="yuv420p"))
            time.sleep(1.3)
            length = rec.seconds
            path = rec.stop()[0]
            with av.open(str(path)) as f:
                frames = [(fr.time, fr.to_ndarray(format="gray").mean()) for fr in f.decode(video=0)]
            with av.open(str(path)) as f:
                keys = sum(p.is_keyframe for p in f.demux(video=0) if p.size)
        self.assertAlmostEqual(frames[-1][0], length, delta=0.2)
        self.assertGreater(frames[-1][1], 200)
        self.assertLess(len(frames), 8)
        self.assertEqual(keys, 1)

    def test_a_repeat_does_not_jump_ahead_of_queued_frames(self):
        up, side = _frame(64, 128, 1), _frame(128, 64, 2)
        pcm = np.zeros((1024, 2), dtype=np.int16)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(record.threading.Thread, "start"):
            rec = record.Recorder(Path(d), audio=True, stamp="rot")  # no thread: the encoder is busy
            t = rec.t0
            for item in (("v", (up, 0), t), ("a", pcm, t + 0.6), ("v", (up, 0), t + 0.61), ("v", (side, 0), t + 0.62),
                         ("end", None, t + 0.63)):
                rec._q.put(item)
            rec._shown = side, 0  # the iPhone was turned meanwhile
            rec._run()
            self.assertEqual(len(rec.paths), 2)

    def test_nothing_is_repeated_after_mirroring_stopped(self):
        from iphone_mirror.airplay import Receiver

        rx = Receiver(config.Settings(Path(tempfile.mkdtemp()) / "s.json"), lambda *a: None, lambda *a: None)
        with tempfile.TemporaryDirectory() as d:
            rec = rx.start_recording(Path(d))
            rec.video(_frame(64, 64, 0))
            rx.emit("mirror_stopped")
            time.sleep(0.7)
            rx.stop_recording()
        self.assertEqual(rec.frames, 1)

    def test_two_recordings_in_the_same_second(self):
        with tempfile.TemporaryDirectory() as d:
            paths = []
            for i in range(2):
                rec = record.Recorder(Path(d), audio=False, stamp="same")
                rec.video(_frame(64, 64, i))
                paths += rec.stop()
        self.assertEqual([p.name for p in paths], ["iPhone same.mp4", "iPhone same (2).mp4"])

    def test_frame_rate_cap(self):
        with tempfile.TemporaryDirectory() as d:
            rec = record.Recorder(Path(d), audio=False, stamp="cap")
            for i in range(20):  # all within a few ms: only the first passes the 30 fps cap
                rec.video(_frame(64, 64, i))
            rec.stop()
            self.assertEqual(rec.frames, 1)


class ShutdownTest(unittest.TestCase):
    def test_quit_during_startup_announcement_is_clean(self):
        import threading

        from iphone_mirror import discovery, net
        from iphone_mirror.airplay import Receiver

        slow_start = discovery.Advertiser.start

        def slow(self):
            time.sleep(2)
            slow_start(self)

        errors = []
        old_hook, threading.excepthook = threading.excepthook, lambda a: errors.append(a.exc_type.__name__)
        old_port, net.PORT = net.PORT, 7165
        try:
            with mock.patch.object(discovery.Advertiser, "start", slow):
                rx = Receiver(config.Settings(Path(tempfile.mkdtemp()) / "s.json"), lambda *a: None, lambda *a: None)
                rx.start()
                time.sleep(0.8)
                rx.stop()
                rx._thread.join(5)
        finally:
            threading.excepthook = old_hook
            net.PORT = old_port
        self.assertEqual(errors, [])


class AllowedDevicesTest(unittest.TestCase):
    """The simulated iPhone (tools/fake_iphone.py) against a real receiver on this PC."""

    def setUp(self):
        from iphone_mirror import net
        from iphone_mirror.airplay import Receiver

        for k, v in (("PORT", 0), ("BIND_HOST", "127.0.0.1"), ("ADVERTISE", False)):
            p = mock.patch.object(net, k, v)
            p.start()
            self.addCleanup(p.stop)
        self.settings = config.Settings(Path(tempfile.mkdtemp()) / "s.json", "Test PC")
        self.settings["audio"] = False
        self.events, self.shapes = [], []
        self.rx = Receiver(self.settings, on_frame=lambda a, w, h: self.shapes.append((w, h)),
                           on_event=lambda e, i: self.events.append((e, i)))
        self.rx.start()
        self.addCleanup(self.rx.stop)
        self.wait(lambda: self.rx.port)

    def wait(self, cond, seconds=15):
        end = time.monotonic() + seconds
        while not cond() and time.monotonic() < end:
            time.sleep(0.02)
        self.assertTrue(cond())

    def names(self):
        return [e for e, _ in self.events]

    def iphone(self, device_id, seconds="0.5", *key_and_pin):
        root = Path(__file__).resolve().parent.parent
        return subprocess.Popen([sys.executable, str(root / "tools" / "fake_iphone.py"), "127.0.0.1",
                                 str(self.rx.port), seconds, device_id, *key_and_pin],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def test_only_allowed_devices_can_mirror(self):
        self.rx.set_only_allowed(True)
        out = self.iphone("aa:bb:cc:00:00:01").communicate(timeout=60)[0]
        self.assertIn("-> 403", out)
        self.assertIn(("device_denied", {"name": "Test iPhone", "id": "AA:BB:CC:00:00:01"}), self.events)
        self.assertNotIn("connecting", self.names())  # the window must not come up for a stranger
        self.assertEqual(self.shapes, [])

        self.rx.allow_device("AA:BB:CC:00:00:01", "Test iPhone")
        p = self.iphone("aa:bb:cc:00:00:01")
        self.assertIn("session finished", p.communicate(timeout=60)[0])
        self.wait(lambda: self.shapes)
        self.assertIn("connecting", self.names())

        saved = config.Settings(self.settings.path)  # survives a restart
        self.assertEqual(saved["allowed_devices"], {"AA:BB:CC:00:00:01": "Test iPhone"})
        self.assertTrue(saved["only_allowed"])
        self.assertEqual(config.DEFAULTS["allowed_devices"], {})

    def with_code(self, device_id, key, wrong=False):
        n = len(self.events)
        p = self.iphone(device_id, "0.5", key, "pin")
        self.wait(lambda: any(e == "pin" for e, _ in self.events[n:]), 30)
        code = next(i["code"] for e, i in self.events[n:] if e == "pin")
        return p.communicate(f"{(int(code) + wrong) % 10000:04}\n", timeout=60)[0]

    def test_a_new_iphone_is_given_a_code(self):
        me, mine, other = "AA:BB:CC:00:00:01", "11" * 32, "22" * 32
        known = self.rx.pk_hex
        self.rx.set_only_allowed(True)
        self.assertNotEqual(self.rx.pk_hex, known)  # an iPhone that knows this PC would not ask for the code
        self.assertEqual(discovery.airplay_txt(self.settings, "")["pw"], "true")
        self.assertIn("-> 470", self.with_code(me, mine, wrong=True))
        self.assertEqual(self.events[-1], ("pin", {"code": ""}))
        self.assertEqual((self.settings["allowed_devices"], self.settings["paired_keys"]), ({}, {}))

        self.assertIn("session finished", self.with_code(me, mine))
        self.assertEqual(self.settings["allowed_devices"], {me: "Test iPhone"})
        self.assertIn("session finished", self.iphone(me, "0.5", mine).communicate(timeout=60)[0])  # no code again
        self.assertIn("-> 403", self.iphone(me, "0.5", other).communicate(timeout=60)[0])  # a copied ID
        self.rx.forget_device(me)
        self.assertIn("-> 403", self.iphone(me, "0.5", mine).communicate(timeout=60)[0])

    def test_codes_cannot_be_tried_one_after_the_other(self):
        self.assertRaises(airplay.DeviceDenied, self.rx.new_pin)  # nobody has to type one now
        self.rx.set_only_allowed(True)
        self.assertRaises(airplay.DeviceDenied, self.rx.take_pin)
        self.rx.new_pin()
        self.rx.take_pin()
        self.assertRaises(airplay.DeviceDenied, self.rx.take_pin)  # one try
        self.rx.new_pin()
        self.rx.cancel_pin()
        self.assertRaises(airplay.DeviceDenied, self.rx.take_pin)
        for _ in range(airplay.PIN_TRIES):
            self.rx.new_pin()
            self.rx.pin_answered(False)
        self.assertRaises(airplay.DeviceDenied, self.rx.new_pin)

    def test_a_stranger_cannot_take_over_a_running_session(self):
        mine = self.iphone("AA:BB:CC:00:00:01", "8")
        try:
            self.wait(lambda: self.shapes, 30)
            self.rx.set_only_allowed(True)  # the iPhone mirroring now stays allowed
            owner = self.rx._mirror_owner
            self.assertIn("-> 403", self.iphone("AA:BB:CC:00:00:02").communicate(timeout=60)[0])
            self.assertIs(self.rx._mirror_owner, owner)
            self.assertNotIn("mirror_stopped", self.names())
            n = len(self.shapes)
            self.wait(lambda: len(self.shapes) > n)  # frames keep coming
        finally:
            mine.kill()
            mine.communicate()

    def test_off_by_default_and_damaged_list(self):
        self.assertTrue(self.rx.is_allowed("ANY"))
        self.settings["only_allowed"] = True
        self.settings["allowed_devices"] = ["damaged"]
        self.assertFalse(self.rx.is_allowed("damaged"))
        self.rx.allow_device("", "no ID")  # a device without an ID can never be allowed
        self.assertFalse(self.rx.is_allowed(""))
        self.rx.allow_device("X", "iPhone")
        self.assertTrue(self.rx.is_allowed("X"))
        self.settings["allowed_devices"] = {" aa:01": "edited by hand", "   ": "empty", 123: "number"}
        self.assertTrue(self.rx.is_allowed("AA:01"))
        self.assertTrue(self.rx.is_allowed("aa:01"))
        self.assertFalse(self.rx.is_allowed(""))
        self.assertFalse(self.rx.is_allowed("   "))
        self.rx.allow_device("bb:02", "lower case")
        self.assertTrue(self.rx.is_allowed("bb:02"))
        self.rx.forget_device("bb:02")
        self.rx.forget_device("aa:01")
        self.assertEqual(self.settings["allowed_devices"], {"123": "number"})
        self.settings["allowed_devices"] = {"X": "iPhone"}
        self.rx.forget_device("X")
        self.assertFalse(self.rx.is_allowed("X"))


class AddressChangeTest(unittest.TestCase):
    def test_a_new_address_is_announced_by_itself(self):
        from iphone_mirror import airplay, net

        settings, events, announced = config.Settings(Path(tempfile.mkdtemp()) / "s.json"), [], []
        address, fail = [["192.168.1.28"]], [False]

        class Advertiser:
            addresses = []

            def __init__(self, *_):
                pass

            def start(self):
                self.addresses = address[0]
                if fail[0]:
                    fail[0] = False
                    raise OSError("network is just coming up")
                announced.append(self.addresses)

            def stop(self):
                pass

        def wait(count):
            deadline = time.monotonic() + 5
            while len(announced) < count and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.1)  # some more checks: they must not announce it again
            return announced

        with mock.patch.object(airplay.discovery, "Advertiser", Advertiser), mock.patch.object(net, "PORT", 0), \
                mock.patch.object(airplay.discovery, "local_ipv4_addresses", lambda: address[0]), \
                mock.patch.object(airplay, "ADDRESS_CHECK_S", 0.01):
            rx = airplay.Receiver(settings, lambda *a: None, lambda e, i: events.append((e, i.get("addresses"))))
            rx.start()
            try:
                self.assertEqual(wait(1), [["192.168.1.28"]])
                address[0] = []  # no network for a moment
                time.sleep(0.1)
                fail[0], address[0] = True, ["192.168.1.6"]
                self.assertEqual(wait(2), [["192.168.1.28"], ["192.168.1.6"]])
                self.assertEqual(events[-1], ("listening", ["192.168.1.6"]))
                rx.set_advertised(False)
                rx._mdns.submit(lambda: None).result(timeout=5)
                address[0] = ["192.168.1.7"]
                time.sleep(0.1)
                self.assertEqual(len(announced), 2)  # hidden stays hidden
            finally:
                rx.stop()


class AdvertiseTest(unittest.TestCase):
    """Real mDNS on this machine: skipped where multicast does not work."""

    def test_hide_and_show_in_screen_mirroring(self):
        from zeroconf import Zeroconf

        from iphone_mirror import net
        from iphone_mirror.airplay import Receiver

        name = f"PocketPane Test {time.time_ns() % 100000}"
        old_port, net.PORT = net.PORT, 7161
        settings = config.Settings(Path(tempfile.mkdtemp()) / "s.json")
        settings["name"] = name
        events = []
        rx = Receiver(settings, on_frame=lambda *a: None, on_event=lambda e, i: events.append(e))
        try:
            rx.start()
            deadline = time.monotonic() + 15
            while "listening" not in events and time.monotonic() < deadline:
                time.sleep(0.1)

            def seen():
                z = Zeroconf()
                try:
                    return z.get_service_info("_airplay._tcp.local.", f"{name}._airplay._tcp.local.", 2500) is not None
                finally:
                    z.close()

            if not seen():
                self.skipTest("mDNS lookups do not work here")
            rx.set_advertised(False)
            time.sleep(1.5)
            self.assertFalse(seen())
            rx.set_advertised(True)
            time.sleep(1.5)
            self.assertTrue(seen())
            for on in (False, True, False, True, False):  # quick clicks: the last one wins
                rx.set_advertised(on)
            rx._mdns.submit(lambda: None).result(timeout=20)  # wait for the queued changes
            self.assertFalse(seen())
            self.assertFalse(rx.advertised)
        finally:
            rx.stop()
            net.PORT = old_port


if __name__ == "__main__":
    unittest.main()
