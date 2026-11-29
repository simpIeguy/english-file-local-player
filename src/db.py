"""SQLite storage for the local player (book state, annotations, pins).

A single connection is kept behind a re-entrant lock.  FastAPI runs the
synchronous endpoints in a worker thread pool, so the shared connection is
kept safe for concurrent requests.

Tables (created automatically by :func:`connect`):

    book_state(level_id, book, last_page, page_offset)
    meta(key, value)
    annotations(level_id, book, page, strokes_json, updated_at)
    pins(id, level_id, book, page, x, y, media_type, media_id, label)
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

_LOCK = threading.RLock()
_CONN = None
_PATH = None

# Gate 10B: auto-detected coordinates live next to this module.  Tests may point
# ``EF_DEFAULT_PINS`` at another file; otherwise ``./src/default_pins.json`` is
# used (and is copied into the portable bundle together with ``src/``).
DEFAULT_PINS_PATH = Path(__file__).resolve().parent / "default_pins.json"

# Gate 10C: five Student's Books (03, 05, 06, 07, 08) have no embedded table of
# contents, so the printed-page -> PDF-page offset was solved once by OCR and is
# stored in ``./src/default_offsets.json``.  When a database has never been
# calibrated for a level (``book_state.page_offset`` is NULL), that default is
# served instead, so all eight books are usable without pressing the ⌖ button.
DEFAULT_OFFSETS_PATH = Path(__file__).resolve().parent / "default_offsets.json"
_OFFSETS_CACHE = {"path": None, "mtime": None, "data": {}}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS book_state (
    level_id    TEXT    NOT NULL,
    book        TEXT    NOT NULL,
    last_page   INTEGER NOT NULL DEFAULT 1,
    page_offset INTEGER,
    PRIMARY KEY (level_id, book)
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS annotations (
    level_id     TEXT NOT NULL,
    book         TEXT NOT NULL,
    page         INTEGER NOT NULL,
    strokes_json TEXT NOT NULL,
    updated_at   TEXT,
    PRIMARY KEY (level_id, book, page)
);

CREATE TABLE IF NOT EXISTS pins (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    level_id   TEXT NOT NULL,
    book       TEXT NOT NULL,
    page       INTEGER NOT NULL,
    x          REAL NOT NULL,
    y          REAL NOT NULL,
    media_type TEXT NOT NULL,
    media_id   TEXT NOT NULL,
    label      TEXT
);

CREATE INDEX IF NOT EXISTS idx_pins_page ON pins(level_id, book, page);

CREATE TABLE IF NOT EXISTS text_boxes (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    level_id  TEXT NOT NULL,
    book      TEXT NOT NULL,
    page      INTEGER NOT NULL,
    x         REAL NOT NULL,
    y         REAL NOT NULL,
    text      TEXT NOT NULL DEFAULT '',
    color     TEXT,
    font_size TEXT
);

CREATE INDEX IF NOT EXISTS idx_textboxes_page ON text_boxes(level_id, book, page);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(db_path):
    """Open (and create if needed) the database, building the schema."""
    global _CONN, _PATH
    _PATH = Path(db_path)
    _PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    conn.commit()
    _CONN = conn
    return conn


def _conn() -> sqlite3.Connection:
    if _CONN is None:
        raise RuntimeError("database not initialised; call db.connect() first")
    return _CONN


def path():
    return _PATH


def migrate_offsets_from_config(config_path) -> int:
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
                    INSERT INTO book_state(level_id, book, last_page, page_offset)
                    VALUES(?, ?, 1, ?)
                    ON CONFLICT(level_id, book) DO UPDATE
                        SET page_offset = COALESCE(book_state.page_offset, excluded.page_offset)
                    """,
                    (level_id, book, int(off)),
                )
                moved += 1
        conn.commit()
    return moved


# ---------------------------------------------------------------------------
# meta + default pins (Gate 10B)
# ---------------------------------------------------------------------------
def get_meta(key):
    with _LOCK:
        row = _conn().execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def set_meta(key, value):
    with _LOCK:
        conn = _conn()
        conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )
        conn.commit()


def default_pins_path() -> Path:
    override = os.environ.get("EF_DEFAULT_PINS")
    return Path(override) if override else DEFAULT_PINS_PATH


def load_default_pins(path=None) -> dict:
    p = Path(path) if path is not None else default_pins_path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _seed_key(level_id: str) -> str:
    return "seeded_default_pins:%s" % level_id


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


def _insert_pin_row(conn, level_id, book, page, pin) -> bool:
    """Insert one default pin unless the same media id already sits on the page."""
    media_id = str(pin.get("media_id") or "")
    exists = conn.execute(
        "SELECT 1 FROM pins WHERE level_id=? AND book=? AND page=? AND media_id=?",
        (level_id, book, page, media_id),
    ).fetchone()
    if exists:
        return False
    conn.execute(
        """
        INSERT INTO pins(level_id, book, page, x, y, media_type, media_id, label)
        VALUES(?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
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


def seed_default_pins(level_id, path=None, force=False) -> int:
    """Import ``default_pins.json`` for one level exactly once.

    The ``seeded_default_pins:<level>`` flag in ``meta`` makes the call
    idempotent.  Pins whose ``media_id`` already exists on the target page are
    skipped, so a database that already holds a user's manual pins is never
    duplicated.  Returns the number of rows inserted.
    """
    key = _seed_key(level_id)
    if not force and get_meta(key) is not None:
        return 0

    data = load_default_pins(path)
    level = data.get(level_id)
    if not isinstance(level, dict):
        set_meta(key, "0")
        return 0

    inserted = 0
    with _LOCK:
        conn = _conn()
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
                        conn, level_id, book, page_int, pin
                    ):
                        inserted += 1
        conn.commit()
    set_meta(key, str(inserted))
    return inserted


def ensure_default_pins(level_id) -> int:
    """Seed the default pins on first use (safe to call on every request)."""
    return seed_default_pins(level_id)


def reset_default_pins(level_id, book, page, path=None) -> int:
    """Delete a page's pins and restore the defaults for that page.

    The level is seeded first, so resetting a page of a level that was never
    opened still marks the level as seeded and later requests get every other
    page too.
    """
    seed_default_pins(level_id, path=path)

    data = load_default_pins(path)
    level = data.get(level_id) or {}
    by_book = level.get(book) or {}
    pins = by_book.get(str(int(page))) or []

    inserted = 0
    with _LOCK:
        conn = _conn()
        conn.execute(
            "DELETE FROM pins WHERE level_id=? AND book=? AND page=?",
            (level_id, book, int(page)),
        )
        for pin in pins:
            if isinstance(pin, dict) and _insert_pin_row(conn, level_id, book, int(page), pin):
                inserted += 1
        conn.commit()
    return inserted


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


def get_book_state(level_id, book):
    with _LOCK:
        row = _conn().execute(
            "SELECT last_page, page_offset FROM book_state WHERE level_id=? AND book=?",
            (level_id, book),
        ).fetchone()
    return _state_row(row, level_id, book)


def get_level_book_state(level_id, books=("sb", "wb", "tg")):
    """Return ``{book: {last_page, page_offset}}`` for every requested book."""
    with _LOCK:
        rows = _conn().execute(
            "SELECT book, last_page, page_offset FROM book_state WHERE level_id=?",
            (level_id,),
        ).fetchall()
    stored = {r["book"]: _state_row(r) for r in rows}
    out = {}
    for book in books:
        out[book] = stored.get(book) or {"last_page": 1, "page_offset": None}
    for book in out:
        if out[book]["page_offset"] is None:
            out[book]["page_offset"] = default_offset(level_id, book)
    return out


def set_last_page(level_id, book, last_page):
    with _LOCK:
        conn = _conn()
        conn.execute(
            """
            INSERT INTO book_state(level_id, book, last_page) VALUES(?, ?, ?)
            ON CONFLICT(level_id, book) DO UPDATE SET last_page = excluded.last_page
            """,
            (level_id, book, int(last_page)),
        )
        conn.commit()
        row = conn.execute(
            "SELECT last_page, page_offset FROM book_state WHERE level_id=? AND book=?",
            (level_id, book),
        ).fetchone()
    return _state_row(row, level_id, book)


def set_page_offset(level_id, book, offset):
    with _LOCK:
        conn = _conn()
        conn.execute(
            """
            INSERT INTO book_state(level_id, book, page_offset) VALUES(?, ?, ?)
            ON CONFLICT(level_id, book) DO UPDATE SET page_offset = excluded.page_offset
            """,
            (level_id, book, int(offset)),
        )
        conn.commit()
        row = conn.execute(
            "SELECT last_page, page_offset FROM book_state WHERE level_id=? AND book=?",
            (level_id, book),
        ).fetchone()
    return _state_row(row, level_id, book)


# ---------------------------------------------------------------------------
# annotations
# ---------------------------------------------------------------------------
def get_strokes(level_id, book, page):
    with _LOCK:
        row = _conn().execute(
            "SELECT strokes_json FROM annotations WHERE level_id=? AND book=? AND page=?",
            (level_id, book, int(page)),
        ).fetchone()
    if row is None:
        return []
    try:
        data = json.loads(row["strokes_json"])
    except (TypeError, ValueError):
        return []
    return data if isinstance(data, list) else []


def set_strokes(level_id, book, page, strokes):
    payload = json.dumps(
        strokes if isinstance(strokes, list) else [], ensure_ascii=False
    )
    with _LOCK:
        conn = _conn()
        conn.execute(
            """
            INSERT INTO annotations(level_id, book, page, strokes_json, updated_at)
            VALUES(?, ?, ?, ?, ?)
            ON CONFLICT(level_id, book, page) DO UPDATE
                SET strokes_json = excluded.strokes_json, updated_at = excluded.updated_at
            """,
            (level_id, book, int(page), payload, _now()),
        )
        conn.commit()
    return len(strokes) if isinstance(strokes, list) else 0


# ---------------------------------------------------------------------------
# pins
# ---------------------------------------------------------------------------
def _pin_dict(row):
    return {
        "id": int(row["id"]),
        "level_id": row["level_id"],
        "book": row["book"],
        "page": int(row["page"]),
        "x": float(row["x"]),
        "y": float(row["y"]),
        "media_type": row["media_type"],
        "media_id": row["media_id"],
        "label": row["label"],
    }


def list_pins(level_id, book, page):
    with _LOCK:
        rows = _conn().execute(
            "SELECT * FROM pins WHERE level_id=? AND book=? AND page=? ORDER BY id",
            (level_id, book, int(page)),
        ).fetchall()
    return [_pin_dict(r) for r in rows]


def create_pin(level_id, book, page, x, y, media_type, media_id, label=None):
    with _LOCK:
        conn = _conn()
        cur = conn.execute(
            """
            INSERT INTO pins(level_id, book, page, x, y, media_type, media_id, label)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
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


def delete_pin(pin_id):
    with _LOCK:
        conn = _conn()
        cur = conn.execute("DELETE FROM pins WHERE id=?", (int(pin_id),))
        conn.commit()
    return cur.rowcount > 0


def update_pin(pin_id, x, y):
    """Move a pin; coordinates are clamped to the page ([0..1])."""
    with _LOCK:
        conn = _conn()
        cur = conn.execute(
            "UPDATE pins SET x=?, y=? WHERE id=?",
            (min(1.0, max(0.0, float(x))), min(1.0, max(0.0, float(y))), int(pin_id)),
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
        "level_id": row["level_id"],
        "book": row["book"],
        "page": int(row["page"]),
        "x": float(row["x"]),
        "y": float(row["y"]),
        "text": row["text"] or "",
        "color": row["color"],
        "font_size": row["font_size"],
    }


def list_text_boxes(level_id, book, page):
    with _LOCK:
        rows = _conn().execute(
            "SELECT * FROM text_boxes WHERE level_id=? AND book=? AND page=? ORDER BY id",
            (level_id, book, int(page)),
        ).fetchall()
    return [_text_box_dict(r) for r in rows]


def get_text_box(box_id):
    with _LOCK:
        row = _conn().execute(
            "SELECT * FROM text_boxes WHERE id=?", (int(box_id),)
        ).fetchone()
    return _text_box_dict(row) if row else None


def create_text_box(level_id, book, page, x, y, text, color=None, font_size=None):
    with _LOCK:
        conn = _conn()
        cur = conn.execute(
            """
            INSERT INTO text_boxes(level_id, book, page, x, y, text, color, font_size)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (level_id, book, int(page), float(x), float(y), text, color, font_size),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM text_boxes WHERE id=?", (cur.lastrowid,)).fetchone()
    return _text_box_dict(row)


def update_text_box(box_id, x, y, text, color=None, font_size=None):
    with _LOCK:
        conn = _conn()
        cur = conn.execute(
            """
            UPDATE text_boxes SET x=?, y=?, text=?, color=?, font_size=? WHERE id=?
            """,
            (float(x), float(y), text, color, font_size, int(box_id)),
        )
        conn.commit()
        if cur.rowcount == 0:
            return None
        row = conn.execute("SELECT * FROM text_boxes WHERE id=?", (int(box_id),)).fetchone()
    return _text_box_dict(row)


def delete_text_box(box_id):
    with _LOCK:
        conn = _conn()
        cur = conn.execute("DELETE FROM text_boxes WHERE id=?", (int(box_id),))
        conn.commit()
    return cur.rowcount > 0


def delete_text_boxes_page(level_id, book, page):
    """Delete every text box on one page; returns how many rows were removed."""
    with _LOCK:
        conn = _conn()
        cur = conn.execute(
            "DELETE FROM text_boxes WHERE level_id=? AND book=? AND page=?",
            (level_id, book, int(page)),
        )
        conn.commit()
    return cur.rowcount
