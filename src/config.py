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

import ipaddress
import json
import os
import secrets
import socket
import threading
from pathlib import Path

try:
    from .json_files import write_json
except ImportError:  # standalone scripts
    from json_files import write_json


APP_VERSION = "1.3.10"
GITHUB_URL = "https://github.com/simpIeguy/english-file-local-player"

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# ``EF_DATA_DIR`` lets tests (and portable installs) relocate the writable
# state without touching the real ``./data`` directory.
_ENV_DATA_DIR = os.environ.get("EF_DATA_DIR")
DATA_DIR = Path(_ENV_DATA_DIR) if _ENV_DATA_DIR else (PROJECT_ROOT / "data")
MANIFESTS_DIR = DATA_DIR / "manifests"
APP_SETTINGS_PATH = DATA_DIR / "app_settings.json"
# Synchronize short publication and snapshot reads, never the PDF scan itself.
LIBRARY_LOCK = threading.RLock()


def _as_existing_dir(value) -> Path | None:
    """Return ``Path(value)`` if it is an existing directory, else ``None``."""
    if value is None or not str(value).strip():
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


def source_root_override() -> Path | None:
    return _as_existing_dir(os.environ.get("EF_SOURCE_ROOT"))


def get_source_root() -> Path | None:
    """Resolve the library root, or ``None`` when it is not configured."""
    env = source_root_override()
    if env is not None:
        return env

    try:
        return _as_existing_dir(get_app_settings().get("source_root"))
    except SettingsReadError:
        return None


class SettingsReadError(Exception):
    """Existing settings must be recovered before another update."""


def get_app_settings() -> dict:
    """Only a missing settings file represents a fresh installation."""
    try:
        data = json.loads(APP_SETTINGS_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise SettingsReadError("Cannot read app_settings.json. Check access or restore a backup.") from exc
    if not isinstance(data, dict):
        raise SettingsReadError("Invalid app_settings.json. Restore a backup.")
    return data


_settings_lock = threading.RLock()


def set_app_settings(settings: dict) -> dict:
    """Persist a settings document, preserving unknown keys."""
    with _settings_lock:
        write_json(APP_SETTINGS_PATH, settings)
    return settings


def get_teacher_lock() -> bool:
    """Gate 14B: LAN Classroom teacher lock (hide keys from remote clients)."""
    try:
        return bool(get_app_settings().get("teacher_lock", False))
    except SettingsReadError:
        return True


def set_teacher_lock(enabled: bool) -> bool:
    """Persist the teacher-lock flag and return its new value."""
    with _settings_lock:
        settings = get_app_settings()
        settings["teacher_lock"] = bool(enabled)
        set_app_settings(settings)
        return bool(enabled)


def is_remote_setup_allowed() -> bool:
    """True when ``EF_ALLOW_REMOTE_SETUP`` explicitly allows remote setup without PIN."""
    raw = os.environ.get("EF_ALLOW_REMOTE_SETUP", "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def get_admin_pin() -> str:
    """Return the Admin PIN (``EF_ADMIN_PIN`` env var, else persisted 6-digit PIN).

    Generates and persists a cryptographically random 6-digit numeric PIN on
    first call if neither ``EF_ADMIN_PIN`` nor ``app_settings.json["admin_pin"]``
    is set.
    """
    env_pin = os.environ.get("EF_ADMIN_PIN", "").strip()
    if env_pin:
        return env_pin
    with _settings_lock:
        settings = get_app_settings()
        stored = str(settings.get("admin_pin") or "").strip()
        if stored:
            return stored
        pin = "%06d" % secrets.randbelow(1_000_000)
        settings["admin_pin"] = pin
        set_app_settings(settings)
        return pin


def ensure_admin_pin() -> str:
    """Ensure an Admin PIN exists (for LAN / headless NAS startup) and return it."""
    return get_admin_pin()


def set_source_root(path) -> Path:
    """Persist ``path`` as the library root in ``data/app_settings.json``."""
    global SOURCE_ROOT
    target = Path(str(path)).expanduser()
    override = source_root_override()
    if override is not None and override.resolve() != target.resolve():
        raise ValueError("EF_SOURCE_ROOT selects a different library.")
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    with _settings_lock:
        settings = get_app_settings()
        settings["source_root"] = str(target)
        set_app_settings(settings)
        SOURCE_ROOT = target
        return target


def snapshot_source_root() -> dict:
    """Capture the persisted ``source_root`` state before a publication commit."""
    with _settings_lock:
        settings_existed = APP_SETTINGS_PATH.is_file()
        settings = get_app_settings()
        return {
            "settings_existed": settings_existed,
            "had_source_root": "source_root" in settings,
            "prev_source_root": settings.get("source_root"),
        }


def restore_source_root_snapshot(snapshot: dict | None) -> None:
    """Restore ``source_root`` from ``snapshot`` while preserving other settings."""
    global SOURCE_ROOT
    if not isinstance(snapshot, dict):
        return
    with _settings_lock:
        current = get_app_settings()
        if snapshot.get("had_source_root"):
            prev = snapshot.get("prev_source_root")
            if current.get("source_root") != prev:
                current["source_root"] = prev
                set_app_settings(current)
        elif "source_root" in current:
            current.pop("source_root", None)
            if not current and not snapshot.get("settings_existed"):
                APP_SETTINGS_PATH.unlink(missing_ok=True)
            else:
                set_app_settings(current)
        SOURCE_ROOT = get_source_root()


# Backwards-compatible snapshot for the older modules/tests that still import
# ``SOURCE_ROOT`` directly.  New code should call :func:`get_source_root`, which
# re-reads the environment and settings on every call.
SOURCE_ROOT = get_source_root()


# ---------------------------------------------------------------------------
# Gate 14A (v1.3.0): optional LAN mode
# ---------------------------------------------------------------------------
# ``EF_HOST`` is the address uvicorn binds to.  The default is loopback-only;
# setting ``EF_HOST=0.0.0.0`` (or any non-loopback address) turns on LAN mode,
# where every student in the classroom opens the teacher's PC by IP.
EF_HOST = os.environ.get("EF_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.environ.get("EF_PORT", "8765"))

_LOOPBACK_NAMES = {"localhost", "localhost.localdomain"}


def is_lan_mode(host: str | None = None) -> bool:
    """True when ``host`` is not a loopback address (i.e. LAN mode is on).

    ``0.0.0.0`` / ``::`` (bind all interfaces) and any explicit LAN address
    count as LAN mode.  Anything that cannot be parsed, and the loopback names,
    count as local-only.
    """
    value = (host if host is not None else EF_HOST) or ""
    value = str(value).strip()
    if not value:
        return False
    if value.lower() in _LOOPBACK_NAMES:
        return False
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    return bool(ip.is_unspecified or not ip.is_loopback)


def local_ipv4_addresses() -> list[str]:
    """Best-effort list of this computer's LAN IPv4 addresses (no network I/O)."""
    found: set[str] = set()
    try:
        hostname = socket.gethostname()
    except OSError:
        hostname = ""
    if hostname:
        try:
            for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
                found.add(str(info[4][0]))
        except OSError:
            pass
        try:
            _, _, addresses = socket.gethostbyname_ex(hostname)
            found.update(str(a) for a in addresses)
        except OSError:
            pass

    out: list[str] = []
    for raw in sorted(found):
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            continue
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
            continue
        if raw not in out:
            out.append(raw)
    return out


def lan_urls(host: str | None = None, port: int | None = None) -> list[str]:
    """``http://192.168.x.x:8765`` URLs to dictate to the class, or ``[]``."""
    if not is_lan_mode(host):
        return []
    actual_port = int(port if port is not None else DEFAULT_PORT)
    return ["http://%s:%d" % (ip, actual_port) for ip in local_ipv4_addresses()]
