"""Read-only input, mapping integrity and offline transcript availability."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import build_study_library as library
from src import indexer
from test_library_relocation import PROJECT_ROOT, _build_synthetic_library


class StudyLibraryTests(unittest.TestCase):
    def setUp(self):
        cache = PROJECT_ROOT / "build_cache"
        cache.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=cache)
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "source"
        self.copy = Path(tmp.name) / "copy"
        _build_synthetic_library(self.source)
        self.addCleanup(indexer._reset_current_root, indexer._CURRENT_ROOT)

    def test_round_trip(self):
        library.build(self.source, self.copy, [1, 5])
        self.assertEqual(len(list(self.copy.rglob("SB 01.01.mp3"))), 2)
        m, _ = indexer.build_level(indexer.LEVELS[0], self.copy)
        clip = m["video"][0]
        self.assertEqual(clip["id"], "ef5e_intplus_1a_4_listening")
        self.assertIn("Subtitles", clip["sub_rel_path"])
        self.assertTrue(clip["sub_vtt_rel_path"])
        self.assertIn("Upper adjacent line", clip["transcript"])
        with self.assertRaises(ValueError):
            library.build(self.source, self.copy, [1])

    def test_invalid_mapping(self):
        folder = self.source / "01. Beginner/Video"
        for value in ("../outside.mp4", "wrong.mp3", "ef5e_beg_1b_1_listening.mp4"):
            (folder / indexer.MEDIA_NAMES).write_text(
                json.dumps({"ef5e_beg_1a_1_listening.mp4": value}), encoding="utf8")
            with self.assertRaises(ValueError):
                indexer.media_files(folder)

    def test_interrupted_copy_not_published(self):
        with patch.object(library.shutil, "copyfile", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                library.build(self.source, self.copy, [1])
        self.assertFalse(self.copy.exists())
        self.assertTrue((self.source / "01. Beginner/Student's Book.pdf").is_file())
