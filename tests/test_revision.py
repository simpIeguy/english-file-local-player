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

from src import db, indexer, indexer_lower, json_files, pdf_renderer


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

    def test_fast_jpeg_and_offline_fallback_preserve_color_and_dimensions(self):
        with pymupdf.open() as doc:
            page = doc.new_page(width=180, height=120)
            page.draw_rect((20, 20, 80, 80), fill=(1, 0, 0))
            pix = page.get_pixmap()
            with patch.object(pdf_renderer, "Image", None):
                offline = pdf_renderer._encode_jpeg(pix)
            with patch.object(pymupdf.Pixmap, "tobytes", side_effect=AssertionError("unexpected fallback")):
                fast = pdf_renderer._encode_jpeg(pix)
            with patch.object(pdf_renderer.Image, "frombytes", side_effect=OSError("codec unavailable")):
                self.assertEqual(pdf_renderer._encode_jpeg(pix), offline)
        for data in (fast, offline):
            self.assertTrue(data.startswith(b"\xff\xd8"))
            decoded = pymupdf.Pixmap(data)
            self.assertEqual((decoded.width, decoded.height), (180, 120))
            red, green, blue = decoded.pixel(50, 50)
            self.assertGreater(red, 240)
            self.assertLess(max(green, blue), 15)

    def test_jpeg_cache_byte_total_tracks_replace_and_clear(self):
        pdf_renderer._cache_put(("a", 1, 1.0), b"x" * 10)
        pdf_renderer._cache_put(("a", 2, 1.0), b"y" * 7)
        self.assertEqual(pdf_renderer.cache_info()["bytes"], 17)
        # Replacing an existing key must not double count the old payload.
        pdf_renderer._cache_put(("a", 1, 1.0), b"z" * 4)
        info = pdf_renderer.cache_info()
        self.assertEqual(info["size"], 2)
        self.assertEqual(info["bytes"], 11)
        self.assertEqual(info["bytes"], sum(len(v) for v in pdf_renderer._CACHE.values()))
        pdf_renderer.clear_cache()
        cleared = pdf_renderer.cache_info()
        self.assertEqual((cleared["size"], cleared["bytes"]), (0, 0))

    def test_jpeg_cache_oversized_page_bypasses_without_evicting(self):
        with patch.object(pdf_renderer, "_CACHE_MAX_BYTES", 8):
            pdf_renderer._cache_put(("keep",), b"k" * 8)
            before = pdf_renderer.cache_info()
            pdf_renderer._cache_put(("huge",), b"h" * 9)
            after = pdf_renderer.cache_info()
        self.assertIsNone(pdf_renderer._cache_get(("huge",)))
        self.assertIsNotNone(pdf_renderer._cache_get(("keep",)))
        self.assertEqual((after["size"], after["bytes"]),
                         (before["size"], before["bytes"]))

    def test_jpeg_cache_evicts_lru_on_byte_budget(self):
        with patch.object(pdf_renderer, "_CACHE_MAX_BYTES", 10):
            pdf_renderer._cache_put(("p1",), b"1" * 4)
            pdf_renderer._cache_put(("p2",), b"2" * 4)
            pdf_renderer._cache_put(("p3",), b"3" * 4)  # 12 > 10 -> evict p1
            self.assertIsNone(pdf_renderer._cache_get(("p1",)))
            pdf_renderer._cache_get(("p2",))             # p2 becomes most recent
            pdf_renderer._cache_put(("p4",), b"4" * 4)   # 12 > 10 -> evict p3
            info = pdf_renderer.cache_info()
        self.assertIsNone(pdf_renderer._cache_get(("p3",)))
        self.assertIsNotNone(pdf_renderer._cache_get(("p2",)))
        self.assertIsNotNone(pdf_renderer._cache_get(("p4",)))
        self.assertEqual((info["size"], info["bytes"]), (2, 8))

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
        self.assertEqual(db.ensure_default_pins(level), 25)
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
                self.assertEqual(db.ensure_default_pins(level, profile), 13)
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
                self.assertEqual(db.ensure_default_pins(level, profile), 10)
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
            "05_intermediate_plus": ("sb", 76, 46, "sb_7.16"),
            "06_upper_intermediate": ("sb", 45, 48, "sb_4.11"),
            "07_advanced": ("sb", 44, 49, "sb_4.11"),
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

    def test_failed_reindex_preserves_previous_library(self):
        lib_a = self.folder / "lib_a"
        lib_b = self.folder / "lib_b"
        lib_c = self.folder / "lib_c"
        for lib, name_tag in ((lib_a, "LIB_A"), (lib_b, "LIB_B"), (lib_c, "LIB_C")):
            p5 = lib / "05. Intermediate Plus"
            p5.mkdir(parents=True)
            with pymupdf.open() as doc:
                doc.new_page().insert_text((50, 50), f"{name_tag} INTPLUS")
                if lib == lib_c:
                    doc.new_page()
                doc.save(p5 / "Student's Book.pdf")
            if lib in (lib_a, lib_b):
                p6 = lib / "06. Upper-Intermediate"
                p6.mkdir(parents=True)
                if lib == lib_a:
                    with pymupdf.open() as doc:
                        doc.new_page().insert_text((50, 50), f"{name_tag} UPPINT")
                        doc.save(p6 / "Student's Book.pdf")
                else:
                    # Corrupt PDF on the second level to simulate mid-scan failure
                    (p6 / "Student's Book.pdf").write_bytes(b"not a valid pdf file")

        data_dir = self.folder / "app_data"
        data_dir.mkdir()
        env = dict(
            os.environ,
            EF_DATA_DIR=str(data_dir),
            EF_STATE_DB=str(data_dir / "state.db"),
        )
        # Never inherit an ambient EF_SOURCE_ROOT: it would override
        # app_settings.json and hide whether a failed index kept the old root.
        env.pop("EF_SOURCE_ROOT", None)
        code = f"""
import json, time, threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from src import server
from src.server import app

lib_a = r'{lib_a}'
lib_b = r'{lib_b}'
lib_c = r'{lib_c}'
manifests_dir = Path(r'{data_dir}') / 'manifests'

def wait_done(cli):
    for _ in range(80):
        st = cli.get('/api/setup/status').json()
        if not st['indexing']:
            return st
        time.sleep(0.05)
    raise AssertionError('indexing timeout')

with TestClient(app) as cli:
    assert cli.post('/api/setup/index', json={{'source_root': lib_a}}).status_code == 202
    st_a = wait_done(cli)
    assert st_a['last_error'] is None, st_a
    assert st_a['manifest_count'] == 2
    assert Path(st_a['source_root']) == Path(lib_a)
    m5_before = (manifests_dir / '05_intermediate_plus.json').read_bytes()
    m6_before = (manifests_dir / '06_upper_intermediate.json').read_bytes()

    # Save SQLite annotation on library A
    stroke = [{{'tool': 'pen', 'color': '#3b82f6', 'width': 6, 'points': [[0.2, 0.2]]}}]
    assert cli.put('/api/annotations/05_intermediate_plus/sb/1', json={{'strokes': stroke}}).status_code == 200

    # Switch to broken library B (level 2 fails mid-scan after level 1 staged)
    assert cli.post('/api/setup/index', json={{'source_root': lib_b}}).status_code == 202
    st_b = wait_done(cli)
    assert st_b['last_error'], st_b
    assert Path(st_b['source_root']) == Path(lib_a), st_b
    assert st_b['library_epoch'] == st_a['library_epoch']
    assert (manifests_dir / '05_intermediate_plus.json').read_bytes() == m5_before
    assert (manifests_dir / '06_upper_intermediate.json').read_bytes() == m6_before
    assert not [p for p in Path(r'{data_dir}').iterdir() if p.name.startswith('.manifests_stage_')]
    # Previous library page render and SQLite annotations keep working cleanly
    assert cli.get('/api/levels/05_intermediate_plus/books/sb/page/1').status_code == 200
    assert cli.get('/api/annotations/05_intermediate_plus/sb/1').json()['strokes'] == stroke

    # Switching to C fails while persisting app_settings: the previous library
    # must stay intact (root, epoch, both manifests) and annotations keep working.
    with patch('src.config.write_json', side_effect=OSError('simulated settings write failure')):
        assert cli.post('/api/setup/index', json={{'source_root': lib_c}}).status_code == 202
        st_fail = wait_done(cli)
    assert st_fail['last_error'] == 'simulated settings write failure', st_fail
    assert Path(st_fail['source_root']) == Path(lib_a), st_fail
    assert st_fail['library_epoch'] == st_a['library_epoch']
    assert (manifests_dir / '05_intermediate_plus.json').read_bytes() == m5_before
    assert (manifests_dir / '06_upper_intermediate.json').read_bytes() == m6_before
    assert cli.get('/api/annotations/05_intermediate_plus/sb/1').json()['strokes'] == stroke

    with patch.dict('os.environ', EF_SOURCE_ROOT=lib_a):
        assert cli.post('/api/setup/index', json={{'source_root': lib_c}}).status_code == 409
        assert (manifests_dir / '06_upper_intermediate.json').read_bytes() == m6_before

    # Pause after replacing files but before switching the root. Both readers
    # must wait for activation, without blocking the scan itself.
    before_root = threading.Event()
    release = threading.Event()
    original = server.set_source_root
    def delayed_activation(root):
        before_root.set()
        assert release.wait(5)
        return original(root)

    def read_at_barrier(started, reader):
        started.set()
        return reader()

    with patch.object(server, 'set_source_root', delayed_activation), ThreadPoolExecutor(2) as pool:
        assert cli.post('/api/setup/index', json={{'source_root': lib_c}}).status_code == 202
        try:
            assert before_root.wait(5)
            started = [threading.Event(), threading.Event()]
            levels = pool.submit(read_at_barrier, started[0], server.list_levels)
            status = pool.submit(read_at_barrier, started[1], lambda: server.setup_status(None))
            assert all(event.wait(2) for event in started)
            assert not any(f.done() for f in (levels, status))
        finally:
            release.set()
        assert len(levels.result(timeout=5)) == 1
        snapshot = status.result(timeout=5)
        assert Path(snapshot['source_root']) == Path(lib_c)
        assert snapshot['manifest_count'] == 1
        assert snapshot['library_epoch'] == st_a['library_epoch'] + 1
    st_c = wait_done(cli)
    assert st_c['last_error'] is None, st_c
    assert Path(st_c['source_root']) == Path(lib_c)
    assert st_c['manifest_count'] == 1
    assert (manifests_dir / '05_intermediate_plus.json').read_bytes() != m5_before
    assert not (manifests_dir / '06_upper_intermediate.json').exists()
    assert cli.get('/api/annotations/05_intermediate_plus/sb/1').json()['strokes'] == stroke

    # A damaged settings document must not unlock materials or be replaced.
    settings = manifests_dir.parent / 'app_settings.json'
    saved_settings = settings.read_bytes()
    settings.write_bytes(b'broken')
    with patch.object(server, 'is_local_client', return_value=False):
        assert cli.get('/api/levels/05_intermediate_plus').json()['keys_hidden']
        assert cli.get('/api/levels/05_intermediate_plus/books/tg/page/1').status_code == 403
    lock_url = '/api/setup/teacher_lock'
    assert cli.post(lock_url, json={{'enabled': False}}).status_code == 503
    assert settings.read_bytes() == b'broken'
    settings.write_bytes(saved_settings)
    assert cli.post(lock_url, json={{'enabled': False}}).status_code == 200
"""
        subprocess.run([sys.executable, "-c", code], env=env, check=True)

    def test_page_text_columns_rotation_and_permissions(self):
        # Two-column layout must read down left column before right column, even with a wide title.
        cols_pdf = self.folder / "cols.pdf"
        with pymupdf.open() as doc:
            p = doc.new_page(width=600, height=800)
            p.insert_text((40, 50), "UNIT 1A WIDE TITLE HEADER ACROSS PAGE")
            p.insert_text((40, 120), "Left one alpha")
            p.insert_text((340, 120), "Right one beta")
            p.insert_text((40, 160), "Left two gamma")
            p.insert_text((340, 160), "Right two delta")
            # Rotated 90deg page
            r = doc.new_page(width=200, height=400)
            r.insert_text((40, 100), "Rotated line")
            r.set_rotation(90)
            # Blank page
            doc.new_page(width=400, height=600)
            doc.save(cols_pdf)

        res_cols = pdf_renderer.page_text(cols_pdf, 1)
        self.assertEqual(res_cols["status"], "available")
        texts = [ln["text"].strip() for ln in res_cols["lines"]]
        self.assertEqual(texts[0], "UNIT 1A WIDE TITLE HEADER ACROSS PAGE")
        self.assertLess(texts.index("Left two gamma"), texts.index("Right one beta"))

        res_rot = pdf_renderer.page_text(cols_pdf, 2)
        self.assertEqual(res_rot["status"], "available")
        self.assertEqual(res_rot["lines"][0]["angle"], 90)
        self.assertTrue(all(0.0 <= v <= 1.0 for v in res_rot["lines"][0]["box"]))

        res_blank = pdf_renderer.page_text(cols_pdf, 3)
        self.assertEqual(res_blank, {"status": "no_text", "lines": []})

        # Copy-restricted PDF must return status=restricted with no text lines
        locked_pdf = self.folder / "locked.pdf"
        with pymupdf.open() as doc:
            doc.new_page().insert_text((50, 50), "Secret")
            doc.save(
                locked_pdf,
                encryption=pymupdf.PDF_ENCRYPT_AES_128,
                owner_pw="owner",
                permissions=int(pymupdf.PDF_PERM_PRINT),
            )
        self.assertEqual(pdf_renderer.page_text(locked_pdf, 1), {"status": "restricted", "lines": []})

        # API route test
        lib = self.folder / "lib"
        lvl = lib / "05. Intermediate Plus"
        lvl.mkdir(parents=True)
        (lvl / "Student's Book.pdf").write_bytes(cols_pdf.read_bytes())
        data_dir = self.folder / "api_data"
        data_dir.mkdir()
        json_files.write_json(
            data_dir / "manifests" / "05_intermediate_plus.json",
            {
                "level_id": "05_intermediate_plus",
                "books": {"sb": {"rel_path": "05. Intermediate Plus/Student's Book.pdf", "pages": 3}},
            },
        )
        env = dict(os.environ, EF_SOURCE_ROOT=str(lib), EF_DATA_DIR=str(data_dir),
                   EF_STATE_DB=str(data_dir / "state.db"))
        code = """
from fastapi.testclient import TestClient
from src.server import app
with TestClient(app) as cli:
    r1 = cli.get('/api/levels/05_intermediate_plus/books/sb/page/1/text')
    assert r1.status_code == 200 and r1.json()['status'] == 'available'
    r3 = cli.get('/api/levels/05_intermediate_plus/books/sb/page/3/text')
    assert r3.status_code == 200 and r3.json()['status'] == 'no_text'
    url = '/api/levels/05_intermediate_plus/books/sb/page/1'
    first = cli.get(url)
    repeat = cli.get(url)
    assert first.status_code == repeat.status_code == 200
    assert first.content == repeat.content
    for response, expected in (
        (first, {'book_lookup', 'pdf_wait', 'pdf_load', 'pdf_render', 'jpeg_encode'}),
        (repeat, {'book_lookup', 'jpeg_hit'}),
    ):
        fields = response.headers['server-timing'].split(', ')
        metrics = dict(field.split(';dur=') for field in fields)
        assert set(metrics) == expected, metrics
        assert all(float(ms) >= 0 for ms in metrics.values())
        assert response.headers['cache-control'] == 'private, max-age=3600'
"""
        subprocess.run([sys.executable, "-c", code], env=env, check=True)

    def test_lower_cpt_vtt_and_unit_enrichment(self):
        vtt_file = self.folder / "sample.vtt"
        vtt_file.write_text(
            "\ufeffWEBVTT\n\n"
            "NOTE editorial comment\nstill ignored\n\n"
            "1\n00:00:00.100 --> 00:00:01.000\n"
            "<v><b>M:</b></v> Hello &amp; welcome\n\n"
            "2\n00:00:01.200 --> 00:00:02.000\n"
            "<v><b>W:</b</v> /&#x0259;/\n",
            encoding="utf-8",
        )
        self.assertEqual(
            indexer_lower._parse_vtt_transcript(str(vtt_file)),
            "M: Hello & welcome\nW: /\u0259/",
        )

        lvl = self.folder / "03. Pre-intermediate"
        sub_dir = lvl / "Teacher's Resources" / "CPT Extras" / "wb" / "subtitle"
        info_dir = lvl / "Teacher's Resources" / "CPT Extras" / "wb" / "info"
        sub_dir.mkdir(parents=True)
        info_dir.mkdir(parents=True)
        (sub_dir / "track_02.vtt").write_bytes(vtt_file.read_bytes())
        (sub_dir / "track_03_alt.vtt").write_text(
            "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nFallback subtitle\n",
            encoding="utf-8",
        )
        json_files.write_json(
            info_dir / "content.json",
            {
                "pageInfo": [
                    {"page": 6, "Audio": [{"file": "track_02.mp3", "subtitle": ["track_02.vtt"]}]},
                    {"page": 8, "Audio": [{"file": "track_03.mp3", "subtitle": ["track_03_alt.vtt"]}]},
                    {"page": 99, "Audio": [{"file": "track_99.mp3"}]},
                ]
            },
        )
        toc = {"1A": {"page": 5}, "1B": {"page": 7}}
        entries = [
            {
                "rel_path": "03. Pre-intermediate/Audio/WB Audio/track_02.mp3",
                "unit_id": None,
                "transcript": None,
            },
            {
                "rel_path": "03. Pre-intermediate/Audio/WB Audio/track_03.mp3",
                "unit_id": "1A",
                "transcript": "Existing PDF script",
            },
            {
                "rel_path": "03. Pre-intermediate/Audio/WB Audio/track_03.mp3",
                "unit_id": None,
                "transcript": "   ",
            },
            {
                "rel_path": "03. Pre-intermediate/Audio/WB Audio/track_99.mp3",
                "unit_id": None,
                "transcript": None,
            },
        ]
        indexer_lower._enrich_audio_from_cpt(str(lvl), "wb", entries, toc)
        self.assertEqual(entries[0]["unit_id"], "1A")
        self.assertEqual(entries[0]["transcript"], "M: Hello & welcome\nW: /\u0259/")
        self.assertEqual(entries[1]["unit_id"], "1A")
        self.assertEqual(entries[1]["transcript"], "Existing PDF script")
        self.assertEqual(entries[2]["unit_id"], "1B")
        self.assertEqual(entries[2]["transcript"], "Fallback subtitle")
        self.assertIsNone(entries[3]["unit_id"])
        self.assertIsNone(entries[3]["transcript"])
        # Missing CPT directory must be a safe no-op
        indexer_lower._enrich_audio_from_cpt(str(lvl), "sb", entries[:1], toc)

    def test_video_transcripts_and_library_compatibility(self):
        # 1) Lower-level video transcript enrichment (direct VTT + content.json subtitle + fallback)
        low_dir = self.folder / "01. Beginner"
        sub_dir = low_dir / "Teacher's Resources" / "CPT Extras" / "sb" / "subtitle"
        info_dir = low_dir / "Teacher's Resources" / "CPT Extras" / "sb" / "info"
        sub_dir.mkdir(parents=True)
        info_dir.mkdir(parents=True)
        (sub_dir / "ef5e_beg_1a_1_listening.vtt").write_text(
            "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\n<v><b>Interviewer:</b></v> Hello!\n",
            encoding="utf-8",
        )
        (sub_dir / "ef5e_beg_1b_alt.vtt").write_text(
            "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nMapped video line\n",
            encoding="utf-8",
        )
        json_files.write_json(
            info_dir / "content.json",
            {"pageInfo": [{"page": 7, "Video": [{"file": "ef5e_beg_1b_1_listening.mp4", "subtitle": ["ef5e_beg_1b_alt.vtt"]}]}]},
        )
        vid_entries = [
            {"id": "ef5e_beg_1a_1_listening", "transcript": None},
            {"id": "ef5e_beg_1b_1_listening", "transcript": None},
            {"id": "ef5e_beg_2a_vocab", "transcript": None},
        ]
        indexer_lower._enrich_video_from_cpt(str(low_dir), vid_entries)
        self.assertEqual(vid_entries[0]["transcript"], "Interviewer: Hello!")
        self.assertEqual(vid_entries[1]["transcript"], "Mapped video line")
        self.assertIsNone(vid_entries[2]["transcript"])

        # 2) Upper-level Video.pdf parsing & permissions + old/new library compatibility
        new_lib = self.folder / "new_lib"
        old_lib = self.folder / "old_lib"
        for lib_root, is_old in ((new_lib, False), (old_lib, True)):
            lv5 = lib_root / "05. Intermediate Plus"
            (lv5 / "Video").mkdir(parents=True)
            with pymupdf.open() as doc:
                doc.new_page().insert_text((50, 50), "SB 05")
                doc.save(lv5 / "Student's Book.pdf")
            for vid_name in (
                "ef5e_intplus_1a_4_listening.mp4",
                "ef5e_intplus_ce1_lead_in.mp4",
                "ef5e_intplus_ce1_conversation.mp4",
                "ef5e_intplus_rc_1and2_video.mp4",
            ):
                (lv5 / "Video" / vid_name).write_bytes(b"mp4")
            with pymupdf.open() as vdoc:
                pg = vdoc.new_page()
                pg.insert_text((50, 70), "1A Listening & Speaking", fontsize=16, fontname="hebo")
                pg.insert_text((50, 95), "Why did they call?", fontsize=10, fontname="hebo")
                pg.insert_text((50, 115), "Interviewer   What is your name?", fontsize=10, fontname="helv")
                pg.insert_text((50, 150), "Colloquial English 1", fontsize=16, fontname="hebo")
                pg.insert_text((50, 175), "An interview with Joa (Lead-in)", fontsize=10, fontname="hebo")
                pg.insert_text((50, 195), "Joa   Hi everyone.", fontsize=10, fontname="helv")
                pg.insert_text((50, 220), "The Conversation", fontsize=10, fontname="hebo")
                pg.insert_text((50, 240), "Tim   Interesting point.", fontsize=10, fontname="helv")
                pg.insert_text((50, 275), "Revise and Check 1&2", fontsize=16, fontname="hebo")
                pg.insert_text((50, 300), "Can you understand these people?", fontsize=10, fontname="hebo")
                pg.insert_text((50, 320), "Male Speaker   Yes indeed.", fontsize=10, fontname="helv")
                vpdf = lv5 / "Video" / "English_File_5th_Edition_Intermediate_Plus_Video.pdf"
                if is_old:
                    vdoc.save(
                        vpdf,
                        encryption=pymupdf.PDF_ENCRYPT_AES_128,
                        owner_pw="owner",
                        permissions=int(pymupdf.PDF_PERM_PRINT),
                    )
                    (lv5 / "legacy_test.doc").write_bytes(b"doc")
                else:
                    vdoc.save(vpdf)

            # Lower level in both old (no CPT Extras) and new (with CPT Extras)
            lv1 = lib_root / "01. Beginner"
            (lv1 / "Video").mkdir(parents=True)
            with pymupdf.open() as doc:
                doc.new_page().insert_text((50, 50), "SB 01")
                doc.save(lv1 / "Student's Book.pdf")
            (lv1 / "Video" / "ef5e_beg_1a_1_listening.mp4").write_bytes(b"mp4")
            if is_old:
                (lv1 / "Presentation Tool.7z").write_bytes(b"7z")
            else:
                sdir = lv1 / "Teacher's Resources" / "CPT Extras" / "sb" / "subtitle"
                sdir.mkdir(parents=True)
                (sdir / "ef5e_beg_1a_1_listening.vtt").write_text(
                    "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nBeginner line\n", encoding="utf-8"
                )

        with patch.object(indexer, "MANIFESTS_DIR", str(self.folder / "new_m")):
            res_new = indexer.index_all_levels(new_lib)
        self.assertEqual({x["level_id"] for x in res_new["indexed"]}, {"01_beginner", "05_intermediate_plus"})
        m1_new = json_files.read_index(self.folder / "new_m" / "01_beginner.json")
        m5_new = json_files.read_index(self.folder / "new_m" / "05_intermediate_plus.json")
        self.assertEqual(m1_new["video"][0]["transcript"], "Beginner line")
        by_id5 = {v["id"]: v for v in m5_new["video"]}
        self.assertEqual(by_id5["ef5e_intplus_1a_4_listening"]["transcript"], "Interviewer: What is your name?")
        self.assertEqual(by_id5["ef5e_intplus_ce1_lead_in"]["transcript"], "Joa: Hi everyone.")
        self.assertEqual(by_id5["ef5e_intplus_ce1_conversation"]["transcript"], "Tim: Interesting point.")
        self.assertEqual(by_id5["ef5e_intplus_rc_1and2_video"]["transcript"], "Male Speaker: Yes indeed.")

        # Old library (encrypted PDF + missing CPT Extras + .7z/.doc) must still index cleanly
        with patch.object(indexer, "MANIFESTS_DIR", str(self.folder / "old_m")):
            res_old = indexer.index_all_levels(old_lib)
        self.assertEqual({x["level_id"] for x in res_old["indexed"]}, {"01_beginner", "05_intermediate_plus"})
        m1_old = json_files.read_index(self.folder / "old_m" / "01_beginner.json")
        m5_old = json_files.read_index(self.folder / "old_m" / "05_intermediate_plus.json")
        self.assertIsNone(m1_old["video"][0]["transcript"])
        self.assertTrue(all(v["transcript"] is None for v in m5_old["video"]))
