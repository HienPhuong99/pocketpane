"""iOS 27+ native CoreDevice control via pymobiledevice3 (no WebDriverAgent needed).

Uses a persistent userspace tunnel (``UserspaceRsdTunnel``) and CoreDevice /
accessibility services so AI agents can inspect the screen, read UI elements,
tap, swipe, type, press hardware buttons, and launch/terminate apps directly.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import hashlib
import io
import itertools
import json
import logging
import math
import plistlib
import re
import secrets
import threading
import time
import unicodedata
import urllib.parse
from typing import Any

from PIL import Image

from .. import config
from . import axtree, usb

log = logging.getLogger(__name__)

HID_MAX = 65535

# The word typed last, as far as it has to be selected to go on with it. Not back to ' " / # @ ( - or a space:
# iOS adds none after those. And only characters that are one step of the cursor each: no emoji, no loose accents.
WORD_END = re.compile(r"[\w!$%&)*+,.:;<=>?\[\\\]^`{|}~]*$")
WORD_KEPT_S = 10.0  # after this long the cursor may have been moved on the iPhone itself

# Named hardware buttons -> (usage_page, usage_code, hold_seconds)
BUTTON_MAP: dict[str, tuple[int, int, float]] = {
    "home": (0x0C, 0x40, 0.05),
    "lock": (0x0C, 0x30, 0.10),  # held half a second it opens Siri instead (iOS 27.3.1)
    "power": (0x0C, 0x30, 0.10),
    "volume_up": (0x0C, 0xE9, 0.05),
    "volume-up": (0x0C, 0xE9, 0.05),
    "volume_down": (0x0C, 0xEA, 0.05),
    "volume-down": (0x0C, 0xEA, 0.05),
    "mute": (0x0C, 0xE2, 0.05),
    "siri": (0x0C, 0xCF, 1.00),
}

# Known portrait (short_px, long_px) -> (short_pt, long_pt, scale)
_KNOWN_SCREENS: dict[tuple[int, int], tuple[int, int, float]] = {
    (1320, 2868): (440, 956, 3.0),
    (1290, 2796): (430, 932, 3.0),
    (1206, 2622): (402, 874, 3.0),
    (1179, 2556): (393, 852, 3.0),
    (1284, 2778): (428, 926, 3.0),
    (1170, 2532): (390, 844, 3.0),
    (1125, 2436): (375, 812, 3.0),
    (1080, 2340): (360, 780, 3.0),
    (1242, 2688): (414, 896, 3.0),
    (828, 1792): (414, 896, 2.0),
    (750, 1334): (375, 667, 2.0),
    (640, 1136): (320, 568, 2.0),
}


# (width, height) in points of an upright iPhone -> scale. 414 x 896 is missing: it exists with both scales
_KNOWN_POINTS = {(w, h): scale for w, h, scale in _KNOWN_SCREENS.values() if (w, h) != (414, 896)}


MSG_WIFI = ("The iPhone was not found over Wi-Fi. It must be on the same Wi-Fi network as this PC and awake "
            "(unlock it once). A cable always works.")


class NativeError(usb.UsbError):
    """Error raised during iOS 27+ native CoreDevice control."""


def infer_screen_points(pixel_w: int, pixel_h: int, product_type: str = "") -> tuple[int, int, float]:
    """Infer logical point dimensions ``(point_w, point_h, scale)`` from physical pixels."""
    if pixel_w <= 0 or pixel_h <= 0:
        raise ValueError(f"invalid screen dimensions: {pixel_w}x{pixel_h}")
    short_px, long_px = min(pixel_w, pixel_h), max(pixel_w, pixel_h)
    known = _KNOWN_SCREENS.get((short_px, long_px))
    if known is not None:
        pt_short, pt_long, scale = known
        return (pt_short, pt_long, scale) if pixel_w <= pixel_h else (pt_long, pt_short, scale)

    is_ipad = "ipad" in (product_type or "").lower()
    if is_ipad:
        scale = 2.0 if short_px >= 1000 else 1.0
    else:
        scale = 3.0 if short_px >= 1080 else (2.0 if short_px >= 640 else 1.0)
    return max(1, round(pixel_w / scale)), max(1, round(pixel_h / scale)), scale


def _require_finite(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number")
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a finite number") from None
    if not math.isfinite(num):
        raise ValueError(f"{name} must be a finite number")
    return num


def _normalize_url_path(raw: str) -> str:
    s = raw.strip()
    if s.startswith("file://"):
        s = s[7:]
    s = urllib.parse.unquote(s).rstrip("/")
    if s.startswith("/private/"):
        s = s[8:]
    return s


def _extract_exec_url(val: Any) -> str:
    if isinstance(val, dict):
        raw = val.get("relative") or val.get("path") or ""
        return _normalize_url_path(raw) if isinstance(raw, str) else ""
    if isinstance(val, str):
        return _normalize_url_path(val)
    return ""


def _match_app_processes(
    apps: list[dict[str, Any]],
    procs: list[dict[str, Any]],
    bundle_id: str,
) -> list[int]:
    """Return deduplicated PIDs belonging to ``bundle_id`` without matching display names."""
    bundle_prefixes: set[str] = set()
    exec_paths: set[str] = set()
    exec_basenames: set[str] = set()

    for app in apps:
        if not isinstance(app, dict):
            continue
        if (app.get("bundleIdentifier") or app.get("CFBundleIdentifier")) != bundle_id:
            continue
        exec_path = _extract_exec_url(app.get("executableURL"))
        if exec_path:
            if "/" in exec_path:
                exec_paths.add(exec_path)
            base = exec_path.rsplit("/", 1)[-1]
            if base and not base.endswith(".app"):
                exec_basenames.add(base)
        for key in ("bundleURL", "path"):
            bpath = _extract_exec_url(app.get(key))
            if bpath:
                bundle_prefixes.add(bpath)
                tail = bpath.rsplit("/", 1)[-1]
                if tail.endswith(".app"):
                    stem = tail[:-4]
                    if stem:
                        exec_basenames.add(stem)

    has_known_paths = bool(exec_paths or bundle_prefixes)
    matched: list[int] = []
    seen_pids: set[int] = set()
    bundle_marker = f"/{bundle_id}.app/"
    bundle_suffix = f"/{bundle_id}"

    for proc in procs:
        if not isinstance(proc, dict):
            continue
        pid = proc.get("processIdentifier")
        if not isinstance(pid, int) or isinstance(pid, bool) or pid in seen_pids:
            continue
        proc_url = _extract_exec_url(proc.get("executableURL"))
        if not proc_url:
            continue
        proc_base = proc_url.rsplit("/", 1)[-1]
        is_match = (
            proc_url in exec_paths
            or any(proc_url == p or proc_url.startswith(p + "/") for p in bundle_prefixes)
            or bundle_marker in proc_url
            or proc_url.endswith(bundle_suffix)
            or (not has_known_paths and proc_base in exec_basenames)
        )
        if is_match:
            seen_pids.add(pid)
            matched.append(pid)
    return matched


def pt_to_hid(x: float, y: float, point_w: float, point_h: float) -> tuple[int, int]:
    """Convert logical point coordinates ``(x, y)`` to 0..65535 normalized HID coordinates."""
    fx = _require_finite(x, "x")
    fy = _require_finite(y, "y")
    fw = _require_finite(point_w, "point_w")
    fh = _require_finite(point_h, "point_h")
    if fw <= 0 or fh <= 0:
        raise ValueError(f"invalid point screen size: {point_w}x{point_h}")
    cx = max(0.0, min(fw, fx))
    cy = max(0.0, min(fh, fy))
    nx = max(0, min(HID_MAX, round(cx / fw * HID_MAX)))
    ny = max(0, min(HID_MAX, round(cy / fh * HID_MAX)))
    return nx, ny


def require_on_screen(x: float, y: float, size) -> tuple[float, float]:
    """Refuse a touch outside the screen: moved to its edge, it would press something nobody asked for.
    ``size(refresh)`` gives the screen size; it is read again first, as the iPhone may have been turned."""
    fx, fy = _require_finite(x, "x"), _require_finite(y, "y")
    for refresh in (False, True):
        w, h = size(refresh)
        if 0 <= fx <= w and 0 <= fy <= h:
            return w, h
    raise ValueError(f"({fx:g}, {fy:g}) is outside the screen, which is {w:g} x {h:g} points")


def process_screenshot_png(
    raw_png: bytes,
    product_type: str = "",
    region: tuple[float, float, float, float] | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Scale a full-resolution PNG to logical points or crop/zoom a requested point region."""
    with Image.open(io.BytesIO(raw_png)) as img:
        img.load()
        pixel_w, pixel_h = img.size
        point_w, point_h, scale = infer_screen_points(pixel_w, pixel_h, product_type)

        if region is None:
            resized = img.resize((point_w, point_h), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            resized.save(buf, format="PNG")
            meta = {
                "width": point_w,
                "height": point_h,
                "point_width": point_w,
                "point_height": point_h,
                "pixel_width": pixel_w,
                "pixel_height": pixel_h,
                "scale": scale,
                "region": None,
                "coordinate_scale": 1.0,
            }
            return buf.getvalue(), meta

        rx = _require_finite(region[0], "x")
        ry = _require_finite(region[1], "y")
        rw = _require_finite(region[2], "width")
        rh = _require_finite(region[3], "height")
        if rw <= 0 or rh <= 0:
            raise ValueError("region width and height must be positive")

        x1_pt = max(0.0, min(float(point_w), rx))
        y1_pt = max(0.0, min(float(point_h), ry))
        x2_pt = max(x1_pt + 1.0, min(float(point_w), rx + rw))
        y2_pt = max(y1_pt + 1.0, min(float(point_h), ry + rh))

        left = max(0, min(pixel_w - 1, round(x1_pt * scale)))
        top = max(0, min(pixel_h - 1, round(y1_pt * scale)))
        right = max(left + 1, min(pixel_w, round(x2_pt * scale)))
        bottom = max(top + 1, min(pixel_h, round(y2_pt * scale)))

        cropped = img.crop((left, top, right, bottom))
        cw, ch = cropped.size
        long_side = max(cw, ch)
        if long_side < 600:
            factor = 600.0 / long_side
            out_w, out_h = max(1, round(cw * factor)), max(1, round(ch * factor))
            cropped = cropped.resize((out_w, out_h), Image.Resampling.LANCZOS)
        elif long_side > 1200:
            factor = 1200.0 / long_side
            out_w, out_h = max(1, round(cw * factor)), max(1, round(ch * factor))
            cropped = cropped.resize((out_w, out_h), Image.Resampling.LANCZOS)
        else:
            out_w, out_h = cw, ch

        crop_pt_x = left / scale
        crop_pt_y = top / scale
        crop_pt_w = (right - left) / scale
        crop_pt_h = (bottom - top) / scale

        buf = io.BytesIO()
        cropped.save(buf, format="PNG")
        meta = {
            "width": out_w,
            "height": out_h,
            "point_width": point_w,
            "point_height": point_h,
            "pixel_width": pixel_w,
            "pixel_height": pixel_h,
            "scale": scale,
            "region": {
                "x": round(crop_pt_x, 2),
                "y": round(crop_pt_y, 2),
                "width": round(crop_pt_w, 2),
                "height": round(crop_pt_h, 2),
            },
            "coordinate_scale": round(out_w / crop_pt_w, 3),
        }
        return buf.getvalue(), meta


_EMPTY_BUT_USEFUL = ("Button", "Switch", "Slider", "TextField", "SecureTextField", "SearchField", "TextView")
_CONTROLS = (*_EMPTY_BUT_USEFUL, "Toggle", "CheckBox", "Stepper", "Link", "MenuButton", "PopUpButton")


class ElementList(list):
    """Elements of a screen. ``truncated`` says why reading stopped early: "timeout", "limit" or None."""

    truncated: str | None = None


def _element_texts(el: dict[str, Any]) -> list[str]:
    vals = []
    for k in ("label", "caption", "name", "value", "spoken_description"):
        v = el.get(k)
        if v is not None:
            s = str(v).strip()
            if s:
                vals.append(s)
    return vals


def match_elements(
    elements: list[dict[str, Any]],
    text: str = "",
    kind: str | None = None,
    element_id: str | None = None,
    match: str = "auto",
) -> list[dict[str, Any]]:
    """Find elements by label/caption/value, optional type ``kind``, and optional ``element_id``."""
    kind_q = (kind or "").strip().lower()
    id_q = (element_id or "").strip()
    text_q = (text or "").strip().lower()
    match_mode = (match or "auto").strip().lower()
    if match_mode not in ("auto", "exact", "contains"):
        raise ValueError(f"unsupported match mode: {match!r}")
    if not (kind_q or id_q or text_q):  # would match whatever happens to be first on the screen
        raise ValueError("give at least one of: text, kind, id")

    filtered: list[dict[str, Any]] = []
    for el in elements:
        if kind_q:
            el_kind = str(el.get("kind") or el.get("type") or "").lower()
            if kind_q not in el_kind:
                continue
        if id_q:
            el_ids = {
                str(el.get("id") or ""),
                str(el.get("identifier") or ""),
            }
            if id_q not in el_ids:
                continue
        filtered.append(el)

    if not text_q:
        return filtered

    exact_hits: list[dict[str, Any]] = []
    contains_hits: list[dict[str, Any]] = []
    for el in filtered:
        texts = [t.lower() for t in _element_texts(el)]
        if any(t == text_q for t in texts):
            exact_hits.append(el)
        elif any(text_q in t for t in texts):
            contains_hits.append(el)

    if match_mode == "exact":
        hits = exact_hits
    elif match_mode == "contains":
        hits = exact_hits + contains_hits
    else:
        hits = exact_hits if exact_hits else contains_hits
    return hits


def match_element(elements: list[dict[str, Any]], *args: Any, index: int = 0, **kwargs: Any) -> dict[str, Any] | None:
    """The match at ``index`` of those match_elements finds, or None."""
    hits = match_elements(elements, *args, **kwargs)
    return hits[index] if 0 <= index < len(hits) else None


def _area(el: dict[str, Any]) -> float:
    f = el.get("frame")
    return f["width"] * f["height"] if f else math.inf


def _same_control(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Whether a tap on either does the same: a row and the text in it, but not a row and the switch in it."""
    if a["point"] == b["point"]:
        return True
    inner, outer = sorted((a, b), key=_area)
    i, o = inner.get("frame"), outer.get("frame")
    if not (i and o and i["x"] >= o["x"] - 2 and i["y"] >= o["y"] - 2
            and i["x"] + i["width"] <= o["x"] + o["width"] + 2 and i["y"] + i["height"] <= o["y"] + o["height"] + 2):
        return False
    x, y = outer["point"]
    return (inner.get("type") not in _CONTROLS or outer.get("type") == "Other"  # a mere container
            or (i["x"] <= x <= i["x"] + i["width"] and i["y"] <= y <= i["y"] + i["height"]))


def element_to_tap(elements: list[dict[str, Any]], index: int | None = None, **what: Any) -> dict[str, Any] | None:
    """As match_element. Without an ``index``, ValueError if different things match: the caller has to say which."""
    if index is not None:
        return match_element(elements, index=index, **what)
    hits = match_elements(elements, **what)
    placed = [(i, h) for i, h in enumerate(hits) if h.get("point")]
    if not placed:
        return hits[0] if hits else None
    if all(_same_control(a, b) for (_, a), (_, b) in itertools.combinations(placed, 2)):
        return min((h for _, h in placed), key=_area)  # the middle of a large one may be something else
    shown = "; ".join("index {}: {} {!r} @{:.0f},{:.0f}".format(
        i, h.get("type") or "", (h.get("label") or h.get("value") or h.get("id") or "")[:60], *h["point"]) for i, h in placed[:10])
    raise ValueError(f"{len(placed)} elements match, nothing was tapped. Say which one with index: {shown}"
                     + ("; ..." if len(placed) > 10 else ""))


def element_contains(el: dict[str, Any], text: str) -> bool:
    """The filter of list_elements, for elements that were read without it."""
    fields = ("type", "label", "caption", "name", "spoken_description", "id", "value")
    return text.strip().lower() in " ".join(str(el.get(k) or "") for k in fields).lower()


def _element_key(el: dict[str, Any]) -> tuple[str, ...]:
    return tuple(str(v or "") for v in (el.get("id"), el.get("label") or el.get("caption"), el.get("value")))


def element_entry(e: axtree.Element, width: float, height: float) -> dict[str, Any] | None:
    """How tools see an element; None for one without content or outside the screen."""
    if not (e.label or e.value or e.kind in _EMPTY_BUT_USEFUL):
        return None
    # file names come with their accents as separate characters; nobody types them that way
    label = unicodedata.normalize("NFC", e.label)
    entry: dict[str, Any] = {"type": e.kind, "label": label, "id": e.identifier}
    if e.value:
        entry["value"] = e.value
    if not e.enabled:
        entry["enabled"] = False
    if e.selected:
        entry["selected"] = True
    if e.frame is not None:
        x, y, w, h = (round(v, 1) for v in e.frame)
        px, py = round(x + w / 2, 1), round(y + h / 2, 1)
        if w <= 0 or h <= 0 or not (0 <= px < width and 0 <= py < height):
            return None
        entry["frame"] = {"x": x, "y": y, "width": w, "height": h}
        entry["point"] = [px, py]
    return entry


def _unread(elements: list[dict[str, Any]]) -> str:
    """For error messages: whether a missing element may just not have been read."""
    why = getattr(elements, "truncated", None)
    return f"; only the first {len(elements)} elements were read ({why})" if why else ""


def dedupe_elements(
    existing: list[dict[str, Any]],
    new_items: list[dict[str, Any]],
    previous: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Append the elements of ``new_items`` that were not on the ``previous`` screen (default:
    ``existing``). Scrolling moves the elements that stay visible, so the distance is read from
    those that occur once on both screens. Equal rows ("Edit", "Edit", ...) are thus kept apart.
    Pass whole screens: a filtered one may have nothing left to read the distance from."""
    before: dict[tuple, list] = {}
    for el in existing if previous is None else previous:
        before.setdefault(_element_key(el), []).append(el.get("point"))
    times = collections.Counter(_element_key(el) for el in new_items)
    moves: collections.Counter = collections.Counter()
    for el in new_items:
        key, pt = _element_key(el), el.get("point")
        old = before.get(key, ())
        if pt and times[key] == 1 and len(old) == 1 and old[0]:
            dy = round(pt[1] - old[0][1])
            if abs(dy) > 2:  # else it does not scroll; either direction: lists bounce at the end
                moves[dy] += 1

    def seen(el: dict[str, Any], dy: float, tolerance: float) -> bool:
        """Whether ``el`` was ``dy`` away on the previous screen; each old element counts once."""
        pt, old = el.get("point"), before.get(_element_key(el), [])
        for i, o in enumerate(old):
            if (not pt and not o) or (
                pt and o and abs(pt[0] - o[0]) <= 2 and abs(pt[1] - o[1] - dy) <= tolerance
            ):
                del old[i]
                return True
        return False

    left = list(new_items)
    if moves:
        shift = moves.most_common(1)[0][0]
        left = [e for e in left if not seen(e, shift, max(2.0, ((e.get("frame") or {}).get("height") or 0) / 2))]
    # what is left is new, or does not scroll (title, tab bar)
    return existing + [e for e in left if not seen(e, 0, 2.0)]


def _live_file(udid: str):
    return config.APP_DIR / f"live-{hashlib.sha256(udid.encode()).hexdigest()[:16]}.lock"


def claim_live(udid: str):
    """Tell other processes that this one shows the iPhone's screen live, until the returned file is
    closed or the process ends. None if another one does."""
    import msvcrt

    path = _live_file(udid)
    path.parent.mkdir(parents=True, exist_ok=True)
    f = path.open("ab")
    try:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        return f
    except OSError:
        f.close()
        return None


def live_elsewhere(udid: str) -> bool:
    if not _live_file(udid).exists():
        return False
    try:
        claim = claim_live(udid)
    except (ImportError, OSError):
        return False
    if claim is not None:
        claim.close()
    return claim is None


class Picture:
    """Gives other processes of this Windows user (the AI's tools) the picture that the window shows: the iPhone
    itself only sends a PNG of several MB, which takes seconds over Wi-Fi. Nothing is written to the disk except
    the key that they need. ``grab()`` returns an image file's bytes, or None if the picture may be old."""

    def __init__(self, udid: str, grab):
        from multiprocessing.connection import Listener

        key = secrets.token_bytes(32)
        self._path, self._grab, self._stopping = _live_file(udid).with_suffix(".key"), grab, False
        self._pipe = rf"\\.\pipe\pocketpane-{secrets.token_hex(16)}"
        self._listener = Listener(self._pipe, "AF_PIPE", authkey=key)
        self._path.write_text(json.dumps([self._pipe, key.hex()]))
        threading.Thread(target=self._serve, name="picture", daemon=True).start()

    def _serve(self):
        while not self._stopping:
            try:
                with self._listener.accept() as c:
                    c.send_bytes(self._grab() or b"")
            except Exception as e:  # a wrong key, or gone again
                log.debug("no picture handed over: %s", e)
                time.sleep(0.05)
        self._listener.close()

    def close(self):
        from multiprocessing.connection import Client

        self._stopping = True
        with contextlib.suppress(OSError):
            self._path.unlink()
        with contextlib.suppress(OSError):
            Client(self._pipe, "AF_PIPE").close()  # wakes the thread


def picture_elsewhere(udid: str, wait: float = 2.0) -> bytes | None:
    """What the window of another process shows of this iPhone (see Picture); None if there is none."""
    from multiprocessing.connection import Client

    try:
        pipe, key = json.loads(_live_file(udid).with_suffix(".key").read_text())
        with Client(pipe, "AF_PIPE", authkey=bytes.fromhex(key)) as c:
            return (c.recv_bytes() or None) if c.poll(wait) else None
    except Exception as e:
        log.debug("no picture from the window: %s", e)
        return None


class _AsyncLoop:
    """Dedicated background asyncio loop so sync callers can reuse a warm async tunnel."""

    def __init__(self, name: str = "native-coredevice"):
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self._thread.start()
        self._ready.wait()

    def _run(self):
        asyncio.set_event_loop(self._loop)
        self._ready.set()
        self._loop.run_forever()

    def call(self, coro, timeout: float = 60.0):
        ended = threading.Event()

        async def run():
            try:
                return await coro
            finally:
                ended.set()

        fut = asyncio.run_coroutine_threadsafe(run(), self._loop)
        try:
            return fut.result(timeout=timeout)
        except TimeoutError:
            if fut.done():
                raise  # raised by the command itself
            fut.cancel()  # or it would go on typing / tapping behind the next command
            ended.wait(3.0)  # until it has released the keys
            raise NativeError(f"The iPhone did not finish within {timeout:g} s; the command was stopped "
                              "and may have been carried out in part") from None

    def stop(self):
        if self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=3.0)
        if not self._loop.is_running() and not self._loop.is_closed():
            self._loop.close()


class NativeSession:
    """Persistent iOS 27+ CoreDevice control session for one iPhone, over USB or Wi-Fi."""

    def __init__(self, udid: str | None = None, hid_idle_secs: float = 90.0):
        self.udid = udid
        self.hid_idle_secs = float(hid_idle_secs)
        self.over_wifi = False
        self.live = False  # live.py keeps a screen stream open, which lets touches through
        self.product_type = ""
        self.ios_version = ""
        self.device_name = "iPhone"
        self.own_name: str | None = None  # the same, but None while the iPhone has not said it
        self.point_size: tuple[int, int] | None = None
        self.scale: float = 3.0

        self._runner: _AsyncLoop | None = None
        self._tunnel = None
        self._rsd = None
        self._hid_cm = None
        self._hid = None
        self._hid_shared = False
        self._kb_service_id: int | None = None
        self._word, self._word_at = "", 0.0  # typed last, right before the cursor
        self._hid_last_used = 0.0
        self._ax: axtree.AXTree | None = None
        self._processes: dict[int, str] = {}  # pid -> name of its executable
        self._hid_timer: threading.Timer | None = None
        self._lock = threading.RLock()
        self._ddi_checked = False

    def _ensure_runner(self) -> _AsyncLoop:
        if self._runner is None:
            self._runner = _AsyncLoop()
        return self._runner

    def _cancel_hid_timer(self):
        if self._hid_timer is not None:
            self._hid_timer.cancel()
            self._hid_timer = None

    def _arm_hid_timer(self):
        self._cancel_hid_timer()
        if self.hid_idle_secs > 0:
            self._hid_timer = threading.Timer(self.hid_idle_secs, self.close_hid)
            self._hid_timer.daemon = True
            self._hid_timer.start()

    def connect(self, udid: str | None = None) -> dict[str, Any]:
        """Open the tunnel over USB, or over Wi-Fi once the iPhone has been connected by cable here.
        A tunnel that was lost (cable pulled, out of range) is opened again."""
        with self._lock:
            if udid and self.udid and udid != self.udid:
                self.close()
                self.udid = udid
            if self._tunnel is not None and self._tunnel.rsd is None:
                self.close()
            if self._rsd is not None:
                return self._info()

            want, on_usb, paired = udid or self.udid, usb.connected_udids(), usb.wifi_udids()
            if want is None and not on_usb and len(paired) == 1:
                want = next(iter(paired))
            self.over_wifi = want in paired and want not in on_usb
            if not self.over_wifi and want not in on_usb:
                devices = usb.list_devices()  # slow, but it explains what is wrong
                if not devices:
                    raise NativeError(usb.MSG_NO_DEVICE)
                known = [d.get("Identifier") or d.get("UniqueDeviceID") for d in devices]
                if want and want not in known:
                    raise NativeError(f"iPhone with UDID {want} is not connected on USB.")
                want = want or known[0]
            self.udid = want

            runner = self._ensure_runner()
            try:
                runner.call(self._async_open_tunnel(), timeout=45.0)
                if not self._ddi_checked and not self._offers(axtree.SERVICE):
                    self._mount_developer_image()
                    runner.call(self._async_close_all(), timeout=10.0)
                    runner.call(self._async_open_tunnel(), timeout=45.0)  # it lists the services anew
                self._ddi_checked = True
                self._read_details()
                if not self.over_wifi:
                    with contextlib.suppress(Exception):  # only means no Wi-Fi control later
                        runner.call(self._async_pair_for_wifi(), timeout=10.0)
            except usb.UsbError:
                self._rsd = self._tunnel = None
                raise
            except Exception as exc:
                self._rsd = self._tunnel = None
                if self.over_wifi:
                    raise NativeError(MSG_WIFI + f"\n({type(exc).__name__})") from None
                raise NativeError(usb.failure_text(str(exc), f"Failed to open CoreDevice tunnel: {exc}")) from None
            return self._info()

    def _info(self) -> dict[str, Any]:
        return {
            "udid": self.udid,
            "name": self.device_name,
            "model": self.product_type,
            "ios_version": self.ios_version,
            "connection": "wifi" if self.over_wifi else "usb",
        }

    def _read_details(self) -> None:
        about = (getattr(self._rsd, "peer_info", None) or {}).get("Properties") or {}
        self.product_type = str(about.get("ProductType") or "")
        self.ios_version = str(about.get("OSVersion") or "")
        with contextlib.suppress(Exception):
            self.own_name = self._runner.call(self._rsd.get_value(key="DeviceName"), timeout=5.0) or None
            self.device_name = str(self.own_name or "iPhone")

    async def _async_pair_for_wifi(self) -> None:
        """Leave a pairing record on both sides. No question on the iPhone: it already trusts this PC.
        At every cable: the iPhone may have forgotten its record, and then refuses Wi-Fi without a word."""
        from pymobiledevice3.lockdown import create_using_usbmux
        from pymobiledevice3.remote.tunnel_service import RemotePairingCompletedError, RemotePairingLockdownService

        async with await create_using_usbmux(serial=self.udid) as lockdown:
            service = await RemotePairingLockdownService.create(lockdown)
            try:
                with contextlib.suppress(RemotePairingCompletedError):  # how it reports success
                    await service.connect(autopair=True)
            finally:
                await service.close()

    def _offers(self, service: str) -> bool:
        return service in ((getattr(self._rsd, "peer_info", None) or {}).get("Services") or {})

    def _mount_developer_image(self) -> None:
        if not usb.developer_mode_enabled(self.udid):
            raise NativeError(usb.MSG_DEV_MODE)
        code, out, err = usb.pmd3("mounter", "auto-mount", "--udid", self.udid, timeout=180)
        if code:
            raise NativeError(usb.failure_text(err or out, "Could not mount Developer Disk Image"))

    async def _async_open_tunnel(self):
        from pymobiledevice3.remote.userspace_tunnel import UserspaceRsdTunnel

        if self.over_wifi:
            tunnel, rsd = await self._async_find_on_wifi()
        else:
            tunnel = UserspaceRsdTunnel(serial=self.udid, autopair=True)
            rsd = await tunnel.aopen()
        self._tunnel = tunnel
        self._rsd = rsd
        return rsd

    async def _async_find_on_wifi(self):
        """At the address it had last time, or else by asking the network. An iPhone that sleeps does
        not always answer the first time."""
        from pymobiledevice3.exceptions import DeviceNotFoundError
        from pymobiledevice3.remote import userspace_tunnel

        memory = config.APP_DIR / "wifi.json"
        try:
            known = json.loads(memory.read_text())
            last = known.get(self.udid)
        except (OSError, ValueError, AttributeError):
            known, last = {}, None
        for address in ([tuple(last)] if last else []) + [None, None]:
            async def connect(address=address):
                provider = await userspace_tunnel._create_remotepairing_tunnel_provider(self.udid, address)
                known[self.udid] = [provider.service.hostname, provider.service.port]
                return provider

            tunnel = userspace_tunnel.UserspaceRsdTunnel(provider_factory=connect)
            try:
                rsd = await tunnel.aopen()
            except DeviceNotFoundError:
                continue
            with contextlib.suppress(OSError):
                memory.parent.mkdir(parents=True, exist_ok=True)
                memory.write_text(json.dumps(known))
            return tunnel, rsd
        raise NativeError(MSG_WIFI)

    async def _async_ensure_hid(self):
        from pymobiledevice3.remote.core_device.hid_service import UniversalHIDServiceService, touch_session

        # An open stream lets everybody's touches through. A second one would stop the picture in the
        # window that shows the first, and without any iOS drops touches silently: so look every time.
        # ponytail: a touch session older than the window still stops it for some seconds, once
        self._word = ""  # a touch may move the cursor
        shared = self.live or live_elsewhere(self.udid)
        if self._hid is not None and shared != self._hid_shared:
            await self._async_close_hid()
        if self._hid is None:
            self._hid_shared = shared
            cm = (UniversalHIDServiceService if shared else touch_session)(self._rsd)
            hid = await cm.__aenter__()
            self._hid_cm = cm
            self._hid = hid
            self._kb_service_id = None
        self._hid_last_used = time.monotonic()
        return self._hid

    async def _async_close_hid(self):
        cm, self._hid_cm = self._hid_cm, None
        self._hid = None
        self._kb_service_id = None
        if cm is not None:
            with contextlib.suppress(BaseException):
                await cm.__aexit__(None, None, None)

    def close_hid(self):
        """Close the touch and screen reading connections (they reopen by themselves)."""
        with self._lock:
            self._cancel_hid_timer()
            if self._runner is not None:
                with contextlib.suppress(Exception):
                    self._runner.call(self._async_close_ax(), timeout=5.0)
                with contextlib.suppress(Exception):
                    self._runner.call(self._async_close_hid(), timeout=10.0)

    async def _async_close_ax(self):
        ax, self._ax = self._ax, None
        if ax is not None:
            await ax.close()

    def close(self):
        """Close HID stream, userspace tunnel, and background asyncio thread cleanly."""
        with self._lock:
            self._cancel_hid_timer()
            runner, self._runner = self._runner, None
            if runner is not None:
                with contextlib.suppress(Exception):
                    runner.call(self._async_close_all(), timeout=10.0)
                runner.stop()
            self._rsd = None
            self._tunnel = None
            self._hid_cm = None
            self._hid = None
            self._kb_service_id = None
            self.point_size = None
            self.scale = 3.0
            self._ddi_checked = False

    async def _async_close_all(self):
        await self._async_close_ax()
        await self._async_close_hid()
        tunnel, self._tunnel = self._tunnel, None
        self._rsd = None
        if tunnel is not None:
            with contextlib.suppress(BaseException):
                await tunnel.aclose()

    def _ensure_point_size(self, refresh: bool = False) -> tuple[int, int]:
        if self.point_size is None and not refresh:
            with contextlib.suppress(Exception):
                self.list_elements(timeout=4.0)  # sets it, in a tenth of the time
        if self.point_size is None or refresh:
            _, meta = self.screenshot()
            self.point_size = (int(meta["point_width"]), int(meta["point_height"]))
            self.scale = float(meta["scale"])
        return self.point_size

    def status(self) -> dict[str, Any]:
        """Connect if needed and return live status including logical screen size."""
        with self._lock:
            info = self.connect()
            pw, ph = self._ensure_point_size()
            locked = None
            try:
                locked = self._runner.call(self._async_is_locked(), timeout=8.0)
            except Exception:
                locked = None  # not known
            return {
                "ready": True,
                "backend": "native",
                **info,
                "point_width": pw,
                "point_height": ph,
                "scale": self.scale,
                "locked": locked,
                "hid_active": self._hid is not None,
            }

    async def _async_is_locked(self) -> bool:
        return bool(await self._rsd.get_value(key="PasswordProtected"))

    def screenshot(self, region: tuple[float, float, float, float] | None = None) -> tuple[bytes, dict[str, Any]]:
        """Capture PNG screenshot scaled to points (or zoomed to ``region``)."""
        with self._lock:
            self.connect()
            raw = None if self.live else picture_elsewhere(self.udid)
            if raw is None:
                raw = self._runner.call(self._async_capture_png(), timeout=60.0)  # 8 MB, over a weak Wi-Fi too
            png_bytes, meta = process_screenshot_png(raw, self.product_type, region=region)
            self.point_size = (int(meta["point_width"]), int(meta["point_height"]))
            self.scale = float(meta["scale"])
            return png_bytes, meta

    async def _async_capture_png(self) -> bytes:
        from pymobiledevice3.remote.core_device.screen_capture_service import ScreenCaptureService

        async with ScreenCaptureService(self._rsd) as cap:
            res = await cap.capture_screenshot(requested_format="png")
        data = res.get("image")
        if not isinstance(data, (bytes, bytearray)):
            raise NativeError("ScreenCaptureService did not return PNG image bytes")
        return bytes(data)

    def tap(self, x: float, y: float, count: int = 1) -> dict[str, Any]:
        """Tap at point ``(x, y)`` ``count`` times (1..10)."""
        count = max(1, min(10, int(count)))
        with self._lock:
            self.connect()
            pw, ph = require_on_screen(x, y, self._ensure_point_size)
            nx, ny = pt_to_hid(x, y, pw, ph)
            self._runner.call(self._async_tap(nx, ny, count), timeout=15.0)
            self._arm_hid_timer()
            return {"ok": True, "x": x, "y": y, "count": count}

    async def _async_tap(self, nx: int, ny: int, count: int):
        hid = await self._async_ensure_hid()
        for idx in range(count):
            await hid.multi_tap([(nx, ny)], hold=0.05)
            if idx + 1 < count:
                await asyncio.sleep(0.09)

    def long_press(self, x: float, y: float, seconds: float = 1.0) -> dict[str, Any]:
        """Press and hold at point ``(x, y)`` for ``seconds``."""
        hold = max(0.2, min(10.0, float(seconds)))
        with self._lock:
            self.connect()
            pw, ph = require_on_screen(x, y, self._ensure_point_size)
            nx, ny = pt_to_hid(x, y, pw, ph)
            self._runner.call(self._async_long_press(nx, ny, hold), timeout=hold + 15.0)
            self._arm_hid_timer()
            return {"ok": True, "x": x, "y": y, "seconds": hold}

    async def _async_long_press(self, nx: int, ny: int, hold: float):
        hid = await self._async_ensure_hid()
        await hid.multi_tap([(nx, ny)], hold=hold)

    def swipe(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        duration: float = 0.35,
    ) -> dict[str, Any]:
        """Swipe from ``(x1, y1)`` to ``(x2, y2)`` in points: under 0.5 s a flick that keeps rolling,
        from 0.5 s on a drag that comes to rest under the finger."""
        dur = max(0.05, min(5.0, float(duration)))
        with self._lock:
            self.connect()
            pw, ph = require_on_screen(x1, y1, self._ensure_point_size)  # the end may lie outside
            nx1, ny1 = pt_to_hid(x1, y1, pw, ph)
            nx2, ny2 = pt_to_hid(x2, y2, pw, ph)
            self._runner.call(self._async_swipe(nx1, ny1, nx2, ny2, dur), timeout=dur + 15.0)
            self._arm_hid_timer()
            return {"ok": True, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "duration": dur}

    async def _async_swipe(self, x1: int, y1: int, x2: int, y2: int, duration: float):
        from pymobiledevice3.remote.core_device.hid_service import TouchscreenContact

        hid = await self._async_ensure_hid()
        x, y, start = x1, y1, time.perf_counter()
        try:
            await hid.send_multitouch([TouchscreenContact(0, x, y, True)])
            t = 0.0
            while t < 1.0:
                # asyncio.sleep rounds to 16 ms on Windows and may not wait at all; time.sleep is exact
                await asyncio.to_thread(time.sleep, 0.008)
                # by the clock, not by a number of steps: a late report must not slow the finger down
                t = min(1.0, (time.perf_counter() - start) / duration)
                way = t ** 1.5 if duration < 0.5 else t * t * (3 - 2 * t)
                x, y = round(x1 + (x2 - x1) * way), round(y1 + (y2 - y1) * way)
                await hid.send_multitouch([TouchscreenContact(0, x, y, True)])
        finally:  # stopped half-way: the finger may not stay down
            await hid.send_multitouch([TouchscreenContact(0, x, y, False)])

    def type_text(self, text: str) -> dict[str, Any]:
        """Type UTF-8 text (including Vietnamese) by pasting via PasteboardService + HID Cmd+V."""
        normalized = str(text).replace("\r\n", "\n").replace("\r", "\n")
        with self._lock:
            self.connect()
            # every line and every backspace is a key press of its own
            keys = normalized.count("\n") + normalized.count("\b")
            self._runner.call(self._async_type_text(normalized), timeout=25.0 + 0.6 * keys)
            self._arm_hid_timer()
            return {"ok": True, "length": len(normalized)}

    async def _async_type_text(self, text: str):
        """iOS puts a space between a word (or a comma...) and what is pasted right after it, so a word that
        goes on is selected and pasted anew. Real keys would not do: a Telex keyboard on the iPhone turns "moon"
        into "môn". Only short numbers are typed as keys, for code fields with a box for each."""
        from pymobiledevice3.remote.core_device import hid_service as keys
        from pymobiledevice3.remote.core_device.pasteboard_service import PasteboardService

        if not text:
            return
        # ponytail: a cursor put behind a word by hand still gets that space, the text there is unknown
        word = self._word if time.monotonic() - self._word_at < WORD_KEPT_S else ""
        hid = await self._async_ensure_hid()  # this forgets the word
        if self._kb_service_id is None:
            self._kb_service_id = await hid.create_keyboard_service()

        async def press(*held, wait=0.03):  # at 0.01 iOS misses some
            await hid.send_keyboard(self._kb_service_id, held)
            await asyncio.sleep(wait)

        async def tap_key(key):
            await press(key)
            await press()

        async def select(count):
            for _ in range(count):
                await press(keys.KEY_LEFT_SHIFT)
                await press(keys.KEY_LEFT_SHIFT, keys.KEY_LEFT)
            await press()

        async with contextlib.AsyncExitStack() as stack:
            pb = previous = None

            async def put(old, new):
                """Make ``old``, the word before the cursor, ``new``."""
                nonlocal pb, previous
                if old == new:
                    return
                if old.startswith(new):
                    # Backspace alone may only remove a suggestion, so select first. But not a whole
                    # word: iOS would take the space before it along.
                    if len(old) - len(new) > (not new):
                        await select(len(old) - max(len(new), 1))
                        await tap_key(keys.KEY_BACKSPACE)
                    if not new:
                        await tap_key(keys.KEY_BACKSPACE)
                    return
                if new.isascii() and new.isdigit() and new.startswith(old) and len(new) <= 12:
                    for c in new[len(old):]:
                        await tap_key(0x59 + (int(c) - 1) % 10)  # keypad: a digit in every keyboard layout
                    return
                if pb is None:
                    pb = await stack.enter_async_context(PasteboardService(self._rsd))
                    with contextlib.suppress(Exception):
                        previous = await self._async_clipboard(pb)
                await pb.set_text(new)
                await select(len(old))
                await press(keys.KEY_LEFT_GUI)  # held first: together with V, iOS types a "v"
                await press(keys.KEY_LEFT_GUI, keys.KEY_V)
                await press(wait=0.15)

            try:
                now = word
                for c in text:
                    if c == "\b" and (now[-1:].isspace() or WORD_END.search(now[-1:])[0]):
                        now = now[:-1]
                    elif c in "\b\n":
                        await put(word, now)
                        await tap_key(keys.KEY_ENTER if c == "\n" else keys.KEY_BACKSPACE)
                        word = now = ""
                    else:
                        now = unicodedata.normalize("NFC", now + c)
                await put(word, now)
                self._word = WORD_END.search(now)[0]
                if len(self._word) > 30:  # selecting it would take seconds
                    self._word = ""
                self._word_at = time.monotonic()
            finally:
                with contextlib.suppress(Exception):
                    await press()  # stopped half-way: no key may stay down
                if previous is not None:
                    with contextlib.suppress(Exception):
                        await pb.set_text(previous)

    def press_keys(self, *held: int) -> None:
        """One key of a keyboard, by its HID usage, with the modifiers named before it."""
        with self._lock:
            self.connect()
            self._runner.call(self._async_press_keys(*held), timeout=10.0)
            self._arm_hid_timer()

    async def _async_press_keys(self, *held: int):
        hid = await self._async_ensure_hid()
        if self._kb_service_id is None:
            self._kb_service_id = await hid.create_keyboard_service()
        try:
            for n in range(1, len(held) + 1):  # one after the other: all at once, iOS misses the modifiers
                await hid.send_keyboard(self._kb_service_id, held[:n])
                await asyncio.sleep(0.03)
        finally:
            await hid.send_keyboard(self._kb_service_id, ())
        await asyncio.sleep(0.03)

    def copy_text(self) -> str:
        """Copy what is selected on the iPhone, and return that text. "": nothing (or no text) was copied."""
        from pymobiledevice3.remote.core_device import hid_service as keys
        from pymobiledevice3.remote.core_device import pasteboard_service as pasteboard

        async def go():
            async with pasteboard.PasteboardService(self._rsd) as pb:
                async def state():
                    snapshot = await pb.get(data_policy=pasteboard.POLICY_ALL_PROMISED)
                    about = (snapshot.get("pasteboard") or {}).get("metadata") or {}
                    return about.get("nonce"), about.get("changeCount")

                before = await state()
                await self._async_press_keys(keys.KEY_LEFT_GUI, keys.KEY_C)
                for _ in range(12):
                    await asyncio.sleep(0.1)
                    if await state() != before:
                        return await self._async_clipboard(pb)

        with self._lock:
            self.connect()
            return self._runner.call(go(), timeout=15.0) or ""

    @staticmethod
    async def _async_clipboard(pb):
        """Its text. Not with get_text(): after a copy in Notes that takes a minute, and nothing else goes on."""
        from pymobiledevice3.remote.core_device.pasteboard_service import POLICY_PROMISE_SECONDARY, snapshot_text

        return snapshot_text(await pb.get(data_policy=POLICY_PROMISE_SECONDARY))

    def paste_image(self, png: bytes) -> None:
        from pymobiledevice3.remote.core_device import hid_service as keys
        from pymobiledevice3.remote.core_device.pasteboard_service import PasteboardService, data_item

        async def go():
            async with PasteboardService(self._rsd) as pb:
                await pb.set([data_item("public.png", png)])
            await self._async_press_keys(keys.KEY_LEFT_GUI, keys.KEY_V)

        with self._lock:
            self.connect()
            self._runner.call(go(), timeout=30.0)

    def press_button(self, button: str) -> dict[str, Any]:
        """Press a hardware button: home, lock, volume_up, volume_down, mute, siri."""
        key = (button or "").strip().lower()
        if key not in BUTTON_MAP:
            raise ValueError(f"Unknown button {button!r}. Expected one of: {sorted(BUTTON_MAP)}")
        usage_page, usage_code, hold = BUTTON_MAP[key]
        self._word = ""
        with self._lock:
            self.connect()
            self._runner.call(self._async_press_button(usage_page, usage_code, hold), timeout=15.0)
            return {"ok": True, "button": key}

    async def _async_press_button(self, usage_page: int, usage_code: int, hold: float):
        from pymobiledevice3.remote.core_device.hid_service import (
            HID_BUTTON_STATE_DOWN,
            HID_BUTTON_STATE_UP,
            IndigoHIDService,
        )

        async with IndigoHIDService(self._rsd) as btn:
            await btn.send_button(usage_page, usage_code, HID_BUTTON_STATE_DOWN)
            await asyncio.sleep(hold)
            await btn.send_button(usage_page, usage_code, HID_BUTTON_STATE_UP)

    def list_apps(self, include_system: bool = False, raw: bool = False) -> list[dict[str, Any]]:
        """List installed applications via CoreDevice AppServiceService. ``raw``: as the iPhone gives them."""
        with self._lock:
            self.connect()
            apps = self._runner.call(self._async_list_apps(include_system, raw), timeout=30.0)
            return apps

    async def _async_list_apps(self, include_system: bool, raw: bool = False) -> list[dict[str, Any]]:
        from pymobiledevice3.remote.core_device.app_service import AppServiceService

        async with AppServiceService(self._rsd) as svc:
            raw_apps = await svc.list_apps(
                include_app_clips=True,
                include_removable_apps=True,
                include_hidden_apps=include_system,
                include_internal_apps=include_system,
                include_default_apps=True,  # without it iOS 27 leaves out every app, the user's own too
            )
        if raw:
            return raw_apps
        out = []
        for item in raw_apps:
            if not isinstance(item, dict):
                continue
            bid = item.get("bundleIdentifier") or item.get("CFBundleIdentifier") or ""
            name = item.get("name") or item.get("CFBundleDisplayName") or item.get("CFBundleName") or bid
            if not include_system and (item.get("isFirstParty") or item.get("isInternal")):
                continue
            out.append({
                "bundle_id": bid,
                "name": name,
                "version": item.get("bundleVersion") or item.get("version") or "",
            })
        out.sort(key=lambda a: (str(a["name"]).lower(), str(a["bundle_id"]).lower()))
        return out

    def launch_app(self, bundle_id: str, kill_existing: bool = False) -> dict[str, Any]:
        """Launch an app by bundle identifier."""
        bid = str(bundle_id).strip()
        if not bid:
            raise ValueError("bundle_id must not be empty")
        self._word = ""
        with self._lock:
            self.connect()
            res = self._runner.call(self._async_launch_app(bid, kill_existing), timeout=20.0)
            return {"ok": True, "bundle_id": bid, "result": str(res)}

    async def _async_launch_app(self, bundle_id: str, kill_existing: bool):
        from pymobiledevice3.remote.core_device.app_service import AppServiceService

        async with AppServiceService(self._rsd) as svc:
            return await svc.launch_application(bundle_id, kill_existing=kill_existing)

    def terminate_app(self, bundle_id: str) -> dict[str, Any]:
        """Terminate running processes matching ``bundle_id`` via AppServiceService."""
        bid = str(bundle_id).strip()
        if not bid:
            raise ValueError("bundle_id must not be empty")
        self._word = ""
        with self._lock:
            self.connect()
            killed = self._runner.call(self._async_terminate_app(bid), timeout=20.0)
            return {"ok": True, "bundle_id": bid, "terminated_pids": killed}

    async def _async_terminate_app(self, bundle_id: str) -> list[int]:
        from pymobiledevice3.remote.core_device.app_service import AppServiceService

        async with AppServiceService(self._rsd) as svc:
            apps = await svc.list_apps(include_internal_apps=True, include_default_apps=True, include_hidden_apps=True)
            procs = await svc.list_processes()
            pids = _match_app_processes(apps, procs, bundle_id)
            killed: list[int] = []
            for pid in pids:
                with contextlib.suppress(Exception):
                    await svc.send_signal_to_process(pid, 9)
                    killed.append(pid)
            return killed

    def open_url(self, url: str) -> dict[str, Any]:
        """Open a web address in Safari."""
        target_url = str(url).strip()
        if not target_url:
            raise ValueError("url must not be empty")
        self._word = ""
        with self._lock:
            self.connect()
            res = self._runner.call(
                self._async_launch_url(target_url),
                timeout=20.0,
            )
            return {"ok": True, "url": target_url, "result": str(res)}

    async def _async_launch_url(self, url: str):
        from pymobiledevice3.remote.core_device.app_service import AppServiceService

        async with AppServiceService(self._rsd) as svc:
            # launch_application() cannot pass an address on; the iPhone says yes to other ways and opens nothing
            return await svc.invoke("com.apple.coredevice.feature.launchapplication", {
                "applicationSpecifier": {"bundleIdentifier": {"_0": "com.apple.mobilesafari"}},
                "options": {
                    "arguments": [], "environmentVariables": {}, "standardIOUsesPseudoterminals": True,
                    "startStopped": False, "terminateExisting": False, "user": {"shortName": "mobile"},
                    "payloadURL": {"relative": url}, "platformSpecificOptions": plistlib.dumps({}),
                },
                "standardIOIdentifiers": {},
            })

    def list_elements(self, filter_text: str = "", limit: int = 150, timeout: float = 8.0) -> ElementList:
        """The elements on the screen, alerts included, with their frames. Nothing moves on the iPhone."""
        with self._lock:
            self.connect()
            limit, timeout = max(1, min(400, int(limit))), max(1.0, float(timeout))
            elements, truncated = self._runner.call(self._async_read_screen(timeout), timeout=timeout + 15.0)
            self._arm_hid_timer()
        if not elements:
            return ElementList()
        _, _, width, height = elements[0].frame or (0, 0, *(self.point_size or (math.inf, math.inf)))
        if self.point_size is None and (width, height) in _KNOWN_POINTS:
            self.point_size, self.scale = (int(width), int(height)), _KNOWN_POINTS[width, height]
        entries = [element_entry(e, width, height) for e in elements[1:]]
        hits = [e for e in entries if e is not None and element_contains(e, filter_text)]
        found = ElementList(hits[:limit])
        found.truncated = "limit" if len(hits) > limit else truncated
        return found

    async def _async_read_screen(self, timeout: float) -> tuple[list[axtree.Element], str | None]:
        """The app in front (its own element first), then what iOS shows over it."""
        for last in (False, True):
            try:
                if self._ax is None or self._ax.closed:
                    await self._async_close_ax()
                    self._ax = await axtree.AXTree.open(self._rsd)
                app = await self._ax.frontmost_app()
                elements, truncated = await self._ax.walk(app, timeout=timeout)
            except Exception as exc:
                await self._async_close_ax()
                if last:
                    raise NativeError(f"Could not read the screen: {exc}") from exc
                if isinstance(exc, axtree.NoAnswer):
                    log.warning("starting the iPhone's accessibility service again: %s", exc)
                    with contextlib.suppress(Exception):
                        await self._async_restart_ax_service()
                continue
            if len(elements) > 1 or last:
                break
            # The lock screen reads empty while a touch session is open, and so does everything on a
            # connection that was open when the iPhone was locked.
            await self._async_close_ax()
            await self._async_close_hid()
            await asyncio.sleep(0.4)

        others = {e.ref[0] for e in elements} - {app[0]}
        with contextlib.suppress(Exception):  # the screen itself was read; do without the rest
            if not others <= self._processes.keys() or "SpringBoard" not in self._processes.values():
                await self._async_list_processes()
        axtree.place(elements, {p for p in others if self._on_screen(p)})
        springboard = next((p for p, name in self._processes.items() if name == "SpringBoard"), app[0])
        if springboard != app[0] and truncated is None:
            try:
                over, truncated = await self._ax.walk(await self._ax.app(springboard, timeout=1.5), timeout=2.0)
                axtree.place(over)
                elements += [e for e in over[1:] if not e.traits & axtree.STATUS_BAR]
            except Exception as exc:
                log.debug("nothing read over the app: %s", exc)
                self._processes.clear()
                await self._async_close_ax()  # its answer may still come
        if truncated == "timeout":
            await self._async_close_ax()
        return elements, truncated

    def _on_screen(self, pid: int) -> bool:
        """The frames of this process's elements are screen points: a web page, the settings of a widget, or the
        editor of the lock screen (PosterBoard, and a provider for each kind of wallpaper)."""
        name = self._processes.get(pid, "")
        return (name.startswith("com.apple.WebKit.WebContent") or name.endswith("PosterProvider")
                or name in ("PosterBoard", "WidgetConfigurationExtension"))

    async def _async_restart_ax_service(self) -> None:
        """It hangs now and then and answers nobody until it is ended; iOS starts it for the next connection.
        Not while the iPhone is locked: it is slow then, and ending it would cut off who still hears from it."""
        with contextlib.suppress(Exception):
            if await self._async_is_locked():
                return
        from pymobiledevice3.remote.core_device.app_service import AppServiceService

        async with AppServiceService(self._rsd) as svc:
            for p in await svc.list_processes():
                if _extract_exec_url(p.get("executableURL")).endswith("/AccessibilityAudit.framework/Support/axauditd"):
                    await svc.send_signal_to_process(p["processIdentifier"], 9)

    async def _async_list_processes(self) -> None:
        from pymobiledevice3.remote.core_device.app_service import AppServiceService

        async with AppServiceService(self._rsd) as svc:
            procs = await svc.list_processes()
        self._processes = {p["processIdentifier"]: _extract_exec_url(p.get("executableURL")).rsplit("/", 1)[-1]
                           for p in procs}

    async def _async_covering(self, entry: dict[str, Any]) -> str | None:
        """What a tap on ``entry`` would hit instead of it; None if nothing (or iOS cannot tell)."""
        try:
            ref = await self._ax.at(*entry["point"])
            top = (await self._ax.walk(ref, limit=1))[0] if ref else []
        except Exception:
            await self._async_close_ax()
            return None
        if not top:
            return None
        if not top[0].label and self._processes.get(ref[0]) == "PosterBoard" and (top[0].frame or ())[2:] == self.point_size:
            return None  # its window, which covers the screen: iOS does not say what is in it
        a, b, f = top[0].label.lower(), entry["label"].lower(), entry["frame"]
        if (a and a in b) or (b and b in a):
            return None
        x, y, w, h = top[0].frame or (0, 0, 0, 0)
        if x >= f["x"] - 2 and y >= f["y"] - 2 and x + w <= f["x"] + f["width"] + 2 and y + h <= f["y"] + f["height"] + 2:
            return None  # a part of it, such as its icon
        return top[0].label or top[0].kind

    def _settled_elements(self) -> ElementList:
        """The elements once nothing moves any more (a list that rolls on, a page sliding in)."""
        previous = None
        for _ in range(8):
            elements = self.list_elements(limit=400)
            now = [(e.get("label"), e.get("point")) for e in elements]
            if now == previous:
                break
            previous = now
            time.sleep(0.08)
        return elements

    def _scroll_page(self, direction: str, x: float) -> None:
        _, ph = self._ensure_point_size()
        y1, y2 = (0.8, 0.3) if direction == "down" else (0.3, 0.8)
        self.swipe(x, ph * y1, x, ph * y2, duration=0.5)

    def tap_element(
        self,
        text: str = "",
        kind: str | None = None,
        element_id: str | None = None,
        match: str = "auto",
        index: int | None = None,
        scroll: str | None = None,
        max_scrolls: int = 8,
    ) -> dict[str, Any]:
        """Find a matching UI element (optionally scrolling) and tap it."""
        direction: str | None = None
        if scroll is not None:
            direction = str(scroll).strip().lower()
            if direction not in ("down", "up"):
                raise ValueError(f"scroll must be 'down' or 'up', got {scroll!r}")
        with self._lock:
            self.connect()
            pw, ph = self._ensure_point_size()
            scrolls_done = 0
            moved = 0
            max_scrolls = max(0, min(15, int(max_scrolls)))
            while True:
                elements = self._settled_elements()
                hit = element_to_tap(elements, index, text=text, kind=kind, element_id=element_id, match=match)
                if hit is not None and hit.get("point"):
                    over = self._runner.call(self._async_covering(hit), timeout=10.0)
                    if over is None:
                        self.tap(*hit["point"])
                        return {"ok": True, "element": hit, "scrolls": scrolls_done, "method": "hid_tap"}
                    if moved >= 2:
                        raise NativeError(f"{hit['label']!r} is covered by {over!r}; nothing was tapped")
                    # under a floating bar: bring it to the middle
                    way = max(-0.3, min(0.3, 0.5 - hit["point"][1] / ph))
                    self.swipe(pw * 0.5, ph * (0.5 - way / 2), pw * 0.5, ph * (0.5 + way / 2), duration=0.5)
                    moved += 1
                    continue
                if not direction or scrolls_done >= max_scrolls:
                    if hit is not None:
                        raise NativeError(f"{hit['label']!r} is there, but iOS does not say where. Take a screenshot "
                                          "and use iphone_tap with its coordinates")
                    raise NativeError(
                        f"Element not found (text={text!r}, kind={kind!r}, id={element_id!r}){_unread(elements)}"
                        + ("" if direction else "; if it may be further down the list, set scroll to 'down'")
                    )
                self._scroll_page(direction, pw * 0.5)
                scrolls_done += 1

    def wait_for(
        self,
        text: str = "",
        kind: str | None = None,
        element_id: str | None = None,
        match: str = "auto",
        state: str = "appeared",
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        """Wait until a matching element appears, and stands still, or disappears."""
        mode = (state or "appeared").strip().lower()
        if mode not in ("appeared", "disappeared"):
            raise ValueError(f"state must be 'appeared' or 'disappeared', got {state!r}")
        deadline = time.monotonic() + max(0.5, min(30.0, float(timeout)))
        before = None
        while True:
            elements = self.list_elements(limit=400)
            hit = match_element(elements, text=text, kind=kind, element_id=element_id, match=match, index=0)
            if mode == "appeared" and hit is not None:
                # what comes next may go by coordinates, and a sheet that slides in takes no swipes
                if before == (hit.get("label"), hit.get("point")) or time.monotonic() >= deadline:
                    return {"ok": True, "state": "appeared", "element": hit}
                before = hit.get("label"), hit.get("point")
            if mode == "disappeared" and hit is None and not getattr(elements, "truncated", None):
                return {"ok": True, "state": "disappeared"}
            if time.monotonic() >= deadline:
                raise NativeError(f"Timed out waiting for element to be {mode} (text={text!r}){_unread(elements)}")
            time.sleep(0.2)

    def scroll_collect(
        self,
        scroll: str = "down",
        filter_text: str = "",
        until: str | None = None,
        max_scrolls: int = 8,
        limit: int = 150,
        x: float | None = None,
    ) -> dict[str, Any]:
        """Scroll through a list and collect deduplicated elements until match, end, or limit."""
        direction = (scroll or "down").strip().lower()
        if direction not in ("down", "up"):
            raise ValueError(f"scroll must be 'down' or 'up', got {scroll!r}")
        fixed_x = _require_finite(x, "x") if x is not None else None
        with self._lock:
            self.connect()
            pw, ph = self._ensure_point_size()
            sx = fixed_x if fixed_x is not None else pw * 0.5
            max_scrolls = max(1, min(15, int(max_scrolls)))
            limit = max(1, min(150, int(limit)))

            collected: list[dict[str, Any]] = []
            previous: list[dict[str, Any]] = []
            reason = "max_scrolls"
            matched = None

            for step in range(max_scrolls + 1):
                page = self._settled_elements()
                fresh = dedupe_elements([], page, previous)
                previous = page
                collected = (collected + [e for e in fresh if element_contains(e, filter_text)])[:limit]

                if until:
                    matched = match_element(page, text=until, match="auto")
                    if matched is not None:
                        reason = "found"
                        break
                if len(collected) >= limit:
                    reason = "limit"
                    break
                if step > 0 and not fresh:
                    reason = "end"
                    break
                if step >= max_scrolls:
                    break

                self._scroll_page(direction, sx)

            return {
                "elements": collected,
                "count": len(collected),
                "reason": reason,
                "matched": matched,
            }
