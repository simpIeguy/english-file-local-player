"""Live lesson (/api/live) API tests — synthetic isolated subprocess TestClient."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from src import json_files


class LiveLessonTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).resolve().parents[1] / "build_cache"
        cache.mkdir(exist_ok=True)
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir=cache)))
        json_files.write_json(
            self.folder / "manifests" / "fixture.json",
            {
                "level_id": "fixture",
                "books": {
                    "sb": {"pages": 4},
                    "wb": {"pages": 4},
                    "tg": {"pages": 4},
                },
            },
        )
        (self.folder / "source").mkdir()

    def _run_test(self, code, *, classroom=True):
        if classroom:
            code = "from src import server\nserver.is_lan_mode = lambda: True\nserver.lan_urls = lambda: []\n" + code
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
        result = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_live_disabled_outside_lan(self):
        """GET and POST /api/live return 403 when EF_HOST is loopback (non-LAN)."""
        code = r'''
from fastapi.testclient import TestClient
from src import server

with TestClient(server.app) as client:
    r = client.get("/api/live")
    assert r.status_code == 403, f"expected 403, got {r.status_code}: {r.text}"

    r = client.post(
        "/api/live",
        headers={"X-EF-Live": "control"},
        json={
            "action": "start",
            "level_id": "fixture",
            "book": "sb",
            "page": 1,
            "epoch": server._index_state["epoch"],
        },
    )
    assert r.status_code == 403, f"expected 403, got {r.status_code}: {r.text}"
'''
        self._run_test(code, classroom=False)

    def test_live_access_control_header_and_nonlocal(self):
        """POST /api/live requires X-EF-Live: control and a local client; nonlocal can only GET."""
        code = r'''
from unittest.mock import patch
from fastapi.testclient import TestClient
from src import server

payload = {
    "action": "start",
    "level_id": "fixture",
    "book": "sb",
    "page": 1,
    "epoch": 1,
}

with TestClient(server.app) as client:
    # Missing X-EF-Live header -> 403
    r = client.post("/api/live", json=payload)
    assert r.status_code == 403, f"expected 403 without header, got {r.status_code}: {r.text}"

    # Wrong X-EF-Live header -> 403
    r = client.post("/api/live", headers={"X-EF-Live": "viewer"}, json=payload)
    assert r.status_code == 403, f"expected 403 with wrong header, got {r.status_code}: {r.text}"

    # Nonlocal client cannot control even with header -> 403, but can GET -> 200
    with patch.object(server, "is_local_client", return_value=False):
        r = client.post("/api/live", headers={"X-EF-Live": "control"}, json=payload)
        assert r.status_code == 403, f"expected 403 for nonlocal, got {r.status_code}: {r.text}"

        r = client.get("/api/live")
        assert r.status_code == 200, f"expected 200 for nonlocal GET, got {r.status_code}: {r.text}"
        assert r.json() == {"active": False}, r.json()
'''
        self._run_test(code)

    def test_live_only_sb_and_wb_and_bounds(self):
        """Live sharing allows only 'sb' and 'wb' within manifest page bounds."""
        code = r'''
from fastapi.testclient import TestClient
from src import server

HDR = {"X-EF-Live": "control"}

with TestClient(server.app) as client:
    epoch = server._index_state["epoch"]

    # Teacher's Guide ('tg') rejected by LiveCommand schema -> 422
    r = client.post("/api/live", headers=HDR, json={
        "action": "start", "level_id": "fixture", "book": "tg", "page": 1, "epoch": epoch,
    })
    assert r.status_code == 422, f"expected 422 for tg, got {r.status_code}: {r.text}"

    # Missing book / level_id -> 422
    r = client.post("/api/live", headers=HDR, json={
        "action": "start", "level_id": "", "book": "sb", "page": 1, "epoch": epoch,
    })
    assert r.status_code == 422, f"expected 422 for empty level_id, got {r.status_code}: {r.text}"

    r = client.post("/api/live", headers=HDR, json={
        "action": "start", "level_id": "fixture", "book": None, "page": 1, "epoch": epoch,
    })
    assert r.status_code == 422, f"expected 422 for None book, got {r.status_code}: {r.text}"

    # Page out of bounds -> 422
    r = client.post("/api/live", headers=HDR, json={
        "action": "start", "level_id": "fixture", "book": "sb", "page": 5, "epoch": epoch,
    })
    assert r.status_code == 422, f"expected 422 for out-of-bounds page, got {r.status_code}: {r.text}"

    # Both 'sb' and 'wb' succeed
    for book in ("sb", "wb"):
        r = client.post("/api/live", headers=HDR, json={
            "action": "start", "level_id": "fixture", "book": book, "page": 2, "epoch": epoch,
        })
        assert r.status_code == 200, f"expected 200 for {book}, got {r.status_code}: {r.text}"
        tok = r.json()["token"]
        r = client.post("/api/live", headers=HDR, json={"action": "stop", "token": tok})
        assert r.status_code == 200, r.text
'''
        self._run_test(code)

    def test_live_start_update_stop_no_leakage_and_closed_curtains_only(self):
        """Follow response exposes only closed curtains and never leaks token or profile."""
        code = r'''
from unittest.mock import patch
from fastapi.testclient import TestClient
from src import server

HDR = {"X-EF-Live": "control"}

with TestClient(server.app) as client:
    epoch = server._index_state["epoch"]

    # Configure one closed and one open curtain on fixture/sb/1
    r = client.put("/api/curtains/fixture/sb/1", json={
        "items": [
            {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.2, "open": False},
            {"x": 0.5, "y": 0.5, "w": 0.2, "h": 0.2, "open": True},
        ],
        "base_revision": 0,
    })
    assert r.status_code == 200, r.text

    # Start live session
    r = client.post("/api/live", headers=HDR, json={
        "action": "start", "level_id": "fixture", "book": "sb", "page": 1, "epoch": epoch,
    })
    assert r.status_code == 200, r.text
    assert r.headers.get("cache-control") == "no-store"
    token = r.json()["token"]
    assert isinstance(token, str) and len(token) > 0

    # Follow from nonlocal client: no token/profile leakage, only closed curtain
    with patch.object(server, "is_local_client", return_value=False):
        r = client.get("/api/live")
        assert r.status_code == 200, r.text
        assert r.headers.get("cache-control") == "no-store"
        data = r.json()
        assert "token" not in data, f"token leaked: {data}"
        assert "profile" not in data, f"profile leaked: {data}"
        assert data == {
            "active": True,
            "level_id": "fixture",
            "book": "sb",
            "page": 1,
            "epoch": epoch,
            "curtains": [{"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.2}],
        }, f"unexpected follow payload: {data}"

    # Update to wb page 3
    r = client.post("/api/live", headers=HDR, json={
        "action": "update", "token": token, "level_id": "fixture", "book": "wb", "page": 3, "epoch": epoch,
    })
    assert r.status_code == 200, r.text
    assert r.json()["token"] == token

    r = client.get("/api/live")
    assert r.status_code == 200, r.text
    assert r.json() == {
        "active": True,
        "level_id": "fixture",
        "book": "wb",
        "page": 3,
        "epoch": epoch,
        "curtains": [],
    }, r.json()

    # Stop session
    r = client.post("/api/live", headers=HDR, json={"action": "stop", "token": token})
    assert r.status_code == 200, r.text
    assert r.json() == {"active": False}, r.json()

    r = client.get("/api/live")
    assert r.status_code == 200, r.text
    assert r.json() == {"active": False}, r.json()
'''
        self._run_test(code)

    def test_live_tokens_and_second_tab_conflict(self):
        """Wrong/stale tokens, second-tab start, and profile change on update return 409."""
        code = r'''
from fastapi.testclient import TestClient
from src import server, db

HDR = {"X-EF-Live": "control"}

with TestClient(server.app) as client:
    epoch = server._index_state["epoch"]
    prof_a = db.create_profile("TeacherA")["id"]
    prof_b = db.create_profile("TeacherB")["id"]

    try:
        # Start on profile A
        r = client.post("/api/live", headers={**HDR, "X-EF-Profile": prof_a}, json={
            "action": "start", "level_id": "fixture", "book": "sb", "page": 1, "epoch": epoch,
        })
        assert r.status_code == 200, r.text
        token = r.json()["token"]

        # Second tab start -> 409
        r = client.post("/api/live", headers={**HDR, "X-EF-Profile": prof_a}, json={
            "action": "start", "level_id": "fixture", "book": "sb", "page": 2, "epoch": epoch,
        })
        assert r.status_code == 409, f"expected 409 for second tab, got {r.status_code}: {r.text}"

        # Wrong token on update and stop -> 409
        r = client.post("/api/live", headers={**HDR, "X-EF-Profile": prof_a}, json={
            "action": "update", "token": "wrong-token", "level_id": "fixture", "book": "sb", "page": 2, "epoch": epoch,
        })
        assert r.status_code == 409, f"expected 409 for wrong token update, got {r.status_code}: {r.text}"

        r = client.post("/api/live", headers={**HDR, "X-EF-Profile": prof_a}, json={
            "action": "stop", "token": "wrong-token",
        })
        assert r.status_code == 409, f"expected 409 for wrong token stop, got {r.status_code}: {r.text}"

        # Profile change during update -> 409 and clears session
        r = client.post("/api/live", headers={**HDR, "X-EF-Profile": prof_b}, json={
            "action": "update", "token": token, "level_id": "fixture", "book": "sb", "page": 2, "epoch": epoch,
        })
        assert r.status_code == 409, f"expected 409 for profile change, got {r.status_code}: {r.text}"
        assert client.get("/api/live").json() == {"active": False}

        # Stale token after session ended -> 409
        r = client.post("/api/live", headers={**HDR, "X-EF-Profile": prof_a}, json={
            "action": "update", "token": token, "level_id": "fixture", "book": "sb", "page": 2, "epoch": epoch,
        })
        assert r.status_code == 409, f"expected 409 for stale token update, got {r.status_code}: {r.text}"

        r = client.post("/api/live", headers={**HDR, "X-EF-Profile": prof_a}, json={
            "action": "stop", "token": token,
        })
        assert r.status_code == 409, f"expected 409 for stale token stop, got {r.status_code}: {r.text}"
    finally:
        db.delete_profile(prof_a)
        db.delete_profile(prof_b)
'''
        self._run_test(code)

    def test_live_expiry_via_perf_counter(self):
        """Session expires after 12s without heartbeat when perf_counter advances."""
        code = r'''
from unittest.mock import patch
from fastapi.testclient import TestClient
from src import server

HDR = {"X-EF-Live": "control"}

with TestClient(server.app) as client:
    epoch = server._index_state["epoch"]
    now = [100.0]

    with patch.object(server, "perf_counter", side_effect=lambda: now[0]):
        r = client.post("/api/live", headers=HDR, json={
            "action": "start", "level_id": "fixture", "book": "sb", "page": 1, "epoch": epoch,
        })
        assert r.status_code == 200, r.text
        token = r.json()["token"]

        # Just before 12s TTL: still active
        now[0] = 111.5
        r = client.get("/api/live")
        assert r.status_code == 200, r.text
        assert r.json()["active"] is True, r.json()

        # At 12s TTL: expired
        now[0] = 112.0
        r = client.get("/api/live")
        assert r.status_code == 200, r.text
        assert r.json() == {"active": False}, r.json()

        # Expired token cannot update
        r = client.post("/api/live", headers=HDR, json={
            "action": "update", "token": token, "level_id": "fixture", "book": "sb", "page": 2, "epoch": epoch,
        })
        assert r.status_code == 409, f"expected 409 after expiry, got {r.status_code}: {r.text}"

        # New session can start once expired
        r = client.post("/api/live", headers=HDR, json={
            "action": "start", "level_id": "fixture", "book": "wb", "page": 1, "epoch": epoch,
        })
        assert r.status_code == 200, r.text
'''
        self._run_test(code)

    def test_live_epoch_change_and_deleted_profile_clears(self):
        """Library epoch change and deleting the host profile both clear the active session."""
        code = r'''
from fastapi.testclient import TestClient
from src import server, db

HDR = {"X-EF-Live": "control"}

with TestClient(server.app) as client:
    epoch = server._index_state["epoch"]

    # 1) Epoch change clears active session and rejects mismatched update
    r = client.post("/api/live", headers=HDR, json={
        "action": "start", "level_id": "fixture", "book": "sb", "page": 1, "epoch": epoch,
    })
    assert r.status_code == 200, r.text
    token = r.json()["token"]

    r = client.post("/api/live", headers=HDR, json={
        "action": "update", "token": token, "level_id": "fixture", "book": "sb", "page": 2, "epoch": epoch + 1,
    })
    assert r.status_code == 409, f"expected 409 for epoch mismatch, got {r.status_code}: {r.text}"

    server._index_state["epoch"] = epoch + 1
    r = client.get("/api/live")
    assert r.status_code == 200, r.text
    assert r.json() == {"active": False}, f"expected cleared session on epoch change, got {r.json()}"

    # 2) Deleted profile clears active session
    new_epoch = server._index_state["epoch"]
    prof = db.create_profile("TempTeacher")["id"]
    r = client.post("/api/live", headers={**HDR, "X-EF-Profile": prof}, json={
        "action": "start", "level_id": "fixture", "book": "wb", "page": 2, "epoch": new_epoch,
    })
    assert r.status_code == 200, r.text
    assert client.get("/api/live").json()["active"] is True

    db.delete_profile(prof)
    r = client.get("/api/live")
    assert r.status_code == 200, r.text
    assert r.json() == {"active": False}, f"expected cleared session on profile delete, got {r.json()}"
'''
        self._run_test(code)


if __name__ == "__main__":
    unittest.main()
