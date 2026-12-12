"""Profile deletion is an admin action and never drops data on refusal."""
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import db, json_files


class ProfileAccessTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).resolve().parents[1] / "build_cache"
        cache.mkdir(exist_ok=True)
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir=cache)))
        json_files.write_json(self.folder / "manifests" / "fixture.json", {"level_id": "fixture"})

    def test_deleted_profile_cannot_regain_rows(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        self.enterContext(patch.object(db, "_CONN", conn))
        db.init_db(conn)
        pid = db.create_profile("Class")["id"]
        pins = self.folder / "pins.json"
        json_files.write_json(pins, {"fixture": {"sb": {"1": [
            {"x": .2, "y": .3, "media_id": "test", "media_type": "audio"}
        ]}}})
        self.enterContext(patch.object(db, "default_pins_path", return_value=pins))
        self.assertTrue(db.delete_profile(pid))
        for action, args in (
            (db.set_last_page, ("fixture", "sb", 1)),
            (db.set_page_offset, ("fixture", "sb", 1)),
            (db.create_text_box, ("fixture", "sb", 1, .1, .2, "note")),
            (db.create_pin, ("fixture", "sb", 1, .1, .2, "audio", "test")),
            (db.seed_default_pins, ("fixture",)),
            (db.ensure_default_pins, ("fixture",)),
            (db.restore_default_pins, ("fixture", "sb", 1)),
            (db.reset_default_pins, ("fixture", "sb", 1)),
        ):
            with self.subTest(action=action.__name__), self.assertRaises(db.ProfileDeletedError):
                action(*args, profile_id=pid)
        with self.assertRaises(db.ProfileDeletedError):
            db.create_bookmark(pid, "fixture", "sb", 1, None, "test")
        self.assertFalse(conn.in_transaction)
        self.assertIsNone(db.get_meta(db._seed_key("fixture", pid)))

    def test_profile_delete_access_and_stroke_safety(self):
        # Importing server opens its database. Keep that process off the real state.
        env = dict(
            os.environ,
            EF_SOURCE_ROOT=str(self.folder),
            EF_DATA_DIR=str(self.folder),
            EF_STATE_DB=str(self.folder / "state.db"),
            EF_ADMIN_PIN="135790",
            EF_ALLOW_REMOTE_SETUP="0",
            EF_HOST="127.0.0.1",
            TEMP=str(self.folder),
            TMP=str(self.folder),
            TMPDIR=str(self.folder),
        )
        code = """
from unittest.mock import patch
from fastapi.testclient import TestClient
from src import server

ANNOT = "/api/annotations/fixture/sb/1"
STROKES = [{"tool": "pen", "points": [[0.1, 0.2], [0.3, 0.4]]}]


def new_profile(client, name):
    r = client.post("/api/profiles", json={"name": name})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def with_strokes(client, profile_id):
    r = client.put(ANNOT, headers={"X-EF-Profile": profile_id}, json={"strokes": STROKES})
    assert r.status_code == 200, r.text


with TestClient(server.app) as client:
    # A remote non-admin must be refused even when the request selects the same
    # profile it tries to delete, and its strokes must survive the refusal.
    remote = new_profile(client, "Remote")
    with_strokes(client, remote)
    with patch.object(server, "is_local_client", return_value=False):
        r = client.delete("/api/profiles/%s" % remote,
                          headers={"X-EF-Profile": remote})
        assert r.status_code == 403, r.text
        with patch.object(server, "is_remote_setup_allowed", return_value=True):
            assert client.get("/api/setup/status").json()["is_admin"]
            assert not client.get("/api/profiles").json()["can_delete_profiles"]
            assert client.delete("/api/profiles/" + remote).status_code == 403
        saved = client.get(ANNOT, headers={"X-EF-Profile": remote})
        assert saved.status_code == 200 and saved.json()["strokes"] == STROKES, saved.text
        ids = {p["id"] for p in client.get("/api/profiles").json()["profiles"]}
        assert remote in ids

    # A valid Admin PIN token unlocks deletion for a remote client.
    admin = new_profile(client, "Admin")
    with_strokes(client, admin)
    with patch.object(server, "is_local_client", return_value=False):
        unlock = client.post("/api/setup/admin/unlock", json={"pin": "135790"})
        assert unlock.status_code == 200, unlock.text
        token = unlock.json()["token"]
        r = client.delete("/api/profiles/%s" % admin,
                          headers={"X-EF-Admin-Token": token})
        assert r.status_code == 200 and r.json()["deleted"] is True, r.text
        ids = {p["id"] for p in client.get("/api/profiles").json()["profiles"]}
        assert admin not in ids

    # The host computer remains allowed without any token.
    local = new_profile(client, "Local")
    with_strokes(client, local)
    with patch.object(server, "is_local_client", return_value=True):
        r = client.delete("/api/profiles/%s" % local)
        assert r.status_code == 200 and r.json()["deleted"] is True, r.text

    # The built-in default profile is protected, not deleted.
    with patch.object(server, "is_local_client", return_value=True):
        r = client.delete("/api/profiles/default")
        assert r.status_code == 400, r.text
        ids = {p["id"] for p in client.get("/api/profiles").json()["profiles"]}
        assert "default" in ids

    # Force the exact interleaving between HTTP profile selection and SQL.
    selected = server.get_profile_id
    def delete_after_selection(request):
        profile = selected(request)
        assert profile == remote
        assert server.db.delete_profile(profile)
        return profile

    with patch.object(server, "get_profile_id", delete_after_selection):
        response = client.put(ANNOT, headers={"X-EF-Profile": remote}, json={"strokes": STROKES})
        assert response.status_code == 409, response.text
    assert server.db.get_strokes("fixture", "sb", 1, remote) == []
    assert client.get(ANNOT).json()["strokes"] == []
"""
        subprocess.run([sys.executable, "-c", code], env=env, check=True)


if __name__ == "__main__":
    unittest.main()
