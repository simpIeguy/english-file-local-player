"""Diagnostics and SQLite database backup endpoint tests."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from src import json_files


class DatabaseBackupTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).resolve().parents[1] / "build_cache"
        cache.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=cache)))
        self.source_dir = self.root / "source"
        self.data_dir = self.root / "data"
        self.source_dir.mkdir()
        self.data_dir.mkdir()
        json_files.write_json(self.data_dir / "manifests" / "fixture.json", {"level_id": "fixture"})

    def test_diagnostics_and_backup_endpoints(self):
        # Importing server opens its database. Keep that process off the real state.
        env = dict(
            os.environ,
            EF_SOURCE_ROOT=str(self.source_dir),
            EF_DATA_DIR=str(self.data_dir),
            EF_STATE_DB=str(self.data_dir / "state.db"),
            EF_ALLOW_REMOTE_SETUP="0",
            EF_HOST="127.0.0.1",
            TEMP=str(self.root),
            TMP=str(self.root),
            TMPDIR=str(self.root),
        )
        code = """
import json
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from src import config, server

ANNOT = "/api/annotations/fixture/sb/1"
STROKES_1 = [{"tool": "pen", "points": [[0.1, 0.2], [0.3, 0.4]]}]
STROKES_2 = [{"tool": "pen", "points": [[0.5, 0.6], [0.7, 0.8]]}]
BACKUPS_DIR = config.DATA_DIR / "backups"


def new_profile(client, name):
    r = client.post("/api/profiles", json={"name": name})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def put_strokes(client, profile_id, strokes):
    r = client.put(ANNOT, headers={"X-EF-Profile": profile_id}, json={"strokes": strokes})
    assert r.status_code == 200, r.text


def check_snapshot(path, expected_profiles, unexpected_profiles, expected_strokes):
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        pids = {row[0] for row in conn.execute("SELECT id FROM profiles").fetchall()}
        assert expected_profiles <= pids
        assert not (unexpected_profiles & pids)
        for pid, strokes in expected_strokes.items():
            row = conn.execute(
                "SELECT strokes_json FROM annotations "
                "WHERE profile_id = ? AND level_id = 'fixture' AND book = 'sb' AND page = 1",
                (pid,),
            ).fetchone()
            assert row is not None and json.loads(row[0]) == strokes
    finally:
        conn.close()


with TestClient(server.app) as client:
    # Remote clients are refused on both routes, with or without the backup header.
    with patch.object(server, "is_local_client", return_value=False):
        assert client.get("/api/setup/diagnostics").status_code == 403
        assert client.post("/api/setup/backup").status_code == 403
        assert client.post("/api/setup/backup", headers={"X-EF-Backup": "create"}).status_code == 403

    with patch.object(server, "is_local_client", return_value=True):
        # Missing or wrong backup confirmation header is refused even locally.
        assert client.post("/api/setup/backup").status_code == 403
        assert client.post("/api/setup/backup", headers={"X-EF-Backup": "other"}).status_code == 403

        # Diagnostics returns database health, cache stats, and active encoder.
        diag = client.get("/api/setup/diagnostics")
        assert diag.status_code == 200, diag.text
        payload = diag.json()
        assert payload["database"] == "ok"
        assert payload["encoder"] in ("Pillow", "MuPDF")
        cache = payload["cache"]
        assert {"size", "max", "bytes", "max_bytes"} <= cache.keys()
        assert all(isinstance(cache[k], int) and cache[k] >= 0 for k in ("size", "max", "bytes", "max_bytes"))

        # First snapshot captures profile 1 and its committed strokes.
        p1 = new_profile(client, "Class A")
        put_strokes(client, p1, STROKES_1)
        r1 = client.post("/api/setup/backup", headers={"X-EF-Backup": "create"})
        assert r1.status_code == 200, r1.text
        fn1 = r1.json()["filename"]
        assert Path(fn1).name == fn1 and fn1.endswith(".db")
        snap1 = BACKUPS_DIR / fn1
        assert snap1.is_file()

        # Second snapshot gets a unique filename and captures both profiles/strokes.
        p2 = new_profile(client, "Class B")
        put_strokes(client, p2, STROKES_2)
        r2 = client.post("/api/setup/backup", headers={"X-EF-Backup": "create"})
        assert r2.status_code == 200, r2.text
        fn2 = r2.json()["filename"]
        assert Path(fn2).name == fn2 and fn2.endswith(".db")
        assert fn2 != fn1
        snap2 = BACKUPS_DIR / fn2
        assert snap2.is_file()

        check_snapshot(snap1, {"default", p1}, {p2}, {p1: STROKES_1})
        check_snapshot(snap2, {"default", p1, p2}, set(), {p1: STROKES_1, p2: STROKES_2})

        # Forced database check failure returns 500 without leaking details or leaving partial files.
        before_files = sorted(p.name for p in BACKUPS_DIR.iterdir())
        with patch("src.db._check_database", side_effect=sqlite3.DatabaseError("private marker")):
            fail = client.post("/api/setup/backup", headers={"X-EF-Backup": "create"})
            assert fail.status_code == 500, fail.text
            assert "private marker" not in fail.text
        after_files = sorted(p.name for p in BACKUPS_DIR.iterdir())
        assert after_files == before_files

        with patch.object(Path, "rename", side_effect=PermissionError("locked")):
            assert client.post("/api/setup/backup", headers={"X-EF-Backup": "create"}).status_code == 500
        with patch.object(server.db, "_read_only_state", side_effect=TimeoutError("busy")):
            assert client.post("/api/setup/backup", headers={"X-EF-Backup": "create"}).status_code == 500
        assert sorted(p.name for p in BACKUPS_DIR.iterdir()) == before_files
        with patch.object(server, "_source_root", return_value=config.DATA_DIR.resolve()):
            assert client.post("/api/setup/backup", headers={"X-EF-Backup": "create"}).status_code == 409
        assert sorted(p.name for p in BACKUPS_DIR.iterdir()) == before_files

        # A restore into a separate file must work through the normal startup schema.
        restored = shutil.copyfile(snap2, config.DATA_DIR / "restored.db")
        with sqlite3.connect(restored) as conn:
            server.db.init_db(conn)
        conn.close()
        check_snapshot(restored, {"default", p1, p2}, set(), {p1: STROKES_1, p2: STROKES_2})

        # Pause validation to overlap a profile write and a second backup.
        started = Event()
        resume = Event()
        original_check = server.db._check_database

        def delayed_check(snapshot):
            started.set()
            assert resume.wait(10)
            original_check(snapshot)

        with patch.object(server.db, "_check_database", delayed_check), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(client.post, "/api/setup/backup", headers={"X-EF-Backup": "create"})
            try:
                assert started.wait(5)
                assert client.post("/api/setup/backup", headers={"X-EF-Backup": "create"}).status_code == 409
                p3 = new_profile(client, "Class C")
            finally:
                resume.set()
            completed = pending.result(timeout=5)
            assert completed.status_code == 200
            check_snapshot(BACKUPS_DIR / completed.json()["filename"], {p1, p2}, {p3}, {p1: STROKES_1})
"""
        subprocess.run([sys.executable, "-c", code], env=env, check=True)


if __name__ == "__main__":
    unittest.main()
