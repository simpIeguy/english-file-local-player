"""Failure recovery on a disposable SQLite database."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import db, json_files


class PinTransactionTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).resolve().parents[1] / "build_cache"
        cache.mkdir(exist_ok=True)
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir=cache)))
        self.path = folder / "defaults.json"
        self.database = folder / "state.db"
        self.enterContext(patch.object(db, "_CONN", None))
        self.enterContext(patch.object(db, "_PATH", None))
        self.conn = db.connect(self.database)
        self.addCleanup(self.conn.close)
        self.other = db.create_profile("Other")["id"]
        for profile in ("default", self.other):
            db.create_pin("L", "sb", 1, .2, .3, "audio", "manual", profile_id=profile)
        self.original = db.list_pins("L", "sb", 1)

    def test_reset_requires_readable_defaults(self):
        for content in (None, "{", "[]", "{}", '{"L":{}}', '{"L":{"sb":{"1":[null]}}}'):
            with self.subTest(content=content):
                if content is not None:
                    self.path.write_text(content, encoding="utf-8")
                with self.assertRaises((ValueError, OSError)):
                    db.reset_default_pins("L", "sb", 1, self.path)
                self.assertEqual(db.list_pins("L", "sb", 1), self.original)
                self.assertIsNone(db.get_meta(db._seed_key("L")))

    def test_marker_failure_rolls_back_first_import(self):
        pin = dict(media_id="first", media_type="audio", x=.1, y=.5)
        json_files.write_json(self.path, {"L": {"sb": {"1": [pin]}}})
        self.conn.execute("""
            CREATE TRIGGER reject_marker BEFORE INSERT ON meta
            BEGIN SELECT RAISE(ABORT, 'marker failed'); END
        """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "marker failed"):
            db.reset_default_pins("L", "sb", 1, self.path)
        self.assertFalse(self.conn.in_transaction)
        self.assertEqual(db.list_pins("L", "sb", 1), self.original)
        self.assertIsNone(db.get_meta(db._seed_key("L")))
        self.conn.execute("DROP TRIGGER reject_marker")
        self.assertEqual(db.seed_default_pins("L", self.path), 1)
        self.assertEqual(db.seed_default_pins("L", self.path), 0)

    def test_seed_and_reset_rollback_and_retry(self):
        pin = dict(media_id="first", media_type="audio", x=.1, y=.5)
        bad = dict(pin, media_id="second", x="bad")
        json_files.write_json(self.path, {"L": {"sb": {"1": [pin, bad]}}})
        with self.assertRaises(ValueError):
            db.seed_default_pins("L", self.path)
        self.assertFalse(self.conn.in_transaction)
        self.assertIsNone(db.get_meta(db._seed_key("L")))
        db.set_meta(db._seed_key("L"), "0")
        with self.assertRaises(ValueError):
            db.reset_default_pins("L", "sb", 1, self.path)
        self.assertFalse(self.conn.in_transaction)
        db.set_meta("unrelated", "committed")
        self.conn.close()
        self.addCleanup(db.connect(self.database).close)
        self.assertEqual(db.list_pins("L", "sb", 1), self.original)
        json_files.write_json(self.path, {"L": {"sb": {"1": [pin]}}})
        self.assertEqual(db.reset_default_pins("L", "sb", 1, self.path), 1)
        self.assertEqual(db.list_pins("L", "sb", 1)[0]["media_id"], "first")
        json_files.write_json(self.path, {"L": {"sb": {}}})
        self.assertEqual(db.reset_default_pins("L", "sb", 1, self.path), 0)
        self.assertEqual(db.list_pins("L", "sb", 1), [])
        self.assertEqual(db.list_pins("L", "sb", 1, self.other)[0]["media_id"], "manual")
