"""SQLite storage for the local player (book state, annotations, pins).

A single connection is kept behind a re-entrant lock.  FastAPI runs the
synchronous endpoints in a worker thread pool, so the shared connection is
kept safe for concurrent requests.

Tables (created automatically by :func:`connect`):

    book_state(level_id, book, last_page, page_offset)
    annotations(level_id, book, page, strokes_json, updated_at)
    pins(id, level_id, book, page, x, y, media_type, media_id, label)
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

_LOCK = threading.RLock()
_CONN = None
_PATH = None

_SCHEMA = """
CREATE TABLE IF NOT EXISTS book_state (
    level_id    TEXT    NOT NULL,
    book        TEXT    NOT NULL,
    last_page   INTEGER NOT NULL DEFAULT 1,
    page_offset INTEGER,
    PRIMARY KEY (level_id, book)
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
# book_state
# ---------------------------------------------------------------------------
def _state_row(row):
    if row is None:
        return None
    offset = row["page_offset"]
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
    return _state_row(row)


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
    return _state_row(row)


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
    return _state_row(row)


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
