"""Lesson plan API tests — synthetic isolated subprocess TestClient.

Covers GET/PUT /api/plan/{level_id}: page, audio, video and question round trip,
stale revision (409), invalid pages/media IDs (422), nonexistent level (404),
per-profile isolation, remote GET/PUT blocked (403) with Teacher Lock off, and
profile-deletion cleanup.

Each test method runs one fresh subprocess with its own EF_DATA_DIR/EF_STATE_DB
manifests folder, mirroring tests/test_curtains.py.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from src import json_files


class LessonPlanTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).resolve().parents[1] / "build_cache"
        cache.mkdir(exist_ok=True)
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir=cache)))
        json_files.write_json(
            self.folder / "manifests" / "planfix.json",
            {
                "level_id": "planfix",
                "books": {"sb": {"pages": 6}, "wb": {"pages": 4}, "tg": {"pages": 2}},
                "audio": [{"id": "track-a"}, {"id": "track-b"}],
                "video": [{"id": "vid-1", "subtitle_edition": {"id": "vid-1_subtitles"}}],
            },
        )
        (self.folder / "source").mkdir()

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
        (self.folder / "source").mkdir(exist_ok=True)
        result = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_lesson_plan_page_audio_video_question_round_trip(self):
        """Mixed page/audio/video/question steps round trip through GET/PUT."""
        code = r'''
from fastapi.testclient import TestClient
from src import server

URL = "/api/plan/planfix"
steps = [
    {"kind": "page", "book": "sb", "page": 3},
    {"kind": "audio", "id": "track-a"},
    {"kind": "video", "id": "vid-1"},
    {"kind": "video", "id": "vid-1_subtitles"},
    {"kind": "question", "question": "What is the time?", "answer": "It is three o'clock."},
]

with TestClient(server.app) as client:
    # Empty plan for a fresh level
    r = client.get(URL)
    assert r.status_code == 200, r.text
    assert r.json() == {"items": [], "revision": 0, "editable": True}, r.text
    assert r.headers["cache-control"] == "no-store"

    # PUT stores every step kind and bumps revision 0 -> 1
    r = client.put(URL, json={"items": steps, "base_revision": 0})
    assert r.status_code == 200, r.text
    assert r.json() == {"items": steps, "revision": 1, "editable": True}, r.text

    # GET reflects the stored plan
    r = client.get(URL)
    assert r.status_code == 200, r.text
    assert r.json() == {"items": steps, "revision": 1, "editable": True}, r.text

    # A second PUT on top of revision 1 bumps to revision 2
    more = [{"kind": "page", "book": "wb", "page": 2}]
    r = client.put(URL, json={"items": more, "base_revision": 1})
    assert r.status_code == 200, r.text
    assert r.json()["revision"] == 2, r.text
    r = client.get(URL)
    assert r.json()["items"] == more and r.json()["revision"] == 2, r.text
'''
        self._run_test(code)

    def test_lesson_plan_stale_revision_conflict_409(self):
        """PUT with an outdated base_revision returns 409."""
        code = r'''
from fastapi.testclient import TestClient
from src import server

URL = "/api/plan/planfix"
step = {"kind": "page", "book": "sb", "page": 1}

with TestClient(server.app) as client:
    r = client.put(URL, json={"items": [step], "base_revision": 0})
    assert r.status_code == 200, r.text
    assert r.json()["revision"] == 1, r.text

    # base_revision 0 is stale now (current revision is 1)
    r = client.put(URL, json={"items": [], "base_revision": 0})
    assert r.status_code == 409, f"expected 409, got {r.status_code}: {r.text}"
    # The plan is untouched by the failed write
    r = client.get(URL)
    assert r.status_code == 200 and r.json()["revision"] == 1, r.text
'''
        self._run_test(code)

    def test_lesson_plan_invalid_pages_media_question_422(self):
        """Invalid page numbers, unknown media ids, empty questions and too many
        steps are rejected with 422."""
        code = r'''
from fastapi.testclient import TestClient
from src import server

URL = "/api/plan/planfix"

with TestClient(server.app) as client:
    # Page beyond the level's book pages
    r = client.put(URL, json={"items": [{"kind": "page", "book": "sb", "page": 99}],
                            "base_revision": 0})
    assert r.status_code == 422 and "Page unavailable" in r.text, r.text

    # Unknown audio id
    r = client.put(URL, json={"items": [{"kind": "audio", "id": "no-such-track"}],
                            "base_revision": 0})
    assert r.status_code == 422 and "Media unavailable" in r.text, r.text

    # Unknown video id
    r = client.put(URL, json={"items": [{"kind": "video", "id": "no-such-vid"}],
                            "base_revision": 0})
    assert r.status_code == 422 and "Media unavailable" in r.text, r.text

    # Empty question (pydantic min_length=1) and whitespace-only question
    # (the endpoint's custom "Enter a question") are both rejected with 422
    r = client.put(URL, json={"items": [{"kind": "question", "question": ""}],
                            "base_revision": 0})
    assert r.status_code == 422, r.text

    r = client.put(URL, json={"items": [{"kind": "question", "question": "   "}],
                            "base_revision": 0})
    assert r.status_code == 422 and "Enter a question" in r.text, r.text

    # More than 60 steps
    many = [{"kind": "page", "book": "sb", "page": 1}] * 61
    r = client.put(URL, json={"items": many, "base_revision": 0})
    assert r.status_code == 422 and "Maximum 60 steps" in r.text, r.text

    # Nothing was persisted by the rejected writes
    r = client.get(URL)
    assert r.status_code == 200 and r.json() == {"items": [], "revision": 0, "editable": True}, r.text
'''
        self._run_test(code)

    def test_lesson_plan_nonexistent_level_404(self):
        """GET/PUT on a level with no manifest returns 404."""
        code = r'''
from fastapi.testclient import TestClient
from src import server

URL = "/api/plan/ghost"

with TestClient(server.app) as client:
    r = client.get(URL)
    assert r.status_code == 404, f"expected 404, got {r.status_code}: {r.text}"
    r = client.put(URL, json={"items": [], "base_revision": 0})
    assert r.status_code == 404, f"expected 404, got {r.status_code}: {r.text}"
'''
        self._run_test(code)

    def test_lesson_plan_other_profile_hidden(self):
        """One profile's plan is invisible to another profile."""
        code = r'''
from fastapi.testclient import TestClient
from src import server, db
from src.db import create_profile, delete_profile

URL = "/api/plan/planfix"
step = {"kind": "page", "book": "sb", "page": 1}

with TestClient(server.app) as client:
    profile_a = create_profile("PlanA")["id"]
    profile_b = create_profile("PlanB")["id"]
    try:
        r = client.put(URL, headers={"X-EF-Profile": profile_a},
                       json={"items": [step], "base_revision": 0})
        assert r.status_code == 200, r.text
        assert r.json()["revision"] == 1, r.text

        # Profile B sees nothing
        r = client.get(URL, headers={"X-EF-Profile": profile_b})
        assert r.status_code == 200, r.text
        assert r.json() == {"items": [], "revision": 0, "editable": True}, r.text

        # Profile A still sees its own plan
        r = client.get(URL, headers={"X-EF-Profile": profile_a})
        assert r.status_code == 200, r.text
        assert r.json()["items"] == [step] and r.json()["revision"] == 1, r.text
    finally:
        delete_profile(profile_a)
        delete_profile(profile_b)
'''
        self._run_test(code)

    def test_lesson_plan_remote_get_put_blocked_403_teacher_lock_off(self):
        """Remote (non-local) clients are blocked for plan GET and PUT even when
        Teacher Lock is off, because lesson plans are local only."""
        code = r'''
from unittest.mock import patch
from fastapi.testclient import TestClient
from src import server

URL = "/api/plan/planfix"

with TestClient(server.app) as client:
    # Control: local client works
    assert server.get_teacher_lock() is False
    r = client.get(URL)
    assert r.status_code == 200, r.text

    # Remote client: Teacher Lock off, yet plans remain local only
    with patch.object(server, "is_local_client", return_value=False):
        r = client.get(URL)
        assert r.status_code == 403, f"expected 403, got {r.status_code}: {r.text}"
        r = client.put(URL, json={"items": [{"kind": "page", "book": "sb", "page": 1}],
                                  "base_revision": 0})
        assert r.status_code == 403, f"expected 403, got {r.status_code}: {r.text}"
'''
        self._run_test(code)

    def test_lesson_plan_keeps_only_existing_unavailable_steps(self):
        self._run_test(r'''
from fastapi.testclient import TestClient
from unittest.mock import patch
from src import server
url = "/api/plan/planfix"
page = {"kind": "page", "book": "sb", "page": 6}
clip = {"kind": "video", "id": "vid-1"}
question = {"kind": "question", "question": "Why?", "answer": "Because."}
with TestClient(server.app) as client:
    def save(steps, revision):
        return client.put(url, json={"items": steps, "base_revision": revision})
    assert save([page, clip], 0).status_code == 200
    with patch.object(server, "_load_manifest", return_value={"books": {"sb": {"pages": 2}}}):
        assert save([clip, question, page], 1).status_code == 200
        assert save([page], 1).status_code == 409
        for extra in [clip, page, dict(clip, id="unknown")]:
            assert save([page, clip, extra], 2).status_code == 422
        assert client.get(url).json()["items"] == [clip, question, page]
        assert save([question], 2).status_code == 200
        assert save([question, clip], 3).status_code == 422
''')

    def test_lesson_plan_deletion_cleanup(self):
        """Deleting a profile removes its lesson plan rows."""
        code = r'''
import sqlite3
from fastapi.testclient import TestClient
from src import server, db
from src.db import create_profile, delete_profile

URL = "/api/plan/planfix"
step = {"kind": "page", "book": "sb", "page": 1}

with TestClient(server.app) as client:
    profile = create_profile("Cleanup")["id"]
    try:
        r = client.put(URL, headers={"X-EF-Profile": profile},
                       json={"items": [step], "base_revision": 0})
        assert r.status_code == 200, r.text

        delete_profile(profile)

        for endpoint in (URL, "/api/vocabulary"):
            r = client.get(endpoint, headers={"X-EF-Profile": profile, "X-EF-Require-Profile": "1"})
            assert r.status_code == 409, r.text

        # The profile's plan is gone: fresh empty plan, revision 0
        r = client.get(URL, headers={"X-EF-Profile": profile})
        assert r.status_code == 200, r.text
        assert r.json() == {"items": [], "revision": 0, "editable": True}, r.text

        # Underlying row removed as well. Open our own connection; do not
        # close db._conn(), which is the server's shared connection.
        conn = sqlite3.connect(db.path())
        try:
            row = conn.execute(
                "SELECT 1 FROM lesson_plans WHERE profile_id=? AND level_id=?",
                (profile, "planfix")).fetchone()
            assert row is None, "lesson_plans row should be deleted"
        finally:
            conn.close()
    finally:
        try:
            delete_profile(profile)
        except ValueError:
            pass
'''
        self._run_test(code)


if __name__ == "__main__":
    unittest.main()
