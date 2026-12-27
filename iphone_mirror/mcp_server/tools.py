"""MCP tool schemas and handlers for controlling an iPhone over USB (iOS 27+ native or WDA)."""
from __future__ import annotations

import base64
import json
import math
import time
from typing import Any

from ..control.backend import MAX_BATCH_STEPS, DeviceManager
from . import routines


def _req_float(args: dict[str, Any], key: str) -> float:
    if key not in args or args[key] is None:
        raise ValueError(f"missing required parameter: {key}")
    val = args[key]
    if isinstance(val, bool):
        raise ValueError(f"{key} must be a finite number")
    try:
        num = float(val)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be a finite number") from None
    if not math.isfinite(num):
        raise ValueError(f"{key} must be a finite number")
    return num


def _opt_float(args: dict[str, Any], key: str, default: float) -> float:
    if key not in args or args[key] is None:
        return default
    return _req_float(args, key)


def _opt_int(args: dict[str, Any], key: str, default: int) -> int:
    if key not in args or args[key] is None:
        return default
    val = args[key]
    if isinstance(val, bool):
        raise ValueError(f"{key} must be an integer")
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        if math.isfinite(val) and val.is_integer():
            return int(val)
        raise ValueError(f"{key} must be an integer")
    if isinstance(val, str):
        try:
            return int(val.strip())
        except ValueError:
            raise ValueError(f"{key} must be an integer") from None
    raise ValueError(f"{key} must be an integer")


def _req_str(args: dict[str, Any], key: str, allow_empty: bool = False) -> str:
    if key not in args or args[key] is None:
        raise ValueError(f"missing required parameter: {key}")
    val = args[key]
    if not isinstance(val, str):
        raise ValueError(f"{key} must be a string")
    if not allow_empty and not val.strip():
        raise ValueError(f"{key} must not be empty")
    return val


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))  # tokens cost


def _row(el: dict[str, Any]) -> str:
    """An element in one short line: a quarter of its JSON. Texts stay quoted, so that a line break in one
    cannot pass for another element. The id is told only where there is no text to find the element by."""
    label, value = el.get("label") or "", el.get("value") or ""
    parts = [str(el.get("type") or ""), _json(label) if label else ""]
    if value and value != label:
        parts.append("=" + _json(value))
    if not (label or value) and el.get("id"):
        parts.append("id=" + _json(el["id"]))
    parts += ["disabled"] * (el.get("enabled") is False) + ["selected"] * bool(el.get("selected"))
    if el.get("point"):
        parts.append("@{:.0f},{:.0f}".format(*map(math.floor, el["point"])))  # rounded up it could be off the screen
    return " ".join(filter(None, parts))


def _lean(data: Any) -> Any:
    if isinstance(data, dict):
        return _row(data) if "label" in data else {k: _lean(v) for k, v in data.items()}
    return [_lean(v) for v in data] if isinstance(data, list) else data


def _text_result(data: Any, is_error: bool = False) -> dict[str, Any]:
    """JSON; the elements of a screen follow it, one per line."""
    data = _lean(data)
    rows = data.pop("elements", []) if isinstance(data, dict) else []
    text = "\n".join([data if isinstance(data, str) else _json(data), *rows])
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _image_result(png_bytes: bytes, meta: dict[str, Any], extra_text: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = dict(meta)
    if extra_text:
        payload.update(extra_text)
    return {
        "content": [
            {"type": "image", "data": base64.b64encode(png_bytes).decode("ascii"), "mimeType": "image/png"},
            {"type": "text", "text": _json(payload)},
        ],
        "isError": False,
    }


def _cut_off(elements: Any) -> dict[str, Any]:
    """Tell the caller when the list is incomplete."""
    why = getattr(elements, "truncated", None)
    if not why:
        return {}
    if why == "unreadable":
        return {"truncated": why, "note": "The screen could not be read. Try again."}
    return {"truncated": why, "note": f"Elements are missing: reading stopped at the {why}. Raise it to get more."}


def _then_prop() -> dict[str, Any]:
    return {
        "type": "string",
        "enum": ["elements", "screenshot"],
        "description": "Optional post-action observation: return UI elements or a fresh screenshot after settling.",
    }


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "iphone_status",
        "description": "Get live status of the selected iPhone (ready, backend native/wda, screen size in points, lock state).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "iphone_doctor",
        "description": "Check USB driver (usbmuxd), connected iPhone, Developer Mode, and native iOS 27+ / WDA readiness.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "iphone_screenshot",
        "description": (
            "Capture a screenshot scaled to logical points (so pixels match tap coordinates). "
            "Optionally specify x, y, width, height (in points) to crop and zoom a region."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
                "width": {"type": "number"},
                "height": {"type": "number"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "iphone_list_elements",
        "description": (
            "List the UI elements on the screen, alerts included, one per line: type \"label\" =\"value\" @x,y (where to "
            "tap). Well under a second on iOS 27+; prefer it to a screenshot. Rows further down a list are not included: use "
            "iphone_scroll_collect, or iphone_tap_element with scroll. If the result has 'truncated', elements are missing."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "filter": {"type": "string", "default": ""},
                "limit": {"type": "integer", "default": 150, "minimum": 1, "maximum": 400},
                "timeout": {"type": "number", "default": 8.0, "minimum": 1.0, "maximum": 30.0},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "iphone_wait_for",
        "description": "Wait for a UI element matching text/kind/id to appear or disappear.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "default": ""},
                "kind": {"type": "string"},
                "id": {"type": "string"},
                "match": {"type": "string", "enum": ["auto", "exact", "contains"], "default": "auto"},
                "state": {"type": "string", "enum": ["appeared", "disappeared"], "default": "appeared"},
                "timeout": {"type": "number", "default": 5.0, "minimum": 0.5, "maximum": 30.0},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "iphone_list_apps",
        "description": "List installed apps on the iPhone, one per line: bundle_id name.",
        "inputSchema": {
            "type": "object",
            "properties": {"include_system": {"type": "boolean", "default": False}},
            "additionalProperties": False,
        },
    },
    {
        "name": "iphone_tap",
        "description": "Tap at point coordinates (x, y) one or more times.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
                "count": {"type": "integer", "default": 1, "minimum": 1, "maximum": 10},
                "then": _then_prop(),
            },
            "required": ["x", "y"],
            "additionalProperties": False,
        },
    },
    {
        "name": "iphone_tap_element",
        "description": (
            "Find a UI element by text/kind/id (optionally scrolling) and tap it. If several match, nothing is tapped and "
            "they are listed: call again with the index of the right one."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "default": ""},
                "kind": {"type": "string"},
                "id": {"type": "string"},
                "match": {"type": "string", "enum": ["auto", "exact", "contains"], "default": "auto"},
                "index": {"type": "integer", "minimum": 0},
                "scroll": {"type": "string", "enum": ["down", "up"]},
                "max_scrolls": {"type": "integer", "default": 8, "minimum": 0, "maximum": 15},
                "then": _then_prop(),
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "iphone_swipe",
        "description": (
            "Swipe from (x1, y1) to (x2, y2) in logical points. Under 0.5 s it is a flick and the list rolls on; "
            "from 0.5 s on it is a drag that stops where the finger stops."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "x1": {"type": "number"},
                "y1": {"type": "number"},
                "x2": {"type": "number"},
                "y2": {"type": "number"},
                "duration": {"type": "number", "default": 0.35, "minimum": 0.05, "maximum": 5.0},
                "then": _then_prop(),
            },
            "required": ["x1", "y1", "x2", "y2"],
            "additionalProperties": False,
        },
    },
    {
        "name": "iphone_long_press",
        "description": "Press and hold at point coordinates (x, y).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
                "seconds": {"type": "number", "default": 1.0, "minimum": 0.2, "maximum": 10.0},
                "then": _then_prop(),
            },
            "required": ["x", "y"],
            "additionalProperties": False,
        },
    },
    {
        "name": "iphone_type_text",
        "description": "Type UTF-8 text (including Vietnamese) into the focused input field (supports \\n and \\b).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "then": _then_prop(),
            },
            "required": ["text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "iphone_press_button",
        "description": "Press a hardware button: home, lock, volume_up, volume_down, mute, or siri.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "button": {
                    "type": "string",
                    "enum": ["home", "lock", "volume_up", "volume_down", "mute", "siri"],
                },
                "then": _then_prop(),
            },
            "required": ["button"],
            "additionalProperties": False,
        },
    },
    {
        "name": "iphone_launch_app",
        "description": "Launch an app on the iPhone by bundle_id (e.g. com.apple.Preferences).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "bundle_id": {"type": "string"},
                "kill_existing": {"type": "boolean", "default": False},
                "then": _then_prop(),
            },
            "required": ["bundle_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "iphone_terminate_app",
        "description": "Terminate a running app by bundle_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "bundle_id": {"type": "string"},
                "then": _then_prop(),
            },
            "required": ["bundle_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "iphone_open_url",
        "description": "Open a URL or deep link on the iPhone.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "then": _then_prop(),
            },
            "required": ["url"],
            "additionalProperties": False,
        },
    },
    {
        "name": "iphone_batch",
        "description": (
            f"Run up to {MAX_BATCH_STEPS} sequential actions (tap, tap_element, swipe, long_press, type_text, "
            "press_button, launch_app, terminate_app, open_url, wait_for, sleep) in a single MCP call. Each step is "
            "{\"action\": name, ...the parameters of that tool}. tap_element waits up to 3 s for its element."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "steps": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_BATCH_STEPS,
                    "items": {"type": "object"},
                },
                "then": _then_prop(),
            },
            "required": ["steps"],
            "additionalProperties": False,
        },
    },
    {
        "name": "iphone_routine",
        "description": (
            "Do again, in one call, steps that worked before. With a name alone it runs the saved routine and stops at the "
            "first step whose screen looks different. With steps (as for iphone_batch) it only keeps them under that name, "
            "nothing is done on the iPhone: when the user asks to remember what you just did. Start from a screen that can "
            "always be reached (launch_app, or press_button home). A tap, long_press or swipe needs a wait_for right "
            "before it; typed text is not kept. forget: true deletes it. Saved: "
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "steps": {"type": "array", "minItems": 1, "maxItems": MAX_BATCH_STEPS, "items": {"type": "object"}},
                "forget": {"type": "boolean", "default": False},
                "then": _then_prop(),
            },
            "required": ["name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "iphone_scroll_collect",
        "description": "Scroll up/down and collect deduplicated elements until `until` text matches, end of list, or max_scrolls.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scroll": {"type": "string", "enum": ["down", "up"], "default": "down"},
                "filter": {"type": "string", "default": ""},
                "until": {"type": "string"},
                "max_scrolls": {"type": "integer", "default": 8, "minimum": 1, "maximum": 15},
                "limit": {"type": "integer", "default": 150, "minimum": 1, "maximum": 150},
                "x": {"type": "number"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "iphone_list_devices",
        "description": "List the iPhones/iPads on USB, and those that can be controlled over Wi-Fi because they were connected before.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "iphone_select_device",
        "description": "Select which connected iPhone UDID subsequent tool calls target.",
        "inputSchema": {
            "type": "object",
            "properties": {"udid": {"type": "string"}},
            "required": ["udid"],
            "additionalProperties": False,
        },
    },
]

_TOOL_PARAMS = {t["name"]: t["inputSchema"]["properties"] for t in TOOL_DEFINITIONS}


class IphoneMcpToolkit:
    """Binds the 20 MCP tool definitions to a ``DeviceManager`` instance."""

    def __init__(self, manager: DeviceManager | None = None):
        self.manager = manager or DeviceManager()

    def list_tools(self) -> list[dict[str, Any]]:
        saved = _json(sorted(routines.load())) if routines.load() else "none"
        return [{**t, "description": t["description"] + saved} if t["name"] == "iphone_routine" else t for t in TOOL_DEFINITIONS]

    def _routine(self, args: dict[str, Any]) -> dict[str, Any]:
        name, steps = _req_str(args, "name").strip(), args.get("steps")
        if args.get("forget"):
            routines.forget(name)
            return _text_result({"ok": True, "forgotten": name})
        if steps is None:
            saved = routines.load()
            if name not in saved:
                raise ValueError(f"there is no routine {name!r}. Saved: {_json(sorted(saved))}")
            res = self.manager.batch(saved[name])
        else:
            steps, actions = DeviceManager.parse_batch(steps)
            routines.check(name, steps, actions)
            if hasattr(self.manager, "may_save"):  # Ask AI: the user is asked
                self.manager.may_save(name, steps)
            routines.save(name, steps)
            return _text_result({"ok": True, "saved": name, "steps": len(steps)})
        if not res.get("ok"):
            return _text_result(res, is_error=True)
        return self._follow_up(None, res, args.get("then"))

    def _follow_up(self, sess: Any, action_result: dict[str, Any], then_mode: str | None) -> dict[str, Any]:
        if not then_mode:
            return _text_result(action_result)
        time.sleep(0.3)
        try:
            sess = sess or self.manager.get_session()
            if then_mode == "elements":
                elements = sess.list_elements(limit=150)
                return _text_result({"action": action_result, **_cut_off(elements), "elements": elements})
            png_bytes, meta = sess.screenshot()
            return _image_result(png_bytes, meta, extra_text={"action": action_result})
        except Exception as exc:  # not an error result: the caller would do the action a second time
            return _text_result({
                "action": action_result,
                "note": f"The action was carried out, do not repeat it. Only the {then_mode} afterwards failed.",
                "observation_error": str(exc) or type(exc).__name__,
            })

    def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name not in _TOOL_PARAMS:
            raise KeyError(name)

        try:
            # before anything happens on the iPhone: a misspelled parameter must not be ignored
            params = _TOOL_PARAMS[name]
            unknown = sorted(set(args) - set(params))
            if unknown:
                raise ValueError(f"unknown parameter: {', '.join(unknown)}. Allowed: {', '.join(params) or 'none'}")
            if args.get("then") and args["then"] not in params["then"]["enum"]:
                raise ValueError(f"unsupported 'then' value: {args['then']!r}")
            if name == "iphone_list_devices":
                return _text_result(self.manager.list_devices())
            if name == "iphone_select_device":
                return _text_result(self.manager.select_device(_req_str(args, "udid")))
            if name == "iphone_doctor":
                return _text_result(self.manager.doctor())

            if name == "iphone_batch":
                if "steps" not in args:
                    raise ValueError("missing required parameter: steps")
                res = self.manager.batch(args["steps"])
                if not res.get("ok"):
                    return _text_result(res, is_error=True)
                then_mode = args.get("then")
                return self._follow_up(None, res, then_mode)

            if name == "iphone_routine":
                return self._routine(args)

            sess = self.manager.get_session()
            then_mode = args.get("then")

            if name == "iphone_status":
                return _text_result(sess.status())
            if name == "iphone_screenshot":
                region = None
                region_keys = ("x", "y", "width", "height")
                present = [k for k in region_keys if k in args and args[k] is not None]
                if 0 < len(present) < 4:
                    raise ValueError("Partial screenshot region: provide all of x, y, width, height")
                if len(present) == 4:
                    rx = _req_float(args, "x")
                    ry = _req_float(args, "y")
                    rw = _req_float(args, "width")
                    rh = _req_float(args, "height")
                    if rw <= 0 or rh <= 0:
                        raise ValueError("region width and height must be positive")
                    region = (rx, ry, rw, rh)
                png_bytes, meta = sess.screenshot(region=region)
                return _image_result(png_bytes, meta)
            if name == "iphone_list_elements":
                items = sess.list_elements(
                    filter_text=str(args.get("filter", "")),
                    limit=_opt_int(args, "limit", 150),
                    timeout=_opt_float(args, "timeout", 8.0),
                )
                return _text_result({"count": len(items), **_cut_off(items), "elements": items})
            if name == "iphone_wait_for":
                return _text_result(
                    sess.wait_for(
                        text=str(args.get("text", "")),
                        kind=args.get("kind"),
                        element_id=args.get("id"),
                        match=str(args.get("match", "auto")),
                        state=str(args.get("state", "appeared")),
                        timeout=_opt_float(args, "timeout", 5.0),
                    )
                )
            if name == "iphone_list_apps":
                apps = sess.list_apps(include_system=bool(args.get("include_system", False)))
                return _text_result("\n".join(f"{a.get('bundle_id')} {a.get('name') or ''}" for a in apps))
            if name == "iphone_tap":
                res = sess.tap(_req_float(args, "x"), _req_float(args, "y"), count=_opt_int(args, "count", 1))
                return self._follow_up(sess, res, then_mode)
            if name == "iphone_tap_element":
                res = sess.tap_element(
                    text=str(args.get("text", "")),
                    kind=args.get("kind"),
                    element_id=args.get("id"),
                    match=str(args.get("match", "auto")),
                    index=None if args.get("index") is None else _opt_int(args, "index", 0),
                    scroll=args.get("scroll"),
                    max_scrolls=_opt_int(args, "max_scrolls", 8),
                )
                return self._follow_up(sess, res, then_mode)
            if name == "iphone_swipe":
                res = sess.swipe(
                    _req_float(args, "x1"),
                    _req_float(args, "y1"),
                    _req_float(args, "x2"),
                    _req_float(args, "y2"),
                    duration=_opt_float(args, "duration", 0.35),
                )
                return self._follow_up(sess, res, then_mode)
            if name == "iphone_long_press":
                res = sess.long_press(
                    _req_float(args, "x"),
                    _req_float(args, "y"),
                    seconds=_opt_float(args, "seconds", 1.0),
                )
                return self._follow_up(sess, res, then_mode)
            if name == "iphone_type_text":
                res = sess.type_text(_req_str(args, "text", allow_empty=True))
                return self._follow_up(sess, res, then_mode)
            if name == "iphone_press_button":
                res = sess.press_button(_req_str(args, "button"))
                return self._follow_up(sess, res, then_mode)
            if name == "iphone_launch_app":
                res = sess.launch_app(
                    _req_str(args, "bundle_id"),
                    kill_existing=bool(args.get("kill_existing", False)),
                )
                return self._follow_up(sess, res, then_mode)
            if name == "iphone_terminate_app":
                res = sess.terminate_app(_req_str(args, "bundle_id"))
                return self._follow_up(sess, res, then_mode)
            if name == "iphone_open_url":
                res = sess.open_url(_req_str(args, "url"))
                return self._follow_up(sess, res, then_mode)
            if name == "iphone_scroll_collect":
                x_val = _req_float(args, "x") if "x" in args and args["x"] is not None else None
                return _text_result(
                    sess.scroll_collect(
                        scroll=str(args.get("scroll", "down")),
                        filter_text=str(args.get("filter", "")),
                        until=args.get("until"),
                        max_scrolls=_opt_int(args, "max_scrolls", 8),
                        limit=_opt_int(args, "limit", 150),
                        x=x_val,
                    )
                )
        except Exception as exc:
            return _text_result({"error": str(exc) or type(exc).__name__}, is_error=True)

        raise KeyError(name)
