"""Unified iPhone control backend routing iOS 27+ to native CoreDevice and iOS 17-26 to WDA."""
from __future__ import annotations

import base64
import contextlib
import logging
import os
import threading
import time
import xml.etree.ElementTree as ET
from typing import Any

from . import setup, usb
from .native import (
    ElementList,
    NativeSession,
    _require_finite,
    _unread,
    dedupe_elements,
    element_contains,
    element_to_tap,
    match_element,
    process_screenshot_png,
    require_on_screen,
)
from .wda import WDA, WDAError

log = logging.getLogger(__name__)

MAX_BATCH_STEPS = 30
ALL = 10_000  # elements: more than a screen has, to look for one
_BATCH_ACTIONS = {  # action -> parameters it cannot do without
    "sleep": (),
    "tap": ("x", "y"),
    "tap_element": (),
    "swipe": ("x1", "y1", "x2", "y2"),
    "long_press": ("x", "y"),
    "type_text": ("text",),
    "press_button": ("button",),
    "launch_app": ("bundle_id",),
    "terminate_app": ("bundle_id",),
    "open_url": ("url",),
    "wait_for": (),
}
_BATCH_NUMBERS = ("x", "y", "x1", "y1", "x2", "y2", "count", "index", "max_scrolls", "seconds", "duration", "timeout")
_BATCH_CHOICES = {
    "scroll": ("down", "up"),
    "match": ("auto", "exact", "contains"),
    "state": ("appeared", "disappeared"),
}


def parse_wda_source_xml(xml_text: str, filter_text: str = "", limit: int = 150) -> ElementList:
    """Parse WDA ``/source`` XML into normalized element dictionaries."""
    elements = ElementList()
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:  # also when it is empty
        elements.truncated = "unreadable"  # not the same as a screen without elements
        return elements

    fq = (filter_text or "").strip().lower()
    for node in root.iter():
        if node.tag in ("XCUIElementTypeApplication", "XCUIElementTypeWindow"):
            continue
        attrib = node.attrib
        visible = attrib.get("visible", "true").lower() != "false"
        if not visible:
            continue
        label = attrib.get("label") or ""
        name = attrib.get("name") or ""
        value = attrib.get("value") or ""
        if not (label or name or value):
            continue
        kind = node.tag.replace("XCUIElementType", "") or node.tag
        try:
            x = float(attrib.get("x", 0))
            y = float(attrib.get("y", 0))
            w = float(attrib.get("width", 0))
            h = float(attrib.get("height", 0))
        except (TypeError, ValueError):
            x = y = w = h = 0.0
        entry: dict[str, Any] = {
            "type": kind,
            "label": label or name,
            "name": name,
            "id": name or label,
            "value": value,
        }
        if w > 0 and h > 0:
            entry["frame"] = {"x": x, "y": y, "width": w, "height": h}
            entry["point"] = [round(x + w / 2.0, 1), round(y + h / 2.0, 1)]
        if fq:
            hay = " ".join(str(entry.get(k) or "") for k in ("type", "label", "name", "id", "value")).lower()
            if fq not in hay:
                continue
        if len(elements) >= limit:
            elements.truncated = "limit"
            break
        elements.append(entry)
    return elements


class WdaBackendSession:
    """Adapter exposing the same control surface over WebDriverAgent (iOS 17-26)."""

    def __init__(self, udid: str | None = None):
        self.udid = udid
        self._usb: usb.UsbSession | None = None
        self._wda: WDA | None = None
        self._product_type = ""
        self._ios_version = ""
        self._name = "iPhone"
        self._lock = threading.RLock()

    def connect(self, udid: str | None = None) -> dict[str, Any]:
        with self._lock:
            want = udid or self.udid
            if udid and self.udid and udid != self.udid:
                self.close()
                self.udid = udid
            if self._wda is not None and self._gone():
                log.info("WebDriverAgent does not answer any more: connecting again")
                self.close()
            if self._wda is not None:
                return {
                    "udid": self.udid,
                    "name": self._name,
                    "model": self._product_type,
                    "ios_version": self._ios_version,
                }
            devices: list[dict[str, Any]] = []
            try:
                devices = usb.list_devices()
            except usb.UsbError:
                if want:
                    raise
                devices = []
            matched_dev = None
            if want and devices:
                matched_dev = next(
                    (d for d in devices if (d.get("Identifier") or d.get("UniqueDeviceID")) == want),
                    None,
                )
                if matched_dev is None:
                    raise usb.UsbError(f"iPhone with UDID {want} is not connected on USB.")
            first_udid = (
                (devices[0].get("Identifier") or devices[0].get("UniqueDeviceID")) if devices else None
            )
            can_reuse_local = (want is None) or (len(devices) <= 1) or (want == first_udid)

            # Reuse an existing local forward if WDA is already listening for the target device
            local_url = f"http://127.0.0.1:{usb.WDA_PORT}"
            if can_reuse_local and usb.wda_ready(local_url, timeout=1.0):
                wda = WDA(local_url)
                try:
                    wda.new_session()
                except BaseException:
                    with contextlib.suppress(Exception):
                        wda.close()
                    raise
                self._wda = wda
                d = matched_dev or (devices[0] if devices else None)
                if d is not None:
                    self.udid = d.get("Identifier") or d.get("UniqueDeviceID")
                    self._name = d.get("DeviceName") or "iPhone"
                    self._product_type = d.get("ProductType") or ""
                    self._ios_version = d.get("ProductVersion") or ""
                return {
                    "udid": self.udid,
                    "name": self._name,
                    "model": self._product_type,
                    "ios_version": self._ios_version,
                }

            sess = usb.UsbSession(udid=want)
            wda = None
            try:
                url = sess.bring_up(udid=want)
                wda = WDA(url)
                wda.new_session()
            except BaseException:
                if wda is not None:
                    with contextlib.suppress(Exception):
                        wda.close()
                with contextlib.suppress(Exception):
                    sess.close()
                raise
            self._usb = sess
            self._wda = wda
            self.udid = sess.udid
            self._name = str(sess.device.get("DeviceName") or "iPhone")
            self._product_type = str(sess.device.get("ProductType") or "")
            self._ios_version = str(sess.device.get("ProductVersion") or "")
            return {
                "udid": self.udid,
                "name": self._name,
                "model": self._product_type,
                "ios_version": self._ios_version,
            }

    def _gone(self) -> bool:
        """Whether WebDriverAgent, or the way to it, has ended. Costs nothing while all is well."""
        if self._usb is not None:
            try:
                self._usb.check()
            except usb.UsbError:
                return True
        return self._wda.lost and not usb.wda_ready(self._wda.base)

    def close(self):
        with self._lock:
            wda, self._wda = self._wda, None
            sess, self._usb = self._usb, None
            if wda is not None:
                with contextlib.suppress(Exception):
                    wda.close()
            if sess is not None:
                with contextlib.suppress(Exception):
                    sess.close()

    def status(self) -> dict[str, Any]:
        with self._lock:
            info = self.connect()
            pw, ph = self._wda.window_size(refresh=True)
            st = self._wda.status()
            return {
                "ready": True,
                "backend": "wda",
                **info,
                "point_width": round(pw),
                "point_height": round(ph),
                "locked": st.get("locked"),
            }

    def screenshot(self, region: tuple[float, float, float, float] | None = None) -> tuple[bytes, dict[str, Any]]:
        with self._lock:
            self.connect()
            payload = self._wda._request("GET", "/screenshot")
            b64 = payload.get("value")
            if not isinstance(b64, str):
                raise WDAError("WDA /screenshot did not return base64 PNG")
            raw = base64.b64decode(b64)
            return process_screenshot_png(raw, self._product_type, region=region)

    def tap(self, x: float, y: float, count: int = 1) -> dict[str, Any]:
        count = max(1, min(10, int(count)))
        with self._lock:
            self.connect()
            require_on_screen(x, y, self._wda.window_size)
            if count == 2:
                self._wda.double_tap(x, y)
            else:
                for idx in range(count):
                    self._wda.tap(x, y)
                    if idx + 1 < count:
                        time.sleep(0.08)
            return {"ok": True, "x": x, "y": y, "count": count}

    def long_press(self, x: float, y: float, seconds: float = 1.0) -> dict[str, Any]:
        hold = max(0.2, min(10.0, _require_finite(seconds, "seconds")))
        hold_ms = round(hold * 1000)
        with self._lock:
            self.connect()
            require_on_screen(x, y, self._wda.window_size)
            self._wda.long_press(x, y, hold_ms=hold_ms)
            return {"ok": True, "x": x, "y": y, "seconds": hold}

    def swipe(self, x1: float, y1: float, x2: float, y2: float, duration: float = 0.35, steps: int = 20) -> dict[str, Any]:
        dur = max(0.05, min(5.0, _require_finite(duration, "duration")))
        with self._lock:
            self.connect()
            require_on_screen(x1, y1, self._wda.window_size)  # the end may lie outside
            self._wda.swipe(x1, y1, x2, y2, duration_ms=max(20, round(dur * 1000)))
            return {"ok": True, "x1": x1, "y1": y1, "x2": x2, "y2": y2, "duration": dur}

    def type_text(self, text: str) -> dict[str, Any]:
        normalized = str(text).replace("\r\n", "\n").replace("\r", "\n")
        with self._lock:
            self.connect()
            self._wda.type_text(normalized)
            return {"ok": True, "length": len(normalized)}

    def press_button(self, button: str) -> dict[str, Any]:
        b = str(button or "").strip().lower()
        if not b:
            raise ValueError("button must not be empty")
        with self._lock:
            self.connect()
            if b == "home":
                self._wda.home()
            elif b in ("lock", "power"):
                self._wda.lock()
            elif b in ("volume_up", "volume-up"):
                self._wda.press_button("volumeUp")
            elif b in ("volume_down", "volume-down"):
                self._wda.press_button("volumeDown")
            else:
                self._wda.press_button(str(button).strip())
            return {"ok": True, "button": b}

    def list_apps(self, include_system: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            self.connect()
            if not self.udid:
                raise usb.UsbError(usb.MSG_NO_DEVICE)
            app_type = "Any" if include_system else "User"
            code, out, err = usb.pmd3("apps", "list", "--type", app_type, "--udid", self.udid, timeout=60)
            if code:
                raise usb.UsbError(usb.failure_text(err or out, "Could not list apps"))
            raw = usb._json(out) or {}
            if isinstance(raw, dict):
                items = list(raw.items())
            elif isinstance(raw, list):
                items = [(a.get("CFBundleIdentifier", ""), a) for a in raw if isinstance(a, dict)]
            else:
                items = []
            apps = []
            for bid, info in items:
                info = info if isinstance(info, dict) else {}
                apps.append({
                    "bundle_id": bid,
                    "name": info.get("CFBundleDisplayName") or info.get("CFBundleName") or bid,
                    "version": info.get("CFBundleShortVersionString") or info.get("CFBundleVersion") or "",
                })
            apps.sort(key=lambda a: (str(a["name"]).lower(), str(a["bundle_id"]).lower()))
            return apps

    def launch_app(self, bundle_id: str, kill_existing: bool = False) -> dict[str, Any]:
        bid = str(bundle_id).strip()
        if not bid:
            raise ValueError("bundle_id must not be empty")
        with self._lock:
            self.connect()
            if kill_existing:
                with contextlib.suppress(WDAError):
                    self._wda._session("POST", "/wda/apps/terminate", {"bundleId": bid})
            self._wda._session("POST", "/wda/apps/launch", {"bundleId": bid})
            return {"ok": True, "bundle_id": bid}

    def terminate_app(self, bundle_id: str) -> dict[str, Any]:
        bid = str(bundle_id).strip()
        if not bid:
            raise ValueError("bundle_id must not be empty")
        with self._lock:
            self.connect()
            res = self._wda._session("POST", "/wda/apps/terminate", {"bundleId": bid})
            return {"ok": True, "bundle_id": bid, "terminated": bool(res.get("value", True))}

    def open_url(self, url: str) -> dict[str, Any]:
        target_url = str(url).strip()
        if not target_url:
            raise ValueError("url must not be empty")
        with self._lock:
            self.connect()
            self._wda._session("POST", "/url", {"url": target_url})
            return {"ok": True, "url": target_url}

    def list_elements(self, filter_text: str = "", limit: int = 150, timeout: float = 8.0) -> ElementList:
        with self._lock:
            self.connect()
            xml_text = self._wda._request("GET", "/source", timeout=max(5.0, float(timeout))).get("value") or ""
            return parse_wda_source_xml(str(xml_text), filter_text=filter_text, limit=limit)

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
        direction: str | None = None
        if scroll is not None:
            direction = str(scroll).strip().lower()
            if direction not in ("down", "up"):
                raise ValueError(f"scroll must be 'down' or 'up', got {scroll!r}")
        with self._lock:
            self.connect()
            pw, ph = self._wda.window_size()
            scrolls_done = 0
            max_scrolls = max(0, min(15, int(max_scrolls)))
            while True:
                elements = self.list_elements(limit=ALL)
                hit = element_to_tap(elements, index, text=text, kind=kind, element_id=element_id, match=match)
                if hit is not None:
                    pt = hit.get("point")
                    if isinstance(pt, (list, tuple)) and len(pt) == 2:
                        self.tap(float(pt[0]), float(pt[1]))
                        return {"ok": True, "element": hit, "scrolls": scrolls_done}
                if not direction or scrolls_done >= max_scrolls:
                    if hit is not None:
                        raise WDAError(f"Element matched {hit.get('label')!r} but has no coordinates")
                    raise WDAError(f"Element not found (text={text!r}, kind={kind!r}, id={element_id!r}){_unread(elements)}")
                if direction == "down":
                    self.swipe(pw * 0.5, ph * 0.72, pw * 0.5, ph * 0.35, duration=0.35)
                else:
                    self.swipe(pw * 0.5, ph * 0.35, pw * 0.5, ph * 0.72, duration=0.35)
                scrolls_done += 1
                time.sleep(0.35)

    def wait_for(
        self,
        text: str = "",
        kind: str | None = None,
        element_id: str | None = None,
        match: str = "auto",
        state: str = "appeared",
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        mode = (state or "appeared").strip().lower()
        if mode not in ("appeared", "disappeared"):
            raise ValueError(f"state must be 'appeared' or 'disappeared', got {state!r}")
        deadline = time.monotonic() + max(0.5, min(30.0, float(timeout)))
        while True:
            elements = self.list_elements(limit=ALL)
            hit = match_element(elements, text=text, kind=kind, element_id=element_id, match=match, index=0)
            if mode == "appeared" and hit is not None:
                return {"ok": True, "state": "appeared", "element": hit}
            if mode == "disappeared" and hit is None and not elements.truncated:
                return {"ok": True, "state": "disappeared"}
            if time.monotonic() >= deadline:
                raise WDAError(f"Timed out waiting for element to be {mode} (text={text!r}){_unread(elements)}")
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
        direction = (scroll or "down").strip().lower()
        if direction not in ("down", "up"):
            raise ValueError(f"scroll must be 'down' or 'up', got {scroll!r}")
        fixed_x = _require_finite(x, "x") if x is not None else None
        max_scrolls = max(1, min(15, int(max_scrolls)))
        limit = max(1, min(150, int(limit)))
        with self._lock:
            self.connect()
            pw, ph = self._wda.window_size()
            sx = fixed_x if fixed_x is not None else pw * 0.5
            collected: list[dict[str, Any]] = []
            previous: list[dict[str, Any]] = []
            reason = "max_scrolls"
            matched = None
            for step in range(max_scrolls + 1):
                page = self.list_elements(limit=400)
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
            return {"elements": collected, "count": len(collected), "reason": reason, "matched": matched}


class DeviceManager:
    """Manages active iPhone selection, backend routing (native vs WDA), and batch flows."""

    def __init__(self, backend_override: str | None = None):
        self.backend_override = backend_override
        self.selected_udid: str | None = None
        self._session: NativeSession | WdaBackendSession | None = None
        self._session_kind: str | None = None
        self._lock = threading.RLock()

    def _active_udid(self) -> str | None:
        return self.selected_udid or (self._session.udid if self._session is not None else None)

    def _wireless_udid(self) -> str | None:
        """The iPhone to look for over Wi-Fi when none is on USB."""
        paired = usb.wifi_udids()
        if self.selected_udid:
            return self.selected_udid if self.selected_udid in paired else None
        return next(iter(paired)) if len(paired) == 1 else None

    def _wanted_backend(self, ios_version: str | None) -> str:
        mode = (self.backend_override or os.environ.get("POCKETPANE_IOS_BACKEND") or "auto").strip().lower()
        if mode in ("native", "wda"):
            return mode
        if usb.parse_version(ios_version) >= setup.NATIVE_IOS_MIN:
            return "native"
        return "wda"

    def list_devices(self) -> dict[str, Any]:
        """List the iPhones on USB, and those that were connected before and may answer over Wi-Fi."""
        listing = self._list_usb_devices()
        known = {d["udid"] for d in listing["devices"]}
        listing["devices"] += [
            {"udid": u, "connection": "wifi", "recommended_backend": "native",
             "note": "Not on USB. Control works if it is awake and on the same Wi-Fi network."}
            for u in sorted(usb.wifi_udids() - known)
        ]
        return listing

    def _list_usb_devices(self) -> dict[str, Any]:
        active_udid = self._active_udid()
        reachable = usb.usbmuxd_reachable()
        if not reachable:
            return {
                "usbmuxd_reachable": False,
                "devices": [],
                "selected_udid": active_udid,
                "message": usb.MSG_NO_USBMUXD,
            }
        try:
            raw_devices = usb.list_devices()
        except usb.UsbError as exc:
            return {
                "usbmuxd_reachable": True,
                "devices": [],
                "selected_udid": active_udid,
                "error": str(exc),
            }

        enriched = []
        for dev in raw_devices:
            udid = dev.get("Identifier") or dev.get("UniqueDeviceID") or ""
            ios_ver = str(dev.get("ProductVersion") or "")
            enriched.append({
                "udid": udid,
                "name": dev.get("DeviceName") or "iPhone",
                "model": dev.get("ProductType") or "",
                "ios_version": ios_ver,
                "connection": "usb",
                "recommended_backend": self._wanted_backend(ios_ver),
            })
        return {
            "usbmuxd_reachable": True,
            "devices": enriched,
            "selected_udid": active_udid or (enriched[0]["udid"] if enriched else None),
        }

    def select_device(self, udid: str) -> dict[str, Any]:
        """Select a target iPhone UDID and reset any cached session on another device."""
        udid = (udid or "").strip()
        if not udid:
            raise ValueError("udid must not be empty")
        with self._lock:
            listing = self.list_devices()
            match = next((d for d in listing["devices"] if d["udid"] == udid), None)
            if match is None:
                raise usb.UsbError(f"iPhone with UDID {udid} is neither on USB nor known from before.")
            if self.selected_udid != udid:
                self.close()
                self.selected_udid = udid
            return {"ok": True, "selected": match}

    def doctor(self) -> dict[str, Any]:
        """Run USB diagnostics and explain native iOS 27+ vs WDA readiness."""
        rep = setup.check(udid=self._active_udid(), needs_wda=lambda version: self._wanted_backend(version) == "wda")
        if not rep.device and self._wireless_udid():
            try:
                return {**self.get_session().status(), "steps": [], "note": "Connected over Wi-Fi; no cable needed."}
            except usb.UsbError as exc:
                wifi_problem = str(exc)
        else:
            wifi_problem = None
        ios_ver = str((rep.device or {}).get("ProductVersion") or "")
        ios_tuple = usb.parse_version(ios_ver)
        native_eligible = ios_tuple >= setup.NATIVE_IOS_MIN
        backend_kind = self._wanted_backend(ios_ver) if rep.device else "auto"
        steps = [{
            "key": st.key,
            "title": st.title,
            "state": st.state,
            "detail": st.detail,
            "how": st.how if st.state in (setup.FAIL, setup.WARN) else "",
        } for st in rep.steps]
        return {
            "ready": bool(rep.device) and rep.ready,
            "usbmuxd_reachable": usb.usbmuxd_reachable(),
            "device": rep.device,
            "udid": rep.udid,
            "ios_version": ios_ver or None,
            "recommended_backend": backend_kind if rep.device else "auto (native for iOS 27+, WDA for iOS 17-26)",
            "wda_required": False if native_eligible else True,
            "note": (
                "iOS 27+ detected: native CoreDevice control works WITHOUT WebDriverAgent, Sideloadly, or Apple ID."
                if native_eligible
                else "iOS 27+ uses native CoreDevice control (no WDA needed); iOS 17-26 uses WebDriverAgent."
            ),
            "steps": steps,
            **({"wifi": wifi_problem} if wifi_problem else {}),
        }

    def get_session(self) -> NativeSession | WdaBackendSession:
        """Return (and lazily open) the active control session for the selected device."""
        with self._lock:
            active = self._session.udid if self._session is not None else None
            if active and self.selected_udid in (None, active) and (
                active in usb.connected_udids() or (self._session_kind == "native" and active in usb.wifi_udids())
            ):
                self._session.connect()  # again, if the connection was lost
                return self._session
            problem = usb.MSG_NO_DEVICE
            try:
                devices = usb.list_devices()
            except usb.UsbError as exc:
                devices, problem = [], str(exc)
            if not devices:
                self.close()
                wireless = self._wireless_udid()
                if wireless is None:
                    raise usb.UsbError(problem)
                sess = NativeSession(udid=wireless)
                sess.connect()
                self._session, self._session_kind = sess, "native"
                return sess

            target = None
            if self.selected_udid:
                target = next(
                    (d for d in devices if (d.get("Identifier") or d.get("UniqueDeviceID")) == self.selected_udid),
                    None,
                )
                if target is None:
                    raise usb.UsbError(f"Selected iPhone {self.selected_udid} is not connected on USB.")
                target_udid = self.selected_udid
            elif self._session is not None:
                active_udid = self._session.udid
                target = next(
                    (d for d in devices if (d.get("Identifier") or d.get("UniqueDeviceID")) == active_udid),
                    None,
                )
                if target is None:
                    self.close()
                    raise usb.UsbError(
                        f"Active iPhone {active_udid} was disconnected from USB. "
                        "Retry to use another connected device."
                    )
                target_udid = active_udid
            else:
                target = devices[0]
                target_udid = target.get("Identifier") or target.get("UniqueDeviceID")

            want_kind = self._wanted_backend(target.get("ProductVersion"))
            if self._session is not None and self._session_kind == want_kind and self._session.udid == target_udid:
                return self._session

            self.close()
            sess: NativeSession | WdaBackendSession
            if want_kind == "native":
                sess = NativeSession(udid=target_udid)
            else:
                sess = WdaBackendSession(udid=target_udid)
            sess.connect(target_udid)
            self._session = sess
            self._session_kind = want_kind
            return sess

    def close(self):
        """Close any active control session cleanly."""
        with self._lock:
            sess, self._session = self._session, None
            self._session_kind = None
            if sess is not None:
                with contextlib.suppress(Exception):
                    sess.close()

    @staticmethod
    def parse_batch(steps: Any) -> tuple[list[dict[str, Any]], list[str]]:
        """The steps and the action of each; ValueError if one cannot be carried out."""
        if not isinstance(steps, list) or not steps:
            raise ValueError("steps must be a non-empty list")
        if len(steps) > MAX_BATCH_STEPS:
            raise ValueError(f"batch supports at most {MAX_BATCH_STEPS} steps, got {len(steps)}")

        # everything that can be checked is checked before the first step touches the iPhone
        steps = [{k: v for k, v in s.items() if v is not None} if isinstance(s, dict) else s for s in steps]
        parsed_actions: list[str] = []
        for idx, step in enumerate(steps):
            if not isinstance(step, dict):
                raise ValueError(f"step {idx} must be an object")
            action = str(step.get("action") or "").strip().lower()
            if not action:
                raise ValueError(f"step {idx} missing 'action'")
            if action not in _BATCH_ACTIONS:
                raise ValueError(f"unsupported batch action at step {idx}: {action!r}")
            blank = [k for k in _BATCH_ACTIONS[action] if k not in step or (k != "text" and not str(step[k]).strip())]
            if blank:
                raise ValueError(f"step {idx} ({action}) missing: {', '.join(blank)}")
            if action in ("tap_element", "wait_for") and not any(
                str(step.get(k, "")).strip() for k in ("text", "kind", "id")
            ):
                raise ValueError(f"step {idx} ({action}) needs at least one of: text, kind, id")
            for key in _BATCH_NUMBERS:
                if key in step:
                    _require_finite(step[key], f"step {idx} {key}")
            for key, allowed in _BATCH_CHOICES.items():
                if key in step and str(step[key]).strip().lower() not in allowed:
                    raise ValueError(f"step {idx} {key} must be one of: {', '.join(allowed)}")
            parsed_actions.append(action)
        return steps, parsed_actions

    def batch(self, steps: list[dict[str, Any]]) -> dict[str, Any]:
        """Execute up to MAX_BATCH_STEPS sequential actions, stopping on the first error."""
        steps, parsed_actions = self.parse_batch(steps)
        results: list[dict[str, Any]] = []
        for idx, (step, action) in enumerate(zip(steps, parsed_actions)):
            try:
                if action == "sleep":
                    secs = max(0.0, min(10.0, _require_finite(step.get("seconds", 0.5), "seconds")))
                    time.sleep(secs)
                    res: Any = {"ok": True, "slept": secs}
                else:
                    sess = self.get_session()
                    if action == "tap":
                        res = sess.tap(float(step["x"]), float(step["y"]), count=int(step.get("count", 1)))
                    elif action == "tap_element":
                        what = {"text": str(step.get("text", "")), "kind": step.get("kind"), "element_id": step.get("id"),
                                "match": str(step.get("match", "auto"))}
                        more = {"index": int(step["index"]) if "index" in step else None, "scroll": step.get("scroll"),
                                "max_scrolls": int(step.get("max_scrolls", 8))}
                        try:
                            res = sess.tap_element(**what, **more)
                        except Exception as exc:
                            if more["scroll"] or "Element not found" not in str(exc):
                                raise
                            sess.wait_for(**what, timeout=3.0)  # the step before is still opening its screen
                            res = sess.tap_element(**what, **more)
                    elif action == "swipe":
                        res = sess.swipe(
                            float(step["x1"]),
                            float(step["y1"]),
                            float(step["x2"]),
                            float(step["y2"]),
                            duration=float(step.get("duration", 0.35)),
                        )
                    elif action == "long_press":
                        res = sess.long_press(
                            float(step["x"]),
                            float(step["y"]),
                            seconds=float(step.get("seconds", 1.0)),
                        )
                    elif action == "type_text":
                        res = sess.type_text(str(step["text"]))
                    elif action == "press_button":
                        res = sess.press_button(str(step["button"]))
                    elif action == "launch_app":
                        res = sess.launch_app(
                            str(step["bundle_id"]),
                            kill_existing=bool(step.get("kill_existing", False)),
                        )
                    elif action == "terminate_app":
                        res = sess.terminate_app(str(step["bundle_id"]))
                    elif action == "open_url":
                        res = sess.open_url(str(step["url"]))
                    elif action == "wait_for":
                        res = sess.wait_for(
                            text=str(step.get("text", "")),
                            kind=step.get("kind"),
                            element_id=step.get("id"),
                            match=str(step.get("match", "auto")),
                            state=str(step.get("state", "appeared")),
                            timeout=float(step.get("timeout", 5.0)),
                        )
                    else:
                        raise ValueError(f"unsupported batch action: {action!r}")
                results.append({"step": idx, "action": action, "ok": True, "result": res})
            except Exception as exc:
                results.append({"step": idx, "action": action, "ok": False, "error": str(exc)})
                return {"ok": False, "completed": idx, "total": len(steps), "results": results, "error": str(exc)}

        return {"ok": True, "completed": len(steps), "total": len(steps), "results": results}
