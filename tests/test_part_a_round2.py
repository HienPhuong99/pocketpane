"""Hardening tests for Season 3 Round 2 Part A (video, audio, airplay, record, ui).

All tests run offline with real PyAV codecs, loopback sockets, and offscreen Qt
(chua thu tren may that / not tested on a real iPhone).
"""
from __future__ import annotations

import asyncio
import math
import os
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import av
import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtWidgets import QApplication  # noqa: E402

from iphone_mirror import airplay, audio, config, record, ui, video  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _encode_one_aac_packet() -> bytes:
    enc = av.CodecContext.create("aac", "w")
    enc.sample_rate = audio.RATE
    enc.layout = "stereo"
    enc.format = "fltp"
    enc.open()
    pcm = np.zeros((2, 1024), dtype=np.float32)
    af = av.AudioFrame.from_ndarray(pcm, format="fltp", layout="stereo")
    af.sample_rate = audio.RATE
    af.pts = 0
    pkts = list(enc.encode(af)) + list(enc.encode(None))
    return bytes(pkts[0])


def _encode_one_h264_idr() -> bytes:
    enc = av.CodecContext.create("libx264", "w")
    enc.width = 64
    enc.height = 64
    enc.pix_fmt = "yuv420p"
    enc.time_base = enc.codec_context.time_base if hasattr(enc, "codec_context") else enc.time_base
    enc.options = {"preset": "ultrafast", "tune": "zerolatency"}
    enc.open()
    img = np.full((64, 64, 3), 120, dtype=np.uint8)
    vf = av.VideoFrame.from_ndarray(img, format="rgb24").reformat(format="yuv420p")
    vf.pts = 0
    pkts = list(enc.encode(vf)) + list(enc.encode(None))
    return b"".join(bytes(p) for p in pkts)


def _make_fake_player():
    class FakePlayer:
        def __init__(self):
            self.chunks = []

        def write(self, pcm):
            self.chunks.append(pcm)

        def flush(self):
            pass

    return FakePlayer()


class DecoderEmptyPacketTest(unittest.TestCase):
    def test_empty_rtp_audio_packet_does_not_flush_decoder_to_eof(self):
        player = _make_fake_player()
        # Use identity-like decryptor by feeding ciphertext? Actually encrypt valid AAC with same key/iv
        aeskey = bytes(16)
        aesiv = bytes(16)
        stream = audio.AudioStream(aeskey, aesiv, ct=4, player=player)  # AAC-LC

        # 12-byte RTP header with zero payload (seq 1) must be ignored
        stream._data(b"\x80\x60\x00\x01" + b"\x00" * 8)
        self.assertIsNone(stream._last_seq)

        raw_aac = _encode_one_aac_packet()
        # Encrypt the 16-byte aligned prefix with AES-CBC so AudioStream._data decrypts back to raw_aac
        n = len(raw_aac) // 16 * 16
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        enc = Cipher(algorithms.AES(aeskey), modes.CBC(aesiv)).encryptor()
        ct_payload = enc.update(raw_aac[:n]) + raw_aac[n:]
        stream._data(b"\x80\x60\x00\x02" + b"\x00" * 8 + ct_payload)
        self.assertEqual(stream._last_seq, 2)
        self.assertGreater(stream._decoded, 0)
        self.assertGreater(len(player.chunks), 0)

    def test_empty_video_packet_does_not_flush_h264_decoder_to_eof(self):
        self.assertIsNone(video.avcc_to_annexb(b""))
        decoded = []
        dec = video.VideoDecoder(on_frame=lambda img, w, h: decoded.append((w, h)))
        dec.visible = False
        dec.start()
        try:
            dec.submit(b"")
            idr = _encode_one_h264_idr()
            dec.submit(idr)
            deadline = time.monotonic() + 5.0
            while not decoded and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(decoded, [(64, 64)])
        finally:
            dec.stop()
            dec.join(timeout=3.0)


class MalformedPacketHardeningTest(unittest.TestCase):
    def test_mirror_stream_rejects_truncated_and_non_finite_codec_config(self):
        events = []
        ms = video.MirrorStream(bytes(16), 1, mock.MagicMock(), lambda e, **kw: events.append((e, kw)))
        hdr = bytearray(128)
        hdr[4] = 1  # codec config
        struct.pack_into("<ff", hdr, 56, 390.0, 844.0)

        for bad_payload in (
            b"",
            b"\x00" * 8,
            b"\x01\x00\x00\x00\x00\x00\x00\x20\x67\x64\x00",  # sps_size=32 past end
            b"\x01\x00\x00\x00\x00\x00\x00\x02\x67\x64\x00\x00\x10\x68",  # pps_size=16 past end
            b"\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00",  # sps_size=0
        ):
            ms._packet(bytes(hdr), bad_payload)
        self.assertIsNone(ms._sps_pps)
        self.assertEqual(events, [])

        # Valid SPS/PPS but NaN / inf dimensions must not emit format
        valid_cfg = b"\x01\x00\x00\x00\x00\x00\x00\x02\x67\x64\x00\x00\x02\x68\xee"
        for bad_w, bad_h in ((math.nan, 844.0), (390.0, math.inf), (0.0, 844.0), (-10.0, 100.0)):
            bad_hdr = bytearray(128)
            bad_hdr[4] = 1
            struct.pack_into("<ff", bad_hdr, 56, bad_w, bad_h)
            ms._packet(bytes(bad_hdr), valid_cfg)
        self.assertEqual(events, [])

        # Empty ptype=0 packet does not touch decoder
        data_hdr = bytearray(128)
        data_hdr[4] = 0
        ms._packet(bytes(data_hdr), b"")
        ms.decoder.submit.assert_not_called()

    def test_mirror_stream_closes_on_oversized_packet_length(self):
        async def run():
            events = []
            ms = video.MirrorStream(bytes(16), 1, mock.MagicMock(), lambda e, **kw: events.append(e))
            port = await ms.start()
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                hdr = bytearray(128)
                struct.pack_into("<I", hdr, 0, video.MAX_VIDEO_PACKET + 1)
                writer.write(bytes(hdr))
                await writer.drain()
                eof = await asyncio.wait_for(reader.read(16), timeout=3.0)
                self.assertEqual(eof, b"")
                writer.close()
                await writer.wait_closed()
            finally:
                await ms.stop()

        asyncio.run(run())

    def test_rtsp_read_request_rejects_bad_content_length_and_non_finite_volume(self):
        with tempfile.TemporaryDirectory() as d:
            rx = airplay.Receiver(config.Settings(Path(d) / "s.json"), lambda *a: None, lambda *a: None)
            writer = mock.MagicMock()
            writer.get_extra_info.return_value = ("127.0.0.1", 12345)

            async def read_case(raw_req: bytes):
                reader = asyncio.StreamReader()
                reader.feed_data(raw_req)
                reader.feed_eof()
                conn = airplay.Connection(rx, reader, writer)
                return await conn._read_request()

            for bad_len in ("-1", "abc", str(airplay.MAX_RTSP_BODY + 1)):
                raw = f"POST /info RTSP/1.0\r\nContent-Length: {bad_len}\r\n\r\n".encode()
                self.assertIsNone(asyncio.run(read_case(raw)), bad_len)

            conn = airplay.Connection(rx, None, writer)
            for bad_vol in (b"volume: nan\r\n", b"volume: inf\r\n", b"volume: -inf\r\n"):
                req = airplay.Request("SET_PARAMETER", "*", "RTSP/1.0", {"content-type": "text/parameters"}, bad_vol)
                conn.on_set_parameter(req)
                self.assertEqual(rx.volume_db, 0.0)


class HandoverStaleMirrorStoppedTest(unittest.TestCase):
    def test_replacing_mirror_owner_does_not_emit_stale_mirror_stopped(self):
        async def run():
            events = []
            with tempfile.TemporaryDirectory() as d:
                rx = airplay.Receiver(
                    config.Settings(Path(d) / "s.json"),
                    lambda *a: None,
                    lambda e, info: events.append(e),
                )
                w1 = mock.MagicMock()
                w1.get_extra_info.return_value = ("127.0.0.1", 1001)
                w2 = mock.MagicMock()
                w2.get_extra_info.return_value = ("127.0.0.1", 1002)
                conn_a = airplay.Connection(rx, asyncio.StreamReader(), w1)
                conn_b = airplay.Connection(rx, asyncio.StreamReader(), w2)

                conn_a.mirror = video.MirrorStream(bytes(16), 1, rx.decoder, conn_a._mirror_event)
                port_a = await conn_a.mirror.start()
                await rx.claim_mirror(conn_a)
                r_a, wr_a = await asyncio.open_connection("127.0.0.1", port_a)
                await asyncio.sleep(0.05)

                # Attach a mock recorder to verify video_ended() is NOT called during handover
                fake_rec = mock.MagicMock()
                rx.recorder = fake_rec

                # conn_b takes over ownership while conn_a's stream is stopped and cleaned up
                conn_b.mirror = video.MirrorStream(bytes(16), 2, rx.decoder, conn_b._mirror_event)
                await conn_b.mirror.start()
                await rx.claim_mirror(conn_b)
                await conn_a.cleanup()
                await asyncio.sleep(0.05)
                wr_a.close()
                await wr_a.wait_closed()
                self.assertNotIn("mirror_stopped", events)
                fake_rec.video_ended.assert_not_called()

                # Normal cleanup of active owner conn_b DOES emit mirror_stopped
                await conn_b.cleanup()
                self.assertEqual(events.count("mirror_stopped"), 1)
                fake_rec.video_ended.assert_called_once()

        asyncio.run(run())


class StrangerOnTheNetworkTest(unittest.TestCase):
    """Anyone on the Wi-Fi can reach the ports. That must not disturb the iPhone that is shown."""

    def setUp(self):
        self.events = []
        self.rx = airplay.Receiver(config.Settings(Path(tempfile.mkdtemp()) / "s.json"), lambda *a: None,
                                   lambda e, info: self.events.append(e))
        self.rx.player = mock.MagicMock()

    def connection(self, ip="127.0.0.1"):
        writer = mock.MagicMock()
        writer.get_extra_info.return_value = (ip, 1000)
        conn = airplay.Connection(self.rx, None, writer)
        conn.aeskey, conn.aesiv = bytes(16), bytes(16)
        return conn

    def request(self, conn, method, plist=None, volume=None):
        body = airplay._bplist(plist) if plist else f"volume: {volume}\r\n".encode()
        req = airplay.Request(method, "*", "RTSP/1.0", {"content-type": "text/parameters"}, body)
        return conn._dispatch(req)

    def test_only_the_iphone_that_plays_sets_the_volume(self):
        async def run():
            sound = {"streams": [{"type": 96, "ct": 8}]}
            iphone, stranger, next_one = self.connection(), self.connection(), self.connection()
            await self.request(iphone, "SET_PARAMETER", volume=-10)  # before its sound: counts once that starts
            self.assertEqual(self.rx.volume_db, 0)
            await self.request(iphone, "SETUP", sound)
            self.assertEqual(self.rx.volume_db, -10)
            await self.request(stranger, "SET_PARAMETER", volume=-144)
            await stranger.cleanup()
            self.assertEqual(self.rx.volume_db, -10)
            await self.request(iphone, "SET_PARAMETER", volume=-144)
            self.assertEqual(self.rx.volume_db, -144)
            await self.request(next_one, "SETUP", sound)  # takes over, with its own volume
            self.assertEqual((self.rx.volume_db, iphone.audio), (0, None))
            await self.request(next_one, "SET_PARAMETER", volume=-144)
            await next_one.cleanup()
            self.assertEqual(self.rx.volume_db, 0)  # the sound of a directly connected iPhone is not muted

        asyncio.run(run())

    def test_another_connection_does_not_stop_the_picture(self):
        async def run():
            iphone = self.connection()
            await self.rx.claim_mirror(iphone)
            iphone.mirror = video.MirrorStream(bytes(16), 1, mock.MagicMock(), iphone._mirror_event, "127.0.0.1")
            port = await iphone.mirror.start()
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            await asyncio.sleep(0.05)
            second, w2 = await asyncio.open_connection("127.0.0.1", port)
            self.assertEqual(await asyncio.wait_for(second.read(1), 3), b"")  # hung up on
            w2.close()
            await asyncio.sleep(0.05)
            iphone.mirror.decoder.reset.assert_called_once()
            self.assertEqual(self.events, [])
            await iphone.mirror.stop()
            self.assertEqual(await asyncio.wait_for(reader.read(1), 3), b"")  # and nothing stays open
            writer.close()

            foreign = video.MirrorStream(bytes(16), 1, mock.MagicMock(), iphone._mirror_event, "192.0.2.7")
            r, w = await asyncio.open_connection("127.0.0.1", await foreign.start())
            self.assertEqual(await asyncio.wait_for(r.read(1), 3), b"")
            foreign.decoder.reset.assert_not_called()
            w.close()
            await foreign.stop()

        asyncio.run(run())

    def test_sound_from_elsewhere_is_dropped(self):
        got = []
        proto = audio._Proto(got.append, "192.0.2.7")
        proto.datagram_received(b"noise", ("192.0.2.8", 5))
        proto.datagram_received(b"sound", ("192.0.2.7", 5))
        self.assertEqual(got, [b"sound"])

    def test_a_name_cannot_turn_the_text_around(self):
        self.assertEqual(airplay.clean_name("\u202eenohPi\u202c  của  An"), "enohPi của An")


class RecordAndUiRound2Test(unittest.TestCase):
    def test_recorder_resets_last_key_on_rotation(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(record.threading.Thread, "start"):
            rec = record.Recorder(Path(d), audio=False, stamp="gop")
            rec._last_key = 0.0
            rec._open(64, 128, 50.0)
            try:
                self.assertEqual(rec._last_key, 50.0)
            finally:
                rec._close()

    def test_ui_screenshot_same_second_does_not_overwrite_and_guards(self):
        tmp = tempfile.mkdtemp()
        win = ui.PhoneWindow(config.Settings(Path(tmp) / "s.json"), None)
        img = np.full((128, 60, 3), 180, dtype=np.uint8)
        win.rx = SimpleNamespace(
            decoder=SimpleNamespace(last_frame=av.VideoFrame.from_ndarray(img, format="rgb24"), target=None),
            recorder=None,
            muted=False,
        )
        win.on_frame(np.zeros((128, 60, 4), dtype=np.uint8), 60, 128)

        # Invalid zero dimensions do not raise ZeroDivisionError
        win.on_frame(np.zeros((128, 60, 4), dtype=np.uint8), 0, 0)

        # Two screenshots in the same second produce two distinct files
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(ui.Path, "home", return_value=Path(d)), \
                mock.patch.object(ui.time, "strftime", return_value="2026-12-24 18-30-00"):
            win.screenshot()
            win.screenshot()
            files = {p.name for p in (Path(d) / "Pictures" / ui.APP_NAME).glob("*.png")}
        self.assertEqual(files, {"iPhone 2026-12-24 18-30-00.png", "iPhone 2026-12-24 18-30-00 (2).png"})

        # Folder open slots survive OSError / AttributeError cleanly
        with tempfile.TemporaryDirectory() as d:
            win._saved_folder = Path(d)
            with mock.patch.object(ui.os, "startfile", side_effect=OSError("no shell"), create=True):
                win._open_saved_folder()
                win._open_media_folder()
        win.close()


if __name__ == "__main__":
    unittest.main()
