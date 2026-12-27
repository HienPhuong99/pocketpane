"""Tests for remote control by a browser: who gets in, what a guest can do, and that everything is let go."""
import base64
import contextlib
import http.client
import json
import logging
import os
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import wsproto
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from wsproto.events import AcceptConnection, BytesMessage, CloseConnection, Request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iphone_mirror.remote import gate, pc_input, server, targets, tunnel  # noqa: E402

KEY_FRAME = b"\0\0\0\1\x67\x64\x00\x2a\x01\0\0\0\1\x68\x01\0\0\0\1\x65\x01\x02"


class Source(threading.Thread):
    def __init__(self, on_frame, ready):
        super().__init__(daemon=True)
        self.on_frame, self.ready, self.keys, self.over = on_frame, ready, 0, threading.Event()

    def run(self):
        self.on_frame(KEY_FRAME, True, 640, 360, 0)
        while not self.over.wait(0.02):
            if self.ready():
                self.on_frame(b"\0\0\0\1\x41" + bytes(3000), False, 640, 360, 0)

    def request_key(self):
        self.keys += 1

    def set_quality(self, **quality):
        pass

    def stop(self):
        self.over.set()
        self.join(5)


class Target:
    name = "pc"

    def __init__(self):
        self.done, self.sources, self.released, self.slow = [], [], 0, 0

    def source(self, on_frame, ready, bitrate):
        self.sources.append(Source(on_frame, ready))
        return self.sources[-1]

    def apply(self, event):
        time.sleep(self.slow)
        if event[0] == "bad":
            raise ValueError("bad")
        if event[0] == "fails":
            raise RuntimeError(f"could not type {event[1]}")
        self.done.append(event)

    def release(self):
        self.released += 1
        self.done.append("released")

    longest = 100
    join = staticmethod(targets.Pc.join)
    height = staticmethod(lambda bitrate: 1080)
    trouble = cursor = staticmethod(lambda: None)


class Browser:
    """What app.js does."""

    def __init__(self, remote, link, host="h.test", origin="https://h.test", secret=None, device=None):
        self.key = device or secret or base64.urlsafe_b64decode(link.partition("#")[2] + "==")
        self.sock = socket.create_connection(("127.0.0.1", remote.port), 5)
        self.ws = wsproto.WSConnection(wsproto.ConnectionType.CLIENT)
        headers = [(b"Origin", origin.encode())] if origin else []
        self.sock.sendall(self.ws.send(Request(host=host, target="/ws", extra_headers=headers)))
        self.events, self.code, self.raw = [], None, []
        nonce, mine = self.message(), os.urandom(32)
        self.nonces = nonce, mine
        self.sock.sendall(self.ws.send(BytesMessage(bytes([bool(device)]) + mine + gate.hmac.digest(
            self.key, b"hello" + nonce + mine, "sha256"))))
        other = gate.Channel(self.key, nonce + mine)
        self.sealer, self.opener, self.out, self.got = other._in, other._out, 0, 0

    def message(self, timeout=5):
        self.sock.settimeout(timeout)
        parts = b""
        while True:
            for event in self.ws.events():
                if isinstance(event, AcceptConnection):
                    continue
                if isinstance(event, CloseConnection):
                    self.code = event.code
                    return None
                if isinstance(event, BytesMessage):
                    parts += event.data
                    if event.message_finished:
                        return bytes(parts)
            try:
                data = self.sock.recv(65536)
            except ConnectionError:
                data = b""
            if not data:
                return None
            self.ws.receive_data(data)

    def hear(self, timeout=5):
        message = self.message(timeout)
        if message is None:
            return None
        self.got += 1
        plain = self.opener.decrypt(gate.struct.pack(">4xQ", self.got), message, None)
        return plain[0], plain[1:]

    def until(self, state):
        while (heard := self.hear()) is not None:
            if heard[0] == server.STATE and (said := json.loads(heard[1]))["state"] == state:
                return said
        return None

    def seal(self, said):
        self.out += 1
        return self.sealer.encrypt(gate.struct.pack(">4xQ", self.out), json.dumps(said).encode(), None)

    def say(self, **said):
        self.sock.sendall(self.ws.send(BytesMessage(self.seal(said))))

    def close(self):
        self.sock.close()


def wait_for(what, timeout=5):
    until = time.monotonic() + timeout
    while not what() and time.monotonic() < until:
        time.sleep(0.01)
    return what()


class RemoteTest(unittest.TestCase):
    def setUp(self):
        self.asked, self.changes, self.answers = [], [], True
        self.target = Target()
        self.browsers = []

    def start(self, **options):
        def ask(name, code, answer):
            self.asked.append((name, code, answer))
            if self.answers is not None:
                answer(self.answers)
        self.remote = server.Remote(self.target, ask, lambda *change: self.changes.append(change), **options)
        self.remote.hosts.add("h.test")
        self.remote.start()
        self.addCleanup(self.remote.wait_stopped)
        self.addCleanup(self.remote.stop)
        self.link = self.remote.link("h.test")
        return self.remote

    def browser(self, **options):
        b = Browser(self.remote, self.link, **options)
        self.addCleanup(b.close)
        return b

    def enter(self):
        b = self.browser()
        b.device = bytes.fromhex(b.until("key")["key"])
        self.assertEqual(b.until("in")["what"], "pc")
        return b

    def get(self, path="/", **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.remote.port, timeout=5)
        self.addCleanup(c.close)
        c.request("GET", path, headers={"Host": "h.test", **headers})
        r = c.getresponse()
        return r, r.read()

    def test_same_network_uses_posts(self):
        self.start()
        down = socket.create_connection(("127.0.0.1", self.remote.port), 5)
        self.addCleanup(down.close)
        same = "Host: h.test\r\nOrigin: https://h.test\r\n"
        down.sendall(f"POST /down HTTP/1.1\r\n{same}Content-Length: 0\r\n\r\n".encode())
        stream = down.makefile("rb")
        self.addCleanup(stream.close)
        self.assertIn(b"200", stream.readline())
        while stream.readline() != b"\r\n":
            pass

        def message():
            size = int.from_bytes(stream.read(4), "big")
            return stream.read(size)
        first = message()
        line, nonce, mine = first[:16].hex(), first[16:], os.urandom(32)
        key = self.remote.gate.link
        up = http.client.HTTPConnection("127.0.0.1", self.remote.port, timeout=5)
        self.addCleanup(up.close)

        def post(data, status=204, **headers):
            up.request("POST", "/up", data, {"Host": "h.test", "Origin": "https://h.test", "X-Line": line, **headers})
            answer = up.getresponse()
            answer.read()
            self.assertEqual(answer.status, status)
        post(b"\0" + mine + gate.hmac.digest(key, b"hello" + nonce + mine, "sha256"))
        page = gate.Channel(key, nonce + mine)
        page._in, page._out = page._out, page._in
        heard = [page.open(message()) for _ in range(6)]
        self.assertEqual([h[0] for h in heard], [server.STATE] * 3 + [server.FORMAT, server.KEY, server.DELTA])
        post(page.seal(b'{"e": [["m", 0.1, 0.2]]}'))
        post(page.seal(b'{"e": [["d", 0]]}'))  # on the same connection
        self.assertTrue(wait_for(lambda: self.target.done == [["m", 0.1, 0.2], ["d", 0]]))
        post(b"", 403, Origin="https://evil.test")  # refused unread: a body could cost the answer
        post(b"x", 404, **{"X-Line": "0" * 32})
        with contextlib.suppress(ConnectionError):  # refused before all of it is read: the answer may get lost
            post(bytes(70_000), 413)
        down.shutdown(socket.SHUT_RDWR)
        self.assertTrue(wait_for(lambda: ("out", "Browser") in self.changes and not self.remote._posts))
        self.assertEqual((self.target.done[-1], self.remote._posts), ("released", {}))

    def test_picture_arrives_and_input_is_carried_out(self):
        self.start()
        b = self.enter()
        kinds = [b.hear() for _ in range(3)]
        self.assertEqual(json.loads(kinds[0][1]), {"codec": "avc1.64002a", "w": 640, "h": 360, "turn": 0})
        self.assertEqual((kinds[1][0], kinds[1][1]), (server.KEY, b"\0\0\0\1" + KEY_FRAME))
        self.assertEqual(kinds[2][0], server.DELTA)
        b.say(e=[["m", 0.5, 0.5], ["d", 0]], a=1, k=1)
        self.assertTrue(wait_for(lambda: self.target.done == [["m", 0.5, 0.5], ["d", 0]]))
        self.assertTrue(wait_for(lambda: self.target.sources[0].keys == 1))
        b.close()
        self.assertTrue(wait_for(lambda: ("out", "Browser") in self.changes))
        self.assertEqual(self.target.done[-1], "released")
        self.assertTrue(wait_for(self.target.sources[0].over.is_set))

    def test_nothing_before_the_yes(self):
        self.answers = None
        self.start()
        b = self.browser()
        code = b.until("ask")["code"]
        self.assertRegex(code, r"^\d{4}$")
        self.assertTrue(wait_for(lambda: self.asked))
        self.assertEqual(self.asked[0][1], code)
        b.say(e=[["d", 0]])
        second = self.browser()  # one question at a time
        self.assertIsNone(second.hear())
        time.sleep(0.1)
        self.assertEqual((self.target.done, self.target.sources, len(self.asked)), ([], [], 1))
        self.asked[0][2](False)
        self.assertEqual(b.until("no"), {"state": "no"})
        self.assertIsNone(b.hear())
        self.assertEqual(self.target.sources, [])

    def test_one_link_lets_one_device_in_which_can_come_back(self):
        self.start()
        b = self.enter()
        other = self.browser()
        self.assertIsNone(other.hear())
        self.assertEqual((other.code, len(self.asked)), (4001, 1))  # used up
        b.close()
        again = self.browser(device=b.device)
        self.assertEqual(again.until("in")["what"], "pc")
        self.assertEqual(len(self.asked), 1)
        third = self.browser(device=b.device)  # the page was opened again before the old one was missed
        self.assertIsNotNone(third.until("in"))
        self.assertIsNone(again.until("never"))

    def test_coming_back_early_lets_go_and_captures_once(self):
        self.start()
        b = self.enter()
        b.say(e=[["d", 0]])
        self.assertTrue(wait_for(lambda: self.target.done == [["d", 0]]))
        running = []
        make = self.target.source
        self.target.source = lambda *a: running.append([s.is_alive() for s in self.target.sources]) or make(*a)
        again = self.browser(device=b.device)
        self.assertIsNotNone(again.until("in"))
        self.assertEqual(self.target.done, [["d", 0], "released"])
        self.assertTrue(wait_for(lambda: running))
        self.assertEqual(running, [[False]])

    def test_a_clear_no_ends_it_and_a_lost_device_does_not(self):
        self.answers = None
        self.start()
        withdrawn = []
        ask = self.remote.ask
        self.remote.ask = lambda *a: ask(*a) or (lambda: withdrawn.append(1))
        b = self.browser()
        b.until("ask")
        b.close()
        self.assertTrue(wait_for(lambda: withdrawn))
        self.assertTrue(wait_for(lambda: not self.remote._asking))
        self.assertFalse(self.remote.ended)
        b = self.browser()
        b.until("ask")
        second = self.browser()
        self.assertIsNone(second.hear())
        self.assertNotEqual(second.code, 4001)  # may try again
        self.asked[-1][2](False)
        self.assertIsNotNone(b.until("no"))
        self.assertTrue(wait_for(lambda: self.remote.ended))

    def test_a_forgotten_page_does_not_block_the_pin(self):
        self.start(pin="123456")
        forgotten = self.browser()
        forgotten.until("pin")
        b = self.browser()
        b.until("pin")
        b.say(pin="123456")
        self.assertIsNotNone(b.until("in"))
        forgotten.say(pin="123456")
        self.assertIsNone(forgotten.until("in"))

    def test_the_page_hears_a_beat_while_the_question_is_open(self):
        self.answers = None
        self.start()
        b = self.browser()
        b.until("ask")
        self.assertEqual(b.hear(3), (server.BEAT, b""))

    def test_the_end_cuts_long_text(self):
        self.start()
        b = self.enter()
        self.target.slow = 0.05
        b.say(e=[["t", "\n" * 3000]])
        self.assertTrue(wait_for(lambda: self.target.done))
        began = time.monotonic()
        self.remote.stop()
        self.assertLess(time.monotonic() - began, 1)
        done = len(self.target.done)
        time.sleep(0.3)
        self.assertEqual((len(self.target.done), self.target.done[-1]), (done, "released"))

    def test_pieces_are_the_whole_text(self):
        text = "một\nhai\b\b" * 40 + "x" * 1000
        for longest in (100, 20_000):
            parts = [p[1] for p in server.pieces(["t", text], longest)]
            self.assertEqual("".join(parts), text)
            self.assertTrue(all(len(p) <= longest and p.count("\n") + p.count("\b") <= 10 for p in parts))
        self.assertEqual(sum(p[1] for p in server.pieces(["b", 37], 100)), 37)

    def test_stop_before_start(self):
        remote = server.Remote(self.target, None)
        remote.stop()
        with self.assertRaises(RuntimeError):
            remote.start()
        remote.wait_stopped()
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", remote.port), 1)

    def test_unread_answers_do_not_pile_up(self):
        with mock.patch.object(server, "HELLO_S", 30):
            self.start()
            c = socket.create_connection(("127.0.0.1", self.remote.port), 5)
            self.addCleanup(c.close)
            ws = wsproto.WSConnection(wsproto.ConnectionType.CLIENT)
            c.sendall(ws.send(Request(host="h.test", target="/ws", extra_headers=[(b"Origin", b"https://h.test")])))
            time.sleep(0.2)
            c.settimeout(20)
            ping = b"\x89\xfd\0\0\0\0" + bytes(125)
            with self.assertRaises(OSError):
                for _ in range(400):
                    c.sendall(ping * 1000)

    def test_wrong_secret_and_repeated_hello(self):
        self.start()
        self.assertIsNone(self.browser(secret=bytes(16)).hear())
        self.assertEqual(self.asked, [])
        g = gate.Gate()
        nonce, mine = os.urandom(32), os.urandom(32)
        proof = gate.hmac.digest(g.link, b"hello" + nonce + mine, "sha256")
        self.assertIsNotNone(g.hello(nonce, "link", mine, proof))
        self.assertIsNone(g.hello(os.urandom(32), "link", mine, proof))

    def test_times(self):
        now = [0.0]
        g = gate.Gate(now=lambda: now[0])
        self.assertTrue(g._secret("link"))
        now[0] = gate.LINK_S + 1
        self.assertIsNone(g._secret("link"))
        now[0] = 1
        g.accept()
        g.left_at = 10
        now[0] = 20
        self.assertTrue(g._secret("device"))
        now[0] = 11 + gate.RESUME_S
        self.assertIsNone(g._secret("device"))
        away = gate.Gate("123456", now=lambda: now[0])
        now[0] += gate.MAX_S + 1
        self.assertIsNone(away._secret("link"))

    def test_pin(self):
        self.start(pin="123456")
        b = self.browser()
        self.assertEqual(b.until("pin"), {"state": "pin"})
        b.say(pin="000000")
        self.assertEqual(b.until("pin")["left"], gate.PIN_TRIES - 1)
        b.say(pin="123456")
        self.assertIsNotNone(b.until("in"))
        self.assertEqual(self.asked, [])

    def test_wrong_pins_end_it(self):
        self.start(pin="123456")
        for n in range(gate.PIN_TRIES):
            b = self.browser()  # also over several connections
            b.until("pin")
            b.say(pin="000000")
            b.until("pin" if n < gate.PIN_TRIES - 1 else "no")
            b.close()
            self.assertTrue(wait_for(lambda: not self.remote._asking))
        self.assertTrue(wait_for(lambda: self.remote.ended))
        self.assertFalse(self.remote.gate.check_pin("123456"))

    def test_encryption_refuses_repeats_changes_and_reflections(self):
        a = gate.Channel(b"s" * 16, b"n" * 64)
        other = gate.Channel(b"s" * 16, b"n" * 64)
        other._in, other._out = other._out, other._in
        one, two = other.seal(b"1"), other.seal(b"2")
        with self.assertRaises(InvalidTag):
            a.open(two)
        self.assertEqual(a.open(one), b"1")
        for bad in (one, a.seal(b"x"), two[:-1] + bytes([two[-1] ^ 1])):
            with self.assertRaises(InvalidTag):
                a.open(bad)
        self.assertEqual(a.open(two), b"2")

    def test_only_the_right_page_can_connect(self):
        self.start()
        for origin in (None, "null", "https://evil.test", "http://h.test", "http://["):
            c = socket.create_connection(("127.0.0.1", self.remote.port), 5)
            self.addCleanup(c.close)
            line = f"Origin: {origin}\r\n" if origin else ""
            c.sendall(f"GET /ws HTTP/1.1\r\nHost: h.test\r\n{line}Upgrade: websocket\r\nConnection: Upgrade\r\n"
                      "Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: AAAAAAAAAAAAAAAAAAAAAA==\r\n\r\n".encode())
            self.assertIn(b" 403 ", c.recv(100))
        self.assertEqual(self.get(Host="evil.test")[0].status, 421)
        self.assertEqual(self.get(Host=f"127.0.0.1:{self.remote.port}")[0].status, 421)
        for path in ("/clipboard", "/restart", "/../server.py", "/%2e%2e/server.py", "/app.js/"):
            self.assertEqual(self.get(path)[0].status, 404)

    def test_page_and_headers(self):
        self.start()
        for path in ("/", "/app.js", "/app.css", "/none"):
            r, body = self.get(path)
            self.assertIn("frame-ancestors 'none'", r.headers["Content-Security-Policy"])
            self.assertNotIn("unsafe", r.headers["Content-Security-Policy"])
            self.assertEqual(r.headers["Cache-Control"], "no-store")
            self.assertNotIn(b"http://", body)
        page = self.get("/")[1].decode()
        self.assertNotRegex(page, r"(?i)\son\w+=|style=|<script>|https:")
        self.assertIsNotNone(self.enter())  # looking at the page did not use the link up

    def test_stop_ends_input_at_once_and_closes_the_door(self):
        self.start()
        b = self.enter()
        self.target.slow = 0.05
        for _ in range(4):
            b.say(e=[["k", "a"]] * 50)
        self.assertTrue(wait_for(lambda: len(self.target.done) > 1))
        self.remote.stop()
        self.assertEqual(self.target.done[-1], "released")
        done = len(self.target.done)
        self.remote.wait_stopped()
        time.sleep(0.2)
        self.assertEqual(len(self.target.done), done)
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", self.remote.port), 1)
        self.assertEqual(self.changes[-1], ("ended", None))

    def test_silence_lets_go(self):
        with mock.patch.object(server, "QUIET_S", 0.2), mock.patch.object(server, "GONE_S", 0.5):
            self.start()
            b = self.enter()
            b.say(e=[["d", 0]])
            self.assertTrue(wait_for(lambda: self.target.done == [["d", 0], "released"], 2))
            self.assertTrue(wait_for(lambda: ("out", "Browser") in self.changes, 2))

    def test_limits(self):
        self.start()
        b = self.enter()
        b.sock.sendall(b.ws.send(BytesMessage(bytes(70_000))))
        while b.message() is not None:
            pass
        self.assertTrue(wait_for(lambda: ("out", "Browser") in self.changes))
        b = self.browser(device=b.device)
        b.until("in")
        self.target.slow = 0.2
        b.say(e=[["k", "a"]] * (server.MAX_WAITING + 50))
        self.assertTrue(wait_for(lambda: self.changes.count(("out", "Browser")) == 2))
        self.target.slow = 0
        for odd in ({"e": [["bad"]]}, {"e": 5}, {"e": ["m"]}, {"e": [[]]}):
            b = self.browser(device=b.key)
            self.assertIsNotNone(b.until("in"), odd)
            b.say(**odd)
            self.assertIsNone(b.until("never"))

    def test_unfinished_requests_do_not_lock_the_page_out(self):
        with mock.patch.object(server, "HELLO_S", 0.5):
            self.start()
            for _ in range(40):
                c = socket.create_connection(("127.0.0.1", self.remote.port), 5)
                self.addCleanup(c.close)
                c.sendall(b"GET / HTTP/1.1\r\n")
            time.sleep(1)
            self.assertEqual(self.get()[0].status, 200)

    def test_the_log_holds_no_secrets(self):
        with self.assertLogs(level=logging.DEBUG) as logs:
            self.start(pin="918273")
            b = self.browser()
            b.until("pin")
            b.say(pin="111222")
            b.until("pin")
            b.say(pin="918273")
            key = b.until("key")["key"]
            b.say(e=[["fails", "my-password"], ["m", 0.123, 0.456]])
            self.assertTrue(wait_for(lambda: self.target.done))
            self.remote.stop()
        text = "\n".join(logs.output)
        self.assertIn("remote input failed", text)
        for secret in (self.link.partition("#")[2], b.key.hex(), key, "918273", "111222", "my-password", "0.123"):
            self.assertNotIn(secret, text)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_page_script(self):
        script = Path(__file__).with_name("remote_page_test.js")
        run = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual((run.stdout.strip(), run.stderr), ("ok", ""))
        secret, nonce, mine = os.urandom(16), os.urandom(32), os.urandom(32)
        c = gate.Channel(secret, nonce + mine)
        given = json.dumps(dict(secret=secret.hex(), nonce=nonce.hex(), mine=mine.hex(),
                                sealed=[c.seal(b"\x01picture").hex(), c.seal(bytes(5000)).hex()]))
        run = subprocess.run(["node", str(script), given], capture_output=True, text=True, encoding="utf-8", timeout=60)
        said = json.loads(run.stdout)
        self.assertEqual(said["opened"], [b"\x01picture".hex(), bytes(5000).hex()])
        self.assertEqual([c.open(bytes.fromhex(m)) for m in said["out"]], [b"one", b"two"])
        self.assertEqual(said["proof"], gate.hmac.digest(secret, b"hello" + nonce + mine, "sha256").hex())


class SpeedTest(unittest.TestCase):
    def test_slow_connection_gets_less_and_a_good_one_more_again(self):
        now = [0.0]
        s = server.Speed(8_000_000, lambda: now[0])
        for _ in range(60):  # everything arrives after 50 ms
            s.frame()
            now[0] += 0.05
            s.shown(s.sent)
        self.assertTrue(s.ready())
        s.frame()
        now[0] += 0.4  # stuck
        self.assertFalse(any(s.ready() for _ in range(5)))
        self.assertEqual(s.adjust(), 4_800_000)
        s.shown(s.sent)
        self.assertTrue(s.ready())
        now[0] += 9
        self.assertEqual(s.adjust(), 6_240_000)


class PcInputTest(unittest.TestCase):
    """Nothing here reaches Windows."""

    def make(self, rect=(0, 0, 1920, 1080), virtual=(0, 0, 1920, 1080), swap=0):
        out = []
        metrics = {76: virtual[0], 77: virtual[1], 78: virtual[2], 79: virtual[3], 23: swap, 0: rect[2], 1: rect[3]}

        def send(inputs):
            out.extend((i.mi.dx, i.mi.dy, i.mi.mouseData, i.mi.dwFlags) if i.type == 0 else
                       (i.ki.wVk, i.ki.wScan, i.ki.dwFlags) for i in inputs)
        return pc_input.PcInput(lambda: rect, send, metrics.__getitem__), out

    def test_every_pixel_is_hit(self):
        for rect, virtual in (((0, 0, 1920, 1080), (0, 0, 1920, 1080)), ((-1280, -200, 1280, 1024), (-1280, -200, 5120, 1640)),
                              ((1920, 0, 3840, 2160), (-1280, 0, 7040, 2160))):
            p, out = self.make(rect, virtual)
            for px in range(0, rect[2], 7):
                out.clear()
                p.move((px + 0.5) / rect[2], 0.5)
                self.assertEqual((out[0][0] * virtual[2] >> 16) + virtual[0], px + rect[0])

    def test_text_and_keys(self):
        p, out = self.make()
        p.text("Việt\r\n😀\t\x07\ud83d")
        self.assertEqual(out[:2], [(0, ord("V"), 4), (0, ord("V"), 6)])
        self.assertEqual([o[0] for o in out if o[0]], [13, 13, 9, 9])
        self.assertEqual([o[1:] for o in out if not o[0] and o[1] >= 0xD800],
                         [(0xD83D, 4), (0xDE00, 4), (0xD83D, 6), (0xDE00, 6)])
        out.clear()
        p.combo("ctrl+shift+esc")
        self.assertEqual([o[0] for o in out], [0xA2, 0xA0, 0x1B, 0x1B, 0xA0, 0xA2])
        out.clear()
        p.combo("win+l")
        p.apply(["kd", "win"])
        p.combo("l")
        self.assertEqual(len(out), 1)  # never locks the PC: nobody could unlock it from there

    def test_rubbish_is_refused_and_nothing_stays_pressed(self):
        rnd = random.Random(1)
        junk = [None, True, -1, float("inf"), "", [], {}, "m", "d", "kd", "zz", 10**30, "\ud800", ["x"]]
        p, _ = self.make()
        phone = targets.Phone(lambda: mock.Mock(), None)
        for _ in range(5000):
            event = [rnd.choice(["m", "d", "u", "w", "t", "b", "k", "kd", "ku", "pd", "pm", "pu", "h", 3])]
            event += [rnd.choice(junk) for _ in range(rnd.randrange(4))]
            for target in (p, phone):
                try:
                    target.apply(event)
                except (ValueError, TypeError, IndexError, KeyError, OverflowError):
                    pass
        p.release_all()
        self.assertEqual((p._keys, p._buttons), ({}, set()))


class PhoneTest(unittest.TestCase):
    def test_what_is_typed_meanwhile_becomes_one_paste(self):
        event = ["t", "tieen"]
        for then in (["b", 2], ["t", "ên"], ["t", "\n"]):
            event = targets.Phone.join(event, then)
        self.assertEqual(event, ["t", "tieen\b\bên\n"])
        self.assertEqual(targets.Phone.join(["pm", 0, 0], ["pm", 1, 1]), ["pm", 1, 1])
        for a, b in ((["pm", 0, 0], ["pu", 1, 1]), (["t", 5], ["t", "x"]), (["b", -1], ["t", "x"]), (["t"], ["t"]),
                     (["t", "x"], ["b", 10**9]), ([[]], [[]]), (["h", "home"], ["h", "home"])):
            self.assertIsNone(targets.Phone.join(a, b))

    def test_the_end_stops_the_wheel(self):
        device = mock.Mock()
        phone = targets.Phone(lambda: device, None)
        phone.apply(["w", 0.5, 0.5, -1])
        phone.release()
        device.stop_glide.assert_called_once_with()
        device.touch.assert_not_called()

    def test_a_new_size_starts_a_new_stream(self):
        import av

        from iphone_mirror.remote.screen import PhoneSource
        decoder, got = mock.Mock(turn=0, last_frame=av.VideoFrame(400, 800, "yuv420p")), []
        with mock.patch.object(PhoneSource, "MODES", ("cpu",)):
            s = PhoneSource(lambda data, key, w, h, turn: got.append((key, w, h)), decoder, height=800)
            s.start()
            self.assertTrue(wait_for(lambda: got))
            decoder.last_frame = av.VideoFrame(800, 400, "yuv420p")
            self.assertTrue(wait_for(lambda: got[-1][1:] == (800, 400)))
            s.stop()
        self.assertTrue(next(g for g in got if g[1:] == (800, 400))[0])

    def test_finger_and_buttons(self):
        device = mock.Mock()
        phone = targets.Phone(lambda: device, None)
        for event in (["pm", 0.1, 0.1], ["pd", 0.5, 2], ["pm", 0.5, 0.4], ["h", "home"], ["h", "volumeUp"], ["b", 2],
                      ["t", "chào"], ["w", 0.5, 0.5, -0.2]):
            phone.apply(event)
        self.assertEqual(device.touch.call_args_list, [mock.call(0.5, 1.0, True), mock.call(0.5, 0.4, True)])
        phone.release()
        device.touch.assert_called_with(0.5, 0.4, False)
        device.home.assert_called_once_with()
        device.press_button.assert_called_once_with("volumeUp")
        self.assertEqual(device.type_text.call_args_list, [mock.call("\b\b"), mock.call("chào")])
        for bad in (["h", "close"], ["h", "open_url"], ["t", 5], ["pd", "x", 1]):
            with self.assertRaises(ValueError):
                phone.apply(bad)


class WindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def run_until(self, what, timeout=5):
        until = time.monotonic() + timeout
        while not what() and time.monotonic() < until:
            self.app.processEvents()
            time.sleep(0.005)
        return what()

    def test_question(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        from iphone_mirror.remote.window import Question
        for press, expected in ((lambda q: QTest.keyClick(q, Qt.Key_Return), False), (lambda q: q.close(), False),
                                (lambda q: q.yes.click(), None)):
            said = []
            q = Question("iPhone", "this PC", "1234", said.append)
            q.show()
            press(q)
            self.app.processEvents()
            self.assertEqual(said, [] if expected is None else [expected])
            if expected is None:  # not in the first second
                self.assertTrue(self.run_until(q.yes.isEnabled))
                q.yes.click()
                self.assertEqual(said, [True])

    def test_the_bar_cannot_be_closed_without_an_end(self):
        """By the device, or because the app quits: that closes every window."""
        from PySide6.QtCore import Qt

        from iphone_mirror.remote import window
        with mock.patch.object(window, "_Hotkey"):
            r = window.RemoteControl(None, None, None, None, None, lambda *a: None, None)
            r.what_name = "this PC"
            remote = r.remote = mock.Mock(ended=False, way=mock.Mock())
            ask = [window.Question("iPhone", "this PC", "1", lambda yes: None)]
            self.assertFalse(ask[0].testAttribute(Qt.WA_QuitOnClose))
            r._on_change(remote, "in", "iPhone")
            r.bar.close()
            r.stop(wait=True)
            self.assertEqual([c[0] for c in remote.mock_calls], ["stop", "wait_stopped", "way.stop"])
            self.assertIsNone(r.bar)

    def test_from_the_dialog_to_the_end(self):
        from PySide6.QtWidgets import QWidget

        from iphone_mirror.remote import window
        from iphone_mirror.ui import qr_image
        told, target, phone, opened = [], Target(), [None], []
        parent = QWidget()
        with mock.patch.object(window, "_Hotkey"), mock.patch.object(targets, "Pc", lambda: target):
            r = window.RemoteControl(parent, lambda: phone[0], lambda: None, lambda: "127.0.0.1", qr_image,
                                     lambda *a: told.append(a), opened.append)
            r.open("iphone")
            r.near.setChecked(True)
            r.go.click()  # no iPhone
            self.assertIsNone(r.remote)
            r.pin = None
            r._on_ready(r.remote, "https://h.test/#x")
            self.assertIn("ANOTHER device", r.note.text())  # the controlled iPhone cannot scan
            r.box.close()
            r.open("pc")
            r.near.setChecked(True)
            r.go.click()
            self.assertTrue(self.run_until(lambda: r.link.text(), 20))  # loads libraries the first time
            remote = r.remote
            remote.hosts.add("h.test")
            self.assertIn("Scan this", r.note.text())
            box = r.box
            r.open("iphone")  # one at a time
            self.assertIs(r.box, box)
            # the page of the same network needs HTTPS; the rest of the way is tested above
            answers = []
            remote.ask("iPhone", "1111", answers.append)()  # the device gave up: no question stays behind
            self.app.processEvents()
            self.assertIsNone(r.question)
            self.assertEqual(answers.pop(), False)
            self.assertTrue(callable(remote.ask("iPhone", "1234", answers.append)))
            self.assertTrue(self.run_until(lambda: r.question is not None))
            self.assertTrue(self.run_until(r.question.yes.isEnabled))
            r.question.yes.click()
            self.assertEqual(answers, [True])
            remote.on_change("in", "iPhone")
            self.assertTrue(self.run_until(lambda: r.bar is not None and r.box is None))
            r.stop(wait=True)
            self.assertTrue(remote.ended)
            self.assertIsNone(r.bar)
            with self.assertRaises(OSError):
                time.sleep(0.4)
                socket.create_connection(("127.0.0.1", remote.port), 1)
            self.assertEqual(opened, [])
            phone[0] = object()  # controlled by PocketPane: iOS keeps its camera black, it cannot scan
            r.open("pc")
            r.near.setChecked(True)
            r.go.click()
            self.assertTrue(self.run_until(lambda: r.link.text(), 20))
            self.assertEqual(opened, [r.link.text()])
            self.assertIn("nothing to scan", r.note.text())
            remote = r.remote
            r.box.close()  # nobody came: closing the dialog ends it
            self.assertTrue(wait_for(lambda: remote.ended))


FAKE = r"""
import sys, time
print("2026 ERR failed to ask https://api.trycloudflare.com/tunnel", file=sys.stderr)
print("2026 INF |  https://some-made-up-name.trycloudflare.com  |", file=sys.stderr, flush=True)
if "MODE" == "ok":
    print("2026 INF Registered tunnel connection connIndex=0", file=sys.stderr, flush=True)
    time.sleep(60)
"""


class TunnelTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def tunnel(self, mode, **options):
        return tunnel.Tunnel([sys.executable, "-c", FAKE.replace("MODE", mode)], 1, self.folder / "t.yml", **options)

    def test_name_loss_and_end(self):
        lost = threading.Event()
        with mock.patch.object(tunnel, "known", return_value=True):
            t = self.tunnel("ok", on_lost=lost.set)
            self.assertEqual(t.wait(), "some-made-up-name.trycloudflare.com")
            self.assertEqual((self.folder / "t.yml").read_text(), "{}\n")
            t._proc.kill()
            self.assertTrue(lost.wait(5))
            lost.clear()
            t = self.tunnel("ok", on_lost=lost.set)
            t.wait()
            t.stop()
            self.assertIsNotNone(t._proc.poll())
            self.assertFalse(lost.wait(0.3))
        with self.assertRaisesRegex(tunnel.TunnelError, "failed to ask"):
            self.tunnel("bad").wait()

    def test_only_the_expected_program_is_run(self):
        good = os.urandom(100_000)
        source = self.folder / "source"
        source.write_bytes(good)
        with mock.patch.object(tunnel, "SHA256", tunnel.hashlib.sha256(good).hexdigest()):
            exe = tunnel.program(self.folder / "bin", source.as_uri())
            exe.write_bytes(b"changed")
            self.assertEqual(tunnel.program(self.folder / "bin", source.as_uri()).read_bytes(), good)
            exe.write_bytes(b"changed")
            source.write_bytes(good + b"!")
            with self.assertRaises(tunnel.TunnelError):
                tunnel.program(self.folder / "bin", source.as_uri())
            self.assertEqual([p.name for p in exe.parent.iterdir()], [exe.name])


if __name__ == "__main__":
    unittest.main()
