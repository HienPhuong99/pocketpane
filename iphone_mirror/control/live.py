"""iOS 27+: the iPhone's picture, sound and touch straight over its CoreDevice tunnel, on USB or Wi-Fi.
Nothing to start on the iPhone (no Screen Mirroring, no WebDriverAgent) once it was connected by cable.

pymobiledevice3's screen server keeps the stream alive and repairs it. The window is its only viewer.
"""
import asyncio
import contextlib
import io
import logging
import math
import secrets
import time

import av
import numpy as np
from pymobiledevice3.remote.core_device.hid_service import (
    DIGITIZER_EDGE_BOTTOM,
    DIGITIZER_EVENT_END,
    DIGITIZER_EVENT_POSITION,
    DIGITIZER_EVENT_START,
    HID_BUTTON_STATE_DOWN,
    HID_BUTTON_STATE_UP,
    IndigoHIDService,
    TouchscreenContact,
)
from pymobiledevice3.remote.core_device.screen_stream import (
    ScreenStreamServer,
    _SubState,
)
from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
from pymobiledevice3.services.dvt.instruments.notifications import Notifications

from ..video import avcc_to_annexb
from . import axtree, usb
from .native import HID_MAX, NativeSession, Picture, claim_live
from .setup import NATIVE_IOS_MIN
from .wda import WDA, WDAError

log = logging.getLogger(__name__)
# upstream writes the text that was being typed into the log when a touch or key fails
logging.getLogger("pymobiledevice3.remote.core_device.screen_stream").addFilter(
    lambda record: "body=" not in str(record.msg))

TICK_S = 0.008  # one touch report, about what an iPhone screen sends itself
GLIDE_EASE = 0.22  # part of the way left that the wheel's finger moves in one tick
GLIDE_START = 0.012  # ... this much has iOS see a scroll; the list only follows what comes after it
FIRST_NEWS_S = 1.5  # after this, what iOS tells about apps is new
LISTEN_S = 60  # how often to ask whether the service that tells about notifications still answers
GLIDE_MIN = 0.025  # of the height: less than this would be a tap, not a scroll


def turn_back(x, y, turn):
    """A point on the picture as shown (fractions) -> on the iPhone's screen, which is always upright."""
    return {90: (y, 1 - x), 180: (1 - x, 1 - y), 270: (1 - y, x)}.get(turn % 360, (x, y))


def banner(data):
    """(app, text) of the notification that iOS shows, from what it says about it; None if it is something else."""
    text = data.get("data")
    if data.get("processName") != "SpringBoard" or not isinstance(text, str):
        return None
    # "APP, now, title, message". ponytail: an app with ", " in its name is cut there, and title and message
    # stay together; reading the banner's own elements would tell them apart
    parts = text.split(", ", 2)
    return (parts[0], parts[2]) if len(parts) == 3 else None


class _Server(ScreenStreamServer):
    def __init__(self, rsd, on_restart):
        # it always listens on this PC itself: nobody gets in without this password
        super().__init__(rsd, http_port=0, password=secrets.token_urlsafe(24))
        self.on_restart = on_restart

    async def _stop_hid(self):
        await super()._stop_hid()
        await self.on_restart()  # touch connections of the previous stream are dead

    async def _ensure_fresh_stream(self, force=False):
        if force and asyncio.get_running_loop().time() - self._last_packet_t > 3:
            # the iPhone ended the picture and the sound; the library starts only the picture again
            try:
                async with self._audio_lock:
                    await self._stop_audio_stream()
                await self._ensure_audio_stream()
            except Exception as e:
                log.warning("no sound: %s", e)
        await super()._ensure_fresh_stream(force)


class NativeDevice(WDA):
    """The calls Controller makes to a WDA, carried out by the iPhone itself. ``screen`` (airplay.Receiver)
    gets the picture and the sound; ``on_lost()`` is called when the iPhone is gone."""

    live = True  # touch() follows the mouse; see Controller.touch

    def __init__(self, screen, on_lost, session=None):
        self.session = session or NativeSession(hid_idle_secs=0)
        self.screen = screen
        self.on_lost = on_lost
        self._server = None
        self._tasks = []
        self._runner = None  # of the session, while connected: it takes a new one for a new connection
        self._claim = self._picture = None
        self._roll = None  # task: the finger that follows the mouse wheel
        self._left = 0.0  # how far it still has to go, fraction of the height
        self._wheel_at = 0.0
        self._pressed = False
        self._several = False  # more than one finger came down since the screen was last untouched
        self._deaf = set()  # fingers that came down during a swipe from the bottom edge, which has only one
        self._edge = None  # IndigoHIDService while a finger that came up from the bottom edge is down
        self._switched = -99.0  # when the app switcher may have been opened last
        self._sps = self._crop = None
        self.notices = None  # notices(app, text) gets each notification iOS shows, on another thread
        self.camera_opened = None  # called when the Camera comes to the front, on another thread

    # ---- connection
    def open(self):
        self.session.connect()
        try:
            self._call(self._open(), 40)
        except BaseException:
            self.close()
            raise
        return self

    async def _open(self):
        s = self.session
        await s._async_close_hid()
        self._runner = s._runner
        s.live = True  # the stream below lets touches through, they need none of their own
        self._server = server = _Server(s._rsd, s._async_close_hid)
        video, audio = asyncio.Queue(600), asyncio.Queue(50)
        server._subscribers[video] = _SubState()
        server._audio_subscribers[audio] = None
        self.screen.live_start(s.device_name)
        serve = asyncio.create_task(server.serve())
        ready = asyncio.create_task(server._stream_ready.wait())
        self._tasks = [serve, asyncio.create_task(self._video(video)), asyncio.create_task(self._audio(audio)),
                       asyncio.create_task(self._listen()), asyncio.create_task(self._watch_camera())]
        await asyncio.wait({serve, ready}, timeout=25, return_when=asyncio.FIRST_COMPLETED)
        ready.cancel()
        if serve.done():
            serve.result()  # why it could not start
            raise WDAError("The iPhone ended the screen stream")
        for _ in range(5):
            self._claim = claim_live(s.udid)
            if self._claim is not None:
                break
            await asyncio.sleep(0.05)  # somebody was only looking
        if self._claim is not None:
            try:
                self._picture = Picture(s.udid, self._grab)
            except Exception as e:  # the others then ask the iPhone itself
                log.info("the picture is not handed to other programs: %s", e)
        serve.add_done_callback(lambda t: self._tasks and self.on_lost())  # not when close() ends it

    async def _listen(self):
        """Hand the iPhone's notifications to ``notices``, over a connection of its own: iOS sends them by itself."""
        last, said = None, 0.0  # iOS sends everything twice

        def heard(data):
            nonlocal last, said
            found, now, show = banner(data), time.monotonic(), self.notices
            if found and show and (found != last or now - said > 2):
                last, said = found, now
                show(*found)

        told = None  # the last thing written to the log
        silent = 0  # times in a row that the service did not answer. Once is normal while the iPhone is locked
        while True:
            tree = None
            try:
                if self.notices:
                    tree = await axtree.AXTree.open(self.session._rsd)
                    tree.on_notice = heard
                    due = 0.0
                    while self.notices and not tree.closed:
                        if time.monotonic() >= due:
                            try:
                                await tree.frontmost_app()
                                silent = 0
                            except axtree.NoAnswer:
                                if silent:
                                    raise
                                silent = 1
                            except axtree.AXTreeError:  # it answered, or the connection is closed
                                silent = 0
                            due = time.monotonic() + LISTEN_S
                        await asyncio.sleep(1)
            except Exception as e:
                if str(e) != told:
                    told = str(e)
                    log.info("not listening for notifications: %s", e)
                silent += isinstance(e, axtree.NoAnswer)
                if silent > 1:
                    silent = 0
                    with contextlib.suppress(Exception):
                        await self.session._async_restart_ax_service()
            finally:
                if tree is not None:
                    await tree.close()
            await asyncio.sleep(3)

    async def _watch_camera(self):
        """Camera stays black while the iPhone is controlled, so whoever opens it wants the iPhone back."""
        told = None
        while self._tasks:  # not "True": what ends the connection may hide that this task was cancelled
            try:
                async with DvtProvider(self.session._rsd) as dvt:
                    news = Notifications(dvt)
                    await news.connect()
                    await news.service.set_application_state_notifications_enabled_(True)
                    await self._camera_news(news.service.events)
            except Exception as e:
                if repr(e) != told:
                    told = repr(e)
                    log.info("not watching for the Camera: %r", e)
            await asyncio.sleep(10)

    async def _camera_news(self, events):
        """iOS tells when an app begins to run and when it is suspended, some seconds after it was left. Whether
        it is in front has to be asked meanwhile, or opening it again within these seconds would be missed."""
        pid, front, since = None, False, time.monotonic()
        while True:
            began = False
            try:
                _, (app, *_) = await asyncio.wait_for(events.get(), None if pid is None else 1)
                if not str(app.get("execName")).endswith("/Camera.app"):
                    continue
                began = app.get("state_description") == "Running"
                pid = app["pid"] if began else None
            except asyncio.TimeoutError:
                pass
            except (TypeError, ValueError, AttributeError):
                continue  # news of another kind
            now = pid is not None and await self._in_front(pid)
            if now is None:  # no answer. iOS also starts the Camera on the lock screen, before anybody opens it
                with contextlib.suppress(Exception):
                    now = front or began and not await self.session._async_is_locked()
            # iOS begins with how things are: a Camera that was open before is the user's own choice
            if now and not front and time.monotonic() - since > FIRST_NEWS_S and self.camera_opened:
                log.info("the Camera was opened on the iPhone")
                self.camera_opened()
            front = bool(now)

    async def _in_front(self, pid):
        """None: iOS does not say."""
        try:
            tree = await axtree.AXTree.open(self.session._rsd)
            try:
                return (await tree.frontmost_app(timeout=2.0))[0] == pid
            finally:
                await tree.close()
        except Exception:
            return None

    @property
    def touched(self):
        """A finger is on the screen, or the wheel is still scrolling."""
        return self._pressed or (self._roll is not None and not self._roll.done())

    def alive(self):
        return bool(self._tasks) and not self._tasks[0].done() and self.session._runner is self._runner

    def close(self):
        if self._tasks:
            with contextlib.suppress(Exception):
                self._call(self._close(), 20)
        if self._picture is not None:
            self._picture.close()
            self._picture = None
        if self._claim is not None:
            self._claim.close()
        self.session.live = False
        self.session.close()
        self.screen.live_stop()

    async def _close(self):
        await self._stop_roll()
        tasks, self._tasks = self._tasks, []
        for t in tasks:
            t.cancel()
        await asyncio.wait(tasks, timeout=15)  # the server tells the iPhone that nobody is watching any more

    def _call(self, coro, timeout=15):
        try:
            return self.session._runner.call(coro, timeout=timeout)
        except (WDAError, usb.UsbError):
            raise
        except Exception as e:
            raise WDAError(str(e) or type(e).__name__) from e

    # ---- picture and sound
    def _grab(self):
        """The picture in the window, as a JPEG, for other programs. None if it is not surely the iPhone's screen of
        this moment: the iPhone sends something every second, also while nothing changes on it."""
        screen, server = self.screen, self._server
        for _ in range(20):
            frame = screen.decoder.last_frame
            if frame is None or not screen.live_shown or screen.decoder.turn:
                return None
            if screen.decoder.q.empty() and time.monotonic() - server._last_packet_t < 2:
                break
            time.sleep(0.05)  # it is being decoded, or a report of the iPhone is late
        else:
            return None
        out = io.BytesIO()
        frame.to_image().save(out, "JPEG", quality=92)
        return out.getvalue()

    async def _video(self, q):
        while True:
            message = await q.get()
            if message[4] > 2:
                continue  # 3, 4: size or orientation, read from the server below; 5: silent / back
            data, key = avcc_to_annexb(message[5:]), message[4] != 1
            if data is None:
                continue
            if key:
                data = self._cut_padding(data)
            if not self.screen.live_video(data, key, self._server._display_rotation % 360):
                self._server._request_recovery_idr(reason="window")  # it can only start at a key frame

    def _cut_padding(self, data):
        """The encoder pads the picture to its block size: have the decoder cut that off again."""
        if self._server._sps_nal != self._sps:
            self._sps, self._crop = self._server._sps_nal, None
            size = self._server._display_size
            try:
                with av.open(io.BytesIO(data), format="hevc") as f:
                    stream = f.streams.video[0]
                    right, bottom = (stream.width - size[0], stream.height - size[1]) if size else (0, 0)
                    if 0 <= right < 64 and 0 <= bottom < 64 and right + bottom:
                        self._crop = av.BitStreamFilterContext(
                            f"hevc_metadata=crop_right={right // 2 * 2}:crop_bottom={bottom // 2 * 2}", stream)
            except av.error.FFmpegError as e:
                log.info("padding stays: %s", e)
        if self._crop is not None:
            return b"".join(bytes(p) for p in self._crop.filter(av.Packet(data)))
        return data

    async def _audio(self, q):
        resampler = av.AudioResampler(format="s16", layout="stereo", rate=44100)
        while True:
            pcm = np.frombuffer(await q.get(), np.int16, offset=4)
            frame = av.AudioFrame.from_ndarray(pcm.reshape(1, -1), format="s16", layout="stereo")
            frame.sample_rate = 48000
            for f in resampler.resample(frame):
                self.screen.live_audio(f.to_ndarray().reshape(-1, 2))

    # ---- touch: positions are fractions of the picture as shown
    async def _finger(self, x, y, down):
        turn, first, self._pressed = self._server._display_rotation, down and not self._pressed, down
        if first and y > 0.985 and not turn:
            # iOS takes a swipe up from the bottom (go home, switch apps) only from touches marked as such
            self.session._word = ""  # another app may come to the front
            self._edge = IndigoHIDService(self.session._rsd)
            await self._edge.connect()
        if self._edge is not None:
            edge = self._edge
            kind = DIGITIZER_EVENT_START if first else DIGITIZER_EVENT_POSITION if down else DIGITIZER_EVENT_END
            try:
                await edge.send_digitizer(x, y, kind, edge=DIGITIZER_EDGE_BOTTOM)
            finally:
                if not down:
                    self._switched = time.monotonic()
                    self._edge = None
                    await edge.close()
            return
        x, y = turn_back(x, y, turn)
        hid = await self.session._async_ensure_hid()
        await hid.send_multitouch([TouchscreenContact(0, round(x * HID_MAX), round(y * HID_MAX), down)])

    def touch(self, x, y, down):
        async def go():
            await self._stop_roll()
            await self._finger(x, y, down)
        self._call(go(), 5)

    async def _fingers(self, points):
        edge = self._edge is not None
        if edge:
            self._deaf |= {n for n, *_ in points if n}
        mine = [p for p in points if p[0] not in self._deaf]
        self._deaf -= {n for n, _, _, down in points if not down}
        if not mine:
            return
        if edge or (len(mine) == 1 and not self._several):
            await self._finger(*mine[0][1:])
            return
        self._pressed = self._several = any(down for *_, down in mine)
        turn, contacts = self._server._display_rotation, []
        for n, x, y, down in mine:
            x, y = turn_back(x, y, turn)
            contacts.append(TouchscreenContact(n, round(x * HID_MAX), round(y * HID_MAX), down))
        hid = await self.session._async_ensure_hid()
        await hid.send_multitouch(contacts)

    def touches(self, points):
        """Every finger on the screen, and those lifted just now: (number, x, y, down). The number is
        0..4 and stays with its finger; the first finger on an untouched screen is 0."""
        async def go():
            await self._stop_roll()
            await self._fingers(points)
        self._call(go(), 5)

    def glide(self, x, y, amount):
        """The mouse wheel: ``amount`` of the height, > 0 moves the finger down."""
        self._call(self._glide(x, y, amount), 5)

    def stop_glide(self):
        self._call(self._stop_roll(), 5)

    async def _glide(self, x, y, amount):
        now = time.monotonic()
        if now - self._wheel_at > 1.0 or self._left * amount < 0:
            self._left = 0.0  # stale, or the wheel changed direction
        self._wheel_at = now
        self._left += amount
        if abs(self._left) >= GLIDE_MIN and (self._roll is None or self._roll.done()):
            self._roll = asyncio.create_task(self._follow_wheel(min(max(x, 0.08), 0.92), y))
            self._roll.add_done_callback(lambda t: t.cancelled() or t.exception() and log.warning(
                "scrolling failed: %s", t.exception()))

    async def _follow_wheel(self, x, y):
        """One finger that eases after the wheel, takes a new hold at the edge, and rests before it is
        lifted, so that the same number of notches always scrolls the same distance."""
        while abs(self._left) >= GLIDE_MIN:
            y = min(max(y, 0.2), 0.45) if self._left > 0 else max(min(y, 0.8), 0.55)
            rest = pace = 0
            try:
                await self._finger(x, y, True)
                y += math.copysign(GLIDE_START, self._left)
                for _ in range(4):
                    await self._finger(x, y, True)
                    await asyncio.to_thread(time.sleep, TICK_S)
                while rest < 8:
                    await self._finger(x, y, True)
                    await asyncio.to_thread(time.sleep, TICK_S)
                    step = self._left * GLIDE_EASE if abs(self._left) > 0.001 else self._left
                    # gather speed as a hand does
                    pace = min(abs(step), abs(pace) * 1.5 + 0.004)
                    step = pace if step > 0 else -pace
                    if not 0.12 < y + step < 0.88:
                        step = 0.0  # rest, lift, take a new hold
                    y += step
                    self._left -= step
                    rest = rest + 1 if abs(step) < 0.0002 else 0
            finally:
                await self._finger(x, y, False)

    async def _stop_roll(self):
        roll, self._roll = self._roll, None
        if roll is not None and not roll.done():
            roll.cancel()
            await asyncio.wait({roll})
            self._left = 0.0

    # ---- the rest of WDA's interface; Back, App Switcher, Control Center... are swipes there already
    def window_size(self, refresh=False):
        w, h = self._server._display_size or (1320, 2868)
        return (h / 3, w / 3) if self._server._display_rotation % 180 else (w / 3, h / 3)

    def swipe(self, x1, y1, x2, y2, duration_ms=300, hold_end_ms=0):
        w, h = self.window_size()
        a, b, seconds = (x1 / w, y1 / h), (x2 / w, y2 / h), duration_ms / 1000

        async def go():
            await self._stop_roll()
            at, start = a, time.perf_counter()
            try:
                while (t := (time.perf_counter() - start) / seconds) < 1 + hold_end_ms / duration_ms:
                    way = min(1.0, t) ** 1.5
                    at = (a[0] + (b[0] - a[0]) * way, a[1] + (b[1] - a[1]) * way)
                    await self._finger(*at, True)
                    await asyncio.to_thread(time.sleep, TICK_S)
            finally:
                await self._finger(*at, False)
        self._call(go(), 15 + seconds)

    def tap(self, x, y):
        self.long_press(x, y, 0.05)

    def double_tap(self, x, y):
        self.tap(x, y)
        time.sleep(0.09)
        self.tap(x, y)

    def long_press(self, x, y, seconds=0.8):
        w, h = self.window_size()
        self.touch(x / w, y / h, True)
        time.sleep(seconds)
        self.touch(x / w, y / h, False)

    def type_text(self, text):
        self.session.type_text(text)

    def press_keys(self, *held):
        self.session.press_keys(*held)

    def copy_text(self):
        return self.session.copy_text()

    def paste_image(self, png):
        self.session.paste_image(png)

    def press_button(self, name):
        self.session.press_button({"volumeUp": "volume_up", "volumeDown": "volume_down"}.get(name, name))

    def home(self):
        async def flick():
            await self._stop_roll()
            for i in range(9):
                await self._finger(0.5, 1 - i * 0.06, i < 8)
                await asyncio.sleep(0.012)
        # In the app switcher the Home button returns to the app; a swipe up goes home from there too.
        if time.monotonic() - self._switched < 60 and not self._server._display_rotation:
            self._call(flick())
            self._switched = -99.0
        self.press_button("home")  # also wakes the screen

    def app_switcher(self):
        self.session._word = ""
        self._switched = time.monotonic()

        async def go():
            async with IndigoHIDService(self.session._rsd) as button:
                for state in (HID_BUTTON_STATE_DOWN, HID_BUTTON_STATE_UP) * 2:  # the Home button, twice
                    await button.send_button(0x0C, 0x40, state)
                    await asyncio.sleep(0.07)
        self._call(go())

    def control_center(self):
        w, h = self.window_size()  # a longer way would go on to its next page
        self.swipe(w * 0.9, 1, w * 0.9, h * 0.3, duration_ms=250)

    def lock(self):
        self.press_button("lock")

    def open_url(self, url):
        self.session.open_url(url)

    def launch(self, bundle_id):
        self.session.launch_app(bundle_id)

    def apps(self):
        return self.session.list_apps(raw=True)

    def elements(self):
        return self.session.list_elements(limit=400)


def open_device(screen, on_lost):
    """Connect to the iPhone on USB, or else to the one that was connected before, over Wi-Fi.
    None: there is none, or it needs WebDriverAgent (before iOS 27)."""
    if usb.connected_udids():
        try:
            version = (usb.list_devices() or [{}])[0].get("ProductVersion")
        except usb.UsbError:
            return None  # the WebDriverAgent way explains what is wrong
        if usb.parse_version(version) < NATIVE_IOS_MIN:
            return None
    elif not usb.wifi_udids():
        return None
    return NativeDevice(screen, on_lost).open()
