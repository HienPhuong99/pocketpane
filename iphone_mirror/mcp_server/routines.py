"""Steps that worked once, kept under a name to be done again without an AI looking at every screen.

A routine finds what it taps by its name. Where it goes by coordinates, a wait_for right before has to see that the
right screen is there. So on a screen that looks different it stops instead of tapping something else.
"""
from __future__ import annotations

import json
import os
from typing import Any

from .. import config

_BLIND = ("tap", "long_press", "swipe")
MAX_NAME = 60


def _file():
    return config.APP_DIR / "routines.json"


def load() -> dict[str, list[dict[str, Any]]]:
    try:
        saved = json.loads(_file().read_text(encoding="utf-8"))
        return {str(k): v for k, v in saved.items() if isinstance(v, list)}
    except (OSError, ValueError, AttributeError):
        return {}


def _write(routines: dict[str, Any]) -> None:
    file = _file()
    file.parent.mkdir(parents=True, exist_ok=True)
    new = file.with_suffix(".tmp")
    new.write_text(json.dumps(routines, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(new, file)


def check(name: str, steps: list[dict[str, Any]], actions: list[str]) -> None:
    """ValueError: these steps are not kept."""
    if len(name) > MAX_NAME or "\n" in name:
        raise ValueError(f"the name must be one line of at most {MAX_NAME} characters")
    if not {"launch_app", "tap_element", "tap", "press_button", "open_url"} & set(actions):
        raise ValueError("these steps do nothing")
    before = None
    for idx, action in enumerate(actions):
        if action == "type_text":
            raise ValueError(f"step {idx}: typed text is not kept on the PC. Leave typing out and do it afterwards")
        if action in _BLIND and before != "wait_for":
            raise ValueError(f"step {idx} ({action}) goes by coordinates: put a wait_for right before it, for something "
                             "that is only on the right screen, or use tap_element")
        before = action


def save(name: str, steps: list[dict[str, Any]]) -> None:
    _write({**load(), name: steps})


def forget(name: str) -> None:
    routines = load()
    if name not in routines:
        raise ValueError(f"there is no routine {name!r}")
    del routines[name]
    _write(routines)
