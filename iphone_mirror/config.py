"""Persistent settings and identity (name, MAC, Ed25519 key) of the receiver."""
import json
import logging
import math
import os
import re
import secrets
import shutil
import socket
import threading
from pathlib import Path

log = logging.getLogger(__name__)

APP_NAME = "PocketPane"
_LOCAL = Path(os.environ.get("LOCALAPPDATA") or Path.home())
APP_DIR = _LOCAL / APP_NAME
OLD_APP_DIR = _LOCAL / "iPhoneMirror"  # data folder of the upstream "iPhone Mirror" app
SETTINGS_FILE = APP_DIR / "settings.json"
LOG_FILE = APP_DIR / "pocketpane.log"

DEFAULTS = {
    # name shown on the iPhone in Control Center -> Screen Mirroring
    "name": "",
    # resolution requested from the iPhone; the height controls the stream size
    "width": 1920,
    "height": 1080,
    "fps": 60,
    "audio": True,
    "always_on_top": False,
    "opacity": 1.0,  # window opacity, 0.3 .. 1
    "keep_awake": True,  # keep the PC (and its display) from sleeping while mirroring
    "auto_connect": True,  # find an iPhone (iOS 27+) that was connected before when the app starts
    "only_allowed": False,  # refuse iPhones that are not in allowed_devices
    "allowed_devices": {},  # device ID -> name; replace the dict, never change it in place
    "paired_keys": {},  # key of an iPhone that was given the code -> its device ID; as above
    # window geometry (logical pixels); 0 = automatic
    "x": None,
    "y": None,
    "phone_height": 0,
    # identity, generated on first start
    "mac": "",
    "ed25519_seed": "",
    "ai_model": "haiku",  # see ai.MODELS
    "ai_allowed": False,  # the user knows that Claude is shown the iPhone's screen
    "ai_allowed_google": False,  # ... and that Gemini is
    "ai_saved": [],  # requests kept for the menu; replace the list, never change it in place
    "recent_apps": [],  # bundle ids opened with Ctrl+O, the last one first
    "speaker": "",  # where the iPhone's sound is played; "" = the speaker of Windows
    "folder": "",  # where everything is saved; "" = Pictures, Videos and Downloads, see save_folder
    "notifications": True,  # show the iPhone's notifications on this PC (iOS 27+)
    "camera_lets_go": True,  # stop the control when the Camera is opened on the iPhone (iOS 27+)
    "updates": True,  # look for a new version now and then
    "update_told": "",  # the last version that the user was told about
    "language": "",  # en or vi; "" = as Windows, see lang.use
    "license": "",  # key from tools/make_key.py, asked for at the first start
}


def migrate_old_settings(path: Path = SETTINGS_FILE, old: Path = OLD_APP_DIR / "settings.json"):
    """Carry the upstream app's settings over once, so the iPhone keeps seeing the same
    receiver (same name, MAC and pairing key) after switching to PocketPane."""
    if path.exists() or not old.exists():
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(old, path)
        log.info("settings copied from %s", old)
        return True
    except OSError as e:
        log.warning("could not copy old settings: %s", e)
        return False


def save_folder(settings, kind) -> Path:
    """kind: Pictures, Videos or Downloads. The app's own folder there, unless the user chose one for everything."""
    return Path(settings.get("folder") or Path.home() / kind / APP_NAME)


def fits(key, value) -> bool:
    """Whether a value from the file is of the kind the app expects there: people edit it by hand."""
    if key not in DEFAULTS:
        return True
    default, number = DEFAULTS[key], isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if key in ("mac", "ed25519_seed"):
        return isinstance(value, str) and re.fullmatch("|[0-9a-fA-F]{%d}" % (12 if key == "mac" else 64), value) is not None
    if default is None:  # x and y
        return value is None or number
    if isinstance(default, (int, float)) and not isinstance(default, bool):
        return number
    return isinstance(value, type(default))


class Settings:
    def __init__(self, path: Path = SETTINGS_FILE, default_name: str = ""):
        self.path = path
        self._saving = threading.Lock()  # the window and the network thread both save
        self.data = dict(DEFAULTS, name=default_name)
        APP_DIR.mkdir(parents=True, exist_ok=True)
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                bad = [k for k, v in loaded.items() if not fits(k, v)]
                self.data.update({k: v for k, v in loaded.items() if k not in bad})
                if bad:
                    raise ValueError("wrong values for " + ", ".join(bad))
            except Exception as e:  # use defaults, but keep the file, as it may hold the license and the identity
                log.warning("settings.json is damaged (%s), using defaults for that", e)
                try:
                    shutil.copy2(path, path.with_name(path.name + ".broken"))
                except OSError as why:
                    log.warning("could not keep the unreadable settings: %s", why)
        changed = False
        if not self.data.get("name"):
            self.data["name"] = socket.gethostname() or "Windows PC"
            changed = True
        if not self.data.get("mac"):
            mac = bytearray(secrets.token_bytes(6))
            mac[0] = (mac[0] | 0x02) & 0xFE  # locally administered, unicast
            self.data["mac"] = mac.hex()
            changed = True
        if not self.data.get("ed25519_seed"):
            self.data["ed25519_seed"] = secrets.token_hex(32)
            changed = True
        if changed:
            self.save()

    def __getitem__(self, k):
        return self.data[k]

    def __setitem__(self, k, v):
        self.data[k] = v

    def get(self, k, default=None):
        return self.data.get(k, default)

    def save(self):
        part = self.path.with_name(self.path.name + ".part")
        try:
            with self._saving:  # all or nothing, also when the power fails meanwhile
                with part.open("w", encoding="utf-8") as f:
                    f.write(json.dumps(self.data, indent=2, ensure_ascii=False))
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(part, self.path)
        except Exception as e:
            log.warning("could not save settings: %s", e)

    @property
    def mac_bytes(self) -> bytes:
        return bytes.fromhex(self.data["mac"])

    @property
    def device_id(self) -> str:  # aa:bb:cc:dd:ee:ff
        return ":".join(f"{b:02x}" for b in self.mac_bytes)

    @property
    def raop_prefix(self) -> str:  # AABBCCDDEEFF
        return self.mac_bytes.hex().upper()
