"""Curtains API tests — synthetic isolated subprocess TestClient."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from src import json_files


class CurtainsTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).resolve().parents[1] / "build_cache"
        cache.mkdir(exist_ok=True)
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir=cache)))
        json_files.write_json(self.folder / "manifests" / "fixture.json", {"level_id": "fixture", "books": {"sb": {"pages": 4}}})

    def _run_test(self, code):
        env = dict(
            os.environ,
            EF_SOURCE_ROOT=str(self.folder / "source"),
            EF_DATA_DIR=str(self.folder),
            EF_STATE_DB=str(self.folder / "state.db"),
            EF_ADMIN_PIN="135790",
            EF_ALLOW_REMOTE_SETUP="0",
            EF_HOST="127.0.0.1",
            TEMP=str(self.folder),
            TMP=str(self.folder),
            TMPDIR=str(self.folder),
        )
        (self.folder / "source").mkdir()
        result = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_curtains_basic_get_put_revision(self):
        """GET /api/curtains/fixture/sb/1 => {items:[],revision:0,editable:true},
        PUT with items => revision 1, stale conflict 409, invalid geometry 422."""
        code = r'''
from unittest.mock import patch
from fastapi.testclient import TestClient
from src import server, db

CURTAINS = "/api/curtains/fixture/sb/1"

with TestClient(server.app) as client:
    # Initial GET: empty items, revision 0, editable true
    r = client.get(CURTAINS)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data == {"items": [], "revision": 0, "editable": True}, f"got {data}"

    # PUT valid geometry -> revision 1
    r = client.put(CURTAINS, json={
        "items": [{"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.2, "open": False}],
        "base_revision": 0,
    })
    assert r.status_code == 200, r.text
    assert r.json()["revision"] == 1, f"got revision {r.json().get('revision')}"

    # Stale base_revision -> 409 conflict
    r = client.put(CURTAINS, json={
        "items": [],
        "base_revision": 0,  # outdated, current is 1
    })
    assert r.status_code == 409, f"expected 409, got {r.status_code}: {r.text}"

    # Invalid geometry (negative width) -> 422
    r = client.put(CURTAINS, json={
        "items": [{"x": 0.1, "y": 0.2, "w": -0.1, "h": 0.2}],
        "base_revision": 1,
    })
    assert r.status_code == 422, f"expected 422, got {r.status_code}: {r.text}"
'''
        self._run_test(code)

    def test_curtains_other_profile_isolated(self):
        """Other profile's curtains are isolated — PUT on one profile does not affect another."""
        code = r'''
from unittest.mock import patch
from fastapi.testclient import TestClient
from src import server, db, json_files
from src.db import create_profile, delete_profile

CURTAINS = "/api/curtains/fixture/sb/1"

with TestClient(server.app) as client:
    # Create two profiles
    profile_a = db.create_profile("ProfileA")["id"]
    profile_b = db.create_profile("ProfileB")["id"]

    try:
        # Set curtains for profile A
        r = client.put(CURTAINS,
                       headers={"X-EF-Profile": profile_a},
                       json={"items": [{"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.2}],
                               "base_revision": 0})
        assert r.status_code == 200, r.text

        # Profile B should see empty curtains
        r = client.get(CURTAINS, headers={"X-EF-Profile": profile_b})
        assert r.status_code == 200, r.text
        assert r.json() == {"items": [], "revision": 0, "editable": True}, r.text

        r = client.get(CURTAINS, headers={"X-EF-Profile": profile_a})
        assert r.status_code == 200, r.text
        assert len(r.json()["items"]) == 1 and r.json()["revision"] == 1, r.text
    finally:
        delete_profile(profile_a)
        delete_profile(profile_b)
'''
        self._run_test(code)

    def test_curtains_teacher_lock_remote_false(self):
        """Remote client with Teacher Lock cannot PUT curtains (403)."""
        code = r'''
from unittest.mock import patch
from fastapi.testclient import TestClient
from src import server, db, json_files
from src.db import create_profile, delete_profile

CURTAINS = "/api/curtains/fixture/sb/1"

with TestClient(server.app) as client:
    # Create remote profile
    profile = db.create_profile("Remote")["id"]
    try:
        # Teacher Lock enabled, non-local client
        with patch.object(server, "get_teacher_lock", return_value=True):
            with patch.object(server, "is_local_client", return_value=False):
                # Initial GET should work
                r = client.get(CURTAINS, headers={"X-EF-Profile": profile})
                assert r.status_code == 200, r.text

                # PUT should be forbidden (403) when remote + teacher lock
                assert r.json()["editable"] is False
                assert client.get("/api/curtains/fixture/tg/1").status_code == 403
                r = client.put(CURTAINS, headers={"X-EF-Profile": profile},
                               json={"items": [{"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.2}],
                                       "base_revision": 0})
                assert r.status_code == 403, f"expected 403, got {r.status_code}: {r.text}"
    finally:
        delete_profile(profile)
'''
        self._run_test(code)


if __name__ == "__main__":
    unittest.main()
