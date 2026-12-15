"""Synthetic regression tests for relocating a library across source roots."""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf

from src import indexer, json_files

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_VTT = "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nM: Hello!\n"


def _write_pdf(path, text="synthetic"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as doc:
        doc.new_page().insert_text((50, 50), text)
        doc.save(path)


def _write_vtt(path, text=DEFAULT_VTT):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _build_synthetic_library(root):
    # Lower level (01. Beginner) with Student's Book, audio, adjacent VTT, and CPT Extras VTT.
    lower = root / "01. Beginner"
    _write_pdf(lower / "Student's Book.pdf", "synthetic beginner sb")
    _write_bytes(lower / "Audio" / "SB Audio" / "SB_1.1.mp3", b"mp3")
    _write_bytes(lower / "Video" / "ef5e_beg_1a_1_listening.mp4", b"mp4")
    _write_vtt(
        lower / "Video" / "ef5e_beg_1a_1_listening.vtt",
        "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nLower adjacent line\n",
    )
    _write_bytes(lower / "Video" / "ef5e_beg_1b_1_listening.mp4", b"mp4")
    _write_vtt(
        lower / "Teacher's Resources" / "CPT Extras" / "sb" / "subtitle" / "ef5e_beg_1b_1_listening.vtt",
        "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nLower CPT line\n",
    )

    # Upper level (05. Intermediate Plus) with Student's Book, Workbook, audio, and paired video + VTT.
    upper = root / "05. Intermediate Plus"
    _write_pdf(upper / "Student's Book.pdf", "synthetic intplus sb")
    _write_pdf(upper / "Workbook.pdf", "synthetic intplus wb")
    _write_bytes(upper / "Audio" / "SB Audio" / "ef5e_intplus_sb_1_1.mp3", b"mp3")
    _write_bytes(upper / "Video" / "ef5e_intplus_1a_4_listening.mp4", b"mp4")
    _write_bytes(upper / "Video" / "ef5e_intplus_1a_4_listening_sub.mp4", b"mp4")
    _write_vtt(
        upper / "Video" / "ef5e_intplus_1a_4_listening.vtt",
        "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nUpper adjacent line\n",
    )


class LibraryRelocationTests(unittest.TestCase):
    def setUp(self):
        cache = PROJECT_ROOT / "build_cache"
        cache.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=cache)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        previous_root = indexer._CURRENT_ROOT
        self.addCleanup(setattr, indexer, "_CURRENT_ROOT", previous_root)

    def _assert_relative_path(self, rel):
        self.assertIsInstance(rel, str)
        self.assertTrue(rel)
        self.assertNotIn("\\", rel)
        self.assertFalse(rel.startswith("/"))
        self.assertFalse(Path(rel).is_absolute())

    def test_relocating_library_preserves_ids_and_relative_paths(self):
        root_a = self.folder / "Primary Library"
        root_b = self.folder / "Перенесённая библиотека (Copy)"
        _build_synthetic_library(root_a)
        shutil.copytree(root_a, root_b)

        manifests_a = self.folder / "manifests_a"
        manifests_b = self.folder / "manifests_b"

        with patch.object(indexer, "MANIFESTS_DIR", str(manifests_a)):
            result_a = indexer.index_all_levels(root_a)
        with patch.object(indexer, "MANIFESTS_DIR", str(manifests_b)):
            result_b = indexer.index_all_levels(root_b)

        self.assertNotEqual(result_a["source_root"], result_b["source_root"])
        expected_levels = {"01_beginner", "05_intermediate_plus"}
        self.assertEqual({item["level_id"] for item in result_a["indexed"]}, expected_levels)
        self.assertEqual({item["level_id"] for item in result_b["indexed"]}, expected_levels)

        forbidden_roots = (
            str(root_a),
            str(root_b),
            root_a.as_posix(),
            root_b.as_posix(),
            str(self.folder),
            self.folder.as_posix(),
        )

        for level_id in sorted(expected_levels):
            path_a = manifests_a / ("%s.json" % level_id)
            path_b = manifests_b / ("%s.json" % level_id)
            raw_a = path_a.read_text(encoding="utf-8")
            raw_b = path_b.read_text(encoding="utf-8")
            for forbidden in forbidden_roots:
                self.assertNotIn(forbidden, raw_a)
                self.assertNotIn(forbidden, raw_b)

            manifest_a = json_files.read_index(path_a)
            manifest_b = json_files.read_index(path_b)
            self.assertEqual(manifest_a["level_id"], level_id)
            self.assertEqual(manifest_a, manifest_b)

            for book in manifest_a["books"].values():
                if book is not None:
                    self._assert_relative_path(book["rel_path"])

            self.assertTrue(manifest_a["audio"])
            self.assertEqual(
                [item["id"] for item in manifest_a["audio"]],
                [item["id"] for item in manifest_b["audio"]],
            )
            for item in manifest_a["audio"]:
                self._assert_relative_path(item["rel_path"])

            self.assertTrue(manifest_a["video"])
            self.assertEqual(
                [item["id"] for item in manifest_a["video"]],
                [item["id"] for item in manifest_b["video"]],
            )
            for item in manifest_a["video"]:
                self._assert_relative_path(item["rel_path"])
                if item.get("sub_rel_path"):
                    self._assert_relative_path(item["sub_rel_path"])
                if item.get("sub_vtt_rel_path"):
                    self._assert_relative_path(item["sub_vtt_rel_path"])

        lower_manifest = json_files.read_index(manifests_b / "01_beginner.json")
        lower_videos = {v["id"]: v for v in lower_manifest["video"]}
        self.assertEqual(
            lower_videos["ef5e_beg_1a_1_listening"]["sub_vtt_rel_path"],
            "01. Beginner/Video/ef5e_beg_1a_1_listening.vtt",
        )
        self.assertEqual(
            lower_videos["ef5e_beg_1a_1_listening"]["transcript"],
            "Lower adjacent line",
        )
        self.assertEqual(
            lower_videos["ef5e_beg_1b_1_listening"]["sub_vtt_rel_path"],
            "01. Beginner/Teacher's Resources/CPT Extras/sb/subtitle/"
            "ef5e_beg_1b_1_listening.vtt",
        )
        self.assertEqual(
            lower_videos["ef5e_beg_1b_1_listening"]["transcript"],
            "Lower CPT line",
        )

        upper_manifest = json_files.read_index(manifests_b / "05_intermediate_plus.json")
        upper_videos = {v["id"]: v for v in upper_manifest["video"]}
        self.assertEqual(
            upper_videos["ef5e_intplus_1a_4_listening"]["sub_rel_path"],
            "05. Intermediate Plus/Video/ef5e_intplus_1a_4_listening_sub.mp4",
        )
        self.assertEqual(
            upper_videos["ef5e_intplus_1a_4_listening"]["sub_vtt_rel_path"],
            "05. Intermediate Plus/Video/ef5e_intplus_1a_4_listening.vtt",
        )
        self.assertEqual(
            upper_videos["ef5e_intplus_1a_4_listening"]["transcript"],
            "Upper adjacent line",
        )


if __name__ == "__main__":
    unittest.main()
