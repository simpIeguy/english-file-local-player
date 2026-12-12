"""Settings and publication failures in a disposable library."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import config, indexer, json_files


class LibrarySafetyTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).resolve().parents[1] / "build_cache"
        cache.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=cache)))
        self.settings = self.root / "app_settings.json"
        self.manifests = self.root / "manifests"
        self.enterContext(patch.object(config, "APP_SETTINGS_PATH", self.settings))
        self.enterContext(patch.object(config, "DATA_DIR", self.root))
        self.enterContext(patch.object(config, "SOURCE_ROOT", None))
        self.enterContext(patch.object(indexer, "MANIFESTS_DIR", self.manifests))
        self.enterContext(patch.object(indexer, "_CURRENT_ROOT", None))
        self.enterContext(patch.dict(os.environ, EF_SOURCE_ROOT="", EF_ADMIN_PIN=""))

    def test_bad_settings_cannot_be_overwritten(self):
        self.assertFalse(config.get_teacher_lock())
        self.assertEqual(config.get_app_settings(), {})
        for raw in (b'{"teacher_lock":true,', b"[]", b"\xff"):
            self.settings.write_bytes(raw)
            with self.subTest(raw=raw):
                self.assertTrue(config.get_teacher_lock())
                self.assertIsNone(config.get_source_root())
                for action in (config.get_admin_pin, lambda: config.set_teacher_lock(False),
                               lambda: config.set_source_root(self.root)):
                    with self.assertRaises(config.SettingsReadError):
                        action()
                    self.assertEqual(self.settings.read_bytes(), raw)

    def test_transient_read_failure_and_recovery(self):
        settings = {"teacher_lock": True, "extra": {"future": 1}}
        json_files.write_json(self.settings, settings)
        with patch.object(Path, "read_text", side_effect=PermissionError):
            self.assertTrue(config.get_teacher_lock())
            with self.assertRaises(config.SettingsReadError):
                config.set_source_root(self.root)
        self.assertEqual(config.get_app_settings(), settings)
        config.set_source_root(self.root)
        self.assertEqual(config.get_source_root(), self.root)
        self.assertTrue(config.get_teacher_lock())
        config.set_teacher_lock(False)
        self.assertFalse(config.get_teacher_lock())
        self.assertEqual(config.get_app_settings()["extra"], settings["extra"])

    def test_empty_scan_preserves_active_library(self):
        old = self.manifests / "05_intermediate_plus.json"
        json_files.write_json(old, {"display_name": "original"})
        empty = self.root / "empty"
        empty.mkdir()
        with self.assertRaisesRegex(ValueError, "No accessible levels"):
            indexer.index_all_levels(empty, finalize=lambda: self.fail("unexpected activation"))
        self.assertEqual(json_files.read_index(old)["display_name"], "original")
        self.assertIsNone(indexer._CURRENT_ROOT)

    def test_level_probe_is_independent_of_entry_order(self):
        folder = self.root / "05. Intermediate Plus"
        folder.mkdir()
        good = folder / "Audio"
        good.mkdir()
        missing = folder / "Workbook.pdf"
        for entries in ([missing, good], [good, missing]):
            with self.subTest(first=entries[0].name), patch.object(Path, "iterdir", return_value=entries):
                self.assertTrue(indexer._has_level_content(folder))
                with self.assertRaises(FileNotFoundError):
                    indexer._has_level_content(folder, strict=True)

    def test_partial_scan_does_not_remove_unreadable_level(self):
        old = self.manifests / "06_upper_intermediate.json"
        json_files.write_json(old, {"display_name": "original"})
        first = self.root / "05. Intermediate Plus"
        second = self.root / "06. Upper-Intermediate"
        for folder in (first, second):
            (folder / "Audio").mkdir(parents=True)
        iterdir = Path.iterdir

        def selective_failure(path):
            if path == second:
                raise PermissionError("level temporarily unavailable")
            return iterdir(path)

        with patch.object(Path, "iterdir", selective_failure):
            self.assertEqual(len(indexer.discover_levels(self.root)), 1)
            with self.assertRaisesRegex(PermissionError, "temporarily unavailable"):
                indexer.index_all_levels(self.root)
        self.assertEqual(list(self.manifests.iterdir()), [old])
        self.assertEqual(json_files.read_index(old)["display_name"], "original")

    def test_environment_root_must_match_activation(self):
        with patch.dict(os.environ, EF_SOURCE_ROOT=str(self.root)):
            config.set_source_root(self.root)
            with self.assertRaisesRegex(ValueError, "EF_SOURCE_ROOT"):
                config.set_source_root(self.root.parent)
            self.assertEqual(config.get_app_settings()["source_root"], str(self.root))

    def test_failed_second_replace_only_rolls_back_first_file(self):
        stage = self.root / "stage"
        ids = ["05_intermediate_plus", "06_upper_intermediate"]
        for lid in ids:
            for directory, name in ((self.manifests, "old"), (stage, "new")):
                json_files.write_json(directory / (lid + ".json"), {"display_name": name})
        replace = os.replace
        touched = []

        def fail_second(src, dest):
            if Path(dest).stem == ids[1]:
                raise PermissionError("second file locked")
            touched.append(Path(dest).stem)
            return replace(src, dest)

        with patch.object(os, "replace", fail_second):
            with self.assertRaisesRegex(PermissionError, "second file locked"):
                indexer._commit_staged_manifests(stage, self.manifests, set(ids))
        self.assertEqual(touched, [ids[0], ids[0]])
        for lid in ids:
            self.assertEqual(json_files.read_index(self.manifests / (lid + ".json"))["display_name"], "old")

    def test_rollback_failure_identifies_the_unrestored_manifest(self):
        lid = "05_intermediate_plus"
        stage = self.root / "stage"
        for directory, name in ((self.manifests, "old"), (stage, "new")):
            json_files.write_json(directory / (lid + ".json"), {"display_name": name})
        replace = os.replace

        def fail_restore(src, dest):
            if str(src).endswith(".rollback.tmp"):
                raise PermissionError("locked")
            return replace(src, dest)

        def fail_settings():
            raise OSError("settings unavailable")

        with patch.object(os, "replace", fail_restore):
            with self.assertRaisesRegex(OSError, "rollback failed: 05_intermediate_plus.json"):
                indexer._commit_staged_manifests(stage, self.manifests, {lid}, fail_settings)
        backup = self.manifests / (lid + ".rollback.tmp")
        self.assertEqual(json_files.read_index(backup)["display_name"], "old")
