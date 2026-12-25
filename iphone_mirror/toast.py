"""Notifications of Windows under the app's own name. The ones of a tray icon carry the name of the program
that runs, which is "Python" here."""
import collections
import winreg
from pathlib import Path
from xml.sax.saxutils import escape

from .config import APP_NAME

APP_ID = "HienPhuong99." + APP_NAME
_shown = collections.deque(maxlen=20)  # a click is only told while its notification is kept


def show(title, text, on_click):
    """on_click is called on a thread of Windows. Raises if the notification cannot be shown this way."""
    from winrt.windows.data.xml.dom import XmlDocument
    from winrt.windows.ui.notifications import ToastNotification, ToastNotificationManager

    icon = Path(__file__).with_name("icon.png")
    if not _shown:  # the name and the icon at its top
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\AppUserModelId\{APP_ID}") as key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
            winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, str(icon))
    xml = XmlDocument()
    xml.load_xml('<toast><visual><binding template="ToastGeneric">'
                 f"<text>{escape(title)}</text><text>{escape(text)}</text>"
                 f'<image placement="appLogoOverride" src="{escape(icon.as_uri())}"/></binding></visual></toast>')
    toast = ToastNotification(xml)
    toast.add_activated(lambda *_: on_click())
    ToastNotificationManager.create_toast_notifier_with_id(APP_ID).show(toast)
    _shown.append(toast)
