"""Project configuration — dynamic English File library location.

The library (the read-only folder that holds the ``01. Beginner`` .. ``08.
Advanced Plus`` level folders) is no longer hard-coded.  It is resolved, in
order, from:

  1. the ``EF_SOURCE_ROOT`` environment variable,
  2. the ``source_root`` field of ``./data/app_settings.json``,
  3. otherwise ``None`` (the server starts anyway and asks the user to pick a
     folder in the Library Setup dialog).

Nothing here ever writes inside the library; the only file it owns is the small
``data/app_settings.json`` under the project directory.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# ``EF_DATA_DIR`` lets tests (and portable installs) relocate the writable
# state without touching the real ``./data`` directory.
_ENV_DATA_DIR = os.environ.get("EF_DATA_DIR")
DATA_DIR = Path(_ENV_DATA_DIR) if _ENV_DATA_DIR else (PROJECT_ROOT / "data")
MANIFESTS_DIR = DATA_DIR / "manifests"
APP_SETTINGS_PATH = DATA_DIR / "app_settings.json"


def _as_existing_dir(value) -> Path | None:
    """Return ``Path(value)`` if it is an existing directory, else ``None``."""
    if value is None:
        return None
    try:
        p = Path(str(value)).expanduser()
    except (TypeError, ValueError, OSError):
        return None
    try:
        if p.is_dir():
            return p
    except OSError:
        return None
    return None


def get_source_root() -> Path | None:
    """Resolve the library root, or ``None`` when it is not configured."""
    env = _as_existing_dir(os.environ.get("EF_SOURCE_ROOT"))
    if env is not None:
        return env

    try:
        raw = APP_SETTINGS_PATH.read_text(encoding="utf-8")
        settings = json.loads(raw)
    except (OSError, ValueError):
        settings = None
    if isinstance(settings, dict):
        return _as_existing_dir(settings.get("source_root"))
    return None


def set_source_root(path) -> Path:
    """Persist ``path`` as the library root in ``data/app_settings.json``."""
    global SOURCE_ROOT
    target = Path(str(path)).expanduser()
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    settings = {}
    try:
        existing = json.loads(APP_SETTINGS_PATH.read_text(encoding="utf-8"))
        if isinstance(existing, dict):
            settings = existing
    except (OSError, ValueError):
        settings = {}

    settings["source_root"] = str(target)
    APP_SETTINGS_PATH.write_text(
        json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    SOURCE_ROOT = target
    return target


# Backwards-compatible snapshot for the older modules/tests that still import
# ``SOURCE_ROOT`` directly.  New code should call :func:`get_source_root`, which
# re-reads the environment and settings on every call.
SOURCE_ROOT = get_source_root()
