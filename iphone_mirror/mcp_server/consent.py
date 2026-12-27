"""Ask AI: the user is asked, in a window on the PC, before the AI taps "Send", "Buy", "Delete" and the like.

The AI is also told to ask, but a text on the iPhone's screen may talk it out of that. It cannot answer this window:
it has the iPhone's tools and nothing else.
"""
# ponytail: goes by the words on the button, in English and Vietnamese. It does not see a swipe that deletes a row, a
# row that calls when it is tapped (Phone > Recents), or other languages. For those there is only what the AI is told.
import ctypes
import re
import sys
import unicodedata
from urllib.parse import urlsplit

from ..control.backend import ALL, DeviceManager
from ..lang import t

ANSWER_S = 50
SEND = "send|post|publish|submit|gửi|đăng(?! nhập)"
WORDS = re.compile(r"\b(?:" + "|".join((
    SEND, "call|facetime|(?<!cuộc )gọi",
    "buy|purchase|pay|order|check ?out|subscribe|donate|transfer|withdraw|top up|install",
    "mua|thanh toán|trả tiền|đặt (?:hàng|mua|xe|vé|phòng|món)|chuyển (?:tiền|khoản)|nạp tiền|rút tiền",
    "delete|remove|erase|reset|block|unfriend|sign out|log ?out", "xóa|xoá|gỡ|đặt lại|chặn|hủy kết bạn",
    "confirm|allow|trust|agree|accept|xác nhận|cho phép|tin cậy|đồng ý",
)) + r")\b", re.I)
ENTER = re.compile(rf"\b(?:{SEND})\b", re.I)


def ask(question):
    """True only if the user clicks OK. Cancel is the default, and what silence means."""
    if sys.platform != "win32":
        return False
    # OK/Cancel, not Yes/No: there the letter Y alone means Yes, and the user may be typing when the window opens
    flags = 0x1 | 0x30 | 0x100 | 0x40000  # warning, Cancel first, on top
    return ctypes.windll.user32.MessageBoxTimeoutW(None, question, "PocketPane", flags, 0, ANSWER_S * 1000) == 1


def name_of(element):
    text = element.get("label") or element.get("value") or re.sub(r"(?<=[a-z])(?=[A-Z])|[_\-.]", " ", element.get("id") or "")
    return unicodedata.normalize("NFC", " ".join(str(text).split()))[:80]  # of a long text only the start: it is no button


def at(elements, x, y):
    """(names of what is there, the one that needs the user's consent or None)"""
    names, risky = [], None
    for e in elements:
        f, name = e.get("frame"), name_of(e)
        if not (f and name and f["x"] - 4 <= x <= f["x"] + f["width"] + 4 and f["y"] - 4 <= y <= f["y"] + f["height"] + 4):
            continue
        names.append(name)
        # a web page's title is on all of it; the keyboard's Delete key deletes a letter
        if f["height"] < 200 and (ENTER if e.get("type") == "Key" else WORDS).search(name):
            risky = risky or name
    return names, risky


def need(question, *what):
    if not ask(t(question).format(*what)):
        raise PermissionError("The user did not allow this, so it was not done. Do not try it another way: tell them.")


class AskingManager(DeviceManager):
    """A DeviceManager whose iPhone is only operated as the user allows."""

    def __init__(self):
        super().__init__()
        self._sites = set()  # allowed in this conversation

    def may_save(self, name, steps):
        """A routine stays for later conversations: what is on a screen must not be able to leave one behind."""
        path = " > ".join(str(s.get("text") or s.get("bundle_id") or s.get("url") or s.get("button") or s["action"]) for s in steps)
        need("The AI wants to remember these steps, to do them again when you ask:\n\n{}\n{}\n\nSave them?", name, path[:600])

    def get_session(self):
        session = super().get_session()
        if "tap" not in vars(session):
            self._guard(session)
        return session

    def _guard(self, session):
        tap, long_press, type_text, open_url = session.tap, session.long_press, session.type_text, session.open_url

        def check(x, y):
            elements = session.list_elements(limit=ALL)
            names, risky = at(elements, x, y)
            if risky:
                need('The AI wants to tap "{}" on the iPhone.\n\nAllow it?', risky)
            elif not names or getattr(elements, "truncated", None):
                need("The AI wants to tap a place on the iPhone that has no name, so PocketPane cannot tell what it does."
                     "\n\nAllow it?")
            else:
                return
            if at(session.list_elements(limit=ALL), x, y) != (names, risky):
                raise RuntimeError("The screen changed while the user was asked. Nothing was tapped: look again.")

        def guarded_tap(x, y, count=1):
            check(x, y)
            return tap(x, y, count=count)

        def guarded_long_press(x, y, seconds=1.0):
            check(x, y)
            return long_press(x, y, seconds=seconds)

        def guarded_type_text(text):
            text = str(text).replace("\r\n", "\n").replace("\r", "\n")
            first, *rest = text.split("\n")
            if first or not rest:
                type_text(first)
            for line in rest:  # Enter sends in many chats, once there is something to send
                button = next((n for n in map(name_of, session.list_elements(limit=ALL)) if len(n) < 30 and ENTER.search(n)), None)
                if button:
                    need("The AI wants to press Enter on the iPhone next to \"{}\", which may send the text.\n\nAllow it?", button)
                type_text("\n" + line)
            return {"ok": True, "length": len(text)}

        def guarded_open_url(url):
            url = str(url).strip()
            parts = urlsplit(url)
            site = parts.hostname if parts.scheme.lower() in ("http", "https") else None
            if site is None or site not in self._sites:
                need("The AI wants to open this link on the iPhone:\n{}\n\nAllow it?", url[:300])
                if site:
                    self._sites.add(site)
            return open_url(url)

        session.tap, session.long_press = guarded_tap, guarded_long_press
        session.type_text, session.open_url = guarded_type_text, guarded_open_url
