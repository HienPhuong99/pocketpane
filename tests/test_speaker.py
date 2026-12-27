"""Where the iPhone's sound is played, and how late."""
import sys
import time
import unittest
from unittest import mock

import numpy as np

from iphone_mirror import audio


class FakeSound:
    """sounddevice, with a device list that is only read again after _initialize, as PortAudio does."""
    WasapiSettings = mock.Mock

    def __init__(self, *names, wasapi=True):
        self.plugged, self.opened, self.live, self.wasapi = list(names), [], 0, wasapi
        self._initialize()

    def _initialize(self):
        self.names = list(self.plugged)

    def _terminate(self):
        assert not self.live, "a stream is still open"

    def query_hostapis(self):
        return [{"name": n, "devices": list(range(len(self.names)))} for n in ("MME", "Windows WASAPI")]

    def query_devices(self, i):
        return {"name": self.names[i], "max_output_channels": 2}

    def OutputStream(self, device, extra_settings, **_):
        if extra_settings is not None and not self.wasapi:
            raise OSError("no WASAPI")
        self.opened.append(self.names[device])
        self.live += 1
        return mock.Mock(latency=0.03, close=lambda: setattr(self, "live", self.live - 1))


class SpeakerTest(unittest.TestCase):
    def play(self, sound, speaker=""):
        """Windows plays on the first one."""
        for p in (mock.patch.dict(sys.modules, sounddevice=sound), mock.patch.object(audio.Player, "CHECK_S", 0),
                  mock.patch.object(audio, "speakers", lambda: [n[:31] for n in sound.plugged]),
                  mock.patch.object(audio, "windows_speaker", lambda: sound.plugged[0][:31])):
            p.start()
            self.addCleanup(p.stop)
        player = audio.Player(speaker)
        self.addCleanup(player.close)
        return player

    def write_until(self, player, sound, opened):
        end = time.monotonic() + 3
        while sound.opened[-1] != opened and time.monotonic() < end:
            player._called = time.monotonic()  # the output is running
            player.write(np.zeros((480, 2), np.int16))
            time.sleep(0.02)
        self.assertEqual(sound.opened[-1], opened)

    def test_unplugged_and_back(self):
        sound = FakeSound("Desk", "Headphones")
        player = self.play(sound, "Headphones")
        self.assertEqual(sound.opened, ["Headphones"])
        sound.plugged.remove("Headphones")
        self.write_until(player, sound, "Desk")
        sound.plugged.append("Headphones")
        self.write_until(player, sound, "Headphones")

    def test_goes_along_with_windows(self):
        sound = FakeSound("Desk", "Headphones with a name that Windows cuts")
        player = self.play(sound)
        self.assertEqual(sound.opened, ["Desk"])
        sound.plugged.reverse()
        self.write_until(player, sound, "Headphones with a name that Windows cuts")

    def test_change_while_playing_and_close(self):
        sound = FakeSound("Desk", "Headphones", wasapi=False)  # the slower way then
        player = self.play(sound)
        self.assertEqual(sound.opened, ["Desk"])
        player.select("Headphones")
        self.write_until(player, sound, "Headphones")
        player.close()
        player._open()  # a change that was still on its way
        self.assertEqual(sound.live, 0)

    def test_windows_list_is_the_one_of_portaudio(self):
        import sounddevice as sd

        mme = next((a for a in sd.query_hostapis() if a["name"] == "MME"), {"devices": ()})
        names = [d["name"] for d in map(sd.query_devices, mme["devices"]) if d["max_output_channels"]]
        self.assertEqual(audio.speakers(), names[1:])  # without the Sound Mapper
        self.assertIn(audio.windows_speaker(), names or [""])


class DelayTest(unittest.TestCase):
    """The clock runs by hand: 10 ms of sound are written and played in every step."""
    STEP = 441

    def setUp(self):
        self.now = 100.0
        with mock.patch.object(audio.Player, "_open"):
            self.player = audio.Player()
        for p in (mock.patch.object(audio.time, "monotonic", lambda: self.now), mock.patch.object(self.player, "_check")):
            p.start()
            self.addCleanup(p.stop)

    def step(self, write=1, play=True):
        self.now += 0.01
        for _ in range(write):
            self.player.write(np.ones((self.STEP, 2), np.int16))
        out = np.zeros((self.STEP, 2), np.int16)
        if play:
            self.player._callback(out, self.STEP, None, None)
        return bool(out.all())

    def ms(self):
        return self.player._buffered / audio.RATE * 1000

    def test_a_burst_does_not_make_everything_later_for_good(self):
        for _ in range(20):
            self.step()
        self.assertLessEqual(self.ms(), 40)
        self.step(write=25)  # the Wi-Fi was away for a moment
        self.assertGreater(self.ms(), 200)
        self.assertTrue(all(self.step() for _ in range(450)))  # and nothing is missing
        self.assertLessEqual(self.ms(), 40)

    def test_bad_wifi_gets_more_buffer_and_a_pause_does_not(self):
        for _ in range(20):
            self.step()
        for _ in range(8):  # late again and again
            for _ in range(12):
                self.step(write=0)
            for _ in range(20):
                self.step()
        self.assertEqual(self.player._spare, self.player.MAX_SPARE)
        self.player.flush()
        for _ in range(3):
            for _ in range(100):
                self.step(write=0)
            for _ in range(20):
                self.step()
        self.assertEqual(self.player._spare, self.player.SPARE)


if __name__ == "__main__":
    unittest.main()
