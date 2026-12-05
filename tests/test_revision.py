"""Regression tests using generated data inside the project workspace."""
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pymupdf

from src import db, json_files, pdf_renderer


class RevisionTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).resolve().parents[1] / "build_cache"
        cache.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=cache)
        self.addCleanup(tmp.cleanup)
        self.addCleanup(pdf_renderer.clear_cache)
        self.folder = Path(tmp.name)

    def test_failed_write_preserves_previous_index(self):
        path = self.folder / "level.json"
        json_files.write_json(path, {"unit": "1A"})
        with self.assertRaises(TypeError):
            json_files.write_json(path, {"unit": object()})
        self.assertEqual(json_files.read_index(path), {"unit": "1A"})
        self.assertEqual(list(self.folder.iterdir()), [path])

    def test_replaced_index_invalidates_cache(self):
        path = self.folder / "level.json"
        for label in ("1A", "1B"):
            json_files.write_json(path, {"unit": label})
            self.assertEqual(json_files.read_index(path)["unit"], label)

    def test_concurrent_requests_render_page_once(self):
        path = self.folder / "lesson.pdf"
        with pymupdf.open() as doc:
            doc.new_page().insert_text((50, 50), "Exercise")
            doc.save(path)
        with patch.object(pdf_renderer, "_scrub_watermark",
                          wraps=pdf_renderer._scrub_watermark) as scrub:
            with ThreadPoolExecutor(max_workers=4) as pool:
                images = list(pool.map(lambda _: pdf_renderer.render_page_jpeg(path, 1), range(8)))
            self.assertEqual(scrub.call_count, 1)
            self.assertTrue(all(data == images[0] for data in images))

    def test_miniature_scanned_page_renders_at_native_resolution(self):
        path = self.folder / "scan.pdf"
        image = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 760, 960))
        image.clear_with(255)
        with pymupdf.open() as doc:
            doc.new_page(width=95, height=120).insert_image(
                pymupdf.Rect(0, 0, 95, 120), pixmap=image,
            )
            doc.new_page(width=95, height=120)
            doc.save(path)
        scan = pymupdf.Pixmap(pdf_renderer.render_page_jpeg(path, 1, 2))
        blank = pymupdf.Pixmap(pdf_renderer.render_page_jpeg(path, 2, 2))
        self.assertEqual((scan.width, scan.height), (760, 960))
        self.assertEqual((blank.width, blank.height), (190, 240))

    def test_media_range_and_stale_profile(self):
        # Importing server opens its database. Isolate that process from the user's state.
        (self.folder / "track.mp3").write_bytes(b"0123456789")
        env = dict(os.environ, EF_SOURCE_ROOT=str(self.folder), EF_DATA_DIR=str(self.folder),
                   EF_STATE_DB=str(self.folder / "test.db"))
        json_files.write_json(self.folder / "manifests" / "fixture.json", {"level_id": "fixture"})
        code = """
from fastapi.testclient import TestClient
from src.server import app
with TestClient(app) as client:
    r = client.get('/api/media/track.mp3', headers={'Range': 'bytes=2-5'})
    assert r.status_code == 206 and r.content == b'2345', r
    assert r.headers['content-type'] == 'audio/mpeg'
    url = '/api/annotations/fixture/sb/1'
    strokes = [{'points': [[0.1, 0.3]]}]
    assert client.put(url, json={'strokes': strokes}).status_code == 200
    stale = client.put(url, headers={'X-EF-Profile':'removed'}, json={'strokes':[]})
    assert stale.status_code == 409
    assert client.get(url).json()['strokes'] == strokes
    from src import db
    db._conn().execute("UPDATE annotations SET strokes_json='invalid'")
    db._conn().commit()
    assert client.get(url).status_code == 500
    assert db._conn().execute("SELECT strokes_json FROM annotations").fetchone()[0] == 'invalid'
from src.server import _visible_units
manifest = {'units': [{'sb_answer_key': 'fixture', 'wb_answer_key': 'fixture'}]}
hidden = _visible_units(manifest, None, True)[0]
assert hidden['sb_answer_key'] is None and hidden['wb_answer_key'] is None
assert _visible_units(manifest, None, False)[0]['sb_answer_key'] == 'fixture'

"""
        subprocess.run([sys.executable, "-c", code], env=env, check=True)

    def test_interrupted_legacy_migration_rolls_back_ddl(self):
        path = self.folder / "legacy.db"
        conn = sqlite3.connect(path)
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE book_state(level_id, book, last_page, page_offset)")
        conn.execute("INSERT INTO book_state VALUES ('fixture', 'sb', 8, 2)")
        conn.commit()
        with patch.object(db, "_INDEXES", "CREATE INDEX broken ON absent_table(x);"):
            with self.assertRaises(sqlite3.OperationalError):
                db.init_db(conn)
        self.assertEqual(conn.execute("SELECT * FROM book_state").fetchall(),
                         [("fixture", "sb", 8, 2)])
        db.init_db(conn)
        self.assertEqual(conn.execute("SELECT profile_id, last_page FROM book_state").fetchone(),
                         ("default", 8))

    def test_release_pin_upgrade_and_explicit_restore(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        self.enterContext(patch.object(db, "_CONN", conn))
        db.init_db(conn)

        level, book, page = "03_pre_intermediate", "sb", 25
        upgrade = json_files.read_index(db.DEFAULT_PIN_UPGRADES_PATH)[level]
        self.assertEqual(db._level_pins_hash(level), upgrade["to"])
        self.assertGreater(db.ensure_default_pins(level), 20)
        first, second, *_ = db.list_pins(level, book, page)
        manual = db.create_pin(level, book, page, 0.1, 0.2, "audio", "manual")

        # Reconstruct the prior release's seeded state, including user edits.
        with conn:
            for added_page, added_ids in upgrade["added"][book].items():
                conn.executemany(
                    "DELETE FROM pins WHERE level_id=? AND book=? AND page=? AND media_id=?",
                    [(level, book, added_page, media_id) for media_id in added_ids],
                )
        db.set_meta(db._pins_hash_key(level), upgrade["from"])
        db.delete_pin(first["id"])
        moved = db.update_pin(second["id"], 0.99, 0.98)
        self.assertEqual(db.ensure_default_pins(level), 20)
        self.assertEqual(db.ensure_default_pins(level), 0)
        current = db.list_pins(level, book, page)
        self.assertNotIn(first["media_id"], {pin["media_id"] for pin in current})
        self.assertIn(moved, current)

        restored = db.restore_default_pins(level, book, page)
        self.assertIn(first["media_id"], {pin["media_id"] for pin in restored})
        self.assertIn(second, restored)
        self.assertIn(manual, restored)
        self.assertEqual(db.restore_default_pins(level, book, page), restored)

    def test_elementary_upgrade_moves_only_untouched_pin(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        self.enterContext(patch.object(db, "_CONN", conn))
        db.init_db(conn)

        level, book, page = "02_elementary", "sb", 70
        upgrade = json_files.read_index(db.DEFAULT_PIN_UPGRADES_PATH)[level]
        move, = upgrade["relocated"]
        self.assertEqual(db._level_pins_hash(level), upgrade["to"])
        original = next(pin for pin in db.load_default_pins()[level][book][str(page)]
                        if pin["media_id"] == move["media_id"])
        target = (original["x"], original["y"])
        old = tuple(move["old_position"])

        for scenario in ("untouched", "moved", "deleted", "duplicate"):
            with self.subTest(scenario=scenario):
                profile = db.create_profile(scenario)["id"]
                db.set_meta(db._pins_hash_key(level, profile), upgrade["from"])
                position = (0.8, 0.9) if scenario == "moved" else old
                if scenario != "deleted":
                    db.create_pin(level, book, page, *position, "video",
                                  move["media_id"], original["label"], profile)
                if scenario == "duplicate":
                    db.create_pin(level, book, page, 0.8, 0.9, "video",
                                  move["media_id"], original["label"], profile)
                self.assertEqual(db.ensure_default_pins(level, profile), 11)
                actual = [(pin["x"], pin["y"]) for pin in db.list_pins(level, book, page, profile)
                          if pin["media_id"] == move["media_id"]]
                expected = {
                    "untouched": [target],
                    "moved": [position],
                    "deleted": [],
                    "duplicate": [old, (0.8, 0.9)],
                }
                self.assertEqual(actual, expected[scenario])
                self.assertEqual(db.ensure_default_pins(level, profile), 0)

    def test_intermediate_upgrade_preserves_customized_retired_pins(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        self.enterContext(patch.object(db, "_CONN", conn))
        db.init_db(conn)

        level, book, page = "04_intermediate", "sb", 24
        upgrade = json_files.read_index(db.DEFAULT_PIN_UPGRADES_PATH)[level]
        self.assertEqual(db._level_pins_hash(level), upgrade["to"])
        retired = next(pin for pin in upgrade["retired"] if pin["page"] == page)
        replacement, = upgrade["added"][book][str(page)]

        for scenario in ("untouched", "moved", "deleted", "duplicate"):
            with self.subTest(scenario=scenario):
                profile = db.create_profile(scenario)["id"]
                db.set_meta(db._pins_hash_key(level, profile), upgrade["from"])
                position = (0.8, 0.9) if scenario == "moved" else (retired["x"], retired["y"])
                if scenario != "deleted":
                    db.create_pin(level, book, page, *position, "video",
                                  retired["media_id"], retired["label"], profile)
                if scenario == "duplicate":
                    db.create_pin(level, book, page, 0.8, 0.9, "video",
                                  retired["media_id"], retired["label"], profile)
                self.assertEqual(db.ensure_default_pins(level, profile), 8)
                pins = db.list_pins(level, book, page, profile)
                self.assertIn(replacement, {pin["media_id"] for pin in pins})
                current = [(pin["x"], pin["y"]) for pin in pins
                           if pin["media_id"] == retired["media_id"]]
                expected = {
                    "untouched": [],
                    "moved": [position],
                    "deleted": [],
                    "duplicate": [position, (0.8, 0.9)],
                }
                self.assertEqual(current, expected[scenario])
                self.assertEqual(db.ensure_default_pins(level, profile), 0)

    def test_upper_levels_pin_upgrades_preserve_user_edits(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        self.enterContext(patch.object(db, "_CONN", conn))
        db.init_db(conn)

        expectations = {
            "05_intermediate_plus": ("sb", 76, 44, "sb_7.16"),
            "06_upper_intermediate": ("sb", 45, 47, "sb_4.11"),
            "07_advanced": ("sb", 44, 48, "sb_4.11"),
            "08_advanced_plus": ("sb", 44, 21, "sb_4.9"),
        }
        upgrades = json_files.read_index(db.DEFAULT_PIN_UPGRADES_PATH)
        defaults = db.load_default_pins()

        for level, (book, page, expected_count, keep_id) in expectations.items():
            with self.subTest(level=level):
                upgrade = upgrades[level]
                self.assertEqual(db._level_pins_hash(level), upgrade["to"])
                profile = db.create_profile(level)["id"]
                db.ensure_default_pins(level, profile)
                keep_pin = next(p for p in db.list_pins(level, book, page, profile) if p["media_id"] == keep_id)
                moved = db.update_pin(keep_pin["id"], 0.91, 0.92, profile)
                added_ids = {mid for ids in upgrade["added"][book].values() for mid in ids}
                deleted_page = next(int(pg) for pg, ids in upgrade["added"][book].items() if ids)
                deleted_id = upgrade["added"][book][str(deleted_page)][0]

                with conn:
                    for added_page, ids in upgrade["added"][book].items():
                        conn.executemany(
                            "DELETE FROM pins WHERE level_id=? AND book=? AND page=? AND media_id=? AND profile_id=?",
                            [(level, book, int(added_page), mid, profile) for mid in ids],
                        )
                db.set_meta(db._pins_hash_key(level, profile), upgrade["from"])

                inserted = db.ensure_default_pins(level, profile)
                self.assertEqual(inserted, expected_count)
                self.assertEqual(db.ensure_default_pins(level, profile), 0)
                self.assertIn(moved, db.list_pins(level, book, page, profile))
                upgraded_ids = {
                    p["media_id"]
                    for pg in upgrade["added"][book]
                    for p in db.list_pins(level, book, int(pg), profile)
                }
                self.assertTrue(added_ids.issubset(upgraded_ids))

                # Also verify restore_default_pins recovers an explicitly deleted pin
                target = next(p for p in db.list_pins(level, book, deleted_page, profile) if p["media_id"] == deleted_id)
                db.delete_pin(target["id"], profile)
                restored = db.restore_default_pins(level, book, deleted_page, profile_id=profile)
                self.assertIn(deleted_id, {p["media_id"] for p in restored})
                self.assertGreaterEqual(len(defaults[level][book][str(deleted_page)]), 1)

    def test_annotations_optimistic_concurrency_conflict(self):
        env = dict(os.environ, EF_SOURCE_ROOT=str(self.folder), EF_DATA_DIR=str(self.folder),
                   EF_STATE_DB=str(self.folder / "conflict.db"))
        json_files.write_json(self.folder / "manifests" / "fixture.json", {"level_id": "fixture"})
        code = """
from fastapi.testclient import TestClient
from src.server import app
with TestClient(app) as client:
    url = '/api/annotations/fixture/sb/3'
    init = client.get(url)
    assert init.status_code == 200
    r0 = init.json()['revision']
    assert init.json()['strokes'] == []

    # Device A saves from r0 -> 200 with new revision r1
    s_a = [{'tool': 'pen', 'color': '#3b82f6', 'width': 6, 'points': [[0.1, 0.1], [0.2, 0.2]]}]
    put_a = client.put(url, json={'strokes': s_a, 'base_revision': r0})
    assert put_a.status_code == 200, put_a.text
    r1 = put_a.json()['revision']
    assert r1 != r0

    # Device B attempts save from stale r0 -> 409 annotation_conflict with server state
    s_b = [{'tool': 'pen', 'color': '#ef4444', 'width': 6, 'points': [[0.5, 0.5], [0.6, 0.6]]}]
    put_b = client.put(url, json={'strokes': s_b, 'base_revision': r0})
    assert put_b.status_code == 409, put_b.text
    detail = put_b.json()['detail']
    assert detail['code'] == 'annotation_conflict'
    assert detail['server_strokes'] == s_a
    assert detail['server_revision'] == r1
    assert client.get(url).json()['strokes'] == s_a

    # Explicit resolution using r1 succeeds -> 200
    put_res = client.put(url, json={'strokes': s_a + s_b, 'base_revision': r1})
    assert put_res.status_code == 200
    assert len(client.get(url).json()['strokes']) == 2

    # Legacy client without base_revision remains compatible
    put_legacy = client.put(url, json={'strokes': s_a})
    assert put_legacy.status_code == 200
    assert client.get(url).json()['strokes'] == s_a
"""
        subprocess.run([sys.executable, "-c", code], env=env, check=True)
