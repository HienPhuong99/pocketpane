"""The page and its connection. One link lets one device in, after a yes on this PC (or, for an owner who is
away, a PIN). Nothing listens before start() and after stop().

The secret is in the address after '#', which browsers never send. The page proves that it knows it, and from
then on everything is encrypted with keys made from it (gate.Channel), also inside HTTPS: the company that runs
the tunnel sees no picture and no input, unless it changes the page itself.

Two ways to carry messages. Through the tunnel: a WebSocket, as Cloudflare holds long answers back. On the
same network: one endless answer to POST /down and a POST /up for each message, as Safari on the iPhone does not
open a WebSocket to a server whose certificate is not signed by an authority it knows.

Messages to the page: 1 byte (what), then data. From the page: JSON."""
import asyncio
import collections
import contextlib
import json
import logging
import queue
import re
import secrets
import struct
import threading
import time
from pathlib import Path

import wsproto
from wsproto.events import AcceptConnection, BytesMessage, CloseConnection, Ping, Request, TextMessage

from .gate import Gate

log = logging.getLogger(__name__)

KEY, DELTA, FORMAT, STATE, NOTE, CURSOR, BEAT = range(7)
MAX_CLIENTS, MAX_NEW, HELLO_S, ASK_S, MAX_MESSAGE = 32, 4, 10, 60, 64 << 10
QUIET_S, GONE_S = 4, 20  # nothing heard for so long (the page says something every second): let go; end
MAX_WAITING = 256  # input the target has not carried out yet
PAGE = Path(__file__).parent / "page"
FILES = {"/": ("index.html", "text/html; charset=utf-8"), "/app.css": ("app.css", "text/css; charset=utf-8"),
         "/app.js": ("app.js", "text/javascript; charset=utf-8")}


class Socket:
    def __init__(self, ws, reader, writer):
        self.ws, self.reader, self.writer = ws, reader, writer

    def send(self, data):
        self.writer.write(self.ws.send(BytesMessage(data)))

    def refuse(self):
        self.writer.write(self.ws.send(CloseConnection(code=4001)))

    async def message(self):
        """The next whole message; None when the other side is gone."""
        parts, size = [], 0
        while True:
            for event in self.ws.events():
                if isinstance(event, BytesMessage):
                    size += len(event.data)
                    if size > MAX_MESSAGE:
                        return None
                    parts.append(bytes(event.data))
                    if event.message_finished:
                        return b"".join(parts)
                elif isinstance(event, Ping):
                    if self.writer.transport.get_write_buffer_size() > 1 << 20:
                        return None  # asks and does not listen
                    self.writer.write(self.ws.send(event.response()))
                elif isinstance(event, (CloseConnection, TextMessage)):
                    return None
            data = await self.reader.read(65536)
            if not data:
                return None
            self.ws.receive_data(data)


class Posts:
    """Down: 4 bytes length, message; length 0 is a refusal. Up: whatever POST /up with this id brings."""

    def __init__(self, reader, writer):
        self.writer, self.id = writer, secrets.token_bytes(16)
        self.came = asyncio.Queue(32)
        self._end = asyncio.create_task(self._ended(reader))
        self._first = True

    async def _ended(self, reader):
        with contextlib.suppress(OSError):
            await reader.read(1)  # nothing more is sent on this connection: it is closed
        while not self.came.empty():
            self.came.get_nowait()
        self.came.put_nowait(None)

    def send(self, data):
        if self._first:  # the page needs the id before it can say anything
            self._first, data = False, self.id + data
        self.writer.write(struct.pack(">I", len(data)) + data)

    def refuse(self):
        self.writer.write(bytes(4))

    async def message(self):
        return await self.came.get()


class Guest:
    """A browser that has proven that it knows the secret."""

    def __init__(self, line, channel, name):
        self.line, self.writer, self.channel, self.name = line, line.writer, channel, name
        self.speed = None  # Speed, once it is let in
        self.hearing = None  # task: the next message. Never cancelled half way, the encryption counts them
        self.gone = False

    def say(self, kind, data=b""):
        """On the network thread only: the order of encryption is the order of sending."""
        if self.gone:
            return
        if self.writer.transport.get_write_buffer_size() > 8 << 20:
            self.leave()  # does not read
            return
        message = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.line.send(self.channel.seal(bytes([kind]) + message))

    def leave(self):
        self.gone = True
        self.writer.transport.abort()


class Speed:
    """How far the page is behind, and so how much picture the connection takes."""
    LATE_S = 0.25  # longer than the best time so far: the connection is filling up

    def __init__(self, top, now=time.monotonic):
        self.top, self.bitrate, self.now = top, top, now
        self.sent, self.under_way = 0, collections.deque()
        self.best, self._late, self._since = 0.5, 0, now()

    def frame(self):
        self.sent += 1
        self.under_way.append((self.sent, self.now()))

    def shown(self, number):
        took = None
        while self.under_way and self.under_way[0][0] <= number:
            took = self.now() - self.under_way.popleft()[1]
        if took is not None:
            self.best = min(self.best + 0.0002, took)  # creeps up, in case the way got longer for good

    def ready(self):
        """Asked by the encoder before each picture: skipping it here is what keeps the delay short."""
        try:
            late = self.now() - self.under_way[0][1] > self.best + self.LATE_S
        except IndexError:
            late = False
        self._late += late
        return not late

    def adjust(self):
        """Called every second. -> the new bit rate, or None."""
        t, late = self.now(), self._late
        if late > 3 and t - self._since > 2:
            new = max(self.bitrate * 6 // 10, 500_000)
        elif not late and self.sent and t - self._since > 8:
            new = min(self.bitrate * 13 // 10, self.top)
        else:
            new = self.bitrate
        self._late = 0
        if new == self.bitrate:
            return None
        self.bitrate, self._since = new, t
        return new


def pieces(event, longest):
    """Long text in parts of at most ten lines, as each is a key press: the end does not wait for all of it."""
    if event[0] == "t" and len(event) == 2 and isinstance(event[1], str) and len(event[1]) <= 20_000:
        text = event[1].replace("\r\n", "\n").replace("\r", "\n")
        return [["t", part[n:n + longest]] for part in re.findall(r"(?:[^\n\x08]*[\n\x08]){1,10}|[^\n\x08]+", text)
                for n in range(0, len(part), longest)]
    if event[0] == "b" and len(event) == 2 and type(event[1]) is int:
        return [["b", min(10, event[1] - n)] for n in range(0, min(event[1], 1000), 10)]
    return [event]


def device_name(agent):
    for word in ("iPhone", "iPad", "Android", "Windows", "Macintosh"):
        if word in agent:
            return {"Macintosh": "Mac or iPad", "Windows": "Windows PC"}.get(word, word)
    return "Browser"


class Remote:
    """target: see targets.py. ask(name, code, answer): called on the network thread when a device wants in;
    answer(True or False) may be called on any thread. on_change(what, name): "in", "out" or "ended"."""

    def __init__(self, target, ask, on_change=lambda what, name: None, pin=None, bitrate=8_000_000):
        self.target, self.ask, self.on_change, self.bitrate = target, ask, on_change, bitrate
        self.gate = Gate(pin)
        self.hosts = set()  # exactly what the Host header may say
        self.ended = False
        self.port = None
        self._guest = None  # the one that was let in
        self._source = None
        self._asking = False
        self._new = 0  # connections that have not proven anything yet
        self._writers = set()
        self._posts = {}  # id -> Posts
        self._inputs = queue.Queue(MAX_WAITING)
        self._doing = threading.Lock()  # held while the target carries an input out
        self._cut = 0  # inputs that came before this last grew are not carried out any more
        self._loop = self._server = self._thread = None

    # ---- called by the app
    def start(self, address="127.0.0.1", ssl=None):
        """Without ssl: only for a tunnel, on this PC itself; add its name to hosts then."""
        ready, problem = threading.Event(), []

        def run():
            self._loop = asyncio.new_event_loop()
            self._loop.set_exception_handler(lambda loop, context: log.debug("%s", context.get("message")))
            try:
                self._server = self._loop.run_until_complete(asyncio.start_server(
                    self._client, address, 0, ssl=ssl, limit=16 << 10, **({"ssl_handshake_timeout": 10} if ssl else {})))
                self.port = self._server.sockets[0].getsockname()[1]
                if ssl:
                    self.hosts.add(f"{address}:{self.port}")
            except OSError as e:
                problem.append(e)
                return
            finally:
                ready.set()
            try:
                self._loop.run_forever()
                tasks = asyncio.all_tasks(self._loop)
                for t in tasks:
                    t.cancel()
                if tasks:
                    self._loop.run_until_complete(asyncio.gather(*tasks, return_exceptions=True))
                self._loop.run_until_complete(self._loop.shutdown_default_executor(5))
            finally:
                self._loop.close()

        self._thread = threading.Thread(target=run, name="remote", daemon=True)
        self._thread.start()
        ready.wait()
        if problem:
            raise problem[0]
        if self.ended:  # by stop() meanwhile
            with contextlib.suppress(RuntimeError):
                self._loop.call_soon_threadsafe(self._close)
            raise RuntimeError("ended meanwhile")
        threading.Thread(target=self._work, name="remote-input", daemon=True).start()
        log.info("remote control of the %s: waiting for a device", self.target.name)

    def link(self, host):
        return f"https://{host}/#{self.gate.link_text()}"

    def stop(self):
        """No input is carried out any more when this returns, whatever the network does."""
        if self.ended:
            return
        self.ended = self.gate.closed = True
        if self._loop is not None:
            with contextlib.suppress(RuntimeError):  # closed already
                self._loop.call_soon_threadsafe(self._close)
        self._let_go()
        with contextlib.suppress(queue.Full):
            self._inputs.put_nowait(None)
        log.info("remote control of the %s ended", self.target.name)
        self.on_change("ended", None)

    def wait_stopped(self, timeout=8):
        if self._thread is not None:
            self._thread.join(timeout)

    def _close(self):
        if self._server is None:
            return  # still starting: start() looks at ended
        self._server.close()
        if self._guest is not None:
            self._guest.say(STATE, {"state": "end"})

        def cut():
            for w in list(self._writers):
                w.transport.abort()
            self._loop.stop()
        self._loop.call_later(0.2, cut)

    # ---- input, on a thread of its own as the iPhone takes its time
    def _work(self):
        while (item := self._next()) is not None:
            guest, event, cut = item
            for piece in pieces(event, self.target.longest):
                with self._doing:
                    if self.ended:
                        return
                    if cut != self._cut or guest is not self._guest or guest.gone:
                        break
                    try:
                        self.target.apply(piece)
                    except (ValueError, TypeError, KeyError, IndexError):
                        log.warning("remote control: the page sent something odd, connection ended")
                        with contextlib.suppress(RuntimeError):
                            self._loop.call_soon_threadsafe(guest.leave)
                    except Exception as e:
                        log.info("remote input failed: %s", type(e).__name__)  # not str(e): it may hold typed text

    def _wait_turn(self, guest, event):
        """Moves that come while the iPhone is busy become one here already: they must not fill the queue."""
        with self._inputs.mutex:
            waiting = self._inputs.queue
            if waiting and waiting[-1] and waiting[-1][0] is guest and waiting[-1][2] == self._cut:
                both = self.target.join(waiting[-1][1], event)
                if both is not None:
                    waiting[-1] = guest, both, self._cut
                    return
        self._inputs.put_nowait((guest, event, self._cut))

    def _next(self):
        item = self._inputs.get()
        with self._inputs.mutex:
            waiting = self._inputs.queue
            while item and waiting and waiting[0] and item[::2] == waiting[0][::2]:  # same guest, nothing cut between
                both = self.target.join(item[1], waiting[0][1])
                if both is None:
                    break
                item = item[0], both, item[2]
                waiting.popleft()
        return item

    def _let_go(self):
        """Forget what waits and release every key, button and finger."""
        self._cut += 1
        with contextlib.suppress(queue.Empty):
            while True:
                self._inputs.get_nowait()
        got = self._doing.acquire(timeout=3)
        try:
            self.target.release()
        except Exception as e:
            log.info("release failed: %s", type(e).__name__)
        finally:
            if got:
                self._doing.release()

    # ---- network
    async def _client(self, reader, writer):
        if len(self._writers) >= MAX_CLIENTS or self.ended:
            writer.transport.abort()
            return
        self._writers.add(writer)
        try:
            while True:
                head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HELLO_S)
                if not await self._answer(head, reader, writer):
                    break
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, OSError,
                wsproto.utilities.ProtocolError, UnicodeError, ValueError) as e:
            log.debug("remote connection ended: %s", type(e).__name__)
        finally:
            self._writers.discard(writer)
            writer.close()
            self._loop.call_later(5, writer.transport.abort)  # if the other side does not take what is left

    async def _answer(self, head, reader, writer):
        """-> True if another request may follow on this connection."""
        lines = head.decode("latin-1").split("\r\n")
        method, address, _ = lines[0].split(" ")
        headers = collections.defaultdict(list)
        for line in lines[1:-2]:
            name, _, value = line.partition(":")
            headers[name.lower()].append(value.strip())
        path = address.partition("?")[0]
        host = headers["host"][0].lower() if len(headers["host"]) == 1 else None
        body, kind, status = b"", "text/plain", "404 Not Found"
        if host not in self.hosts:
            status, host = "421 Misdirected Request", "invalid"
        elif path in FILES:
            if method == "GET":
                name, kind = FILES[path]
                body, status = (PAGE / name).read_bytes(), "200 OK"
            else:
                status = "405 Method Not Allowed"
        elif (method, path) not in (("GET", "/ws"), ("POST", "/down"), ("POST", "/up")):
            pass
        elif headers["origin"] != [f"https://{host}"]:
            status = "403 Forbidden"  # another page in the same browser: it has another origin
        elif path == "/up":
            length = " ".join(headers["content-length"])
            if not (length.isascii() and length.isdigit() and int(length) <= MAX_MESSAGE) or headers["transfer-encoding"]:
                status = "413 Content Too Large"
            else:
                data = await asyncio.wait_for(reader.readexactly(int(length)), HELLO_S)
                line = self._posts.get(" ".join(headers["x-line"]))
                if line is not None:
                    await asyncio.wait_for(line.came.put(data), HELLO_S)
                    writer.write(b"HTTP/1.1 204 No Content\r\nCache-Control: no-store\r\n\r\n")
                    await writer.drain()
                    return True
        else:
            agent = " ".join(headers["user-agent"])
            if path == "/ws":
                ws = wsproto.WSConnection(wsproto.ConnectionType.SERVER)
                ws.receive_data(head)
                if any(isinstance(e, Request) for e in ws.events()):
                    writer.write(ws.send(AcceptConnection()))
                    await self._talk(Socket(ws, reader, writer), agent)
            else:
                writer.write(self._head("200 OK", "application/octet-stream", host))
                line = Posts(reader, writer)
                self._posts[line.id.hex()] = line
                try:
                    await self._talk(line, agent)
                finally:
                    del self._posts[line.id.hex()]
                    line._end.cancel()
            return False
        writer.write(self._head(status, kind, host, len(body)) + body)
        await writer.drain()
        return False

    @staticmethod
    def _head(status, kind, host, length=None):
        return (
            f"HTTP/1.1 {status}\r\nContent-Type: {kind}\r\nConnection: close\r\n"
            + ("" if length is None else f"Content-Length: {length}\r\n") +
            "Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; "
            f"connect-src 'self' wss://{host}; base-uri 'none'; form-action 'none'; frame-ancestors 'none'\r\n"
            "X-Frame-Options: DENY\r\nReferrer-Policy: no-referrer\r\nX-Content-Type-Options: nosniff\r\n"
            "Cache-Control: no-store\r\nCross-Origin-Opener-Policy: same-origin\r\n"
            "Permissions-Policy: camera=(), microphone=(), geolocation=()\r\n\r\n").encode("latin-1")

    async def _talk(self, line, agent):
        if self._new >= MAX_NEW:
            return
        self._new += 1
        try:
            nonce = secrets.token_bytes(32)
            line.send(nonce)
            hello = await asyncio.wait_for(line.message(), HELLO_S)
            if hello is None or len(hello) != 65 or hello[0] > 1:
                return
            kind = "device" if hello[0] else "link"
            passed = self.gate.hello(nonce, kind, hello[1:33], hello[33:])
        finally:
            self._new -= 1
        if passed is None:
            # unknown, used up and too late all look alike
            line.refuse()
            await line.writer.drain()
            return
        guest = Guest(line, passed[0], device_name(agent))
        beat = asyncio.create_task(self._beat(guest))
        try:
            if kind == "device" or await self._ask(guest, passed[1]):
                await self._serve(guest)
        finally:
            beat.cancel()

    @staticmethod
    async def _beat(guest):
        """A still screen sends nothing: this tells the page that the connection is alive."""
        while True:
            await asyncio.sleep(1)
            guest.say(BEAT)

    async def _hear(self, guest):
        message = await guest.line.message()
        if message is None:
            return None
        from cryptography.exceptions import InvalidTag
        try:
            said = json.loads(guest.channel.open(message))
        except InvalidTag:
            return None
        if not isinstance(said, dict):
            raise ValueError("not an object")
        return said

    def _listen(self, guest):
        if guest.hearing is None:
            guest.hearing = asyncio.ensure_future(self._hear(guest))
        return guest.hearing

    async def _ask(self, guest, code):
        """The first time: the owner says yes on this PC, or the guest knows the PIN."""
        if self._guest is not None:
            guest.line.refuse()
            await guest.writer.drain()
            return False
        if self._asking and not self.gate.pin:
            return False  # one question at a time. The page tries again: it may be the same device, reconnecting
        self._asking = True
        try:
            if self.gate.pin:
                guest.say(STATE, {"state": "pin"})
                async with asyncio.timeout(ASK_S * 3):
                    while True:
                        said = await self._hear(guest)
                        if said is None:
                            return False
                        if "pin" not in said:
                            continue
                        if self.gate.check_pin(said["pin"]):
                            break
                        log.warning("remote control: wrong PIN, %d tries left", self.gate.tries)
                        if self.gate.closed:
                            return await self._no(guest)
                        guest.say(STATE, {"state": "pin", "left": self.gate.tries})
            else:
                answer = self._loop.create_future()

                def answered(yes):
                    with contextlib.suppress(RuntimeError):  # the network has stopped already
                        self._loop.call_soon_threadsafe(lambda: answer.done() or answer.set_result(bool(yes)))

                guest.say(STATE, {"state": "ask", "code": code})
                log.info("remote control: %s asks to be let in", guest.name)
                done = self.ask(guest.name, code, answered)
                try:
                    if not await self._yes(guest, answer):
                        # after a clear no the link is worth nothing: it could bring the question back for ever
                        return await self._no(guest) if answer.done() else False
                finally:
                    if callable(done):
                        done()  # takes the question off the screen
            key = self.gate.accept()
            if key is None:
                return False
            guest.say(STATE, {"state": "key", "key": key.hex()})
            return True
        finally:
            self._asking = False

    async def _no(self, guest):
        guest.say(STATE, {"state": "no"})
        await guest.writer.drain()
        threading.Thread(target=self.stop, daemon=True).start()
        return False

    async def _yes(self, guest, answer):
        until = self._loop.time() + ASK_S
        while True:
            hear = self._listen(guest)
            await asyncio.wait({hear, answer}, timeout=max(0, until - self._loop.time()),
                               return_when=asyncio.FIRST_COMPLETED)
            if answer.done():
                return answer.result()
            if not hear.done() or hear.result() is None:
                return False
            guest.hearing = None  # a heartbeat; input does not count before the yes

    async def _serve(self, guest):
        old, self._guest = self._guest, guest
        self.gate.left_at = None
        if old is not None:  # it came back before the old connection was missed
            old.leave()
            await asyncio.to_thread(self._let_go)
        if self._source is not None:  # the screen can be captured only once at a time
            await asyncio.to_thread(self._source.stop)
        if self._guest is not guest:
            return
        log.info("remote control: %s is in", guest.name)
        self.on_change("in", guest.name)
        guest.speed = Speed(self.bitrate)
        guest.say(STATE, {"state": "in", "what": self.target.name})
        shown = [None]

        def on_frame(data, key, width, height, turn=0):  # on the encoder's thread
            def send():
                if guest.gone or guest is not self._guest or self.ended:
                    return
                form = (width, height, turn)
                if key:
                    config = {"codec": codec(data), "w": width, "h": height, "turn": turn}
                    if config != shown[0]:
                        shown[0] = config
                        guest.say(FORMAT, config)
                elif shown[0] is None or form != (shown[0]["w"], shown[0]["h"], shown[0]["turn"]):
                    return
                guest.speed.frame()
                guest.say(KEY if key else DELTA, struct.pack(">I", guest.speed.sent) + data)
            with contextlib.suppress(RuntimeError):
                self._loop.call_soon_threadsafe(send)

        source = self._source = self.target.source(on_frame, guest.speed.ready, self.bitrate)
        watch = asyncio.create_task(self._watch(guest, source))
        source.start()
        try:
            quiet = False
            while True:
                hear = self._listen(guest)
                done, _ = await asyncio.wait({hear}, timeout=GONE_S - QUIET_S if quiet else QUIET_S)
                if not done:
                    if quiet:
                        break
                    quiet = True
                    await asyncio.to_thread(self._let_go)
                    continue
                quiet = False
                said = hear.result()
                if said is None or guest is not self._guest:
                    break
                guest.hearing = None
                if type(number := said.get("a")) is int:
                    guest.speed.shown(number)
                if said.get("k"):
                    source.request_key()
                events = said.get("e", [])
                if not isinstance(events, list) or not all(isinstance(e, list) and e for e in events):
                    break
                for event in events:
                    self._wait_turn(guest, event)
        except OSError:
            pass  # the connection broke
        except (queue.Full, ValueError):
            log.warning("remote control: %s sent too much or something odd", guest.name)
        finally:
            guest.gone = True
            if guest.hearing is not None:
                guest.hearing.cancel()
            watch.cancel()
            if self._guest is guest:
                self._guest = None
                self.gate.left_at = self.gate.now()
                if not self.ended:
                    await asyncio.shield(asyncio.to_thread(self._let_go))
                    log.info("remote control: %s is gone", guest.name)
                    self.on_change("out", guest.name)
            guest.writer.transport.abort()
            await asyncio.shield(asyncio.to_thread(source.stop))

    async def _watch(self, guest, source):
        note = None
        while True:
            await asyncio.sleep(1)
            if (rate := guest.speed.adjust()) is not None:
                source.set_quality(bitrate=rate, height=self.target.height(rate))
            now = await asyncio.to_thread(self.target.trouble)
            if now != note:
                note = now
                guest.say(NOTE, {"note": note})
            if note is None and (at := self.target.cursor()) is not None:
                guest.say(CURSOR, at)


def codec(key_frame):
    """WebCodecs' name for the H.264 profile and level in the key frame's SPS."""
    from .screen import codec_string, nal_units

    return codec_string(next(n for n in nal_units(key_frame) if n[0] & 31 == 7))
