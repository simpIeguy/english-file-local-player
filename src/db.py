"""SQLite storage for the local player (profiles, book state, annotations, pins).

A single connection is kept behind a re-entrant lock.  FastAPI runs the
synchronous endpoints in a worker thread pool, so the shared connection is
kept safe for concurrent requests.

Gate 14A (v1.3.0) adds **multi-profile** support.  Every user table carries a
``profile_id`` (``"default"`` for the pre-existing data) and the schema is
migrated in place, without ever dropping user rows:

    profiles(id, name, created_at)
    book_state(profile_id, level_id, book, last_page, page_offset)
    meta(key, value)
    annotations(profile_id, level_id, book, page, strokes_json, updated_at)
    pins(id, profile_id, level_id, book, page, x, y, media_type, media_id, label)
    text_boxes(id, profile_id, level_id, book, page, x, y, text, color, font_size)
    bookmarks(id, profile_id, level_id, book, page, unit_id, title, note, created_at)

The default pins (``default_pins.json``) are seeded **per profile**: the flag is
``seeded_default_pins:<profile_id>:<level_id>``.  For the ``default`` profile
the legacy ``seeded_default_pins:<level_id>`` flag is honoured as well, so an
already-seeded v1.2 database is toped up (idempotently) instead of duplicated.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import tempfile
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

try:
    from .json_files import read_index
except ImportError:  # standalone scripts
    from json_files import read_index


_LOCK = threading.RLock()
_CONN = None
_PATH = None

DEFAULT_PROFILE_ID = "default"
DEFAULT_PROFILE_NAME = "Default"
MAX_PROFILE_NAME_LEN = 40

# Gate 10B: auto-detected coordinates live next to this module.  Tests may point
# ``EF_DEFAULT_PINS`` at another file; otherwise ``./src/default_pins.json`` is
# used (and is copied into the portable bundle together with ``src/``).
DEFAULT_PINS_PATH = Path(__file__).resolve().parent / "default_pins.json"
DEFAULT_PIN_UPGRADES_PATH = DEFAULT_PINS_PATH.with_name("default_pin_upgrades.json")

# Gate 10C: five Student's Books (03, 05, 06, 07, 08) have no embedded table of
# contents, so the printed-page -> PDF-page offset was solved once by OCR and is
# stored in ``./src/default_offsets.json``.  When a database has never been
# calibrated for a level (``book_state.page_offset`` is NULL), that default is
# served instead, so all eight books are usable without pressing the ⌖ button.
DEFAULT_OFFSETS_PATH = Path(__file__).resolve().parent / "default_offsets.json"
_OFFSETS_CACHE = {"path": None, "mtime": None, "data": {}}

# Tables only.  Indexes are created by ``_create_indexes`` *after* the v1.2 ->
# v1.3 migration, because a composite index that mentions ``profile_id`` cannot
# be created while an old table still lacks that column.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS book_state (
    profile_id  TEXT    NOT NULL DEFAULT 'default',
    level_id    TEXT    NOT NULL,
    book        TEXT    NOT NULL,
    last_page   INTEGER NOT NULL DEFAULT 1,
    page_offset INTEGER,
    PRIMARY KEY (profile_id, level_id, book)
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS annotations (
    profile_id   TEXT    NOT NULL DEFAULT 'default',
    level_id     TEXT    NOT NULL,
    book         TEXT    NOT NULL,
    page         INTEGER NOT NULL,
    strokes_json TEXT    NOT NULL,
    updated_at   TEXT,
    PRIMARY KEY (profile_id, level_id, book, page)
);

CREATE TABLE IF NOT EXISTS lesson_plans (
    profile_id TEXT NOT NULL,
    level_id TEXT NOT NULL,
    items_json TEXT NOT NULL,
    revision INTEGER NOT NULL,
    PRIMARY KEY (profile_id, level_id)
);

CREATE TABLE IF NOT EXISTS vocabulary (
    id TEXT PRIMARY KEY,
    profile_id TEXT NOT NULL,
    term TEXT NOT NULL,
    meaning TEXT NOT NULL,
    revision INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS vocabulary_profile ON vocabulary(profile_id, term COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS curtains (
    profile_id TEXT NOT NULL,
    level_id TEXT NOT NULL,
    book TEXT NOT NULL,
    page INTEGER NOT NULL,
    items_json TEXT NOT NULL,
    revision INTEGER NOT NULL,
    PRIMARY KEY (profile_id, level_id, book, page)
);

CREATE TABLE IF NOT EXISTS pins (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id TEXT NOT NULL DEFAULT 'default',
    level_id   TEXT NOT NULL,
    book       TEXT NOT NULL,
    page       INTEGER NOT NULL,
    x          REAL NOT NULL,
    y          REAL NOT NULL,
    media_type TEXT NOT NULL,
    media_id   TEXT NOT NULL,
    label      TEXT
);

CREATE TABLE IF NOT EXISTS text_boxes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id TEXT NOT NULL DEFAULT 'default',
    level_id   TEXT NOT NULL,
    book       TEXT NOT NULL,
    page       INTEGER NOT NULL,
    x          REAL NOT NULL,
    y          REAL NOT NULL,
    text       TEXT NOT NULL DEFAULT '',
    color      TEXT,
    font_size  TEXT
);

CREATE TABLE IF NOT EXISTS bookmarks (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id TEXT NOT NULL DEFAULT 'default',
    level_id   TEXT NOT NULL,
    book       TEXT NOT NULL,
    page       INTEGER NOT NULL,
    unit_id    TEXT,
    title      TEXT NOT NULL,
    note       TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""

_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_book_state_profile
    ON book_state(profile_id, level_id, book);
CREATE INDEX IF NOT EXISTS idx_annotations_profile
    ON annotations(profile_id, level_id, book, page);
CREATE INDEX IF NOT EXISTS idx_pins_profile_page
    ON pins(profile_id, level_id, book, page);
CREATE INDEX IF NOT EXISTS idx_textboxes_profile_page
    ON text_boxes(profile_id, level_id, book, page);
CREATE INDEX IF NOT EXISTS idx_bookmarks_profile
    ON bookmarks(profile_id, level_id, book, page);
"""

# Gate 14A: old (v1.2) secondary indexes are replaced by the profile-aware ones.
_LEGACY_INDEXES = ("idx_pins_page", "idx_textboxes_page")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# connection + schema migration (Gate 14A)
# ---------------------------------------------------------------------------
def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {str(row[1]) for row in conn.execute("PRAGMA table_info(%s)" % table)}
    except sqlite3.DatabaseError:
        return set()


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    return column in _columns(conn, table)


def _rebuild_table(conn: sqlite3.Connection, table: str, columns_sql: str,
                   copy_sql: str) -> None:
    """Recreate ``table`` with a new PRIMARY KEY, keeping every old row.

    ``columns_sql`` is the body of the new ``CREATE TABLE`` (without the name),
    ``copy_sql`` is the ``SELECT`` whose result matches the new column order and
    hard-codes ``profile_id = 'default'`` when needed.
    """
    legacy = table + "_legacy_v12"
    # An unexpected legacy table may be the only copy of user data.
    # Let ALTER fail in that case and roll back the transaction.
    conn.execute("ALTER TABLE %s RENAME TO %s" % (table, legacy))
    conn.execute("CREATE TABLE %s (%s)" % (table, columns_sql))
    conn.execute(
        "INSERT INTO %s SELECT %s FROM %s" % (table, copy_sql, legacy)
    )
    conn.execute("DROP TABLE %s" % legacy)


def _ensure_default_profile(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT 1 FROM profiles WHERE id=?", (DEFAULT_PROFILE_ID,)
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO profiles(id, name, created_at) VALUES(?, ?, ?)",
            (DEFAULT_PROFILE_ID, DEFAULT_PROFILE_NAME, _now()),
        )


def _migrate_profile_columns(conn: sqlite3.Connection) -> list[str]:
    """Non-destructively upgrade a v1.2 database.  Returns the steps applied."""
    steps: list[str] = []

    # book_state: PRIMARY KEY (level_id, book) -> (profile_id, level_id, book)
    if not _has_column(conn, "book_state", "profile_id"):
        _rebuild_table(
            conn,
            "book_state",
            "profile_id TEXT NOT NULL DEFAULT 'default', "
            "level_id TEXT NOT NULL, book TEXT NOT NULL, "
            "last_page INTEGER NOT NULL DEFAULT 1, page_offset INTEGER, "
            "PRIMARY KEY (profile_id, level_id, book)",
            "'default', level_id, book, last_page, page_offset",
        )
        steps.append("book_state: rebuilt, old rows copied as profile_id='default'")

    # annotations: PRIMARY KEY (level_id, book, page) -> (+ profile_id)
    if not _has_column(conn, "annotations", "profile_id"):
        _rebuild_table(
            conn,
            "annotations",
            "profile_id TEXT NOT NULL DEFAULT 'default', "
            "level_id TEXT NOT NULL, book TEXT NOT NULL, page INTEGER NOT NULL, "
            "strokes_json TEXT NOT NULL, updated_at TEXT, "
            "PRIMARY KEY (profile_id, level_id, book, page)",
            "'default', level_id, book, page, strokes_json, updated_at",
        )
        steps.append("annotations: rebuilt, old rows copied as profile_id='default'")

    # pins / text_boxes keep their autoincrement ids; just add the column.
    for table in ("pins", "text_boxes"):
        if not _has_column(conn, table, "profile_id"):
            conn.execute(
                "ALTER TABLE %s ADD COLUMN profile_id TEXT NOT NULL DEFAULT 'default'"
                % table
            )
            steps.append("%s: ALTER TABLE ADD COLUMN profile_id" % table)

    # Replace the old v1.2 indexes with the profile-aware ones.
    for name in _LEGACY_INDEXES:
        conn.execute("DROP INDEX IF EXISTS %s" % name)
    return steps


def init_db(conn: sqlite3.Connection | None = None) -> sqlite3.Connection:
    """Create/complete the schema and migrate a v1.2 database in place.

    Safe to call on every start (and in tests).  Existing user rows are never
    deleted: old tables are rebuilt and copied with ``profile_id = 'default'``.
    """
    conn = conn if conn is not None else _conn()
    # executescript commits pending work implicitly. Keep DDL, copied rows and
    # indexes inside one explicit transaction, including on an existing DB.
    with conn:
        conn.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA)
        _ensure_default_profile(conn)
        steps = _migrate_profile_columns(conn)
        for statement in _INDEXES.split(";"):
            if statement.strip():
                conn.execute(statement)
    if steps and _CONN is conn:
        # Only surface migration details for the live database.
        for step in steps:
            print("[db] migrated: %s" % step, flush=True)
    return conn


def connect(db_path):
    """Open (and create if needed) the database, building/migrating the schema."""
    global _CONN, _PATH
    _PATH = Path(db_path)
    _PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    _CONN = conn
    init_db(conn)
    return conn


def _conn() -> sqlite3.Connection:
    if _CONN is None:
        raise RuntimeError("database not initialised; call db.connect() first")
    return _CONN


def path():
    return _PATH


def _read_only_state() -> sqlite3.Connection:
    # A separate reader sees committed changes without holding the writer's
    # lock for the duration of a check or an incremental backup.
    uri = _PATH.resolve(strict=True).as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True)


def _check_database(conn: sqlite3.Connection) -> None:
    if conn.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
        raise sqlite3.DatabaseError("Database check failed")
    # SQLite considers an empty, zero-byte file a valid database.
    if not conn.execute("SELECT 1 FROM profiles WHERE id=?", (DEFAULT_PROFILE_ID,)).fetchone():
        raise sqlite3.DatabaseError("Missing default profile")


def check_database() -> None:
    with closing(_read_only_state()) as source:
        _check_database(source)


def backup_database(directory: Path) -> Path:
    """Publish a checked snapshot beside its temporary file on the same volume."""
    directory.mkdir(mode=0o700, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%SZ")
    with tempfile.NamedTemporaryFile(dir=directory, prefix=f"user_state-{stamp}-",
                                     suffix=".tmp", delete=False) as handle:
        temporary = Path(handle.name)
    destination = temporary.with_suffix(".db")
    deadline = monotonic() + 60

    def check_deadline(status, remaining, total):
        if status != sqlite3.SQLITE_DONE and monotonic() > deadline:
            raise TimeoutError("Database backup timed out")

    try:
        with closing(_read_only_state()) as source, closing(sqlite3.connect(temporary)) as snapshot:
            source.backup(snapshot, pages=128, progress=check_deadline)
            _check_database(snapshot)
        if destination.exists():
            raise FileExistsError(destination)
        temporary.rename(destination)
        return destination
    finally:
        temporary.unlink(missing_ok=True)


def migrate_offsets_from_config(config_path, profile_id: str = DEFAULT_PROFILE_ID) -> int:
    """Copy ``{"offsets": {...}}`` from an old user_config.json into ``book_state``.

    Existing ``page_offset`` values in the database win (COALESCE), so running
    the migration again never overwrites a newer calibration.
    """
    p = Path(config_path)
    if not p.is_file():
        return 0
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    offsets = cfg.get("offsets") if isinstance(cfg, dict) else None
    if not isinstance(offsets, dict):
        return 0

    profile_id = _norm_profile(profile_id)
    moved = 0
    with _LOCK:
        conn = _conn()
        for level_id, per_book in offsets.items():
            if not isinstance(per_book, dict):
                continue
            for book, off in per_book.items():
                if not isinstance(off, (int, float)):
                    continue
                conn.execute(
                    """
                    INSERT INTO book_state(profile_id, level_id, book, last_page, page_offset)
                    VALUES(?, ?, ?, 1, ?)
                    ON CONFLICT(profile_id, level_id, book) DO UPDATE
                        SET page_offset = COALESCE(book_state.page_offset, excluded.page_offset)
                    """,
                    (profile_id, level_id, book, int(off)),
                )
                moved += 1
        conn.commit()
    return moved


# ---------------------------------------------------------------------------
# profiles (Gate 14A)
# ---------------------------------------------------------------------------
def _norm_profile(profile_id) -> str:
    value = str(profile_id or "").strip()
    return value or DEFAULT_PROFILE_ID


class ProfileDeletedError(Exception):
    """The selected profile disappeared before a write acquired the DB lock."""


@contextmanager
def _profile_write(profile_id):
    # Hold the same lock as delete_profile through the insert and commit.
    with _LOCK:
        if profile_id != DEFAULT_PROFILE_ID and get_profile(profile_id) is None:
            raise ProfileDeletedError("Profile no longer exists. Select a profile.")
        yield _conn()


def _profile_dict(row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "created_at": row["created_at"],
    }


def list_profiles() -> list[dict]:
    with _LOCK:
        rows = _conn().execute(
            "SELECT id, name, created_at FROM profiles "
            "ORDER BY CASE WHEN id = '%s' THEN 0 ELSE 1 END, created_at, id"
            % DEFAULT_PROFILE_ID
        ).fetchall()
    return [_profile_dict(r) for r in rows]


def get_profile(profile_id) -> dict | None:
    profile_id = _norm_profile(profile_id)
    with _LOCK:
        row = _conn().execute(
            "SELECT id, name, created_at FROM profiles WHERE id=?", (profile_id,)
        ).fetchone()
    return _profile_dict(row) if row else None


def ensure_profile(profile_id) -> str:
    """Return a profile id that really exists, falling back to ``default``."""
    profile_id = _norm_profile(profile_id)
    return profile_id if get_profile(profile_id) is not None else DEFAULT_PROFILE_ID


def create_profile(name) -> dict:
    """Create a profile with any (Unicode) display name and an ASCII id."""
    name = str(name or "").strip()
    if not name:
        raise ValueError("profile name must not be empty")
    if len(name) > MAX_PROFILE_NAME_LEN:
        raise ValueError(
            "profile name must be at most %d characters" % MAX_PROFILE_NAME_LEN
        )
    with _LOCK:
        conn = _conn()
        while True:
            profile_id = "p_" + secrets.token_hex(4)
            if conn.execute(
                "SELECT 1 FROM profiles WHERE id=?", (profile_id,)
            ).fetchone() is None:
                break
        created_at = _now()
        conn.execute(
            "INSERT INTO profiles(id, name, created_at) VALUES(?, ?, ?)",
            (profile_id, name, created_at),
        )
        conn.commit()
    return {"id": profile_id, "name": name, "created_at": created_at}


def delete_profile(profile_id) -> bool:
    """Delete a custom profile and every row it owns, in one transaction.

    ``default`` is protected.  Returns False when the profile does not exist.
    """
    profile_id = _norm_profile(profile_id)
    if profile_id == DEFAULT_PROFILE_ID:
        raise ValueError("the default profile cannot be deleted")
    with _LOCK:
        conn = _conn()
        row = conn.execute(
            "SELECT 1 FROM profiles WHERE id=?", (profile_id,)
        ).fetchone()
        if row is None:
            return False
        try:
            for table in ("book_state", "annotations", "curtains", "vocabulary", "lesson_plans",
                          "text_boxes", "pins", "bookmarks"):
                conn.execute(
                    "DELETE FROM %s WHERE profile_id=?" % table, (profile_id,)
                )
            conn.execute(
                "DELETE FROM meta WHERE key LIKE ?",
                ("seeded_default_pins:%s:%%" % profile_id,),
            )
            conn.execute(
                "DELETE FROM meta WHERE key LIKE ?",
                ("seeded_default_pins_hash:%s:%%" % profile_id,),
            )
            conn.execute("DELETE FROM profiles WHERE id=?", (profile_id,))
            conn.commit()
        except sqlite3.DatabaseError:
            conn.rollback()
            raise
    return True


# ---------------------------------------------------------------------------
# meta + default pins
# ---------------------------------------------------------------------------
def get_meta(key):
    with _LOCK:
        row = _conn().execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def _write_meta(conn, key, value):
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


def set_meta(key, value):
    with _LOCK, _conn() as conn:
        _write_meta(conn, key, value)


def default_pins_path() -> Path:
    override = os.environ.get("EF_DEFAULT_PINS")
    return Path(override) if override else DEFAULT_PINS_PATH


def load_default_pins(path=None) -> dict:
    p = Path(path) if path is not None else default_pins_path()
    if not p.is_file():
        return {}
    try:
        data = read_index(p)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _seed_key(level_id: str, profile_id: str = DEFAULT_PROFILE_ID) -> str:
    return "seeded_default_pins:%s:%s" % (profile_id, level_id)


def _legacy_seed_key(level_id: str) -> str:
    return "seeded_default_pins:%s" % level_id


def _pins_hash_key(level_id: str, profile_id: str = DEFAULT_PROFILE_ID) -> str:
    """Gate 14E: the content hash of ``default_pins.json[level_id]`` we seeded."""
    return "seeded_default_pins_hash:%s:%s" % (profile_id, level_id)


_PINS_HASH_CACHE = {"path": None, "mtime": None, "hash": {}}


def _level_pins_hash(level_id) -> str:
    """First 16 hex chars of SHA-256 over the level's serialised default pins.

    Recomputed whenever ``default_pins.json`` changes on disk (mtime check), so
    a shipped update (v1.2 -> v1.3 with the new ``jump`` pins) is detected on
    the next request and only the missing pins are added.
    """
    p = default_pins_path()
    try:
        mtime = p.stat().st_mtime_ns
    except OSError:
        return ""
    cache = _PINS_HASH_CACHE
    if cache["path"] != str(p) or cache["mtime"] != mtime:
        cache.update(path=str(p), mtime=mtime, hash={})
    level_id = str(level_id)
    if level_id in cache["hash"]:
        return cache["hash"][level_id]
    level = load_default_pins(p).get(level_id)
    if not isinstance(level, dict):
        cache["hash"][level_id] = ""
        return ""
    payload = json.dumps(level, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    cache["hash"][level_id] = digest
    return digest


def default_offsets_path() -> Path:
    override = os.environ.get("EF_DEFAULT_OFFSETS")
    return Path(override) if override else DEFAULT_OFFSETS_PATH


def load_default_offsets(path=None) -> dict:
    """Return ``{level_id: {book: offset}}`` from ``src/default_offsets.json``.

    The file is tiny and read on every state lookup, so it is memoised by
    (path, mtime); editing it while the server runs is picked up on the next
    request.
    """
    p = Path(path) if path is not None else default_offsets_path()
    try:
        mtime = p.stat().st_mtime_ns
    except OSError:
        return {}
    if _OFFSETS_CACHE["path"] == str(p) and _OFFSETS_CACHE["mtime"] == mtime:
        return _OFFSETS_CACHE["data"]
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    _OFFSETS_CACHE.update(path=str(p), mtime=mtime, data=data)
    return data


def default_offset(level_id, book="sb"):
    """Solved printed-page -> PDF-page offset, or ``None`` if unknown."""
    per_book = load_default_offsets().get(level_id)
    if not isinstance(per_book, dict):
        return None
    value = per_book.get(book)
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    return None


def _insert_pin_row(conn, profile_id, level_id, book, page, pin) -> bool:
    """Insert one default pin unless the same media id already sits on the page."""
    media_id = str(pin.get("media_id") or "")
    exists = conn.execute(
        "SELECT 1 FROM pins WHERE profile_id=? AND level_id=? AND book=? AND page=? "
        "AND media_id=?",
        (profile_id, level_id, book, page, media_id),
    ).fetchone()
    if exists:
        return False
    conn.execute(
        """
        INSERT INTO pins(profile_id, level_id, book, page, x, y, media_type, media_id, label)
        VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            profile_id,
            level_id,
            book,
            int(page),
            min(1.0, max(0.0, float(pin.get("x", 0.0)))),
            min(1.0, max(0.0, float(pin.get("y", 0.0)))),
            str(pin.get("media_type") or "audio"),
            media_id,
            pin.get("label"),
        ),
    )
    return True


def seed_default_pins(level_id, path=None, force=False,
                      profile_id: str = DEFAULT_PROFILE_ID) -> int:
    """Import ``default_pins.json`` into one profile/level exactly once.

    The ``seeded_default_pins:<profile_id>:<level_id>`` flag in ``meta`` makes
    the call idempotent.  For the ``default`` profile the legacy
    ``seeded_default_pins:<level_id>`` flag is also honoured: a v1.2 database is
    topped up (missing media ids only) and never duplicated.

    Pins whose ``media_id`` already exists on the target page are skipped, so a
    database that already holds a user's manual pins is never modified beyond
    the additive defaults.  Returns the number of rows inserted.
    """
    profile_id = _norm_profile(profile_id)
    with _profile_write(profile_id) as conn, conn:
        key = _seed_key(level_id, profile_id)
        if not force and get_meta(key) is not None:
            return 0
        level = load_default_pins(path).get(level_id)
        return _seed_level_pins(conn, profile_id, level_id, level)


def _seed_level_pins(conn, profile_id, level_id, level):
    """Write defaults and their marker in the caller's transaction."""
    inserted = 0
    if isinstance(level, dict):
        for book, pages in level.items():
            if not isinstance(pages, dict):
                continue
            for page, pins in pages.items():
                try:
                    page_int = int(page)
                except (TypeError, ValueError):
                    continue
                for pin in pins or []:
                    if isinstance(pin, dict) and _insert_pin_row(
                        conn, profile_id, level_id, book, page_int, pin
                    ):
                        inserted += 1
    _write_meta(conn, _seed_key(level_id, profile_id), inserted)
    return inserted


def _apply_pin_upgrade(conn, profile_id, level_id, upgrade):
    """Apply shipped corrections without changing reader-customized pins."""
    level = load_default_pins().get(level_id, {})
    inserted = sum(
        _insert_pin_row(conn, profile_id, level_id, book, int(page), pin)
        for book, pages in upgrade["added"].items()
        for page, media_ids in pages.items()
        for pin in level.get(book, {}).get(page, ())
        if pin["media_id"] in media_ids
    )
    for move in upgrade.get("relocated", []):
        book, page = move["book"], move["page"]
        identity = (move["media_type"], move["media_id"])
        existing = [
            pin for pin in list_pins(level_id, book, page, profile_id)
            if (pin["media_type"], pin["media_id"]) == identity
        ]
        if len(existing) != 1:
            continue
        pin = existing[0]
        original = next(
            (default for default in level[book][str(page)]
             if (default["media_type"], default["media_id"]) == identity),
            None,
        )
        if (original and pin["label"] == original.get("label")
                and [pin["x"], pin["y"]] == move["old_position"]):
            conn.execute("UPDATE pins SET x=?, y=? WHERE id=?",
                         (original["x"], original["y"], pin["id"]))
    for retired in upgrade.get("retired", []):
        existing = [
            pin for pin in list_pins(level_id, retired["book"], retired["page"], profile_id)
            if (pin["media_type"], pin["media_id"]) == (retired["media_type"], retired["media_id"])
        ]
        if len(existing) == 1 and all(existing[0][key] == value for key, value in retired.items()):
            conn.execute("DELETE FROM pins WHERE id=?", (existing[0]["id"],))
    return inserted


def ensure_default_pins(level_id, profile_id: str = DEFAULT_PROFILE_ID) -> int:
    """Keep a profile's default pins in sync with ``default_pins.json``.

    Gate 14E: the flag is now a *content hash*
    (``seeded_default_pins_hash:<profile_id>:<level_id>``).  When the shipped
    JSON changes, a matching upgrade record applies its new markers and
    corrects recorded positions that still match the old defaults. Other
    revisions use the legacy additive seeder.
    """
    profile_id = _norm_profile(profile_id)
    current = _level_pins_hash(level_id)
    if not current:
        return 0
    key = _pins_hash_key(level_id, profile_id)
    with _profile_write(profile_id) as conn:
        previous = get_meta(key)
        if previous == current:
            return 0
        if previous and default_pins_path() == DEFAULT_PINS_PATH:
            upgrade = read_index(DEFAULT_PIN_UPGRADES_PATH).get(level_id)
            if upgrade and (previous, current) == (upgrade["from"], upgrade["to"]):
                with conn:
                    inserted = _apply_pin_upgrade(conn, profile_id, level_id, upgrade)
                    conn.execute("UPDATE meta SET value=? WHERE key=?", (current, key))
                return inserted
        inserted = seed_default_pins(level_id, profile_id=profile_id, force=True)
        set_meta(key, current)
        return inserted


def reset_default_pins(level_id, book, page, path=None,
                       profile_id: str = DEFAULT_PROFILE_ID) -> int:
    """Delete a page's pins and restore the defaults for that profile/page.

    The level is seeded first, so resetting a page of a level that was never
    opened still marks the level as seeded and later requests get every other
    page too.
    """
    profile_id = _norm_profile(profile_id)
    # A missing or unreadable snapshot is not an instruction to clear a page.
    data = read_index(Path(path) if path is not None else default_pins_path())
    level = data.get(level_id) if isinstance(data, dict) else None
    if not isinstance(level, dict) or not level:
        raise ValueError("Missing default pins for level")
    pages = level.get(book, {})
    pins = pages.get(str(int(page)), []) if isinstance(pages, dict) else None
    if not isinstance(pins, list) or any(
        not isinstance(pin, dict) or not pin.get("media_id")
        or "x" not in pin or "y" not in pin for pin in pins
    ):
        raise ValueError("Invalid default pins for page")

    inserted = 0
    with _profile_write(profile_id) as conn, conn:
        if get_meta(_seed_key(level_id, profile_id)) is None:
            _seed_level_pins(conn, profile_id, level_id, level)
        conn.execute(
            "DELETE FROM pins WHERE profile_id=? AND level_id=? AND book=? AND page=?",
            (profile_id, level_id, book, int(page)),
        )
        for pin in pins:
            if _insert_pin_row(conn, profile_id, level_id, book, int(page), pin):
                inserted += 1
    return inserted


def restore_default_pins(level_id, book, page, profile_id: str = DEFAULT_PROFILE_ID):
    """Restore missing defaults and reposition unambiguous default matches."""
    profile_id = _norm_profile(profile_id)
    defaults = load_default_pins().get(level_id, {}).get(book, {}).get(str(page), [])
    ensure_default_pins(level_id, profile_id)
    with _profile_write(profile_id) as conn:
        pins = list_pins(level_id, book, page, profile_id)
        by_media = {}
        for pin in pins:
            by_media.setdefault((pin["media_type"], pin["media_id"]), []).append(pin)
        with conn:
            for default in defaults:
                matches = by_media.get((default["media_type"], default["media_id"]), [])
                if not matches:
                    _insert_pin_row(conn, profile_id, level_id, book, page, default)
                elif len(matches) == 1 and matches[0]["label"] == default.get("label"):
                    conn.execute(
                        "UPDATE pins SET x=?, y=? WHERE id=? AND profile_id=?",
                        (default["x"], default["y"], matches[0]["id"], profile_id),
                    )
        return list_pins(level_id, book, page, profile_id)


# ---------------------------------------------------------------------------
# book_state
# ---------------------------------------------------------------------------
def _state_row(row, level_id=None, book=None):
    if row is None:
        return None
    offset = row["page_offset"]
    if offset is None and level_id is not None and book is not None:
        # Gate 10C: fall back to the solved default so nobody has to calibrate.
        offset = default_offset(level_id, book)
    return {
        "last_page": int(row["last_page"]),
        "page_offset": int(offset) if offset is not None else None,
    }


def get_book_state(level_id, book, profile_id: str = DEFAULT_PROFILE_ID):
    profile_id = _norm_profile(profile_id)
    with _LOCK:
        row = _conn().execute(
            "SELECT last_page, page_offset FROM book_state "
            "WHERE profile_id=? AND level_id=? AND book=?",
            (profile_id, level_id, book),
        ).fetchone()
    return _state_row(row, level_id, book)


def get_level_book_state(level_id, books=("sb", "wb", "tg"),
                         profile_id: str = DEFAULT_PROFILE_ID):
    """Return ``{book: {last_page, page_offset}}`` for every requested book."""
    profile_id = _norm_profile(profile_id)
    with _LOCK:
        rows = _conn().execute(
            "SELECT book, last_page, page_offset FROM book_state "
            "WHERE profile_id=? AND level_id=?",
            (profile_id, level_id),
        ).fetchall()
    stored = {r["book"]: _state_row(r) for r in rows}
    out = {}
    for book in books:
        out[book] = stored.get(book) or {"last_page": 1, "page_offset": None}
    for book in out:
        if out[book]["page_offset"] is None:
            out[book]["page_offset"] = default_offset(level_id, book)
    return out


def set_last_page(level_id, book, last_page, profile_id: str = DEFAULT_PROFILE_ID):
    profile_id = _norm_profile(profile_id)
    with _profile_write(profile_id) as conn:
        conn.execute(
            """
            INSERT INTO book_state(profile_id, level_id, book, last_page)
            VALUES(?, ?, ?, ?)
            ON CONFLICT(profile_id, level_id, book)
                DO UPDATE SET last_page = excluded.last_page
            """,
            (profile_id, level_id, book, int(last_page)),
        )
        conn.commit()
        row = conn.execute(
            "SELECT last_page, page_offset FROM book_state "
            "WHERE profile_id=? AND level_id=? AND book=?",
            (profile_id, level_id, book),
        ).fetchone()
    return _state_row(row, level_id, book)


def set_page_offset(level_id, book, offset, profile_id: str = DEFAULT_PROFILE_ID):
    profile_id = _norm_profile(profile_id)
    with _profile_write(profile_id) as conn:
        conn.execute(
            """
            INSERT INTO book_state(profile_id, level_id, book, page_offset)
            VALUES(?, ?, ?, ?)
            ON CONFLICT(profile_id, level_id, book)
                DO UPDATE SET page_offset = excluded.page_offset
            """,
            (profile_id, level_id, book, int(offset)),
        )
        conn.commit()
        row = conn.execute(
            "SELECT last_page, page_offset FROM book_state "
            "WHERE profile_id=? AND level_id=? AND book=?",
            (profile_id, level_id, book),
        ).fetchone()
    return _state_row(row, level_id, book)


# ---------------------------------------------------------------------------
# annotations
# ---------------------------------------------------------------------------
class AnnotationConflictError(Exception):
    """Raised when a stroke save is based on an outdated server revision."""

    def __init__(self, server_strokes: list, server_revision: str, updated_at: str | None):
        super().__init__("Annotation conflict")
        self.server_strokes = server_strokes
        self.server_revision = server_revision
        self.updated_at = updated_at


def _strokes_revision(payload: str) -> str:
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _parse_strokes_json(raw_json: str) -> list:
    data = json.loads(raw_json)
    if not isinstance(data, list):
        raise ValueError("Invalid stored drawing")
    return data


def get_plan(profile_id, level_id):
    with _LOCK:
        row = _conn().execute(
            "SELECT items_json, revision FROM lesson_plans WHERE profile_id=? AND level_id=?",
            (profile_id, level_id)).fetchone()
    if row is None:
        return {"items": [], "revision": 0}
    return {"items": json.loads(row["items_json"]), "revision": row["revision"]}


def save_plan(profile_id, level_id, items, base_revision):
    payload = json.dumps(items, ensure_ascii=False)
    with _profile_write(profile_id) as conn, conn:
        if base_revision == 0:
            result = conn.execute(
                "INSERT OR IGNORE INTO lesson_plans(profile_id,level_id,items_json,revision) VALUES(?,?,?,1)",
                (profile_id, level_id, payload))
        else:
            result = conn.execute(
                "UPDATE lesson_plans SET items_json=?, revision=revision+1 "
                "WHERE profile_id=? AND level_id=? AND revision=?",
                (payload, profile_id, level_id, base_revision))
        return result.rowcount == 1


def list_vocabulary(profile_id):
    with _LOCK:
        rows = _conn().execute(
            "SELECT id,term,meaning,revision FROM vocabulary WHERE profile_id=? ORDER BY term COLLATE NOCASE,id",
            (profile_id,)).fetchall()
    return [dict(row) for row in rows]


def save_word(profile_id, term, meaning, *, word_id=None, base_revision=0):
    with _profile_write(profile_id) as conn, conn:
        if word_id is None:
            word_id = secrets.token_hex(12)
            conn.execute("INSERT INTO vocabulary(id,profile_id,term,meaning,revision) VALUES(?,?,?,?,1)",
                         (word_id, profile_id, term, meaning))
        else:
            result = conn.execute(
                "UPDATE vocabulary SET term=?, meaning=?, revision=revision+1 "
                "WHERE id=? AND profile_id=? AND revision=?",
                (term, meaning, word_id, profile_id, base_revision))
            if not result.rowcount:
                return None
    return {"id": word_id, "term": term, "meaning": meaning, "revision": base_revision + 1}


def delete_word(profile_id, word_id, base_revision):
    with _profile_write(profile_id) as conn, conn:
        return conn.execute(
            "DELETE FROM vocabulary WHERE id=? AND profile_id=? AND revision=?",
            (word_id, profile_id, base_revision)).rowcount == 1


def get_curtains(level_id, book, page, profile_id):
    with _LOCK:
        row = _conn().execute(
            "SELECT items_json, revision FROM curtains WHERE profile_id=? AND level_id=? AND book=? AND page=?",
            (profile_id, level_id, book, page),
        ).fetchone()
    if row is None:
        return {"items": [], "revision": 0}
    return {"items": json.loads(row["items_json"]), "revision": row["revision"]}


def save_curtains(level_id, book, page, profile_id, items, base_revision):
    # Keep an empty row after clearing so stale devices cannot recreate deleted masks.
    key = (profile_id, level_id, book, page)
    payload = json.dumps(items, allow_nan=False)
    with _profile_write(profile_id) as conn, conn:
        if base_revision == 0:
            result = conn.execute(
                "INSERT OR IGNORE INTO curtains(profile_id,level_id,book,page,items_json,revision) "
                "VALUES(?,?,?,?,?,1)", (*key, payload))
        else:
            result = conn.execute(
                "UPDATE curtains SET items_json=?, revision=revision+1 "
                "WHERE profile_id=? AND level_id=? AND book=? AND page=? AND revision=?",
                (payload, *key, base_revision))
        return result.rowcount == 1


def get_strokes_state(level_id, book, page, profile_id: str = DEFAULT_PROFILE_ID) -> dict:
    profile_id = _norm_profile(profile_id)
    with _LOCK:
        row = _conn().execute(
            "SELECT strokes_json, updated_at FROM annotations "
            "WHERE profile_id=? AND level_id=? AND book=? AND page=?",
            (profile_id, level_id, book, int(page)),
        ).fetchone()
    if row is None:
        return {"strokes": [], "revision": _strokes_revision("[]"), "updated_at": None}
    raw_json = row["strokes_json"]
    data = _parse_strokes_json(raw_json)
    canonical = json.dumps(data, ensure_ascii=False)
    return {
        "strokes": data,
        "revision": _strokes_revision(canonical),
        "updated_at": row["updated_at"],
    }


def get_strokes(level_id, book, page, profile_id: str = DEFAULT_PROFILE_ID):
    return get_strokes_state(level_id, book, page, profile_id=profile_id)["strokes"]


def set_strokes_state(level_id, book, page, strokes,
                      profile_id: str = DEFAULT_PROFILE_ID,
                      base_revision: str | None = None) -> dict:
    profile_id = _norm_profile(profile_id)
    clean = strokes if isinstance(strokes, list) else []
    payload = json.dumps(clean, ensure_ascii=False)
    revision = _strokes_revision(payload)
    now = _now()
    with _profile_write(profile_id) as conn:
        if base_revision is not None:
            row = conn.execute(
                "SELECT strokes_json, updated_at FROM annotations "
                "WHERE profile_id=? AND level_id=? AND book=? AND page=?",
                (profile_id, level_id, book, int(page)),
            ).fetchone()
            if row is None:
                cur_strokes = []
                cur_rev = _strokes_revision("[]")
                cur_updated = None
            else:
                cur_strokes = _parse_strokes_json(row["strokes_json"])
                cur_rev = _strokes_revision(json.dumps(cur_strokes, ensure_ascii=False))
                cur_updated = row["updated_at"]
            if cur_rev != base_revision:
                raise AnnotationConflictError(cur_strokes, cur_rev, cur_updated)
        conn.execute(
            """
            INSERT INTO annotations(profile_id, level_id, book, page, strokes_json, updated_at)
            VALUES(?, ?, ?, ?, ?, ?)
            ON CONFLICT(profile_id, level_id, book, page) DO UPDATE
                SET strokes_json = excluded.strokes_json,
                    updated_at = excluded.updated_at
            """,
            (profile_id, level_id, book, int(page), payload, now),
        )
        conn.commit()
    return {"count": len(clean), "revision": revision, "updated_at": now}


def set_strokes(level_id, book, page, strokes,
                profile_id: str = DEFAULT_PROFILE_ID,
                base_revision: str | None = None):
    return set_strokes_state(
        level_id, book, page, strokes,
        profile_id=profile_id, base_revision=base_revision,
    )["count"]


# ---------------------------------------------------------------------------
# pins
# ---------------------------------------------------------------------------
def _pin_dict(row):
    return {
        "id": int(row["id"]),
        "profile_id": row["profile_id"],
        "level_id": row["level_id"],
        "book": row["book"],
        "page": int(row["page"]),
        "x": float(row["x"]),
        "y": float(row["y"]),
        "media_type": row["media_type"],
        "media_id": row["media_id"],
        "label": row["label"],
    }


def list_pins(level_id, book, page, profile_id: str = DEFAULT_PROFILE_ID):
    profile_id = _norm_profile(profile_id)
    with _LOCK:
        rows = _conn().execute(
            "SELECT * FROM pins "
            "WHERE profile_id=? AND level_id=? AND book=? AND page=? ORDER BY id",
            (profile_id, level_id, book, int(page)),
        ).fetchall()
    return [_pin_dict(r) for r in rows]


def create_pin(level_id, book, page, x, y, media_type, media_id, label=None,
               profile_id: str = DEFAULT_PROFILE_ID):
    profile_id = _norm_profile(profile_id)
    with _profile_write(profile_id) as conn:
        cur = conn.execute(
            """
            INSERT INTO pins(profile_id, level_id, book, page, x, y, media_type, media_id, label)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                profile_id,
                level_id,
                book,
                int(page),
                float(x),
                float(y),
                media_type,
                media_id,
                label,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM pins WHERE id=?", (cur.lastrowid,)).fetchone()
    return _pin_dict(row)


def delete_pin(pin_id, profile_id: str = DEFAULT_PROFILE_ID):
    profile_id = _norm_profile(profile_id)
    with _LOCK:
        conn = _conn()
        cur = conn.execute(
            "DELETE FROM pins WHERE id=? AND profile_id=?",
            (int(pin_id), profile_id),
        )
        conn.commit()
    return cur.rowcount > 0


def update_pin(pin_id, x, y, profile_id: str = DEFAULT_PROFILE_ID):
    """Move a pin; coordinates are clamped to the page ([0..1])."""
    profile_id = _norm_profile(profile_id)
    with _LOCK:
        conn = _conn()
        cur = conn.execute(
            "UPDATE pins SET x=?, y=? WHERE id=? AND profile_id=?",
            (min(1.0, max(0.0, float(x))), min(1.0, max(0.0, float(y))),
             int(pin_id), profile_id),
        )
        conn.commit()
        if cur.rowcount == 0:
            return None
        row = conn.execute("SELECT * FROM pins WHERE id=?", (int(pin_id),)).fetchone()
    return _pin_dict(row)


# ---------------------------------------------------------------------------
# text boxes
# ---------------------------------------------------------------------------
def _text_box_dict(row):
    return {
        "id": int(row["id"]),
        "profile_id": row["profile_id"],
        "level_id": row["level_id"],
        "book": row["book"],
        "page": int(row["page"]),
        "x": float(row["x"]),
        "y": float(row["y"]),
        "text": row["text"] or "",
        "color": row["color"],
        "font_size": row["font_size"],
    }


def list_text_boxes(level_id, book, page, profile_id: str = DEFAULT_PROFILE_ID):
    profile_id = _norm_profile(profile_id)
    with _LOCK:
        rows = _conn().execute(
            "SELECT * FROM text_boxes "
            "WHERE profile_id=? AND level_id=? AND book=? AND page=? ORDER BY id",
            (profile_id, level_id, book, int(page)),
        ).fetchall()
    return [_text_box_dict(r) for r in rows]


def get_text_box(box_id, profile_id: str = DEFAULT_PROFILE_ID):
    profile_id = _norm_profile(profile_id)
    with _LOCK:
        row = _conn().execute(
            "SELECT * FROM text_boxes WHERE id=? AND profile_id=?",
            (int(box_id), profile_id),
        ).fetchone()
    return _text_box_dict(row) if row else None


def create_text_box(level_id, book, page, x, y, text, color=None, font_size=None,
                    profile_id: str = DEFAULT_PROFILE_ID):
    profile_id = _norm_profile(profile_id)
    with _profile_write(profile_id) as conn:
        cur = conn.execute(
            """
            INSERT INTO text_boxes(profile_id, level_id, book, page, x, y, text, color, font_size)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (profile_id, level_id, book, int(page), float(x), float(y), text,
             color, font_size),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM text_boxes WHERE id=?", (cur.lastrowid,)).fetchone()
    return _text_box_dict(row)


def update_text_box(box_id, x, y, text, color=None, font_size=None,
                    profile_id: str = DEFAULT_PROFILE_ID):
    profile_id = _norm_profile(profile_id)
    with _LOCK:
        conn = _conn()
        cur = conn.execute(
            """
            UPDATE text_boxes SET x=?, y=?, text=?, color=?, font_size=?
            WHERE id=? AND profile_id=?
            """,
            (float(x), float(y), text, color, font_size, int(box_id), profile_id),
        )
        conn.commit()
        if cur.rowcount == 0:
            return None
        row = conn.execute("SELECT * FROM text_boxes WHERE id=?", (int(box_id),)).fetchone()
    return _text_box_dict(row)


def delete_text_box(box_id, profile_id: str = DEFAULT_PROFILE_ID):
    profile_id = _norm_profile(profile_id)
    with _LOCK:
        conn = _conn()
        cur = conn.execute(
            "DELETE FROM text_boxes WHERE id=? AND profile_id=?",
            (int(box_id), profile_id),
        )
        conn.commit()
    return cur.rowcount > 0


def delete_text_boxes_page(level_id, book, page,
                           profile_id: str = DEFAULT_PROFILE_ID):
    """Delete every text box on one page; returns how many rows were removed."""
    profile_id = _norm_profile(profile_id)
    with _LOCK:
        conn = _conn()
        cur = conn.execute(
            "DELETE FROM text_boxes "
            "WHERE profile_id=? AND level_id=? AND book=? AND page=?",
            (profile_id, level_id, book, int(page)),
        )
        conn.commit()
    return cur.rowcount


# ---------------------------------------------------------------------------
# bookmarks (Gate 14A — global across all 8 levels, per profile)
# ---------------------------------------------------------------------------
def _bookmark_dict(row) -> dict:
    return {
        "id": int(row["id"]),
        "profile_id": row["profile_id"],
        "level_id": row["level_id"],
        "book": row["book"],
        "page": int(row["page"]),
        "unit_id": row["unit_id"],
        "title": row["title"],
        "note": row["note"] or "",
        "created_at": row["created_at"],
    }


def list_bookmarks(profile_id: str = DEFAULT_PROFILE_ID, q: str | None = None,
                   level_id: str | None = None) -> list[dict]:
    """Every bookmark of one profile, newest first.

    ``q`` is matched (case-insensitively, Unicode-aware) against the title,
    note, unit id, level id and book; ``level_id`` narrows to one level.
    """
    profile_id = _norm_profile(profile_id)
    sql = "SELECT * FROM bookmarks WHERE profile_id=?"
    params: list = [profile_id]
    if level_id:
        sql += " AND level_id=?"
        params.append(str(level_id))
    sql += " ORDER BY created_at DESC, id DESC"
    with _LOCK:
        rows = _conn().execute(sql, params).fetchall()
    items = [_bookmark_dict(r) for r in rows]
    needle = (q or "").strip().lower()
    if needle:
        items = [
            b for b in items
            if needle in " ".join(
                str(b.get(k) or "") for k in
                ("title", "note", "unit_id", "level_id", "book")
            ).lower()
        ]
    return items


def get_bookmark(bookmark_id, profile_id: str = DEFAULT_PROFILE_ID) -> dict | None:
    profile_id = _norm_profile(profile_id)
    with _LOCK:
        row = _conn().execute(
            "SELECT * FROM bookmarks WHERE id=? AND profile_id=?",
            (int(bookmark_id), profile_id),
        ).fetchone()
    return _bookmark_dict(row) if row else None


def create_bookmark(profile_id: str, level_id: str, book: str, page: int,
                    unit_id: str | None, title: str, note: str = "") -> dict:
    profile_id = _norm_profile(profile_id)
    created_at = _now()
    with _profile_write(profile_id) as conn:
        cur = conn.execute(
            """
            INSERT INTO bookmarks(profile_id, level_id, book, page, unit_id, title, note, created_at)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (profile_id, level_id, book, int(page), unit_id, title, note or "",
             created_at),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM bookmarks WHERE id=?", (cur.lastrowid,)).fetchone()
    return _bookmark_dict(row)


def update_bookmark(bookmark_id, profile_id: str = DEFAULT_PROFILE_ID,
                    title: str | None = None, note: str | None = None) -> dict | None:
    profile_id = _norm_profile(profile_id)
    with _LOCK:
        conn = _conn()
        row = conn.execute(
            "SELECT * FROM bookmarks WHERE id=? AND profile_id=?",
            (int(bookmark_id), profile_id),
        ).fetchone()
        if row is None:
            return None
        new_title = row["title"] if title is None else title
        new_note = row["note"] if note is None else note
        conn.execute(
            "UPDATE bookmarks SET title=?, note=? WHERE id=? AND profile_id=?",
            (new_title, new_note or "", int(bookmark_id), profile_id),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM bookmarks WHERE id=?", (int(bookmark_id),)
        ).fetchone()
    return _bookmark_dict(row)


def delete_bookmark(bookmark_id, profile_id: str = DEFAULT_PROFILE_ID) -> bool:
    profile_id = _norm_profile(profile_id)
    with _LOCK:
        conn = _conn()
        cur = conn.execute(
            "DELETE FROM bookmarks WHERE id=? AND profile_id=?",
            (int(bookmark_id), profile_id),
        )
        conn.commit()
    return cur.rowcount > 0
