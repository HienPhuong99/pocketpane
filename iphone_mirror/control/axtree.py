"""Read the whole screen of an iOS 27+ iPhone at once, without moving anything on it.

Speaks ``com.apple.accessibility.axAuditDaemon.remoteAXService``, the service of Xcode 27's Device
Hub: DTX messages whose payloads are NSKeyedArchiver archives. Every element comes with its frame.

The protocol is not public. Its message layout, handshake, attribute numbers and trait bits were worked
out by the iphone-control project (https://github.com/Derrors/iphone-control, crate ``ictl-ax``):
MIT License, Copyright (c) 2026 iphone-control contributors.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import plistlib
import re
import struct
import time
from dataclasses import dataclass, field
from typing import Any

SERVICE = "com.apple.accessibility.axAuditDaemon.remoteAXService"

_MAGIC = 0x1F3D5B79
_MAX_MESSAGE = 64 << 20
_WINDOW = 64  # requests in flight at once; one at a time takes about 40 ms per element
_HOST_API_VERSION = 7  # what Xcode 27 answers
_CLIENT_TYPE = 2

_APP_OBJECT, _FRONTMOST_APP, _ATTRIBUTES, _HIT_TEST = 1, 4, 5, 6  # request types

_CHILDREN, _NAVIGATION_ORDER, _FRAME, _IDENTIFIER, _ENABLED, _SELECTED = 8, 9, 21, 25, 27, 30
_LABEL, _PLACEHOLDER, _VALUE, _TYPE, _TRAITS = 33, 42, 53, 61, 77
_WALK = [_CHILDREN, _NAVIGATION_ORDER, _FRAME, _IDENTIFIER, _ENABLED, _SELECTED,
         _LABEL, _PLACEHOLDER, _VALUE, _TYPE, _TRAITS]

STATUS_BAR = 1 << 23
REMOTE_HOST = 1 << 34  # a view that shows another process's elements; their frames are relative to it

# XCUIElementType, in Apple's order
TYPES = (
    "Any Other Application Group Window Sheet Drawer Alert Dialog Button RadioButton RadioGroup CheckBox "
    "DisclosureTriangle PopUpButton ComboBox MenuButton ToolbarButton Popover Keyboard Key NavigationBar TabBar "
    "TabGroup Toolbar StatusBar Table TableRow TableColumn Outline OutlineRow Browser CollectionView Slider "
    "PageIndicator ProgressIndicator ActivityIndicator SegmentedControl Picker PickerWheel Switch Toggle Link Image "
    "Icon SearchField ScrollView ScrollBar StaticText TextField SecureTextField DatePicker TextView Menu MenuItem "
    "MenuBar MenuBarItem Map WebView"
).split()
_TRAIT_TYPES = ((1 << 5, "Key"), (1 << 10, "SearchField"), (1 << 18, "TextField"), (1 << 53, "Switch"),
                (1 << 12, "Slider"), (1 << 1, "Link"), (1, "Button"), (1 << 2, "Image"), (1 << 6, "StaticText"))


class AXTreeError(Exception):
    """The accessibility service refused, closed or did not answer."""


# --- NSKeyedArchiver ---------------------------------------------------------------------------------

class _Archive:
    def __init__(self) -> None:
        self.objects: list[Any] = ["$null"]

    def add(self, value: Any) -> plistlib.UID:
        self.objects.append(value)
        return plistlib.UID(len(self.objects) - 1)

    def instance(self, name: str, **fields: Any) -> plistlib.UID:
        cls = self.add({"$classname": name, "$classes": [name, "NSObject"]})
        return self.add({**fields, "$class": cls})

    def dictionary(self, items: dict[str, Any]) -> plistlib.UID:
        return self.instance("NSDictionary", **{
            "NS.keys": [self.add(k) for k in items],
            "NS.objects": [v if isinstance(v, plistlib.UID) else self.add(v) for v in items.values()],
        })

    def finish(self, root: plistlib.UID) -> bytes:
        return plistlib.dumps({"$archiver": "NSKeyedArchiver", "$version": 100000,
                               "$top": {"root": root}, "$objects": self.objects}, fmt=plistlib.FMT_BINARY)


def archive(value: Any) -> bytes:
    a = _Archive()
    return a.finish(a.dictionary(value) if isinstance(value, dict) else a.add(value))


def unarchive(data: bytes) -> Any:
    """Plain Python values; other classes as a dict with their name under ``$class``."""
    top = plistlib.loads(data, fmt=plistlib.FMT_BINARY)
    objects = top["$objects"]
    budget = [len(data) * 8 + 10_000]  # shared references could blow a small archive up

    def resolve(v: Any, path: tuple[int, ...]) -> Any:
        budget[0] -= 1
        if budget[0] < 0:
            raise AXTreeError("archive holds too many values for its size")
        if isinstance(v, plistlib.UID):
            if v.data == 0 or v.data in path or len(path) > 200:
                return None
            return resolve(objects[v.data], (*path, v.data))
        if isinstance(v, list):
            return [resolve(x, path) for x in v]
        if not isinstance(v, dict):
            return v
        cls = v.get("$class")
        name = objects[cls.data].get("$classname", "") if isinstance(cls, plistlib.UID) else ""
        get = lambda key: resolve(v.get(key), path)  # noqa: E731
        base = name.replace("Mutable", "")
        if base == "NSDictionary":
            return dict(zip(get("NS.keys") or [], get("NS.objects") or []))
        if base in ("NSArray", "NSSet", "NSOrderedSet"):
            return get("NS.objects") or []
        if base == "NSString":
            return get("NS.string") or ""
        if base == "NSAttributedString":
            return get("NSString") or ""
        if base == "NSData":
            return get("NS.data")
        if name == "NSValue" and "NS.rectval" in v:
            numbers = [float(n) for n in re.findall(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", get("NS.rectval") or "")]
            return tuple(numbers) if len(numbers) == 4 else None
        return {"$class": name, **{k: resolve(x, path) for k, x in v.items() if k != "$class"}}

    root = top["$top"]
    return resolve(root["root"] if "root" in root else next(iter(root.values())), ())


# --- DTX ---------------------------------------------------------------------------------------------

def message(ident: int, kind: int, payload: bytes = b"", args: tuple[bytes, ...] = (),
            conversation: int = 0, channel: int = 0, reply: bool = False) -> bytes:
    values = b"".join(struct.pack("<III", 10, 2, len(a)) + a for a in args)
    aux = struct.pack("<IIII", 496, 0, len(values), 0) + values if args else b""
    body = struct.pack("<IIII", kind, len(aux), len(aux) + len(payload), 0) + aux + payload
    return struct.pack("<IIHHIIIiI", _MAGIC, 32, 0, 1, len(body), ident, conversation, channel, int(reply)) + body


def _first_argument(aux: bytes) -> bytes | None:
    pos = 16
    while pos + 8 <= len(aux):
        kind = struct.unpack_from("<I", aux, pos)[0]
        if kind == 10:  # no key
            pos += 4
            continue
        if kind == 2:
            size = struct.unpack_from("<I", aux, pos + 4)[0]
            return aux[pos + 8:pos + 8 + size]
        pos += 8 if kind == 3 else 12
    return None


@dataclass
class _Frame:
    ident: int
    conversation: int
    channel: int
    wants_reply: bool
    kind: int
    aux: bytes
    data: bytes


async def read_message(read) -> _Frame:
    """The next whole message; ``read(n)`` returns exactly n bytes."""
    body = b""
    for _ in range(4096):
        magic, header, part, parts, size, ident, conversation, channel, reply = struct.unpack(
            "<IIHHIIIiI", await read(32))
        if magic != _MAGIC or header != 32 or part >= parts:
            raise AXTreeError("not a DTX message")
        if parts > 1 and part == 0:
            continue  # the first of several is the header alone
        if len(body) + size > _MAX_MESSAGE:
            raise AXTreeError("DTX message too large")
        body += await read(size)
        if part == parts - 1:
            if len(body) < 16:
                raise AXTreeError("DTX message too short")
            kind, aux, total, _ = struct.unpack_from("<IIII", body)
            if aux > total or 16 + total > len(body):
                raise AXTreeError("DTX message with wrong lengths")
            return _Frame(ident, conversation, channel, reply == 1, kind & 0xFF,
                          body[16:16 + aux], body[16 + aux:16 + total])
    raise AXTreeError("DTX message in too many parts")


class NoAnswer(AXTreeError):
    pass


# --- Elements ----------------------------------------------------------------------------------------

@dataclass
class Element:
    ref: tuple[int, int, bool]  # process, id within it, whether it is the application itself
    parent: "Element | None"
    label: str
    value: str
    identifier: str
    kind: str
    traits: int
    enabled: bool
    selected: bool
    frame: tuple[float, float, float, float] | None
    children: list[tuple[int, int, bool]] = field(repr=False)


def _ref(obj: Any) -> tuple[int, int, bool] | None:
    if not isinstance(obj, dict) or obj.get("$class") != "AXPTranslationObject":
        return None
    return int(obj.get("pid") or 0), int(obj.get("objectID") or 0), bool(obj.get("isApplicationElement"))


def _text(value: Any) -> str:
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip() if isinstance(value, (str, int, float)) else ""


def _element(ref: tuple[int, int, bool], attrs: Any, parent: Element | None) -> Element:
    a = attrs if isinstance(attrs, dict) else {}
    traits, number = a.get(_TRAITS) or 0, a.get(_TYPE) or 0
    kind = TYPES[number] if 0 < number < len(TYPES) else next((n for bit, n in _TRAIT_TYPES if traits & bit), "Other")
    order = a.get(_NAVIGATION_ORDER)
    children = order if isinstance(order, list) else a.get(_CHILDREN)
    frame = a.get(_FRAME)
    return Element(
        ref, parent, _text(a.get(_LABEL)), _text(a.get(_VALUE)) or _text(a.get(_PLACEHOLDER)),
        _text(a.get(_IDENTIFIER)), kind, traits, a.get(_ENABLED) is not False, bool(a.get(_SELECTED)),
        frame if isinstance(frame, tuple) else None,
        [r for r in map(_ref, children if isinstance(children, list) else []) if r],
    )


def place(elements: list[Element], on_screen: set[int] = frozenset()) -> None:
    """Turn the frames of other processes' elements (keyboard, extensions) into screen points, in place.
    Those of the processes ``on_screen`` are screen points already (web pages, the lock screen's editor). What
    cannot be placed (home screen widgets) loses its frame."""
    if not elements:
        return
    app = elements[0].ref[0]
    host: dict[int, tuple[float, ...] | None] = {}  # by element: the frame its other-process children are relative to
    before: tuple[float, ...] | None = None         # the host listed right before
    offsets: dict[int, tuple[float, ...]] = {}
    for e in elements:
        around = host.get(id(e.parent))
        pid = e.ref[0]
        if pid != app and e.frame is not None:
            for h in (around, before if pid not in offsets else None):
                if h is not None and e.frame[2] <= h[2] + 1 and e.frame[3] <= h[3] + 1:
                    offsets[pid] = h
                    break
            h = offsets.get(pid)
            if h is not None:
                e.frame = (e.frame[0] + h[0], e.frame[1] + h[1], e.frame[2], e.frame[3])
            elif pid not in on_screen:
                e.frame = None
        elif pid == app:
            before = None
        if e.traits & REMOTE_HOST and e.frame is not None:
            around = before = e.frame
        host[id(e)] = around


class AXTree:
    """One connection to the service. ``connection`` has ``recvall(n)``, ``sendall(data)`` and ``close()``."""

    def __init__(self, connection: Any) -> None:
        self._connection = connection
        self._answers: asyncio.Queue = asyncio.Queue()
        self._ready = asyncio.Event()
        self._next = 4
        self._reader: asyncio.Task | None = None
        self.on_notice = lambda data: None  # what iOS says unasked, such as the text of a banner it shows

    @classmethod
    async def open(cls, rsd: Any) -> "AXTree":
        tree = cls(await rsd.start_lockdown_developer_service(SERVICE))
        try:
            await tree.handshake()
        except BaseException:
            await tree.close()
            raise
        return tree

    @property
    def closed(self) -> bool:
        return self._reader is None or self._reader.done()

    async def handshake(self, timeout: float = 5.0) -> None:
        self._reader = asyncio.create_task(self._read())
        await self._connection.sendall(
            message(1, 2, archive("_notifyOfPublishedCapabilities:"),
                    (archive({"com.apple.private.DTXBlockCompression": 0, "com.apple.private.DTXConnection": 1}),))
            + message(2, 2, archive("deviceAPIVersion"), reply=True))
        await self._wait(self._ready.wait(), timeout, "the handshake")
        await self._connection.sendall(message(3, 2, archive("clientNeedsAccessibility:"), (archive(True),)))

    async def close(self) -> None:
        try:
            if self._reader is not None:
                self._reader.cancel()
                await asyncio.gather(self._reader, return_exceptions=True)  # lets a cancel of the caller through
        finally:
            with contextlib.suppress(Exception):
                await self._connection.close()

    async def _wait(self, coro: Any, timeout: float, what: str) -> Any:
        """``coro``'s result, unless the connection closes or time runs out."""
        task = asyncio.ensure_future(coro)
        try:
            await asyncio.wait({task, self._reader}, timeout=max(0.0, timeout), return_when=asyncio.FIRST_COMPLETED)
            if task.done():
                return task.result()
            if self.closed:
                raise AXTreeError("the accessibility service closed the connection")
            raise NoAnswer(f"the accessibility service did not answer {what} in time")
        finally:
            task.cancel()

    async def _read(self) -> None:
        while True:
            f = await read_message(self._connection.recvall)
            selector = unarchive(f.data) if f.kind == 2 and f.data else None
            if f.wants_reply:  # the phone stops talking to a host that leaves messages unanswered
                value = archive(_HOST_API_VERSION) if selector == "hostAPIVersion" else b""
                await self._connection.sendall(
                    message(f.ident, 3 if value else 0, value, conversation=f.conversation + 1, channel=f.channel))
            if f.ident == 2 and f.conversation % 2 == 1:
                self._ready.set()
            if selector != "processDataFromRemoteDevice:":
                continue
            data = _first_argument(f.aux)
            inner = unarchive(data) if data else None
            answer = unarchive(inner) if isinstance(inner, bytes) else None
            if not isinstance(answer, dict):
                continue
            if not answer.get("notification"):
                self._answers.put_nowait(answer)
            elif isinstance(answer.get("resultData"), dict):
                self.on_notice(answer["resultData"])

    def _request(self, kind: int, ref: tuple[int, int, bool] | None = None, params: dict[str, Any] | None = None) -> bytes:
        a = _Archive()
        null = plistlib.UID(0)
        translation = null if ref is None else a.instance(
            "AXPTranslationObject", bridgeDelegateToken=null, didPopuldateAppInfo=False,  # sic
            isApplicationElement=ref[2], objectID=a.add(ref[1]), pid=ref[0], rawElementData=null)

        def parameter(v: Any) -> Any:
            if isinstance(v, list):
                return a.instance("NSArray", **{"NS.objects": [a.add(n) for n in v]})
            if isinstance(v, tuple):
                return a.instance("NSValue", **{"NS.pointval": a.add("{%s, %s}" % v), "NS.special": 1})
            return v

        parameters = null if not params else a.dictionary({k: parameter(v) for k, v in params.items()})
        root = a.instance("AXPTranslatorRequest", requestType=kind, attributeType=0, actionType=0,
                          clientType=_CLIENT_TYPE, translation=translation, parameters=parameters)
        self._next += 1
        return message(self._next, 2, archive("processDataFromHost:"), (archive(a.finish(root)),))

    async def _ask(self, kind: int, timeout: float, **params: Any) -> tuple[int, int, bool] | None:
        await self._connection.sendall(self._request(kind, params=params))
        deadline = time.monotonic() + timeout
        while True:
            answer = await self._wait(self._answers.get(), deadline - time.monotonic(), "a request")
            if answer.get("associatedRequestType") != kind:
                continue  # a late answer to an earlier request
            return _ref(answer.get("resultData"))

    async def _application(self, kind: int, timeout: float, **params: Any) -> tuple[int, int, bool]:
        ref = await self._ask(kind, timeout, **params)
        if ref is None:
            raise AXTreeError("no application element")
        return ref

    async def frontmost_app(self, timeout: float = 4.0) -> tuple[int, int, bool]:
        return await self._application(_FRONTMOST_APP, timeout)

    async def app(self, pid: int, timeout: float = 4.0) -> tuple[int, int, bool]:
        return await self._application(_APP_OBJECT, timeout, pid=pid)

    async def at(self, x: float, y: float, timeout: float = 2.0) -> tuple[int, int, bool] | None:
        """The element that a tap at ``(x, y)`` would hit; None if iOS cannot tell."""
        return await self._ask(_HIT_TEST, timeout, point=(float(x), float(y)))

    async def walk(self, root: tuple[int, int, bool], limit: int = 1000, timeout: float = 4.0,
                   ) -> tuple[list[Element], str | None]:
        """``root`` and everything under it in reading order, and why reading stopped early ("timeout",
        "limit") or None. After a timeout answers are still on their way: close the connection."""
        deadline = time.monotonic() + timeout
        found: dict[tuple[int, int], Any] = {}
        known = {root[:2]}
        todo, waiting = collections.deque([root]), {}
        cut = None
        while todo or waiting:
            batch = b""
            while todo and len(waiting) < _WINDOW and len(found) + len(waiting) < limit:
                ref = todo.popleft()
                waiting[ref[:2]] = ref
                batch += self._request(_ATTRIBUTES, ref, {"attributes": _WALK})
            if batch:
                await self._connection.sendall(batch)
            if not waiting:
                cut = "limit"
                break
            try:
                answer = await self._wait(self._answers.get(), deadline - time.monotonic(), "a read")
            except AXTreeError:
                if self.closed or len(found) < 2:
                    raise
                cut = "timeout"
                break
            if answer.get("associatedRequestType") != _ATTRIBUTES:
                continue
            # iOS 27.3.1 does not say which element an answer is about; answers come in the order of the requests
            about = _ref(answer.get("associatedTranslationObject"))
            ref = waiting.pop(about[:2] if about else next(iter(waiting)), None)
            if ref is None or answer.get("error"):
                continue  # late, or the element is gone by now
            found[ref[:2]] = answer.get("resultData")
            for child in _element(ref, found[ref[:2]], None).children:
                if child[:2] not in known:
                    known.add(child[:2])
                    todo.append(child)

        out: list[Element] = []
        stack: list[tuple[tuple[int, int, bool], Element | None]] = [(root, None)]
        while stack:
            ref, parent = stack.pop()
            if ref[:2] not in found:
                continue
            e = _element(ref, found.pop(ref[:2]), parent)  # popped: an element may be listed under two parents
            out.append(e)
            stack.extend((child, e) for child in reversed(e.children))
        return out, cut
