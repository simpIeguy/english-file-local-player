"""Gate 4A: FastAPI app for the English File local player.

Adds SQLite-backed user state (per-book last page + calibration offset),
SVG annotation strokes and media click-pins on top of the Gate 3 renderer.

Everything the API exposes from ``SOURCE_ROOT`` is validated with
``Path.resolve().is_relative_to(SOURCE_ROOT.resolve())`` first, so no request
can escape the strictly read-only source tree.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path
from time import perf_counter
from typing import Literal

try:
    from .json_files import read_index
except ImportError:  # standalone scripts
    from json_files import read_index


from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

try:  # works with `python -m uvicorn src.server:app`
    from .config import (
        APP_VERSION,
        DATA_DIR,
        GITHUB_URL,
        MANIFESTS_DIR,
        LIBRARY_LOCK as _index_lock,
        SettingsReadError,
        EF_HOST,
        ensure_admin_pin,
        get_admin_pin,
        get_source_root,
        get_teacher_lock,
        is_lan_mode as _config_is_lan_mode,
        is_remote_setup_allowed,
        lan_urls as _config_lan_urls,
        set_source_root,
        source_root_override,
        set_teacher_lock,
    )
    from .textutil import clean_readable_text
    from . import book_search, db, pdf_renderer
except ImportError:  # pragma: no cover - fallback for direct execution
    from config import (  # type: ignore
        APP_VERSION,
        DATA_DIR,
        GITHUB_URL,
        MANIFESTS_DIR,
        LIBRARY_LOCK as _index_lock,
        SettingsReadError,
        EF_HOST,
        ensure_admin_pin,
        get_admin_pin,
        get_source_root,
        get_teacher_lock,
        is_lan_mode as _config_is_lan_mode,
        is_remote_setup_allowed,
        lan_urls as _config_lan_urls,
        set_source_root,
        source_root_override,
        set_teacher_lock,
    )
    from textutil import clean_readable_text  # type: ignore
    import db  # type: ignore
    import book_search
    import pdf_renderer  # type: ignore

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_ROOT / "web"
USER_CONFIG_PATH = DATA_DIR / "user_config.json"

_override_db = os.environ.get("EF_STATE_DB")
STATE_DB_PATH = Path(_override_db) if _override_db else (DATA_DIR / "user_state.db")

MEDIA_TYPES = {"mp3": "audio/mpeg", "mp4": "video/mp4", "vtt": "text/vtt"}
BOOK_KEYS = ("sb", "wb", "tg")
MEDIA_KINDS = ("audio", "video", "jump")

# Open the state database and migrate any Gate 3 offsets once at import time.
db.connect(STATE_DB_PATH)
db.migrate_offsets_from_config(USER_CONFIG_PATH)


# ---------------------------------------------------------------------------
# Gate 14A (v1.3.0): LAN mode + per-profile request context
# ---------------------------------------------------------------------------
# ``EF_HOST`` (imported from config) is the address uvicorn binds to.  When it
# is 0.0.0.0 / :: / a LAN IP the app runs in LAN mode and the library-setup
# endpoints are restricted to the host computer.
_LOCAL_CLIENT_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}
_LOCAL_ADDRESS_CACHE: dict = {"addresses": None}


def _host_ipv4_addresses() -> frozenset:
    """Every IPv4 address that belongs to this computer (cached once).

    A teacher who opens ``http://192.168.100.5:8765`` on the machine that runs
    the server is still *local*: the request arrives from one of the host's own
    NIC addresses, not from loopback.  Without this the LAN Classroom lock
    would hide the answer keys from the teacher's own browser.
    """
    cached = _LOCAL_ADDRESS_CACHE.get("addresses")
    if cached is not None:
        return cached
    addresses = {"127.0.0.1"}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addresses.add(str(info[4][0]))
    except OSError:  # pragma: no cover - no DNS/hostname in a sandbox
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            addresses.add(str(ip))
    except OSError:  # pragma: no cover
        pass
    try:
        for info in socket.getaddrinfo(None, 0, socket.AF_INET):
            addresses.add(str(info[4][0]))
    except OSError:  # pragma: no cover
        pass
    cached = frozenset(addresses)
    _LOCAL_ADDRESS_CACHE["addresses"] = cached
    return cached


def reset_local_address_cache() -> None:
    """Forget the cached host addresses (used by the verification suite)."""
    _LOCAL_ADDRESS_CACHE["addresses"] = None


def is_lan_mode() -> bool:
    return _config_is_lan_mode(EF_HOST)


def lan_urls() -> list[str]:
    return _config_lan_urls(EF_HOST)


def is_local_client(request: Request) -> bool:
    """True for loopback *and* for the host's own LAN addresses.

    Gate 14F: the teacher may open the player through the LAN URL printed by
    ``Start_LAN_Server.bat`` (``http://192.168.x.x:8765``) on the same computer.
    That request comes from one of the host's own NIC addresses, so it must not
    be treated as a remote student.
    """
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client is not None else None
    if not host:
        return False
    host = str(host).strip()
    if host.lower().startswith("::ffff:"):  # IPv4-mapped IPv6 peer
        host = host[7:]
    if host in _LOCAL_CLIENT_HOSTS:
        return True
    return host in _host_ipv4_addresses()


def get_profile_id(request: Request) -> str:
    """Active profile for a request: ``X-EF-Profile`` header or ``?profile=``.

    Reads tolerate stale profile selections. Writes with an explicit deleted
    profile must never modify the default profile.
    """
    raw = ""
    try:
        raw = request.headers.get("X-EF-Profile") or ""
        if not raw:
            raw = request.query_params.get("profile") or ""
    except Exception:  # pragma: no cover - defensive
        raw = ""
    raw = str(raw).strip()
    if not raw:
        return db.DEFAULT_PROFILE_ID
    profile = db.ensure_profile(raw)
    if profile != raw and (request.method not in {"GET", "HEAD", "OPTIONS"}
                           or request.headers.get("X-EF-Require-Profile") == "1"):
        raise HTTPException(status_code=409, detail="Profile no longer exists. Select a profile.")
    return profile


_ADMIN_TOKENS: set[str] = set()
_ADMIN_TOKENS_LOCK = threading.Lock()


def _is_host_or_unlocked_admin(request: Request) -> bool:
    """Remote setup alone does not grant permission to erase user data."""
    if is_local_client(request):
        return True
    try:
        token = (request.headers.get("X-EF-Admin-Token") or "").strip()
    except Exception:  # pragma: no cover - defensive
        token = ""
    if not token or not token.isascii():
        return False
    with _ADMIN_TOKENS_LOCK:
        return any(secrets.compare_digest(token, t) for t in _ADMIN_TOKENS)


def is_admin_client(request: Request) -> bool:
    return is_remote_setup_allowed() or _is_host_or_unlocked_admin(request)


def _require_admin(request: Request) -> None:
    if not is_admin_client(request):
        raise HTTPException(
            status_code=403,
            detail="Library setup is allowed only from the host computer or with a valid Admin PIN",
        )


def _require_local(request: Request) -> None:
    _require_admin(request)

# --- background indexing state (Gate 6) ------------------------------------
_index_state = {
    "indexing": False,
    "current": 0,
    "total": 0,
    "level": "",
    "message": "",
    "last_error": None,
    "epoch": 1,
}


# ---------------------------------------------------------------------------
# Path helpers (all reads stay inside SOURCE_ROOT)
# ---------------------------------------------------------------------------
def _abs(path) -> Path:
    p = Path(path)
    return p if p.is_absolute() else (PROJECT_ROOT / p)


def _source_root() -> Path | None:
    """Resolved library root, or ``None`` while it is not configured."""
    root = get_source_root()
    return root.resolve() if root is not None else None


def _require_source_root() -> Path:
    root = _source_root()
    if root is None:
        raise HTTPException(status_code=409, detail="library folder is not configured")
    return root


def _safe_source_path(rel_path: str) -> Path:
    """Resolve ``rel_path`` against the library root, rejecting escapes."""
    root = _require_source_root()
    candidate = (root / rel_path).resolve()
    if not candidate.is_relative_to(root):
        raise HTTPException(status_code=400, detail="path outside source root")
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="file not found")
    return candidate


# ---------------------------------------------------------------------------
# Manifest access
# ---------------------------------------------------------------------------
def _manifest_path(level_id: str) -> Path:
    manifests = _abs(MANIFESTS_DIR)
    if level_id != os.path.basename(level_id) or level_id in (".", ".."):
        raise HTTPException(status_code=400, detail="invalid level id")
    return manifests / ("%s.json" % level_id)


def _ensure_publication_recovered(*, cleanup_stale_staging: bool = False) -> None:
    recovery_dir = _abs(MANIFESTS_DIR).parent / ".publish_recovery"
    if not cleanup_stale_staging and not recovery_dir.exists():
        return
    try:
        from . import indexer
    except ImportError:  # pragma: no cover - direct execution
        import indexer  # type: ignore
    indexer.recover_pending_publication(
        manifests_dir=_abs(MANIFESTS_DIR),
        cleanup_stale_staging=cleanup_stale_staging,
    )


def _load_manifest(level_id: str) -> dict:
    with _index_lock:
        _ensure_publication_recovered()
        path = _manifest_path(level_id)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="level not found")
        try:
            return read_index(path)
        except (OSError, ValueError) as exc:  # pragma: no cover - defensive
            raise HTTPException(status_code=500, detail="manifest unreadable") from exc


def _validate_target(level_id: str, book: str) -> None:
    if book not in BOOK_KEYS:
        raise HTTPException(status_code=400, detail="unknown book")
    _load_manifest(level_id)  # 404 when the level does not exist


def _decorate_units(manifest: dict, sb_offset) -> list:
    """Fill every unit's ``sb_page_start``.

    A calibrated ``sb_offset`` plus the TG-derived ``sb_printed_page_hint``
    wins when both are present; otherwise the manifest value is preserved
    (levels 01..04 carry an exact TOC-derived PDF page there) instead of being
    nulled.  ``wb_page_start`` always survives untouched via the dict copy.
    """
    units = []
    for unit in manifest.get("units", []):
        item = dict(unit)
        hint = unit.get("sb_printed_page_hint")
        if sb_offset is not None and hint is not None:
            item["sb_page_start"] = int(hint) + int(sb_offset)
        else:
            item["sb_page_start"] = unit.get("sb_page_start")
        units.append(item)
    return units


def _clean_unit(unit: dict) -> dict:
    item = dict(unit)
    for key in ("title", "sb_answer_key", "wb_answer_key"):
        if key in item and isinstance(item[key], str):
            item[key] = clean_readable_text(item[key])
    return item


def _visible_units(manifest, sb_offset, keys_hidden):
    units = [_clean_unit(u) for u in _decorate_units(manifest, sb_offset)]
    if keys_hidden:
        for unit in units:
            unit["sb_answer_key"] = None
            unit["wb_answer_key"] = None
    return units


def _jump_back_map(level_id: str, book: str = "sb") -> dict:
    """Gate 14G: ``{page: target_page}`` for the shipped *reverse* jump pins.

    A back-of-book Grammar Bank page carries a ``[↪ p.93]`` pin back to the unit
    it belongs to.  The client reads this synchronous map to keep the unit
    selector on that unit instead of falling through to the last unit of the
    level when the reader opens a bank page.
    """
    level = db.load_default_pins().get(level_id) or {}
    pages = level.get(book) or {}
    out = {}
    for page_str, pins in pages.items():
        try:
            page = int(page_str)
        except (TypeError, ValueError):
            continue
        targets = []
        for pin in pins or []:
            if pin.get("media_type") != "jump":
                continue
            media_id = str(pin.get("media_id", ""))
            if not media_id.startswith("p_"):
                continue
            try:
                target = int(media_id[2:])
            except ValueError:
                continue
            if target < page:
                targets.append(target)
        if targets:
            out[page_str] = min(targets)
    return out


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------
@asynccontextmanager
async def _lifespan(_app: FastAPI):
    with _index_lock:
        try:
            _ensure_publication_recovered(cleanup_stale_staging=True)
        except SettingsReadError as exc:
            print(str(exc), flush=True)
    if is_lan_mode():
        try:
            pin = ensure_admin_pin()
        except SettingsReadError as exc:
            print(str(exc), flush=True)
        else:
            print(
                "Admin PIN (Library Setup, Teacher Lock and profile deletion): %s" % pin,
                flush=True,
            )
        if is_remote_setup_allowed():
            print(
                "Remote setup allowed without PIN (EF_ALLOW_REMOTE_SETUP=1).",
                flush=True,
            )
    yield


app = FastAPI(title="English File Local Player", version=APP_VERSION, lifespan=_lifespan)


@app.exception_handler(SettingsReadError)
async def _settings_unavailable(request: Request, exc: SettingsReadError):
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(db.ProfileDeletedError)
async def _profile_deleted(request: Request, exc: db.ProfileDeletedError):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.middleware("http")
async def _no_stale_cache_headers(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "no-cache, must-revalidate")
    elif path.startswith("/api/") and "/books/" not in path and not path.startswith("/api/media/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


if WEB_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


_FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="7" fill="#2d6fd0"/>'
    '<text x="16" y="22" font-family="Segoe UI,Arial" font-size="15" '
    'font-weight="700" fill="#ffffff" text-anchor="middle">EF</text></svg>'
)


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    return Response(content=_FAVICON_SVG, media_type="image/svg+xml")


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    index_file = WEB_DIR / "index.html"
    if not index_file.is_file():
        raise HTTPException(status_code=500, detail="web/index.html not found")
    return HTMLResponse(index_file.read_text(encoding="utf-8"))


@app.get("/api/levels")
def list_levels() -> list:
    with _index_lock:
        _ensure_publication_recovered()
        manifests = _abs(MANIFESTS_DIR)
        levels = []
        if manifests.is_dir():
            for path in sorted(manifests.glob("*.json")):
                try:
                    m = read_index(path)
                except (OSError, ValueError):
                    continue
                levels.append(
                    {
                        "level_id": m.get("level_id", path.stem),
                        "display_name": m.get("display_name", path.stem),
                        "folder_name": m.get("folder_name"),
                        "books": m.get("books", {}),
                        "counts": {
                            "units": len(m.get("units", [])),
                            "audio": len(m.get("audio", [])),
                            "video": len(m.get("video", [])),
                        },
                    }
                )
    levels.sort(key=lambda x: x["level_id"])
    return levels


@app.get("/api/levels/{level_id}")
def get_level(level_id: str, request: Request) -> dict:
    profile_id = get_profile_id(request)
    manifest = _load_manifest(level_id)
    book_state = db.get_level_book_state(level_id, profile_id=profile_id)
    sb_offset = book_state["sb"]["page_offset"]

    result = dict(manifest)
    keys_hidden = bool(get_teacher_lock() and not is_local_client(request))
    result["units"] = _visible_units(manifest, sb_offset, keys_hidden)
    result["audio"] = [
        {**a, "transcript": clean_readable_text(a.get("transcript"))}
        for a in manifest.get("audio", [])
    ]
    result["book_state"] = book_state
    result["keys_hidden"] = keys_hidden
    result["jump_back"] = _jump_back_map(level_id, "sb")
    result["offsets"] = {
        b: st["page_offset"] for b, st in book_state.items() if st["page_offset"] is not None
    }
    return result


# ---------------------------------------------------------------------------
# Per-book page state
# ---------------------------------------------------------------------------
class LastPageBody(BaseModel):
    last_page: int


@app.put("/api/state/{level_id}/{book}/page")
def put_last_page(level_id: str, book: str, body: LastPageBody, request: Request) -> dict:
    _validate_target(level_id, book)
    profile_id = get_profile_id(request)
    page = max(1, int(body.last_page))
    state = db.set_last_page(level_id, book, page, profile_id=profile_id)
    return {"level_id": level_id, "book": book, **(state or {"last_page": page, "page_offset": None})}


# ---------------------------------------------------------------------------
# Calibration
# ---------------------------------------------------------------------------
class CalibrateBody(BaseModel):
    book: str = "sb"
    unit_id: str
    pdf_page: int


@app.post("/api/levels/{level_id}/calibrate")
def calibrate(level_id: str, body: CalibrateBody, request: Request) -> dict:
    if body.book not in BOOK_KEYS:
        raise HTTPException(status_code=400, detail="unknown book")
    profile_id = get_profile_id(request)
    manifest = _load_manifest(level_id)
    unit = next(
        (u for u in manifest.get("units", []) if u.get("unit_id") == body.unit_id),
        None,
    )
    if unit is None:
        raise HTTPException(status_code=404, detail="unit not found")
    hint = unit.get("sb_printed_page_hint")
    if hint is None:
        raise HTTPException(status_code=400, detail="unit has no printed page hint")

    offset = int(body.pdf_page) - int(hint)
    db.set_page_offset(level_id, body.book, offset, profile_id=profile_id)

    book_state = db.get_level_book_state(level_id, profile_id=profile_id)
    return {
        "level_id": level_id,
        "book": body.book,
        "unit_id": body.unit_id,
        "pdf_page": int(body.pdf_page),
        "printed_page_hint": int(hint),
        "offset": offset,
        "book_state": book_state,
        "units": _visible_units(manifest, book_state["sb"]["page_offset"],
                                get_teacher_lock() and not is_local_client(request)),
    }


# ---------------------------------------------------------------------------
# Page rendering
# ---------------------------------------------------------------------------
def _book_page_path(level_id: str, book: str, request: Request):
    if book not in BOOK_KEYS:
        raise HTTPException(status_code=400, detail="unknown book")
    # Gate 14B: the Teacher's Guide itself is part of the lock.
    if book == "tg" and get_teacher_lock() and not is_local_client(request):
        raise HTTPException(
            status_code=403,
            detail="Teacher's Guide is hidden in LAN Classroom mode",
        )
    with _index_lock:
        manifest = _load_manifest(level_id)
        info = (manifest.get("books") or {}).get(book)
        if not info or not info.get("rel_path"):
            raise HTTPException(status_code=404, detail="book not available")
        return _safe_source_path(info["rel_path"])


@app.get("/api/levels/{level_id}/books/{book}/page/{page_num}")
def book_page(
    level_id: str,
    book: str,
    page_num: int,
    request: Request,
    scale: float = Query(default=pdf_renderer.DEFAULT_SCALE),
) -> Response:
    started = perf_counter()
    pdf_path = _book_page_path(level_id, book, request)
    timings = {"book_lookup": (perf_counter() - started) * 1000}
    try:
        data = pdf_renderer.render_page_jpeg(pdf_path, page_num, scale, timings=timings)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(
        content=data,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "no-store" if book == "tg" else "private, max-age=3600",
            "Server-Timing": ", ".join(f"{key};dur={ms:.3f}" for key, ms in timings.items()),
        },
    )


@app.get("/api/levels/{level_id}/books/{book}/page/{page_num}/text")
def book_page_text(level_id: str, book: str, page_num: int, request: Request) -> JSONResponse:
    pdf_path = _book_page_path(level_id, book, request)
    try:
        text = pdf_renderer.page_text(pdf_path, page_num)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return JSONResponse(text, headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# SVG annotations
# ---------------------------------------------------------------------------
class StrokesBody(BaseModel):
    strokes: list
    base_revision: str | None = None


class LiveCommand(BaseModel):
    action: Literal["start", "update", "stop"]
    token: str = Field(default="", max_length=128)
    level_id: str = ""
    book: Literal["sb", "wb"] | None = None
    page: int = Field(default=1, ge=1)
    epoch: int | None = None


# A single teacher tab owns the session. Library changes and missed heartbeats
# invalidate it without storing a token, profile or shared page on disk.
_live_session = {}


def _expire_live():
    if (_live_session.get("expires", 0) <= perf_counter()
            or _live_session.get("epoch") != _index_state["epoch"]
            or _index_state["indexing"]):
        _live_session.clear()


@app.post("/api/live")
def publish_live(body: LiveCommand, request: Request):
    if not is_lan_mode() or not is_local_client(request) or request.headers.get("X-EF-Live") != "control":
        raise HTTPException(403, "Sharing requires the LAN host")
    with _index_lock:
        _expire_live()
        if body.action == "start":
            if _live_session:
                raise HTTPException(409, "Another tab is sharing")
            token = secrets.token_urlsafe(24)
        else:
            if not _live_session or not secrets.compare_digest(body.token.encode(), _live_session["token"].encode()):
                raise HTTPException(409, "Sharing ended")
            if body.action == "stop":
                _live_session.clear()
                return {"active": False}
            token = body.token
        if body.epoch != _index_state["epoch"] or _index_state["indexing"]:
            raise HTTPException(409, "Library changed")
        profile = get_profile_id(request)
        if _live_session and profile != _live_session["profile"]:
            _live_session.clear()
            raise HTTPException(409, "Profile changed")
        if not body.book or not body.level_id:
            raise HTTPException(422, "Select a book")
        info = (_load_manifest(body.level_id).get("books") or {}).get(body.book) or {}
        if body.page > (info.get("pages") or 0):
            raise HTTPException(422, "Page unavailable")
        _live_session.update(token=token, profile=profile, expires=perf_counter() + 12,
                             level_id=body.level_id, book=body.book, page=body.page, epoch=body.epoch)
    return JSONResponse({"token": token}, headers={"Cache-Control": "no-store"})


@app.get("/api/live")
def follow_live():
    if not is_lan_mode():
        raise HTTPException(403, "LAN mode is disabled")
    result = {"active": False}
    with _index_lock:
        _expire_live()
        if _live_session and not db.get_profile(_live_session["profile"]):
            _live_session.clear()
        if _live_session:
            page = {k: _live_session[k] for k in ("level_id", "book", "page", "epoch")}
            masks = db.get_curtains(page["level_id"], page["book"], page["page"], _live_session["profile"])
            result = {"active": True, **page, "curtains": [
                {k: item[k] for k in ("x", "y", "w", "h")}
                for item in masks["items"] if not item["open"]
            ]}
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


class PlanPage(BaseModel):
    kind: Literal["page"]
    book: Literal["sb", "wb", "tg"]
    page: int = Field(ge=1)


class PlanMedia(BaseModel):
    kind: Literal["audio", "video"]
    id: str = Field(min_length=1, max_length=512)


class PlanQuestion(BaseModel):
    kind: Literal["question"]
    question: str = Field(min_length=1, max_length=500)
    answer: str = Field(default="", max_length=500)


class PlanBody(BaseModel):
    items: list[PlanPage | PlanMedia | PlanQuestion]
    base_revision: int = Field(ge=0, lt=2**53)


@app.get("/api/plan/{level_id}")
def get_plan(level_id: str, request: Request):
    if not is_local_client(request):
        raise HTTPException(403, "Lesson plans are local only")
    _load_manifest(level_id)
    return JSONResponse({**db.get_plan(get_profile_id(request), level_id), "editable": True},
                        headers={"Cache-Control": "no-store"})


@app.put("/api/plan/{level_id}")
def put_plan(level_id: str, request: Request, body: PlanBody):
    if not is_local_client(request):
        raise HTTPException(403, "Lesson plans are local only")
    manifest = _load_manifest(level_id)
    if len(body.items) > 60:
        raise HTTPException(422, "Maximum 60 steps")
    profile = get_profile_id(request)
    saved = db.get_plan(profile, level_id)
    if saved["revision"] != body.base_revision:
        raise HTTPException(409, "Plan changed on another device")
    for step in body.items:
        unavailable = None
        if isinstance(step, PlanPage):
            info = (manifest.get("books") or {}).get(step.book) or {}
            if step.page > (info.get("pages") or 0):
                unavailable = "Page unavailable"
        elif isinstance(step, PlanMedia):
            if not any(
                item.get("id") == step.id
                or (step.kind == "video" and item.get("subtitle_edition", {}).get("id") == step.id)
                for item in manifest.get(step.kind, [])
            ):
                unavailable = "Media unavailable"
        elif not step.question.strip():
            raise HTTPException(422, "Enter a question")
        if unavailable:
            # A library change may orphan existing steps. Retain at most the saved count.
            if dict(step) not in saved["items"]:
                raise HTTPException(422, unavailable)
            saved["items"].remove(dict(step))
    items = [dict(step) for step in body.items]
    if not db.save_plan(profile, level_id, items, body.base_revision):
        raise HTTPException(409, "Plan changed on another device")
    return {"items": items, "revision": body.base_revision + 1, "editable": True}


class WordBody(BaseModel):
    term: str = Field(min_length=1, max_length=160)
    meaning: str = Field(default="", max_length=1000)


class WordEditBody(WordBody):
    base_revision: int = Field(ge=1, lt=2**53)


@app.get("/api/vocabulary")
def vocabulary(request: Request):
    return JSONResponse({"items": db.list_vocabulary(get_profile_id(request))},
                        headers={"Cache-Control": "no-store"})


@app.post("/api/vocabulary")
def add_word(body: WordBody, request: Request):
    if not body.term.strip():
        raise HTTPException(422, "Enter a word or phrase")
    return db.save_word(get_profile_id(request), body.term.strip(), body.meaning.strip())


@app.put("/api/vocabulary/{word_id}")
def edit_word(word_id: str, body: WordEditBody, request: Request):
    if not body.term.strip():
        raise HTTPException(422, "Enter a word or phrase")
    word = db.save_word(get_profile_id(request), body.term.strip(), body.meaning.strip(),
                        word_id=word_id, base_revision=body.base_revision)
    if word is None:
        raise HTTPException(409, "Entry changed or deleted")
    return word


@app.delete("/api/vocabulary/{word_id}")
def delete_word(word_id: str, request: Request, base_revision: int = Query(ge=1, lt=2**53)):
    if not db.delete_word(get_profile_id(request), word_id, base_revision):
        raise HTTPException(409, "Entry changed or deleted")
    return {"ok": True}


class LevelSearchBody(BaseModel):
    query: str = Field(min_length=1, max_length=160)
    epoch: int


@app.post("/api/levels/{level_id}/search")
def search_level(level_id: str, body: LevelSearchBody, request: Request):
    needle = " ".join(body.query.split()).casefold()
    if not needle:
        raise HTTPException(422, "Enter search text")
    with _index_lock:
        if body.epoch != _index_state["epoch"]:
            raise HTTPException(409, "Library changed")
        books = _load_manifest(level_id)["books"]
        paths = {}
        for book in ("sb", "wb", "tg"):
            if not books.get(book):
                continue
            if book == "tg" and get_teacher_lock() and not is_local_client(request):
                continue
            paths[book] = _book_page_path(level_id, book, request)
    result = {}
    stamps = {}
    try:
        for book, path in paths.items():
            stamps[book], pages = book_search.pages(
                _abs(MANIFESTS_DIR).parent / "search", level_id, book, path)
            result[book] = book_search.search(pages, needle, 101)
        with _index_lock:
            if body.epoch != _index_state["epoch"] or any(
                book_search.signature(path) != stamps[key] for key, path in paths.items()
            ):
                raise HTTPException(409, "Library changed")
            if get_teacher_lock() and not is_local_client(request):
                result.pop("tg", None)
    except (OSError, ValueError, RuntimeError) as exc:
        raise HTTPException(409, "Book unavailable. Refresh the library.") from exc
    return JSONResponse({"books": result}, headers={"Cache-Control": "no-store"})


class BookSearchBody(LevelSearchBody):
    start: int = Field(ge=1)


@app.post("/api/levels/{level_id}/books/{book}/search")
def search_book(level_id: str, book: str, body: BookSearchBody, request: Request):
    """Scan a small batch using the same permissions and line order as text selection."""
    needle = " ".join(body.query.split()).casefold()
    if not needle:
        raise HTTPException(422, "Enter search text")
    with _index_lock:
        if body.epoch != _index_state["epoch"]:
            raise HTTPException(409, "Library changed")
        path = _book_page_path(level_id, book, request)
        total = _load_manifest(level_id)["books"][book].get("pages") or 0
    hits = []
    restricted = False
    text_pages = 0
    stop = min(total + 1, body.start + 8)
    for page in range(body.start, stop):
        try:
            text = pdf_renderer.search_text(path, page)
        except (ValueError, RuntimeError, OSError) as exc:
            raise HTTPException(409, "Book unavailable. Refresh the library.") from exc
        if text is None:
            restricted = True
            break
        if text:
            text_pages += 1
        pos = text.casefold().find(needle)
        if pos >= 0:
            left, right = max(0, pos - 45), pos + len(needle) + 60
            snippet = ("…" if left else "") + text[left:right] + ("…" if right < len(text) else "")
            hits.append({"page": page, "snippet": snippet})
    with _index_lock:
        if body.epoch != _index_state["epoch"]:
            raise HTTPException(409, "Library changed")
        if book == "tg" and get_teacher_lock() and not is_local_client(request):
            raise HTTPException(403, "Teacher Lock is enabled")
    return JSONResponse({
        "hits": hits, "next": stop if not restricted and stop <= total else None,
        "restricted": restricted, "text_pages": text_pages,
    }, headers={"Cache-Control": "no-store"})


class Curtain(BaseModel):
    x: float = Field(ge=0, lt=1)
    y: float = Field(ge=0, lt=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)
    open: bool = False


class CurtainsBody(BaseModel):
    items: list[Curtain]
    base_revision: int = Field(ge=0, lt=2**53)


def _curtain_access(level_id, book, page, request):
    locked = get_teacher_lock() and not is_local_client(request)
    if locked and (book == "tg" or request.method == "PUT"):
        raise HTTPException(403, "Teacher Lock is enabled")
    if book not in BOOK_KEYS:
        raise HTTPException(400, "unknown book")
    info = (_load_manifest(level_id).get("books") or {}).get(book) or {}
    if not 1 <= page <= (info.get("pages") or 0):
        raise HTTPException(404, "page not available")
    return not locked


@app.get("/api/curtains/{level_id}/{book}/{page}")
def get_curtains(level_id: str, book: str, page: int, request: Request):
    editable = _curtain_access(level_id, book, page, request)
    return {**db.get_curtains(level_id, book, page, get_profile_id(request)), "editable": editable}


@app.put("/api/curtains/{level_id}/{book}/{page}")
def put_curtains(level_id: str, book: str, page: int, body: CurtainsBody, request: Request):
    _curtain_access(level_id, book, page, request)
    if len(body.items) > 64 or any(c.x + c.w > 1 or c.y + c.h > 1 for c in body.items):
        raise HTTPException(422, "Invalid curtain count or bounds")
    items = [dict(c) for c in body.items]
    if not db.save_curtains(level_id, book, page, get_profile_id(request), items, body.base_revision):
        raise HTTPException(409, "Curtains changed on another device")
    return {"items": items, "revision": body.base_revision + 1, "editable": True}


@app.get("/api/annotations/{level_id}/{book}/{page}")
def get_annotations(level_id: str, book: str, page: int, request: Request) -> dict:
    _validate_target(level_id, book)
    profile_id = get_profile_id(request)
    try:
        state = db.get_strokes_state(level_id, book, page, profile_id=profile_id)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=500, detail="Stored drawing could not be read") from exc
    return state


@app.put("/api/annotations/{level_id}/{book}/{page}")
def put_annotations(level_id: str, book: str, page: int, body: StrokesBody,
                    request: Request) -> dict:
    _validate_target(level_id, book)
    profile_id = get_profile_id(request)
    try:
        saved = db.set_strokes_state(
            level_id, book, page, body.strokes,
            profile_id=profile_id, base_revision=body.base_revision,
        )
    except db.AnnotationConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "annotation_conflict",
                "message": "Another device saved newer annotations on this page.",
                "server_strokes": exc.server_strokes,
                "server_revision": exc.server_revision,
                "updated_at": exc.updated_at,
            },
        ) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=500, detail="Stored drawing could not be read") from exc
    return {
        "ok": True,
        "count": saved["count"],
        "strokes": body.strokes,
        "revision": saved["revision"],
        "updated_at": saved["updated_at"],
    }


# ---------------------------------------------------------------------------
# Click-pins
# ---------------------------------------------------------------------------
class PinBody(BaseModel):
    level_id: str
    book: str
    page: int
    x: float
    y: float
    media_type: str
    media_id: str
    label: str | None = None


@app.get("/api/pins/{level_id}/{book}/{page}")
def get_pins(level_id: str, book: str, page: int, request: Request) -> dict:
    _validate_target(level_id, book)
    profile_id = get_profile_id(request)
    # Gate 10B: the first pins request for a level imports the auto-detected
    # default pins from ./src/default_pins.json into the regular ``pins`` table
    # (idempotent, and it never duplicates a media id already on the page).
    # Gate 14A: seeded separately for every profile.
    db.ensure_default_pins(level_id, profile_id=profile_id)
    return {"pins": db.list_pins(level_id, book, page, profile_id=profile_id)}


@app.post("/api/pins/reset/{level_id}/{book}/{page}")
def reset_pins(level_id: str, book: str, page: int, request: Request) -> dict:
    """Restore the auto-detected default pins of one page (Gate 10B)."""
    _validate_target(level_id, book)
    profile_id = get_profile_id(request)
    try:
        inserted = db.reset_default_pins(level_id, book, page, profile_id=profile_id)
    except (OSError, ValueError, TypeError, OverflowError) as exc:
        raise HTTPException(status_code=500, detail="Default pins could not be loaded") from exc
    return {
        "reset": True,
        "count": inserted,
        "level_id": level_id,
        "book": book,
        "page": int(page),
        "pins": db.list_pins(level_id, book, page, profile_id=profile_id),
    }


@app.post("/api/pins")
def post_pin(body: PinBody, request: Request) -> dict:
    _validate_target(body.level_id, body.book)
    if body.media_type not in MEDIA_KINDS:
        raise HTTPException(
            status_code=400,
            detail="media_type must be 'audio', 'video' or 'jump'",
        )
    profile_id = get_profile_id(request)
    x = min(1.0, max(0.0, float(body.x)))
    y = min(1.0, max(0.0, float(body.y)))
    return db.create_pin(
        body.level_id, body.book, body.page, x, y,
        body.media_type, body.media_id, body.label, profile_id=profile_id,
    )


@app.post("/api/pins/restore/{level_id}/{book}/{page}")
def restore_pins(level_id: str, book: str, page: int, request: Request) -> dict:
    _validate_target(level_id, book)
    return {"pins": db.restore_default_pins(level_id, book, page, get_profile_id(request))}


@app.delete("/api/pins/{pin_id}")
def delete_pin(pin_id: int, request: Request) -> dict:
    profile_id = get_profile_id(request)
    if not db.delete_pin(pin_id, profile_id=profile_id):
        raise HTTPException(status_code=404, detail="pin not found")
    return {"deleted": True, "id": pin_id}


class PinMoveBody(BaseModel):
    x: float
    y: float


@app.put("/api/pins/{pin_id}")
def move_pin(pin_id: int, body: PinMoveBody, request: Request) -> dict:
    """Drag a pin to a new page-relative position (Gate 6B #5)."""
    profile_id = get_profile_id(request)
    updated = db.update_pin(pin_id, body.x, body.y, profile_id=profile_id)
    if updated is None:
        raise HTTPException(status_code=404, detail="pin not found")
    return updated


# ---------------------------------------------------------------------------
# Text boxes (typed answers placed directly on a page)
# ---------------------------------------------------------------------------
FONT_SIZES = ("S", "M", "L")


class TextBoxCreate(BaseModel):
    level_id: str
    book: str
    page: int
    x: float
    y: float
    text: str = ""
    color: str | None = None
    font_size: str | None = None


class TextBoxUpdate(BaseModel):
    x: float
    y: float
    text: str = ""
    color: str | None = None
    font_size: str | None = None


def _valid_font_size(value):
    if value is None:
        return None
    return value if value in FONT_SIZES else "M"


@app.get("/api/textboxes/{level_id}/{book}/{page}")
def get_text_boxes(level_id: str, book: str, page: int, request: Request) -> dict:
    _validate_target(level_id, book)
    profile_id = get_profile_id(request)
    return {"textboxes": db.list_text_boxes(level_id, book, page, profile_id=profile_id)}


@app.post("/api/textboxes")
def post_text_box(body: TextBoxCreate, request: Request) -> dict:
    _validate_target(body.level_id, body.book)
    profile_id = get_profile_id(request)
    return db.create_text_box(
        body.level_id, body.book, body.page,
        min(1.0, max(0.0, float(body.x))),
        min(1.0, max(0.0, float(body.y))),
        body.text or "",
        body.color,
        _valid_font_size(body.font_size),
        profile_id=profile_id,
    )


@app.put("/api/textboxes/{box_id}")
def put_text_box(box_id: int, body: TextBoxUpdate, request: Request) -> dict:
    profile_id = get_profile_id(request)
    box = db.get_text_box(box_id, profile_id=profile_id)
    if box is None:
        raise HTTPException(status_code=404, detail="text box not found")
    _validate_target(box["level_id"], box["book"])
    updated = db.update_text_box(
        box_id,
        min(1.0, max(0.0, float(body.x))),
        min(1.0, max(0.0, float(body.y))),
        body.text or "",
        body.color,
        _valid_font_size(body.font_size),
        profile_id=profile_id,
    )
    if updated is None:  # pragma: no cover - race
        raise HTTPException(status_code=404, detail="text box not found")
    return updated


@app.delete("/api/textboxes/{box_id}")
def delete_text_box(box_id: int, request: Request) -> dict:
    profile_id = get_profile_id(request)
    if not db.delete_text_box(box_id, profile_id=profile_id):
        raise HTTPException(status_code=404, detail="text box not found")
    return {"deleted": True, "id": box_id}


@app.delete("/api/textboxes/{level_id}/{book}/{page}")
def delete_text_boxes_page(level_id: str, book: str, page: int,
                           request: Request) -> dict:
    """Clear every text box on a page (Gate 6B #4: Clear Page)."""
    _validate_target(level_id, book)
    profile_id = get_profile_id(request)
    count = db.delete_text_boxes_page(level_id, book, page, profile_id=profile_id)
    return {"deleted": count, "level_id": level_id, "book": book, "page": int(page)}


# ---------------------------------------------------------------------------
# Profiles + global bookmarks (Gate 14A, v1.3.0)
# ---------------------------------------------------------------------------
_LEVEL_NAME_CACHE: dict[str, str] = {}


def _level_display_name(level_id: str) -> str:
    with _index_lock:
        _ensure_publication_recovered()
        if level_id in _LEVEL_NAME_CACHE:
            return _LEVEL_NAME_CACHE[level_id]
        name = level_id
        try:
            if level_id == os.path.basename(level_id):
                path = _abs(MANIFESTS_DIR) / ("%s.json" % level_id)
                if path.is_file():
                    m = read_index(path)
                    name = m.get("display_name") or level_id
        except (OSError, ValueError):
            name = level_id
        _LEVEL_NAME_CACHE[level_id] = name
        return name


def _decorate_bookmark(bookmark: dict) -> dict:
    item = dict(bookmark)
    item["level_display_name"] = _level_display_name(item.get("level_id", ""))
    return item


class ProfileBody(BaseModel):
    name: str = ""


@app.get("/api/profiles")
def list_profiles(request: Request) -> dict:
    return {
        "profiles": db.list_profiles(),
        "can_delete_profiles": _is_host_or_unlocked_admin(request),
        "lan_mode": is_lan_mode(),
        "active_profile": get_profile_id(request),
    }


@app.post("/api/profiles")
def create_profile(body: ProfileBody) -> dict:
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="profile name must not be empty")
    if len(name) > db.MAX_PROFILE_NAME_LEN:
        raise HTTPException(
            status_code=400,
            detail="profile name must be at most %d characters" % db.MAX_PROFILE_NAME_LEN,
        )
    try:
        return db.create_profile(name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/profiles/{profile_id}")
def delete_profile_route(profile_id: str, request: Request) -> dict:
    if not _is_host_or_unlocked_admin(request):
        raise HTTPException(status_code=403, detail="Only the host or a PIN-unlocked admin can delete profiles")
    try:
        removed = db.delete_profile(profile_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not removed:
        raise HTTPException(status_code=404, detail="profile not found")
    return {"deleted": True, "id": profile_id}


class BookmarkBody(BaseModel):
    level_id: str
    book: str = "sb"
    page: int
    unit_id: str | None = None
    title: str = ""
    note: str = ""


class BookmarkUpdate(BaseModel):
    title: str | None = None
    note: str | None = None


@app.get("/api/bookmarks")
def get_bookmarks(request: Request, q: str | None = Query(default=None),
                  level_id: str | None = Query(default=None)) -> dict:
    profile_id = get_profile_id(request)
    items = db.list_bookmarks(profile_id, q=q, level_id=level_id)
    with _index_lock:
        return {"bookmarks": [_decorate_bookmark(b) for b in items]}


@app.post("/api/bookmarks")
def post_bookmark(body: BookmarkBody, request: Request) -> dict:
    _validate_target(body.level_id, body.book)
    profile_id = get_profile_id(request)
    page = max(1, int(body.page))
    title = (body.title or "").strip()[:200] or ("p. %d" % page)
    note = (body.note or "")[:4000]
    unit_id = (body.unit_id or "").strip() or None
    created = db.create_bookmark(
        profile_id, body.level_id, body.book, page, unit_id, title, note
    )
    return _decorate_bookmark(created)


@app.put("/api/bookmarks/{bookmark_id}")
def put_bookmark(bookmark_id: int, body: BookmarkUpdate, request: Request) -> dict:
    profile_id = get_profile_id(request)
    if db.get_bookmark(bookmark_id, profile_id=profile_id) is None:
        raise HTTPException(status_code=404, detail="bookmark not found")
    title = None if body.title is None else (body.title.strip()[:200] or "Untitled")
    note = None if body.note is None else body.note[:4000]
    updated = db.update_bookmark(bookmark_id, profile_id=profile_id,
                                 title=title, note=note)
    if updated is None:  # pragma: no cover - race
        raise HTTPException(status_code=404, detail="bookmark not found")
    return _decorate_bookmark(updated)


@app.delete("/api/bookmarks/{bookmark_id}")
def delete_bookmark_route(bookmark_id: int, request: Request) -> dict:
    profile_id = get_profile_id(request)
    if not db.delete_bookmark(bookmark_id, profile_id=profile_id):
        raise HTTPException(status_code=404, detail="bookmark not found")
    return {"deleted": True, "id": bookmark_id}


# ---------------------------------------------------------------------------
# Library setup (Gate 6) — choose the folder + index it in the background
# ---------------------------------------------------------------------------
def _manifest_count() -> int:
    d = _abs(MANIFESTS_DIR)
    if not d.is_dir():
        return 0
    return sum(1 for _ in d.glob("*.json"))


def _progress_payload() -> dict:
    with _index_lock:
        return {
            "current": _index_state["current"],
            "total": _index_state["total"],
            "level": _index_state["level"],
            "message": _index_state["message"],
        }


@app.get("/api/setup/status")
def setup_status(request: Request) -> dict:
    # Gate 7: one atomic snapshot of the shared state so a background indexer
    # can never be observed half-updated (``_index_lock`` is re-entrant).
    with _index_lock:
        _ensure_publication_recovered()
        root = _source_root()
        manifest_count = _manifest_count()
        indexing = bool(_index_state["indexing"])
        last_error = _index_state["last_error"]
        progress = _progress_payload()
        library_epoch = int(_index_state.get("epoch", 1))
    lan_mode = is_lan_mode()
    local_client = is_local_client(request)
    return {
        "version": APP_VERSION,
        "github_url": GITHUB_URL,
        "source_root": str(root) if root is not None else None,
        "source_valid": bool(root is not None and root.is_dir()),
        "manifest_count": manifest_count,
        "indexing": indexing,
        "progress": progress,
        "last_error": last_error,
        "library_epoch": library_epoch,
        # Gate 14A: LAN-mode awareness for the UI.
        "lan_mode": lan_mode,
        "is_local_client": local_client,
        "is_admin": is_admin_client(request),
        "browse_gui_supported": local_client,
        "remote_setup_allowed": is_remote_setup_allowed(),
        "lan_urls": lan_urls() if lan_mode else [],
        # Gate 14B: LAN Classroom teacher lock.
        "teacher_lock": get_teacher_lock(),
    }


@app.get("/api/setup/diagnostics")
def database_diagnostics(request: Request) -> JSONResponse:
    if not is_local_client(request):
        raise HTTPException(403, "Database checks are available on the host only.")
    try:
        db.check_database()
    except (OSError, sqlite3.Error) as exc:
        raise HTTPException(500, "Database check failed.") from exc
    return JSONResponse({
        "database": "ok",
        "cache": pdf_renderer.cache_info(),
        "encoder": "Pillow" if pdf_renderer.Image is not None else "MuPDF",
    }, headers={"Cache-Control": "no-store"})


_backup_lock = threading.Lock()


@app.post("/api/setup/backup")
def create_database_backup(request: Request) -> dict:
    if not is_local_client(request) or request.headers.get("X-EF-Backup") != "create":
        raise HTTPException(403, "Start a backup from Library Setup on the host.")
    if not _backup_lock.acquire(blocking=False):
        raise HTTPException(409, "A database backup is already running.")
    try:
        directory = DATA_DIR.resolve() / "backups"
        root = _source_root()
        if directory.resolve() != directory or (root and directory.is_relative_to(root)):
            raise HTTPException(409, "Choose a data directory outside the library.")
        snapshot = db.backup_database(directory)
        return {"filename": snapshot.name}
    except (OSError, sqlite3.Error) as exc:
        raise HTTPException(500, "Could not create a verified database backup.") from exc
    finally:
        _backup_lock.release()


class AdminUnlockBody(BaseModel):
    pin: str = ""


@app.post("/api/setup/admin/unlock")
def setup_admin_unlock(body: AdminUnlockBody) -> dict:
    """Exchange the server's 6-digit Admin PIN for an in-memory session token."""
    entered = (body.pin or "").strip()
    expected = get_admin_pin()
    if not entered or not secrets.compare_digest(entered, expected):
        raise HTTPException(status_code=403, detail="Invalid Admin PIN")
    token = secrets.token_urlsafe(32)
    with _ADMIN_TOKENS_LOCK:
        _ADMIN_TOKENS.add(token)
    return {"ok": True, "token": token, "is_admin": True}


class TeacherLockBody(BaseModel):
    enabled: bool = False


@app.post("/api/setup/teacher_lock")
def setup_teacher_lock(body: TeacherLockBody, request: Request) -> dict:
    """Toggle the LAN Classroom answer-key lock (host computer or unlocked admin)."""
    _require_admin(request)
    value = set_teacher_lock(bool(body.enabled))
    return {"ok": True, "teacher_lock": value}


_BROWSE_SCRIPT = (
    "import tkinter as tk\n"
    "from tkinter import filedialog\n"
    "root = tk.Tk()\n"
    "root.withdraw()\n"
    "try:\n"
    "    root.attributes('-topmost', True)\n"
    "except Exception:\n"
    "    pass\n"
    "root.lift()\n"
    "root.focus_force()\n"
    "path = filedialog.askdirectory(parent=root, title='Select your English File 5th Edition folder')\n"
    "print(path or '')\n"
)

# Gate 8: the portable/embeddable Python ships without ``tkinter``.  On Windows
# fall back to the PowerShell ``FolderBrowserDialog`` (single-threaded, UTF-8
# console) so *Browse...* still works in the offline bundle and with Cyrillic
# paths.  Cancelling the dialog prints nothing and exits 0.
#
# Gate 12: a 1x1, fully transparent, TopMost owner form is shown first so the
# picker *always* pops up ABOVE the browser window instead of hiding behind it.
_PS_BROWSE_SCRIPT = (
    "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8\n"
    "Add-Type -AssemblyName System.Windows.Forms\n"
    "$owner = New-Object System.Windows.Forms.Form\n"
    "$owner.TopMost = $true\n"
    "$owner.StartPosition = 'CenterScreen'\n"
    "$owner.Width = 1; $owner.Height = 1; $owner.Opacity = 0\n"
    "$owner.ShowInTaskbar = $false\n"
    "$owner.Show(); $owner.Activate()\n"
    "$d = New-Object System.Windows.Forms.FolderBrowserDialog\n"
    "$d.Description = 'Select English File 5th Edition root folder'\n"
    "$d.ShowNewFolderButton = $false\n"
    "$res = $d.ShowDialog($owner)\n"
    "$owner.Close(); $owner.Dispose()\n"
    "if ($res -eq [System.Windows.Forms.DialogResult]::OK) "
    "{ Write-Output $d.SelectedPath }\n"
)


def _run_picker(argv, hide_console: bool = False) -> tuple[bool, str | None, bool]:
    """Run a folder-picker command and return ``(ok, chosen_path, timed_out)``.

    ``ok`` is True when the helper ran to completion (even if the user
    cancelled, in which case ``chosen_path`` is None).  ``ok`` is False when the
    helper could not start or exited non-zero (e.g. ``tkinter`` missing), which
    lets the caller try the next backend.  ``timed_out`` is True when the picker
    outlived ``timeout`` seconds; the child is then killed so it can never hang
    the request thread.
    """
    kwargs = {}
    if hide_console and sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            argv,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            # Gate 12: never let a stuck dialog freeze the endpoint forever.
            timeout=120,
            # Gate 7/8: force UTF-8 in the child so a Cyrillic folder path is not
            # mangled by a cp1251 system locale.
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
            **kwargs,
        )
    except subprocess.TimeoutExpired:
        # ``subprocess.run`` kills the child and reaps it before raising, so the
        # stuck dialog process is already gone here — the endpoint just reports
        # the timeout instead of hanging.
        return False, None, True
    except (OSError, subprocess.SubprocessError):
        return False, None, False
    if proc.returncode != 0:
        return False, None, False
    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    chosen = lines[-1] if lines else ""
    return True, (chosen or None), False


@app.post("/api/setup/browse")
def setup_browse(request: Request) -> dict:
    """Open the OS folder picker in a short-lived subprocess (best effort).

    Gate 14A/16: requires admin access; remote admins receive
    ``{"supported": false}`` so they use the Web Folder Picker instead of
    popping a GUI dialog on a headless server.

    Declared as a plain synchronous ``def`` on purpose: FastAPI then runs it in
    the threadpool, so the blocking ``subprocess.run`` can NEVER stall the async
    event loop (i.e. the website keeps responding while the dialog is open).

    Gate 8: try ``tkinter`` first (as before); the portable embeddable runtime
    has no ``tkinter``, so on Windows fall back to the PowerShell
    ``FolderBrowserDialog``.
    """
    _require_admin(request)
    if not is_local_client(request):
        return {"path": None, "supported": False}
    ok, chosen, timed_out = _run_picker([sys.executable, "-c", _BROWSE_SCRIPT])
    if timed_out:
        return {"path": None, "supported": True, "error": "timeout"}
    if ok:
        return {"path": chosen, "supported": True}

    if sys.platform == "win32":
        ok, chosen, timed_out = _run_picker(
            ["powershell", "-NoProfile", "-STA", "-Command", _PS_BROWSE_SCRIPT],
            hide_console=True,
        )
        if timed_out:
            return {"path": None, "supported": True, "error": "timeout"}
        if ok:
            return {"path": chosen, "supported": True}

    return {"path": None, "supported": False}


class ListDirsBody(BaseModel):
    path: str = ""


def _dir_has_levels(path: Path) -> bool:
    try:
        if _level_metas(path):
            return True
        try:
            from . import indexer
        except ImportError:  # pragma: no cover - direct execution
            import indexer  # type: ignore
        return bool(indexer.match_level_meta(path.name) and indexer._has_level_content(path))
    except OSError:
        return False


def _list_root_entries() -> list[dict]:
    items: list[dict] = []
    if sys.platform == "win32":
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            drive = Path(f"{letter}:\\")
            try:
                if drive.is_dir():
                    items.append({
                        "name": str(drive),
                        "path": str(drive),
                        "has_levels": _dir_has_levels(drive),
                    })
            except OSError:
                continue
        return items
    seen: set[str] = set()
    for p, label in ((Path("/"), "/"), (Path.home(), f"~ ({Path.home()})")):
        try:
            resolved = "/" if p == Path("/") else str(p.resolve())
            if resolved in seen or not p.is_dir():
                continue
            seen.add(resolved)
            items.append({
                "name": label,
                "path": resolved,
                "has_levels": _dir_has_levels(p),
            })
        except OSError:
            continue
    return items


@app.post("/api/setup/list_dirs")
def setup_list_dirs(body: ListDirsBody, request: Request) -> dict:
    """List server directories for the built-in Web Folder Picker (admin only)."""
    _require_admin(request)
    raw = (body.path or "").strip()
    if not raw:
        return {
            "path": "",
            "parent": None,
            "is_root": True,
            "has_levels": False,
            "dirs": _list_root_entries(),
        }
    target = Path(raw).expanduser()
    try:
        is_dir = target.is_dir()
    except OSError:
        is_dir = False
    if not is_dir:
        raise HTTPException(status_code=400, detail="folder does not exist: %s" % raw)
    try:
        resolved = target.resolve()
    except OSError:
        resolved = target
    parent = "" if resolved.parent == resolved else str(resolved.parent)
    try:
        entries = sorted(resolved.iterdir(), key=lambda p: p.name.lower())
    except OSError as exc:
        raise HTTPException(status_code=403, detail="cannot read folder: %s" % exc) from exc
    dirs: list[dict] = []
    for entry in entries:
        if entry.name.startswith("."):
            continue
        try:
            if not entry.is_dir():
                continue
        except OSError:
            continue
        dirs.append({
            "name": entry.name,
            "path": str(entry),
            "has_levels": _dir_has_levels(entry),
        })
        if len(dirs) >= 500:
            break
    return {
        "path": str(resolved),
        "parent": parent,
        "is_root": False,
        "has_levels": _dir_has_levels(resolved),
        "dirs": dirs,
    }


class SetupIndexBody(BaseModel):
    source_root: str


def _level_metas(root: Path):
    try:
        from . import indexer
    except ImportError:  # pragma: no cover - direct execution
        import indexer  # type: ignore
    return indexer.discover_levels(root)


def _resolve_library_root(selected: Path) -> dict | None:
    try:
        from . import indexer
    except ImportError:  # pragma: no cover - direct execution
        import indexer  # type: ignore
    return indexer.resolve_library_root(selected)


def _describe_unrecognized(selected: Path) -> str:
    try:
        from . import indexer
    except ImportError:  # pragma: no cover - direct execution
        import indexer  # type: ignore
    return indexer.describe_unrecognized_folder(selected)


def _progress_cb(step, total, name, status):
    with _index_lock:
        _index_state["current"] = step
        _index_state["total"] = total
        _index_state["level"] = name
        if status and status.startswith("indexing search"):
            _index_state["message"] = "Indexing %s (%d/%d) — %s..." % (name, step, total, status)
        else:
            _index_state["message"] = "Indexing %s (%d/%d)..." % (name, step, total)


def _run_index(root: Path, only_level_id: str | None = None) -> None:
    try:
        from . import indexer
    except ImportError:  # pragma: no cover - direct execution
        import indexer  # type: ignore

    def activate():
        # Called inside the same critical section as manifest replacement.
        with _index_lock:
            set_source_root(root)
            _LEVEL_NAME_CACHE.clear()
            _index_state["epoch"] += 1

    try:
        result = indexer.index_all_levels(
            root, progress_cb=_progress_cb, only_level_id=only_level_id,
            finalize=activate,
        )
        with _index_lock:
            _index_state["message"] = "Indexed %d level(s)." % len(result["indexed"])
    except Exception as exc:  # noqa: BLE001 - surface the reason to the UI
        with _index_lock:
            _index_state["last_error"] = str(exc)
            _index_state["message"] = "Indexing failed: %s" % exc
    finally:
        with _index_lock:
            _index_state["indexing"] = False


@app.post("/api/setup/index", status_code=202)
def setup_index(body: SetupIndexBody, request: Request) -> dict:
    # Gate 14A/16: only the host computer or an unlocked admin may point the
    # library at another folder or start a re-index.
    _require_admin(request)
    selected = Path(body.source_root).expanduser()
    if not selected.is_dir():
        raise HTTPException(status_code=400, detail="folder does not exist: %s" % selected)
    resolved = _resolve_library_root(selected)
    if resolved is None:
        raise HTTPException(
            status_code=400,
            detail=_describe_unrecognized(selected),
        )
    actual_root = resolved["source_root"]
    only_level_id = resolved["only_level_id"]
    override = source_root_override()
    if override is not None and override.resolve() != actual_root.resolve():
        raise HTTPException(status_code=409, detail="EF_SOURCE_ROOT selects a different library.")

    with _index_lock:
        if _index_state["indexing"]:
            return {"started": False, "indexing": True,
                    "message": "Indexing is already running."}
        _index_state.update(indexing=True, current=0, total=0, level="",
                            message="Starting...", last_error=None)
        threading.Thread(
            target=_run_index, args=(actual_root, only_level_id), daemon=True
        ).start()
    return {
        "started": True,
        "indexing": True,
        "source_root": str(actual_root),
        "only_level_id": only_level_id,
    }


# ---------------------------------------------------------------------------
# Media streaming
# ---------------------------------------------------------------------------
@app.get("/api/media/{rel_path:path}")
def media(rel_path: str) -> FileResponse:
    ext = Path(rel_path).suffix.lower().lstrip(".")
    if ext not in MEDIA_TYPES:
        raise HTTPException(status_code=400, detail="unsupported media type")
    with _index_lock:
        path = _safe_source_path(rel_path)
    return FileResponse(
        path,
        media_type=MEDIA_TYPES[ext],
        headers={"Cache-Control": "private, max-age=3600"},
    )
