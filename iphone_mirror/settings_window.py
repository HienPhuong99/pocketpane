"""The Settings window: what is otherwise spread over the right-click menu. Every change applies at once."""
from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from . import __version__, autostart, lang
from .lang import t


class SettingsDialog(QDialog):
    def __init__(self, win):
        super().__init__(win)
        from .ui import FRAME_RATES, OPACITIES, QUALITIES  # here: ui imports this module

        self.win, self.shown = win, []  # shown: put what is set now into each field
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(t("Settings"))
        self.layout_ = QVBoxLayout(self)
        rx, s = win.rx, win.settings

        form = self.group("This PC")
        self.name = QLineEdit(maxLength=60)
        self.name.setToolTip(t("Name of this PC in Screen Mirroring on the iPhone:").rstrip(":"))
        self.name.editingFinished.connect(self.rename)
        self.shown.append(lambda: self.name.hasFocus() or self.name.setText(s["name"]))
        form.addRow(t("PC Name"), self.name)
        self.combo(form, "Language / Ngôn ngữ", lang.LANGUAGES, lambda: lang.current, self.set_language)
        self.check(form, "Start with Windows", autostart.enabled, win._toggle_autostart)
        self.check(form, "Tell Me About New Versions", lambda: bool(s.get("updates", True)), win.updates.toggle)
        look = QPushButton(t("Check for Updates..."), autoDefault=False)
        look.clicked.connect(lambda: win.updates.look(asked=True))
        row = QHBoxLayout()
        row.addWidget(QLabel(__version__), 1)
        row.addWidget(look)
        form.addRow(t("Version"), row)
        self.folder = QLineEdit(readOnly=True)
        words = t("Pictures, Videos and Downloads")
        self.folder.setMinimumWidth(self.folder.fontMetrics().horizontalAdvance(words) + 20)  # all of it to be seen
        self.shown.append(lambda: (self.folder.setText(s.get("folder") or words),
                                   self.folder.setToolTip(self.folder.text()), self.folder.setCursorPosition(0)))
        change, default = QPushButton(t("Change..."), autoDefault=False), QPushButton(t("Default"), autoDefault=False)
        change.clicked.connect(self.choose_folder)
        default.clicked.connect(lambda: self.set_folder(""))
        row = QHBoxLayout()
        for w in (self.folder, change, default):
            row.addWidget(w)
        form.addRow(t("Save to"), row)

        form = self.group("Picture and Sound")
        self.combo(form, "Stream Quality", [(label, (w, h)) for label, w, h in QUALITIES],
                   lambda: (int(s["width"]), int(s["height"])), lambda size: win._set_quality(*size))
        self.combo(form, "Frame Rate", [(f"{fps} fps", fps) for fps in FRAME_RATES],
                   lambda: int(s["fps"]), lambda fps: win._set_quality(fps=fps))
        self.check(form, "Sound", lambda: not (rx and rx.muted), win._toggle_mute)
        from .audio import speakers  # here: loads the sound libraries

        now, names = str(s.get("speaker") or ""), speakers()
        choices = [(t("Same as Windows"), "")] + [(n + "…" * (len(n) == 31), n) for n in names]
        if now and now not in names:
            choices.append((t("{} (not connected)").format(now), now))
        self.combo(form, "Speaker", choices, lambda: str(s.get("speaker") or ""), lambda name: rx and rx.set_speaker(name))
        self.check(form, "Keep PC Awake While Mirroring", lambda: bool(s.get("keep_awake", True)), win._toggle_keep_awake)

        form = self.group("Window")
        self.combo(form, "Opacity", [(f"{v:.0%}", v) for v in OPACITIES], lambda: s.get("opacity") or 1.0, win._set_opacity)
        self.check(form, "Always on Top", lambda: bool(s.get("always_on_top")), self.pin)

        form = self.group("iPhone")
        self.check(form, "Connect to My iPhone by Itself", lambda: bool(s.get("auto_connect", True)), win._toggle_auto_connect)
        self.check(form, "Show iPhone Notifications on This PC", lambda: bool(s.get("notifications", True)),
                   win._toggle_notifications)
        self.check(form, "Stop Control When the iPhone's Camera Opens", lambda: bool(s.get("camera_lets_go", True)),
                   win._toggle_camera_lets_go)
        self.check(form, "Visible in Screen Mirroring", lambda: bool(rx and rx.advertised), win._toggle_advertised)
        self.check(form, "Only Allowed iPhones Can Connect", lambda: bool(s.get("only_allowed")), win._toggle_only_allowed)

        buttons = QDialogButtonBox()
        buttons.addButton(t("Close"), QDialogButtonBox.RejectRole).setAutoDefault(False)
        buttons.rejected.connect(self.close)
        self.layout_.addWidget(buttons)
        self.refresh()

    # ---- making the fields
    def group(self, title):
        box = QGroupBox(t(title))
        self.layout_.addWidget(box)
        return QFormLayout(box)

    def check(self, form, label, on, toggle):
        box = QCheckBox(t(label))
        box.setEnabled(self.win.rx is not None)  # for a moment at the start
        box.clicked.connect(lambda: (toggle(), self.refresh()))
        self.shown.append(lambda: box.setChecked(on()))
        form.addRow(box)

    def combo(self, form, label, choices, now, choose):
        box = QComboBox()
        for text, _ in choices:
            box.addItem(text)
        values = [v for _, v in choices]
        box.activated.connect(lambda i: choose(values[i]))
        # -1: a value of the user's own, written into settings.json
        self.shown.append(lambda: box.setCurrentIndex(values.index(now()) if now() in values else -1))
        form.addRow(t(label), box)

    def refresh(self):
        for show in self.shown:
            show()

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.ActivationChange and self.isActiveWindow():  # the menu may have changed something
            self.refresh()

    # ---- what needs more than a call
    def rename(self):
        if self.name.text().strip() != self.win.settings["name"]:  # each time the iPhone loses sight of the PC
            self.win.set_name(self.name.text())
        self.name.setText(self.win.settings["name"])

    def set_language(self, code):
        self.win._set_language(code)
        self.close()
        self.win.open_settings()  # in the new language

    def pin(self):
        self.win._button("pin")  # Windows makes the window anew, and hides those that belong to it
        self.show()
        self.raise_()
        self.activateWindow()

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, t("Save to"), self.win.settings.get("folder") or "")
        if folder:
            self.set_folder(folder)

    def set_folder(self, folder):
        self.win.set_folder(folder)
        self.refresh()
