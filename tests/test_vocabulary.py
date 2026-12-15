"""Vocabulary API tests — synthetic isolated subprocess TestClient."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from src import json_files


class VocabularyTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).resolve().parents[1] / "build_cache"
        cache.mkdir(exist_ok=True)
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir=cache)))
        json_files.write_json(self.folder / "manifests" / "fixture.json",
                              {"level_id": "fixture", "books": {"sb": {"pages": 4}}})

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

    def test_vocabulary_crud_and_stale_revisions(self):
        """GET/POST/PUT/DELETE CRUD, stale revisions -> 409, unknown id -> 409."""
        code = r'''
from fastapi.testclient import TestClient
from src import server

VOCAB = "/api/vocabulary"

with TestClient(server.app) as client:
    # Empty to start
    r = client.get(VOCAB)
    assert r.status_code == 200, r.text
    assert r.json() == {"items": []}, r.text

    # Create -> revision 1
    r = client.post(VOCAB, json={"term": "apple", "meaning": "яблоко"})
    assert r.status_code == 200, r.text
    word = r.json()
    assert word["term"] == "apple" and word["meaning"] == "яблоко", word
    assert word["revision"] == 1, word
    wid = word["id"]

    r = client.get(VOCAB)
    items = r.json()["items"]
    assert len(items) == 1 and items[0]["id"] == wid and items[0]["revision"] == 1, items

    # Edit with the current revision -> 2
    r = client.put(VOCAB + "/" + wid,
                   json={"term": "apple", "meaning": "fruit", "base_revision": 1})
    assert r.status_code == 200, r.text
    assert r.json()["revision"] == 2 and r.json()["meaning"] == "fruit", r.json()

    # Stale edit -> 409
    r = client.put(VOCAB + "/" + wid,
                   json={"term": "apple", "meaning": "stale", "base_revision": 1})
    assert r.status_code == 409, f"expected 409, got {r.status_code}: {r.text}"

    # Stale delete -> 409
    r = client.delete(VOCAB + "/" + wid, params={"base_revision": 1})
    assert r.status_code == 409, f"expected 409, got {r.status_code}: {r.text}"

    # Edit an unknown id with a plausible revision -> 409
    r = client.put(VOCAB + "/does-not-exist",
                   json={"term": "x", "meaning": "", "base_revision": 1})
    assert r.status_code == 409, f"expected 409, got {r.status_code}: {r.text}"

    # Delete an unknown id -> 409
    r = client.delete(VOCAB + "/does-not-exist", params={"base_revision": 1})
    assert r.status_code == 409, f"expected 409, got {r.status_code}: {r.text}"

    # Delete with the current revision -> ok
    r = client.delete(VOCAB + "/" + wid, params={"base_revision": 2})
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True}, r.text

    r = client.get(VOCAB)
    assert r.json() == {"items": []}, r.text
'''
        self._run_test(code)

    def test_vocabulary_validation_rejects_bad_input(self):
        """Empty/whitespace/oversized fields and missing revisions -> 422."""
        code = r'''
from fastapi.testclient import TestClient
from src import server

VOCAB = "/api/vocabulary"

with TestClient(server.app) as client:
    # term empty (pydantic min_length) and missing term
    assert client.post(VOCAB, json={"term": ""}).status_code == 422
    assert client.post(VOCAB, json={"meaning": "x"}).status_code == 422
    # whitespace-only term is rejected by the endpoint
    assert client.post(VOCAB, json={"term": "   ", "meaning": "x"}).status_code == 422
    # oversized term / meaning
    assert client.post(VOCAB, json={"term": "a" * 161}).status_code == 422
    assert client.post(VOCAB, json={"term": "ok", "meaning": "b" * 1001}).status_code == 422

    # Valid create, revision 1
    r = client.post(VOCAB, json={"term": "ok"})
    assert r.status_code == 200, r.text
    wid = r.json()["id"]

    # PUT: missing and out-of-range base_revision, whitespace term
    assert client.put(VOCAB + "/" + wid, json={"term": "ok"}).status_code == 422
    assert client.put(VOCAB + "/" + wid, json={"term": "ok", "base_revision": 0}).status_code == 422
    assert client.put(VOCAB + "/" + wid,
                      json={"term": "  ", "base_revision": 1}).status_code == 422

    # DELETE: missing and out-of-range base_revision
    assert client.delete(VOCAB + "/" + wid).status_code == 422
    assert client.delete(VOCAB + "/" + wid, params={"base_revision": 0}).status_code == 422

    # The entry survived every rejected write
    items = client.get(VOCAB).json()["items"]
    assert len(items) == 1 and items[0]["revision"] == 1, items
'''
        self._run_test(code)

    def test_vocabulary_profile_isolated(self):
        """Each profile has its own vocabulary; a word in one is invisible to another."""
        code = r'''
from fastapi.testclient import TestClient
from src import server, db

VOCAB = "/api/vocabulary"

with TestClient(server.app) as client:
    profile_a = db.create_profile("ProfileA")["id"]
    profile_b = db.create_profile("ProfileB")["id"]
    try:
        r = client.post(VOCAB, headers={"X-EF-Profile": profile_a}, json={"term": "alpha"})
        assert r.status_code == 200, r.text
        wid = r.json()["id"]

        # Profile B and the default profile see nothing
        assert client.get(VOCAB, headers={"X-EF-Profile": profile_b}).json() == {"items": []}
        assert client.get(VOCAB).json() == {"items": []}

        # Profile A sees its word
        items = client.get(VOCAB, headers={"X-EF-Profile": profile_a}).json()["items"]
        assert len(items) == 1 and items[0]["id"] == wid, items

        # B cannot edit or delete A's word even with the right revision
        r = client.put(VOCAB + "/" + wid, headers={"X-EF-Profile": profile_b},
                       json={"term": "hijack", "base_revision": 1})
        assert r.status_code == 409, f"expected 409, got {r.status_code}: {r.text}"
        r = client.delete(VOCAB + "/" + wid, headers={"X-EF-Profile": profile_b},
                          params={"base_revision": 1})
        assert r.status_code == 409, f"expected 409, got {r.status_code}: {r.text}"

        # A's word is untouched
        items = client.get(VOCAB, headers={"X-EF-Profile": profile_a}).json()["items"]
        assert len(items) == 1 and items[0]["revision"] == 1, items
    finally:
        db.delete_profile(profile_a)
        db.delete_profile(profile_b)
'''
        self._run_test(code)

    def test_vocabulary_deleted_profile_blocked_and_cleanup(self):
        """Deleted profile: reads fall back, writes return 409, rows are removed."""
        code = r'''
from fastapi.testclient import TestClient
from src import server, db

VOCAB = "/api/vocabulary"

with TestClient(server.app) as client:
    profile_id = db.create_profile("Gone")["id"]
    r = client.post(VOCAB, headers={"X-EF-Profile": profile_id}, json={"term": "temp"})
    assert r.status_code == 200, r.text
    wid = r.json()["id"]
    assert len(db.list_vocabulary(profile_id)) == 1

    assert db.delete_profile(profile_id)

    # A stale GET is tolerated but no longer exposes the deleted word
    r = client.get(VOCAB, headers={"X-EF-Profile": profile_id})
    assert r.status_code == 200, r.text
    assert r.json() == {"items": []}, r.text

    # Writes with an explicit deleted profile are blocked (409), never default
    r = client.post(VOCAB, headers={"X-EF-Profile": profile_id}, json={"term": "blocked"})
    assert r.status_code == 409, f"expected 409, got {r.status_code}: {r.text}"
    r = client.put(VOCAB + "/" + wid, headers={"X-EF-Profile": profile_id},
                   json={"term": "blocked", "base_revision": 1})
    assert r.status_code == 409, f"expected 409, got {r.status_code}: {r.text}"
    r = client.delete(VOCAB + "/" + wid, headers={"X-EF-Profile": profile_id},
                      params={"base_revision": 1})
    assert r.status_code == 409, f"expected 409, got {r.status_code}: {r.text}"

    # Deleted profile's rows were cleaned up and the profile is gone
    assert db.list_vocabulary(profile_id) == []
    assert db.get_profile(profile_id) is None
    # The default profile was never touched by the blocked writes
    assert client.get(VOCAB).json() == {"items": []}
'''
        self._run_test(code)

    def test_vocabulary_persists_after_db_reopen(self):
        """A saved word is still there after the state database is reopened."""
        code = r'''
from fastapi.testclient import TestClient
from src import server, db

VOCAB = "/api/vocabulary"

with TestClient(server.app) as client:
    r = client.post(VOCAB, json={"term": "persist", "meaning": "kept"})
    assert r.status_code == 200, r.text
    wid = r.json()["id"]

    # Simulate an application restart: close and reopen the state database.
    db._conn().close()
    db.connect(str(db.path()))

    items = client.get(VOCAB).json()["items"]
    assert len(items) == 1, items
    assert items[0]["id"] == wid, items
    assert items[0]["term"] == "persist" and items[0]["meaning"] == "kept", items
    assert items[0]["revision"] == 1, items
'''
        self._run_test(code)


if __name__ == "__main__":
    unittest.main()
