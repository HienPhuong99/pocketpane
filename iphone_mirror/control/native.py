"""iOS 27+ native CoreDevice control via pymobiledevice3 (no WebDriverAgent needed).

Uses a persistent userspace tunnel (``UserspaceRsdTunnel``) and CoreDevice /
AccessibilityAudit services so AI agents can inspect the screen, read UI elements,
tap, swipe, type, press hardware buttons, and launch/terminate apps directly.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import io
import logging
import math
import re
import threading
import time
import urllib.parse
from typing import Any

from PIL import Image

from . import usb

log = logging.getLogger(__name__)

HID_MAX = 65535

# Named hardware buttons -> (usage_page, usage_code, hold_seconds)
BUTTON_MAP: dict[str, tuple[int, int, float]] = {
    "home": (0x0C, 0x40, 0.05),
    "lock": (0x0C, 0x30, 0.50),
    "power": (0x0C, 0x30, 0.50),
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

_FRAME_RE = re.compile(r"\{\s*\{?\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)\s*\}?\s*,\s*\{?\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)\s*\}?\s*\}")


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


def parse_frame_rect(frame: Any) -> tuple[float, float, float, float] | None:
    """Parse an accessibility frame (dict or NSRect string ``{{x, y}, {w, h}}``)."""
    if isinstance(frame, dict):
        try:
            x = float(frame.get("x", frame.get("X", 0)))
            y = float(frame.get("y", frame.get("Y", 0)))
            w = float(frame.get("width", frame.get("Width", 0)))
            h = float(frame.get("height", frame.get("Height", 0)))
            if w > 0 and h > 0:
                return x, y, w, h
        except (TypeError, ValueError):
            return None
    if isinstance(frame, str):
        m = _FRAME_RE.search(frame)
        if m:
            x, y, w, h = (float(g) for g in m.groups())
            if w > 0 and h > 0:
                return x, y, w, h
    return None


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


def _element_texts(el: dict[str, Any]) -> list[str]:
    vals = []
    for k in ("label", "caption", "name", "value", "spoken_description"):
        v = el.get(k)
        if v is not None:
            s = str(v).strip()
            if s:
                vals.append(s)
    return vals


def match_element(
    elements: list[dict[str, Any]],
    text: str = "",
    kind: str | None = None,
    element_id: str | None = None,
    match: str = "auto",
    index: int = 0,
) -> dict[str, Any] | None:
    """Find an element by label/caption/value, optional type ``kind``, and optional ``element_id``."""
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
                str(el.get("platform_identifier") or ""),
            }
            if id_q not in el_ids:
                continue
        filtered.append(el)

    if not text_q:
        return filtered[index] if 0 <= index < len(filtered) else None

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
    return hits[index] if 0 <= index < len(hits) else None


def element_contains(el: dict[str, Any], text: str) -> bool:
    """The filter of list_elements, for elements that were read without it."""
    fields = ("type", "label", "caption", "name", "spoken_description", "id", "value")
    return text.strip().lower() in " ".join(str(el.get(k) or "") for k in fields).lower()


def _element_key(el: dict[str, Any]) -> tuple[str, ...]:
    return tuple(
        str(v or "")
        for v in (el.get("platform_identifier"), el.get("id"), el.get("label") or el.get("caption"), el.get("value"))
    )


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
    """Persistent iOS 27+ CoreDevice control session for one USB-connected iPhone."""

    def __init__(self, udid: str | None = None, hid_idle_secs: float = 90.0):
        self.udid = udid
        self.hid_idle_secs = float(hid_idle_secs)
        self.device_info: dict[str, Any] = {}
        self.product_type = ""
        self.ios_version = ""
        self.device_name = "iPhone"
        self.point_size: tuple[int, int] | None = None
        self.scale: float = 3.0

        self._runner: _AsyncLoop | None = None
        self._tunnel = None
        self._rsd = None
        self._hid_cm = None
        self._hid = None
        self._kb_service_id: int | None = None
        self._hid_last_used = 0.0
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
        """Ensure USB device, DDI mount, and UserspaceRsdTunnel are ready."""
        with self._lock:
            if udid and self.udid and udid != self.udid:
                self.close()
                self.udid = udid
            if self._rsd is not None:
                return {
                    "udid": self.udid,
                    "name": self.device_name,
                    "model": self.product_type,
                    "ios_version": self.ios_version,
                }

            devices = usb.list_devices()
            if not devices:
                raise NativeError(usb.MSG_NO_DEVICE)

            target = None
            if udid or self.udid:
                want = udid or self.udid
                target = next(
                    (d for d in devices if (d.get("Identifier") or d.get("UniqueDeviceID")) == want),
                    None,
                )
                if target is None:
                    raise NativeError(f"iPhone with UDID {want} is not connected on USB.")
            else:
                target = devices[0]

            self.device_info = target
            self.udid = target.get("Identifier") or target.get("UniqueDeviceID")
            self.product_type = str(target.get("ProductType") or "")
            self.ios_version = str(target.get("ProductVersion") or "")
            self.device_name = str(target.get("DeviceName") or "iPhone")

            ios_tuple = usb.parse_version(self.ios_version)
            if ios_tuple[0] >= 16 and not usb.developer_mode_enabled(self.udid):
                raise NativeError(usb.MSG_DEV_MODE)

            if not self._ddi_checked:
                code, out, err = usb.pmd3("mounter", "auto-mount", "--udid", self.udid, timeout=180)
                if code:
                    raise NativeError(usb.failure_text(err or out, "Could not mount Developer Disk Image"))
                self._ddi_checked = True

            runner = self._ensure_runner()
            try:
                runner.call(self._async_open_tunnel(), timeout=45.0)
            except Exception as exc:
                self._rsd = None
                self._tunnel = None
                raise NativeError(usb.failure_text(str(exc), f"Failed to open CoreDevice tunnel: {exc}")) from None

            return {
                "udid": self.udid,
                "name": self.device_name,
                "model": self.product_type,
                "ios_version": self.ios_version,
            }

    async def _async_open_tunnel(self):
        from pymobiledevice3.remote.userspace_tunnel import UserspaceRsdTunnel

        tunnel = UserspaceRsdTunnel(serial=self.udid, autopair=True, remotepairing_fallback=True)
        rsd = await tunnel.aopen()
        self._tunnel = tunnel
        self._rsd = rsd
        return rsd

    async def _async_ensure_hid(self):
        from pymobiledevice3.remote.core_device.hid_service import touch_session

        if self._hid is None:
            cm = touch_session(self._rsd)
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
        """Close the active HID/media stream (required before lockscreen AX reads and on exit)."""
        with self._lock:
            self._cancel_hid_timer()
            if self._hid_cm is not None and self._runner is not None:
                with contextlib.suppress(Exception):
                    self._runner.call(self._async_close_hid(), timeout=10.0)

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
        await self._async_close_hid()
        tunnel, self._tunnel = self._tunnel, None
        self._rsd = None
        if tunnel is not None:
            with contextlib.suppress(BaseException):
                await tunnel.aclose()

    def _ensure_point_size(self) -> tuple[int, int]:
        if self.point_size is None:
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
                locked = None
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

    async def _async_is_locked(self) -> bool | None:
        from pymobiledevice3.lockdown import create_using_usbmux

        with contextlib.suppress(Exception):
            with create_using_usbmux(serial=self.udid) as lockdown:
                return bool(lockdown.all_values.get("PasswordProtected"))
        return None

    def screenshot(self, region: tuple[float, float, float, float] | None = None) -> tuple[bytes, dict[str, Any]]:
        """Capture PNG screenshot scaled to points (or zoomed to ``region``)."""
        with self._lock:
            self.connect()
            raw = self._runner.call(self._async_capture_png(), timeout=20.0)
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
            pw, ph = self._ensure_point_size()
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
            pw, ph = self._ensure_point_size()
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
        steps: int = 20,
    ) -> dict[str, Any]:
        """Swipe from ``(x1, y1)`` to ``(x2, y2)`` in points."""
        dur = max(0.05, min(5.0, float(duration)))
        nsteps = max(2, min(120, int(steps)))
        with self._lock:
            self.connect()
            pw, ph = self._ensure_point_size()
            nx1, ny1 = pt_to_hid(x1, y1, pw, ph)
            nx2, ny2 = pt_to_hid(x2, y2, pw, ph)
            self._runner.call(self._async_swipe(nx1, ny1, nx2, ny2, nsteps, dur), timeout=dur + 15.0)
            self._arm_hid_timer()
            return {"ok": True, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "duration": dur}

    async def _async_swipe(self, nx1: int, ny1: int, nx2: int, ny2: int, steps: int, duration: float):
        hid = await self._async_ensure_hid()
        await hid.multi_drag([(nx1, ny1, nx2, ny2)], steps=steps, duration=duration)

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
        from pymobiledevice3.remote.core_device.hid_service import (
            KEY_BACKSPACE,
            KEY_ENTER,
            KEY_LEFT_GUI,
            KEY_V,
        )
        from pymobiledevice3.remote.core_device.pasteboard_service import PasteboardService

        if not text:
            return

        hid = await self._async_ensure_hid()
        if self._kb_service_id is None:
            self._kb_service_id = await hid.create_keyboard_service()
        kb_id = self._kb_service_id

        # Split around special control chars (\n, \b) while pasting normal chunks cleanly
        parts = re.split(r"([\n\b])", text)
        previous_pb: str | None = None
        has_paste_chunk = any(p and p not in ("\n", "\b") for p in parts)

        if has_paste_chunk:
            async with PasteboardService(self._rsd) as pb:
                with contextlib.suppress(Exception):
                    previous_pb = await pb.get_text()
                try:
                    for part in parts:
                        if not part:
                            continue
                        if part == "\n":
                            await hid.send_keyboard(kb_id, (KEY_ENTER,))
                            await asyncio.sleep(0.03)
                            await hid.send_keyboard(kb_id, ())
                        elif part == "\b":
                            await hid.send_keyboard(kb_id, (KEY_BACKSPACE,))
                            await asyncio.sleep(0.03)
                            await hid.send_keyboard(kb_id, ())
                        else:
                            await pb.set_text(part)
                            await asyncio.sleep(0.05)
                            await hid.send_keyboard(kb_id, (KEY_LEFT_GUI, KEY_V))
                            await asyncio.sleep(0.05)
                            await hid.send_keyboard(kb_id, ())
                            await asyncio.sleep(0.10)
                finally:
                    with contextlib.suppress(Exception):
                        await hid.send_keyboard(kb_id, ())  # stopped half-way: no key may stay down
                    if previous_pb is not None:
                        with contextlib.suppress(Exception):
                            await pb.set_text(previous_pb)
        else:
            try:
                for part in parts:
                    if part:
                        await hid.send_keyboard(kb_id, (KEY_ENTER if part == "\n" else KEY_BACKSPACE,))
                        await asyncio.sleep(0.03)
                        await hid.send_keyboard(kb_id, ())
            finally:
                with contextlib.suppress(Exception):
                    await hid.send_keyboard(kb_id, ())

    def press_button(self, button: str) -> dict[str, Any]:
        """Press a hardware button: home, lock, volume_up, volume_down, mute, siri."""
        key = (button or "").strip().lower()
        if key not in BUTTON_MAP:
            raise ValueError(f"Unknown button {button!r}. Expected one of: {sorted(BUTTON_MAP)}")
        usage_page, usage_code, hold = BUTTON_MAP[key]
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

    def list_apps(self, include_system: bool = False) -> list[dict[str, Any]]:
        """List installed applications via CoreDevice AppServiceService."""
        with self._lock:
            self.connect()
            apps = self._runner.call(self._async_list_apps(include_system), timeout=30.0)
            return apps

    async def _async_list_apps(self, include_system: bool) -> list[dict[str, Any]]:
        from pymobiledevice3.remote.core_device.app_service import AppServiceService

        async with AppServiceService(self._rsd) as svc:
            raw_apps = await svc.list_apps(
                include_app_clips=True,
                include_removable_apps=True,
                include_hidden_apps=include_system,
                include_internal_apps=include_system,
                include_default_apps=include_system,
            )
        out = []
        for item in raw_apps:
            if not isinstance(item, dict):
                continue
            bid = item.get("bundleIdentifier") or item.get("CFBundleIdentifier") or ""
            name = item.get("name") or item.get("CFBundleDisplayName") or item.get("CFBundleName") or bid
            is_default = bool(item.get("isDefaultApp") or item.get("isInternal"))
            if not include_system and is_default:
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
        """Open a URL via Safari or deep-link (best-effort on native CoreDevice)."""
        target_url = str(url).strip()
        if not target_url:
            raise ValueError("url must not be empty")
        with self._lock:
            self.connect()
            # Launch Safari with URL argument; deep-links fall back gracefully if needed
            res = self._runner.call(
                self._async_launch_url(target_url),
                timeout=20.0,
            )
            return {"ok": True, "url": target_url, "result": str(res)}

    async def _async_launch_url(self, url: str):
        from pymobiledevice3.remote.core_device.app_service import AppServiceService

        async with AppServiceService(self._rsd) as svc:
            return await svc.launch_application(
                "com.apple.mobilesafari",
                arguments=["-u", url],
                kill_existing=False,
            )

    def list_elements(
        self,
        filter_text: str = "",
        limit: int = 150,
        timeout: float = 8.0,
    ) -> list[dict[str, Any]]:
        """Read on-screen accessibility elements via AccessibilityAudit (closes HID first)."""
        with self._lock:
            self.connect()
            # Close HID/media stream before reading AX so lockscreen & overlays are visible
            self.close_hid()
            return self._runner.call(
                self._async_list_elements(filter_text, max(1, min(400, int(limit))), float(timeout)),
                timeout=float(timeout) + 8.0,
            )

    async def _async_list_elements(self, filter_text: str, limit: int, timeout: float) -> list[dict[str, Any]]:
        from pymobiledevice3.services.accessibilityaudit import AccessibilityAudit

        items: list[dict[str, Any]] = []
        fq = (filter_text or "").strip().lower()
        deadline = time.monotonic() + timeout

        async with AccessibilityAudit(self._rsd) as ax:
            async for focus in ax.iter_elements():
                if time.monotonic() > deadline or len(items) >= limit:
                    break
                entry: dict[str, Any] = {
                    "label": focus.caption or "",
                    "caption": focus.caption or "",
                    "spoken_description": focus.spoken_description or "",
                    "platform_identifier": focus.platform_identifier,
                    "id": focus.estimated_uid,
                }
                elem = focus.element
                if elem is not None:
                    with contextlib.suppress(Exception):
                        attrs = await ax.element_attributes(
                            elem.identifier,
                            ["Label", "Identifier", "Value", "Frame", "Traits"],
                        )
                        if attrs.get("Label"):
                            entry["label"] = str(attrs["Label"])
                        if attrs.get("Identifier"):
                            entry["id"] = str(attrs["Identifier"])
                        if attrs.get("Value") is not None:
                            entry["value"] = str(attrs["Value"])
                        if attrs.get("Traits"):
                            entry["type"] = str(attrs["Traits"])
                        rect = parse_frame_rect(attrs.get("Frame"))
                        if rect is not None:
                            rx, ry, rw, rh = rect
                            entry["frame"] = {"x": rx, "y": ry, "width": rw, "height": rh}
                            entry["point"] = [round(rx + rw / 2.0, 1), round(ry + rh / 2.0, 1)]
                if fq:
                    hay = " ".join(str(entry.get(k) or "") for k in ("label", "caption", "spoken_description", "id", "value", "type")).lower()
                    if fq not in hay:
                        continue
                items.append(entry)
        return items

    def tap_element(
        self,
        text: str = "",
        kind: str | None = None,
        element_id: str | None = None,
        match: str = "auto",
        index: int = 0,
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
            max_scrolls = max(0, min(15, int(max_scrolls)))
            while True:
                elements = self.list_elements(limit=200, timeout=8.0)
                hit = match_element(elements, text=text, kind=kind, element_id=element_id, match=match, index=index)
                if hit is not None:
                    pt = hit.get("point")
                    if isinstance(pt, (list, tuple)) and len(pt) == 2:
                        self.tap(float(pt[0]), float(pt[1]))
                        return {"ok": True, "element": hit, "scrolls": scrolls_done, "method": "hid_tap"}
                    # Fall back to AccessibilityAudit perform_press if no frame coordinate was returned
                    ident = hit.get("platform_identifier")
                    if ident:
                        if isinstance(ident, (bytes, bytearray)):
                            ident_bytes = bytes(ident)
                        elif isinstance(ident, str):
                            try:
                                ident_bytes = bytes.fromhex(ident)
                            except ValueError:
                                raise NativeError(
                                    f"Element matched {hit.get('label')!r} but platform_identifier is not valid hex"
                                ) from None
                        else:
                            raise NativeError(
                                f"Element matched {hit.get('label')!r} but has unsupported platform_identifier"
                            )
                        self._runner.call(self._async_press_ax(ident_bytes), timeout=10.0)
                        return {"ok": True, "element": hit, "scrolls": scrolls_done, "method": "ax_press"}
                    if not direction or scrolls_done >= max_scrolls:
                        raise NativeError(
                            f"Element matched {hit.get('label')!r} but has no coordinates or identifier"
                        )

                if not direction or scrolls_done >= max_scrolls:
                    raise NativeError(f"Element not found (text={text!r}, kind={kind!r}, id={element_id!r})")

                if direction == "down":
                    self.swipe(pw * 0.5, ph * 0.72, pw * 0.5, ph * 0.35, duration=0.35)
                else:
                    self.swipe(pw * 0.5, ph * 0.35, pw * 0.5, ph * 0.72, duration=0.35)
                scrolls_done += 1
                time.sleep(0.35)

    async def _async_press_ax(self, identifier: bytes):
        from pymobiledevice3.services.accessibilityaudit import AccessibilityAudit

        async with AccessibilityAudit(self._rsd) as ax:
            await ax.perform_press(identifier)

    def wait_for(
        self,
        text: str = "",
        kind: str | None = None,
        element_id: str | None = None,
        match: str = "auto",
        state: str = "appeared",
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        """Wait until a matching element appears or disappears."""
        mode = (state or "appeared").strip().lower()
        if mode not in ("appeared", "disappeared"):
            raise ValueError(f"state must be 'appeared' or 'disappeared', got {state!r}")
        deadline = time.monotonic() + max(0.5, min(30.0, float(timeout)))
        while True:
            elements = self.list_elements(limit=200, timeout=5.0)
            hit = match_element(elements, text=text, kind=kind, element_id=element_id, match=match, index=0)
            if mode == "appeared" and hit is not None:
                return {"ok": True, "state": "appeared", "element": hit}
            if mode == "disappeared" and hit is None:
                return {"ok": True, "state": "disappeared"}
            if time.monotonic() >= deadline:
                raise NativeError(f"Timed out waiting for element to be {mode} (text={text!r})")
            time.sleep(0.4)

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
                page = self.list_elements(limit=400, timeout=6.0)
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

                if direction == "down":
                    self.swipe(sx, ph * 0.72, sx, ph * 0.35, duration=0.35)
                else:
                    self.swipe(sx, ph * 0.35, sx, ph * 0.72, duration=0.35)
                time.sleep(0.35)

            return {
                "elements": collected,
                "count": len(collected),
                "reason": reason,
                "matched": matched,
            }
