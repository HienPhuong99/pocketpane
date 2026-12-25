"""Two small windows: open an app or a web address on the iPhone, and copy the text that it shows."""
import re
import unicodedata

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QVBoxLayout,
)

from .lang import t

# Apple's apps with their Vietnamese names. The iPhone gives their English names only, among those of many
# helpers that cannot be opened: of Apple's, only these are shown.
APPLE = {
    "AppStore": "", "compass": "La bàn", "freeform": "", "journal": "Nhật ký", "mobilemail": "Mail",
    "Maps": "Bản đồ", "MobileSMS": "Tin nhắn", "Preferences": "Cài đặt", "VoiceMemos": "Ghi âm", "Passbook": "Ví",
    "weather": "Thời tiết", "MobileStore": "", "camera": "Camera", "mobiletimer": "Đồng hồ", "DocumentsApp": "Tệp",
    "findmy": "Tìm", "Fitness": "Thể dục", "games": "Trò chơi", "measure": "Đo", "Music": "Nhạc",
    "mobilephone": "Điện thoại", "GenerativePlaygroundApp": "", "podcasts": "", "reminders": "Lời nhắc",
    "mobilesafari": "", "stocks": "Chứng khoán", "Translate": "Dịch", "iBooks": "Sách", "calculator": "Máy tính",
    "mobilecal": "Lịch", "MobileAddressBook": "Danh bạ", "facetime": "", "Health": "Sức khỏe", "Home": "Nhà",
    "Magnifier": "Kính lúp", "mobilenotes": "Ghi chú", "mobileslideshow": "Ảnh", "shortcuts": "Phím tắt",
    "tips": "Mẹo", "tv": "", "Passwords": "Mật khẩu", "Bridge": "Watch", "Photo-Booth": "", "news": "",
}
WAIT_MS = 12000  # control that ends meanwhile gives no answer at all
LINK = re.compile(r"https?://\S+|(?:[\w-]+\.)+[a-z]{2,}(?:[:/?#]\S*)?", re.I)


def fold(text):
    """For comparing: without case and accents, as people type on a PC."""
    text = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    return "".join(c for c in text if not unicodedata.combining(c))


def link(text):
    """The web address in text, or None if it is something else."""
    text = text.strip()
    if not LINK.fullmatch(text):
        return None
    return text if re.match("https?://", text, re.I) else "https://" + text


def shown_apps(raw):
    """[(name, other name, bundle id)] of what the user can open, from what the iPhone lists."""
    apps = []
    for a in raw:
        bid, name = a.get("bundleIdentifier") or "", a.get("name") or ""
        other = ""
        if a.get("isFirstParty") or bid.startswith("com.apple."):
            other = APPLE.get(bid.removeprefix("com.apple."))
        if bid and name and other is not None and not (a.get("isHidden") or a.get("isInternal") or a.get("isAppClip")):
            apps.append((name, other, bid))
    return sorted(apps, key=lambda a: fold(a[0]))


def matching(apps, text, recent=()):
    """The apps for what was typed, best first; for nothing, those opened last first."""
    want = fold(text.strip())

    def rank(app):
        names = [fold(n) for n in app[:2] if n]
        if not want:
            return recent.index(app[2]) if app[2] in recent else len(recent)
        return min((0 if n.startswith(want) else 1 if f" {want}" in n else 2 for n in names if want in n), default=None)

    return [a for r, a in sorted(((rank(a), a) for a in apps if rank(a) is not None), key=lambda x: x[0])]


def screen_lines(elements):
    """What is written on the screen, from top to bottom, each text once."""
    lines = []
    for e in elements:
        for text in (e.get("label"), e.get("value")):
            text = str(text or "").strip()
            if text and text not in lines:
                lines.append(text)
    return "\n".join(lines)


class OpenDialog(QDialog):
    """``read(got)`` asks for the apps; ``run(kind, what)`` opens: launch, bundle id or open_url, address."""
    got = Signal(object)  # from the control thread

    def __init__(self, parent, read, run, recent=()):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(t("Open on the iPhone"))
        self.run, self.recent, self.apps, self.note = run, list(recent), [], t("Loading the apps...")
        self.line, self.list = QLineEdit(placeholderText=t("App name or web address")), QListWidget()
        self.list.setFocusPolicy(Qt.NoFocus)  # the line has the keyboard, arrows included
        layout = QVBoxLayout(self)
        layout.addWidget(self.line)
        layout.addWidget(self.list)
        self.resize(320, 380)
        self.line.textChanged.connect(self.show_matches)
        self.line.returnPressed.connect(self.open)
        self.list.itemDoubleClicked.connect(lambda _: self.open())  # one click: the second would tap the iPhone
        self.got.connect(self.fill)
        self.show_matches()
        read(self.got.emit)
        QTimer.singleShot(WAIT_MS, self, lambda: self.apps or self.fill(None))

    def fill(self, raw):
        self.apps = shown_apps(raw or ())
        self.note = "" if self.apps else t("The iPhone did not answer. Try again.")
        self.show_matches()

    def show_matches(self):
        text = self.line.text()
        self.list.clear()
        address = link(text or QApplication.clipboard().text()[:2000])
        rows = [(t("Open {}").format(address), ("open_url", address))] if address else []
        for name, other, bid in matching(self.apps, text, self.recent):
            rows.append((f"{name}  ·  {other}" if other and other != name else name, ("launch", bid)))
        for label, what in rows:
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, what)
            self.list.addItem(item)
        if self.note and not self.apps:
            self.list.addItem(QListWidgetItem(self.note))
        self.list.setCurrentRow(0)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Up, Qt.Key_Down):
            step = 1 if e.key() == Qt.Key_Down else -1
            self.list.setCurrentRow(max(0, min(self.list.count() - 1, self.list.currentRow() + step)))
        elif e.key() not in (Qt.Key_Return, Qt.Key_Enter):  # those are the line's
            super().keyPressEvent(e)

    def open(self):
        item = self.list.currentItem()
        what = item and item.data(Qt.UserRole)
        if what:
            self.run(*what)
            self.close()


class TextDialog(QDialog):
    """The text on the iPhone's screen, to select and copy. ``read(got)`` asks for its elements."""
    got = Signal(object)

    def __init__(self, parent, read):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(t("Text on the iPhone's Screen"))
        self.read, self.box = read, QPlainTextEdit(readOnly=True)
        buttons = QDialogButtonBox()
        self.copy = buttons.addButton(t("Copy All"), QDialogButtonBox.ActionRole)
        buttons.addButton(t("Read Again"), QDialogButtonBox.ActionRole).clicked.connect(self.again)
        self.copy.clicked.connect(lambda: QApplication.clipboard().setText(self.box.toPlainText()))
        layout = QVBoxLayout(self)
        layout.addWidget(self.box)
        layout.addWidget(buttons)
        self.resize(420, 460)
        self.got.connect(self.fill)
        self.wait = QTimer(self, singleShot=True, interval=WAIT_MS, timeout=lambda: self.fill(None))
        self.again()

    def again(self):
        self.copy.setEnabled(False)
        self.box.setPlainText(t("Reading..."))
        self.wait.start()
        self.read(self.got.emit)

    def fill(self, elements):
        self.wait.stop()
        text = screen_lines(elements or ())
        self.copy.setEnabled(bool(text))
        self.box.setPlainText(text or t("The iPhone did not answer. Try again." if elements is None else
                                        "No text was found on this screen."))
