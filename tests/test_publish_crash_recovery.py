"""Subprocess crash-recovery tests for library manifest publication."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from src import config, indexer, json_files

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_audio_level(root: Path, folder_name: str, track_name: str) -> None:
    audio_dir = root / folder_name / "Audio" / "SB Audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    (audio_dir / track_name).write_bytes(b"ID3test")


def _subproc_env(data_dir: Path, source_root: Path | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["EF_DATA_DIR"] = str(data_dir)
    env["EF_STATE_DB"] = str(data_dir / "state.db")
    env["EF_HOST"] = "127.0.0.1"
    env.pop("EF_SOURCE_ROOT", None)
    env.pop("EF_ADMIN_PIN", None)
    env.pop("EF_ALLOW_REMOTE_SETUP", None)
    if source_root is not None:
        env["EF_SOURCE_ROOT"] = str(source_root)
    return env


def _run_python(code: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(PROJECT_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


class PublishCrashRecoveryTests(unittest.TestCase):
    def setUp(self):
        cache = PROJECT_ROOT / "build_cache"
        cache.mkdir(exist_ok=True)
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory(dir=cache)))
        self.data_dir = self.tmp / "data"
        self.lib_a = self.tmp / "lib_a"
        self.lib_b = self.tmp / "lib_b"

        _make_audio_level(self.lib_a, "05. Intermediate Plus", "lib_a_1_05.mp3")
        _make_audio_level(self.lib_a, "06. Upper-Intermediate", "lib_a_1_06.mp3")

        _make_audio_level(self.lib_b, "05. Intermediate Plus", "lib_b_2_05.mp3")
        _make_audio_level(self.lib_b, "06. Upper-Intermediate", "lib_b_2_06.mp3")
        _make_audio_level(self.lib_b, "07. Advanced", "lib_b_2_07.mp3")

    def _seed_library_a(self) -> dict[str, bytes]:
        code = """
import sys
from pathlib import Path
from src import config, indexer

lib_a = Path(sys.argv[1])
config.set_app_settings({"teacher_lock": True, "custom_note": "keep"})
indexer.index_all_levels(lib_a, finalize=lambda: config.set_source_root(lib_a))
"""
        res = subprocess.run(
            [sys.executable, "-c", code, str(self.lib_a)],
            cwd=str(PROJECT_ROOT),
            env=_subproc_env(self.data_dir),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        manifests = self.data_dir / "manifests"
        return {
            "05": (manifests / "05_intermediate_plus.json").read_bytes(),
            "06": (manifests / "06_upper_intermediate.json").read_bytes(),
        }

    def _probe_via_fresh_server(self) -> dict:
        code = """
import json
from fastapi.testclient import TestClient
from src import server

with TestClient(server.app) as client:
    levels = client.get("/api/levels").json()
    status = client.get("/api/setup/status").json()
    details = {}
    for item in levels:
        lid = item["level_id"]
        details[lid] = client.get(f"/api/levels/{lid}").json()
    print(json.dumps({"levels": levels, "status": status, "details": details}))
"""
        res = _run_python(code, _subproc_env(self.data_dir))
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout.strip().splitlines()[-1])

    def test_crash_between_manifest_replacements_recovers_on_startup(self):
        expected = self._seed_library_a()
        crash_code = f"""
import os
from pathlib import Path
from src import config, indexer

lib_b = Path({str(self.lib_b)!r})
real_replace = os.replace
manifests_dir = Path(indexer.MANIFESTS_DIR).resolve()

def crash_after_first(src, dst):
    real_replace(src, dst)
    dst_path = Path(dst).resolve()
    if dst_path.parent == manifests_dir and dst_path.name == "05_intermediate_plus.json":
        os._exit(99)

os.replace = crash_after_first
indexer.index_all_levels(lib_b, finalize=lambda: config.set_source_root(lib_b))
"""
        res = _run_python(crash_code, _subproc_env(self.data_dir))
        self.assertEqual(res.returncode, 99, res.stderr)

        payload = self._probe_via_fresh_server()
        level_ids = [x["level_id"] for x in payload["levels"]]
        self.assertEqual(level_ids, ["05_intermediate_plus", "06_upper_intermediate"])
        self.assertEqual(Path(payload["status"]["source_root"]).resolve(), self.lib_a.resolve())
        self.assertEqual(
            payload["details"]["05_intermediate_plus"]["audio"][0]["rel_path"],
            "05. Intermediate Plus/Audio/SB Audio/lib_a_1_05.mp3",
        )
        self.assertEqual(
            payload["details"]["06_upper_intermediate"]["audio"][0]["rel_path"],
            "06. Upper-Intermediate/Audio/SB Audio/lib_a_1_06.mp3",
        )

        manifests = self.data_dir / "manifests"
        self.assertEqual((manifests / "05_intermediate_plus.json").read_bytes(), expected["05"])
        self.assertEqual((manifests / "06_upper_intermediate.json").read_bytes(), expected["06"])
        self.assertFalse((manifests / "07_advanced.json").exists())

        settings = json_files.read_index(self.data_dir / "app_settings.json")
        self.assertTrue(settings["teacher_lock"])
        self.assertEqual(settings["custom_note"], "keep")
        self.assertEqual(Path(settings["source_root"]).resolve(), self.lib_a.resolve())

        leftovers = [p.name for p in self.data_dir.iterdir() if p.name.startswith(".")]
        self.assertEqual(leftovers, [])

    def test_crash_after_settings_write_before_commit_finish_recovers_both(self):
        expected = self._seed_library_a()
        crash_code = f"""
import os
from pathlib import Path
from src import config, indexer

lib_b = Path({str(self.lib_b)!r})

def finalize_and_crash():
    config.set_source_root(lib_b)
    os._exit(98)

indexer.index_all_levels(lib_b, finalize=finalize_and_crash)
"""
        res = _run_python(crash_code, _subproc_env(self.data_dir))
        self.assertEqual(res.returncode, 98, res.stderr)

        payload = self._probe_via_fresh_server()
        self.assertEqual(
            [x["level_id"] for x in payload["levels"]],
            ["05_intermediate_plus", "06_upper_intermediate"],
        )
        self.assertEqual(Path(payload["status"]["source_root"]).resolve(), self.lib_a.resolve())

        manifests = self.data_dir / "manifests"
        self.assertEqual((manifests / "05_intermediate_plus.json").read_bytes(), expected["05"])
        self.assertEqual((manifests / "06_upper_intermediate.json").read_bytes(), expected["06"])
        self.assertFalse((manifests / "07_advanced.json").exists())

        settings = json_files.read_index(self.data_dir / "app_settings.json")
        self.assertTrue(settings["teacher_lock"])
        self.assertEqual(settings["custom_note"], "keep")
        self.assertEqual(Path(settings["source_root"]).resolve(), self.lib_a.resolve())

    def test_crash_on_initial_setup_clears_partial_manifests_and_source_root(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        crash_code = f"""
import os
from pathlib import Path
from src import config, indexer

lib_b = Path({str(self.lib_b)!r})

def finalize_and_crash():
    config.set_source_root(lib_b)
    os._exit(97)

indexer.index_all_levels(lib_b, finalize=finalize_and_crash)
"""
        res = _run_python(crash_code, _subproc_env(self.data_dir))
        self.assertEqual(res.returncode, 97, res.stderr)

        payload = self._probe_via_fresh_server()
        self.assertEqual(payload["levels"], [])
        self.assertIsNone(payload["status"]["source_root"])
        self.assertFalse((self.data_dir / "manifests" / "05_intermediate_plus.json").exists())
        self.assertFalse((self.data_dir / "app_settings.json").exists())

    def test_incomplete_recovery_dir_without_active_marker_keeps_committed_state(self):
        expected = self._seed_library_a()
        recovery = self.data_dir / ".publish_recovery"
        (recovery / "backup").mkdir(parents=True)
        (recovery / "backup" / "05_intermediate_plus.bak").write_bytes(b'{"corrupt":true}')
        (self.data_dir / ".manifests_stage_orphaned").mkdir()
        ((self.data_dir / ".manifests_stage_orphaned") / "07_advanced.json").write_bytes(b"{}")

        payload = self._probe_via_fresh_server()
        self.assertEqual(
            [x["level_id"] for x in payload["levels"]],
            ["05_intermediate_plus", "06_upper_intermediate"],
        )
        manifests = self.data_dir / "manifests"
        self.assertEqual((manifests / "05_intermediate_plus.json").read_bytes(), expected["05"])
        self.assertEqual((manifests / "06_upper_intermediate.json").read_bytes(), expected["06"])
        leftovers = [p.name for p in self.data_dir.iterdir() if p.name.startswith(".")]
        self.assertEqual(leftovers, [])

    def test_recovery_after_failed_in_process_rollback_cleans_rollback_tmp(self):
        expected = self._seed_library_a()
        fail_code = f"""
import os
from pathlib import Path
from unittest.mock import patch
from src import config, indexer

lib_b = Path({str(self.lib_b)!r})
real_replace = os.replace

def fail_rollback(src, dst):
    if str(src).endswith(".rollback.tmp"):
        raise PermissionError("locked during rollback")
    return real_replace(src, dst)

def fail_finalize():
    raise OSError("settings write failed")

with patch.object(os, "replace", fail_rollback):
    try:
        indexer.index_all_levels(lib_b, finalize=fail_finalize)
    except OSError as exc:
        assert "Manifest rollback failed" in str(exc), exc
"""
        res = _run_python(fail_code, _subproc_env(self.data_dir))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue((self.data_dir / ".publish_recovery" / "ACTIVE").is_file())
        self.assertTrue((self.data_dir / "manifests" / "05_intermediate_plus.rollback.tmp").is_file())

        payload = self._probe_via_fresh_server()
        self.assertEqual(
            [x["level_id"] for x in payload["levels"]],
            ["05_intermediate_plus", "06_upper_intermediate"],
        )
        manifests = self.data_dir / "manifests"
        self.assertEqual((manifests / "05_intermediate_plus.json").read_bytes(), expected["05"])
        self.assertEqual((manifests / "06_upper_intermediate.json").read_bytes(), expected["06"])
        self.assertFalse((manifests / "07_advanced.json").exists())
        self.assertFalse((manifests / "05_intermediate_plus.rollback.tmp").exists())
        self.assertEqual([p.name for p in self.data_dir.iterdir() if p.name.startswith(".")], [])

    def test_crash_after_active_unlinked_keeps_new_library(self):
        self._seed_library_a()
        crash_code = f"""
import shutil
from pathlib import Path
from unittest.mock import patch
from src import config, indexer

lib_b = Path({str(self.lib_b)!r})
real_rmtree = shutil.rmtree

def crash_on_cleanup(path, *args, **kwargs):
    if Path(path).name == ".publish_recovery":
        import os
        os._exit(96)
    return real_rmtree(path, *args, **kwargs)

with patch.object(shutil, "rmtree", crash_on_cleanup):
    indexer.index_all_levels(lib_b, finalize=lambda: config.set_source_root(lib_b))
"""
        res = _run_python(crash_code, _subproc_env(self.data_dir))
        self.assertEqual(res.returncode, 96, res.stderr)

        payload = self._probe_via_fresh_server()
        self.assertEqual(
            [x["level_id"] for x in payload["levels"]],
            ["05_intermediate_plus", "06_upper_intermediate", "07_advanced"],
        )
        self.assertEqual(Path(payload["status"]["source_root"]).resolve(), self.lib_b.resolve())
        self.assertEqual([p.name for p in self.data_dir.iterdir() if p.name.startswith(".")], [])

    def test_unreadable_settings_keeps_active_marker_until_settings_recover(self):
        expected = self._seed_library_a()
        crash_code = f"""
import os
from pathlib import Path
from src import config, indexer

lib_b = Path({str(self.lib_b)!r})

def finalize_and_crash():
    config.set_source_root(lib_b)
    os._exit(95)

indexer.index_all_levels(lib_b, finalize=finalize_and_crash)
"""
        res = _run_python(crash_code, _subproc_env(self.data_dir))
        self.assertEqual(res.returncode, 95, res.stderr)

        probe_blocked = """
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from src import config, server

orig_read = Path.read_text
def deny_settings(self, *args, **kwargs):
    if self.resolve() == config.APP_SETTINGS_PATH.resolve():
        raise PermissionError("settings locked")
    return orig_read(self, *args, **kwargs)

with patch.object(Path, "read_text", deny_settings):
    with TestClient(server.app) as client:
        r = client.get("/api/levels")
        assert r.status_code == 503, r.text
"""
        res2 = _run_python(probe_blocked, _subproc_env(self.data_dir))
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertTrue((self.data_dir / ".publish_recovery" / "ACTIVE").is_file())

        payload = self._probe_via_fresh_server()
        self.assertEqual(
            [x["level_id"] for x in payload["levels"]],
            ["05_intermediate_plus", "06_upper_intermediate"],
        )
        self.assertEqual(Path(payload["status"]["source_root"]).resolve(), self.lib_a.resolve())
        manifests = self.data_dir / "manifests"
        self.assertEqual((manifests / "05_intermediate_plus.json").read_bytes(), expected["05"])
        self.assertEqual((manifests / "06_upper_intermediate.json").read_bytes(), expected["06"])
        self.assertEqual([p.name for p in self.data_dir.iterdir() if p.name.startswith(".")], [])

    def test_corrupt_recovery_journal_is_quarantined_without_bricking_startup(self):
        expected = self._seed_library_a()
        recovery = self.data_dir / ".publish_recovery"
        recovery.mkdir(parents=True)
        (recovery / "meta.json").write_bytes(b"{corrupt")
        (recovery / "ACTIVE").write_bytes(b"active\n")

        payload = self._probe_via_fresh_server()
        self.assertEqual(
            [x["level_id"] for x in payload["levels"]],
            ["05_intermediate_plus", "06_upper_intermediate"],
        )
        manifests = self.data_dir / "manifests"
        self.assertEqual((manifests / "05_intermediate_plus.json").read_bytes(), expected["05"])
        self.assertEqual((manifests / "06_upper_intermediate.json").read_bytes(), expected["06"])
        self.assertFalse(recovery.exists())
        quarantined = [p.name for p in self.data_dir.iterdir() if p.name.startswith(".publish_recovery_corrupt_")]
        self.assertEqual(len(quarantined), 1)
