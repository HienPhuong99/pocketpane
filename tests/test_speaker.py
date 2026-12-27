"""The speaker that the user chose: found by name, left when it is unplugged, taken again when it is back."""
import sys
import time
import unittest
from unittest import mock

import numpy as np

from iphone_mirror import audio


class FakeSound:
    """sounddevice, with a device list that is only read again after _initialize, as PortAudio does."""

    def __init__(self, *names):
        self.plugged, self.opened, self.live = ["Mapper", *names], [], 0
        self._initialize()

    def _initialize(self):
        self.names = list(self.plugged)

    def _terminate(self):
        assert not self.live, "a stream is still open"

    def query_hostapis(self):
        return [{"name": "MME", "devices": list(range(len(self.names)))}]

    def query_devices(self, i):
        return {"name": self.names[i], "max_output_channels": 2}

    def OutputStream(self, device, **_):
        self.opened.append(self.names[device])
        self.live += 1
        return mock.Mock(close=lambda: setattr(self, "live", self.live - 1))


class SpeakerTest(unittest.TestCase):
    def play(self, sound, speaker):
        for p in (mock.patch.dict(sys.modules, sounddevice=sound), mock.patch.object(audio.Player, "CHECK_S", 0),
                  mock.patch.object(audio, "speakers", lambda: sound.plugged[1:])):
            p.start()
            self.addCleanup(p.stop)
        player = audio.Player(speaker)
        self.addCleanup(player.close)
        player._callback(np.zeros((1, 2), np.int16), 1, None, None)
        return player

    def write_until(self, player, sound, opened):
        end = time.monotonic() + 3
        while sound.opened[-1] != opened and time.monotonic() < end:
            player._called = time.monotonic() + 9  # the output is running
            player.write(np.zeros((480, 2), np.int16))
            time.sleep(0.02)
        self.assertEqual(sound.opened[-1], opened)

    def test_unplugged_and_back(self):
        sound = FakeSound("Desk", "Headphones")
        player = self.play(sound, "Headphones")
        self.assertEqual(sound.opened, ["Headphones"])
        sound.plugged.remove("Headphones")
        self.write_until(player, sound, "Mapper")
        sound.plugged.append("Headphones")
        self.write_until(player, sound, "Headphones")

    def test_change_while_playing_and_close(self):
        sound = FakeSound("Desk")
        player = self.play(sound, "")
        self.assertEqual(sound.opened, ["Mapper"])
        player.select("Desk")
        self.write_until(player, sound, "Desk")
        player.close()
        player._open()  # a change that was still on its way
        self.assertEqual(sound.live, 0)

    def test_windows_list_is_the_one_of_portaudio(self):
        import sounddevice as sd

        mme = next((a for a in sd.query_hostapis() if a["name"] == "MME"), {"devices": ()})
        names = [d["name"] for d in map(sd.query_devices, mme["devices"]) if d["max_output_channels"]]
        self.assertEqual(audio.speakers(), names[1:])  # without the Sound Mapper


if __name__ == "__main__":
    unittest.main()
