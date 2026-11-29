"""Gate 12B: re-seed the shipped default pins into the user database.

Signing in to a level seeds ``src/default_pins.json`` **once** (the
``seeded_default_pins:<level>`` flag in ``meta``), so the extra Video pins that
Gate 12B detected with ``build_default_pins.py --videos-only`` would never reach
an already-used database.  This script forces one re-seed per level.

It is safe and idempotent: :func:`db.seed_default_pins` inserts a pin only when
that ``media_id`` is not already present on the page, so existing Audio pins and
any pins the user added by hand are left untouched.  Nothing is ever deleted.

Run with the project virtual environment::

    .\\.venv\\Scripts\\python.exe scripts\\reseed_default_pins.py
"""

from __future__ import annotations

import sys
from pathlib import Path

try:  # UTF-8 console on Windows
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import db  # noqa: E402

STATE_DB_PATH = PROJECT_ROOT / "data" / "user_state.db"
MANIFESTS = PROJECT_ROOT / "data" / "manifests"


def main() -> int:
    if not STATE_DB_PATH.is_file():
        raise SystemExit(f"no database at {STATE_DB_PATH}")
    db.connect(STATE_DB_PATH)
    levels = sorted(p.stem for p in MANIFESTS.glob("*.json"))
    print(f"database : {STATE_DB_PATH}")
    total = 0
    for level_id in levels:
        # Only levels this database has already seeded are refreshed: a level
        # that was never opened is seeded with the current JSON on first use.
        if db.get_meta(f"seeded_default_pins:{level_id}") is None:
            print(f"  {level_id:22} not seeded yet — skipped")
            continue
        inserted = db.seed_default_pins(level_id, force=True)
        total += inserted
        print(f"  {level_id:22} +{inserted:3} pins")
    print(f"total inserted: {total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
