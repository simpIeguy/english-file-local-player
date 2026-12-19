"""Synthetic regression tests for adjacent WebVTT video indexing and serving."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf

from src import indexer, indexer_lower, json_files

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_VTT = "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nM: Hello!\n"


def _write_vtt(path, text=DEFAULT_VTT):
    path.write_text(text, encoding="utf-8")


class VideoVttTests(unittest.TestCase):
    def setUp(self):
        cache = PROJECT_ROOT / "build_cache"
        cache.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=cache)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        previous_root = indexer._CURRENT_ROOT
        self.addCleanup(setattr, indexer, "_CURRENT_ROOT", previous_root)

    def _level(self, folder_name, root=None):
        level = (root or self.folder) / folder_name
        (level / "Video").mkdir(parents=True)
        return level

    def test_separate_intermediate_editions_keep_original_tracks(self):
        level = self._level("04. Intermediate")
        for stem, edition in (
            ("ef5e_int_2b_1b_listening", "ef5e_int_2b_1_listening_subtitles"),
            ("ef5e_int_2b_2a_grammar", "ef5e_int_2b_2_grammar_subtitles"),
        ):
            for name in (stem, edition):
                (level / "Video" / (name + ".mp4")).touch()
                _write_vtt(level / "Video" / (name + ".vtt"))
        entries = indexer_lower.index_video_lower(level)[0]
        indexer_lower._group_intermediate_editions(entries)
        self.assertEqual(len(entries), 2)
        for entry in entries:
            alt = entry["subtitle_edition"]
            self.assertTrue(alt["id"].endswith("_subtitles"))
            for item in (entry, alt):
                self.assertEqual(Path(item["rel_path"]).stem, item["id"])
                self.assertEqual(Path(item["sub_vtt_rel_path"]).stem, item["id"])
            standalone = [alt]
            indexer_lower._group_intermediate_editions(standalone)
            self.assertEqual(standalone, [alt])

    def test_adjacent_vtt_keeps_ids_and_sub_pair(self):
        level = self._level("05. Intermediate Plus")
        video = level / "Video"
        (video / "ef5e_intplus_1a_4_listening.mp4").write_bytes(b"mp4")
        (video / "ef5e_intplus_1a_4_listening_sub.mp4").write_bytes(b"mp4")
        _write_vtt(video / "ef5e_intplus_1a_4_listening.vtt")
        # When the main stem has no VTT, the paired _sub stem is the fallback.
        (video / "ef5e_intplus_1a_5_speaking.mp4").write_bytes(b"mp4")
        (video / "ef5e_intplus_1a_5_speaking_sub.mp4").write_bytes(b"mp4")
        _write_vtt(
            video / "ef5e_intplus_1a_5_speaking_sub.vtt",
            "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nOnly the sub track\n",
        )

        indexer.set_source_root_for_indexing(self.folder)
        entries, disk, _records, pairs, _without = indexer.index_video(str(level))

        self.assertEqual(disk, 4)
        self.assertEqual(pairs, 2)
        by_id = {entry["id"]: entry for entry in entries}
        entry = by_id["ef5e_intplus_1a_4_listening"]
        self.assertEqual(
            entry["rel_path"],
            "05. Intermediate Plus/Video/ef5e_intplus_1a_4_listening.mp4",
        )
        self.assertEqual(
            entry["sub_rel_path"],
            "05. Intermediate Plus/Video/ef5e_intplus_1a_4_listening_sub.mp4",
        )
        self.assertEqual(
            entry["sub_vtt_rel_path"],
            "05. Intermediate Plus/Video/ef5e_intplus_1a_4_listening.vtt",
        )
        self.assertIsNone(entry["transcript"])
        self.assertEqual(
            by_id["ef5e_intplus_1a_5_speaking"]["sub_vtt_rel_path"],
            "05. Intermediate Plus/Video/ef5e_intplus_1a_5_speaking_sub.vtt",
        )

        indexer.enrich_video_from_vtt(str(level), entries)
        self.assertEqual(entry["transcript"], "M: Hello!")
        self.assertEqual(
            by_id["ef5e_intplus_1a_5_speaking"]["transcript"],
            "Only the sub track",
        )

    def test_non_webvtt_and_outside_root_are_rejected(self):
        level = self._level("05. Intermediate Plus", self.folder / "lib")
        video = level / "Video"
        (video / "bad.mp4").write_bytes(b"mp4")
        (video / "bad.vtt").write_text("not a WebVTT file", encoding="utf-8")
        (video / "broken.mp4").write_bytes(b"mp4")
        (video / "broken.vtt").write_bytes(b"WEBVTT\n\n\xff")
        (video / "good.mp4").write_bytes(b"mp4")
        _write_vtt(video / "good.vtt")
        outside = self.folder / "outside.vtt"
        _write_vtt(outside)

        root = self.folder / "lib"
        indexer.set_source_root_for_indexing(root)
        entries, *_ = indexer.index_video(str(level))
        by_id = {entry["id"]: entry for entry in entries}

        self.assertIsNone(by_id["bad"]["sub_vtt_rel_path"])
        self.assertIsNone(by_id["broken"]["sub_vtt_rel_path"])
        self.assertEqual(
            by_id["good"]["sub_vtt_rel_path"],
            "05. Intermediate Plus/Video/good.vtt",
        )
        self.assertFalse(indexer.is_webvtt_source(video / "bad.vtt", root))
        self.assertFalse(indexer.is_webvtt_source(outside, root))
        self.assertTrue(indexer.is_webvtt_source(video / "good.vtt", root))

    def test_pdf_transcript_wins_and_missing_is_filled_from_vtt(self):
        level = self._level("05. Intermediate Plus")
        video = level / "Video"
        for stem, line in (("pdf_first", "VTT first"), ("vtt_only", "VTT second")):
            (video / ("%s.mp4" % stem)).write_bytes(b"mp4")
            _write_vtt(
                video / ("%s.vtt" % stem),
                "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\n%s\n" % line,
            )

        indexer.set_source_root_for_indexing(self.folder)
        entries, *_ = indexer.index_video(str(level))
        by_id = {entry["id"]: entry for entry in entries}
        by_id["pdf_first"]["transcript"] = "Existing PDF script"

        indexer.enrich_video_from_vtt(str(level), entries)

        self.assertEqual(by_id["pdf_first"]["transcript"], "Existing PDF script")
        self.assertEqual(by_id["vtt_only"]["transcript"], "VTT second")

    def test_lower_cpt_fallback_prefers_adjacent_vtt(self):
        level = self._level("03. Pre-intermediate")
        video = level / "Video"
        (video / "ef5e_beg_1a_1_listening.mp4").write_bytes(b"mp4")
        (video / "ef5e_beg_1b_1_listening.mp4").write_bytes(b"mp4")
        _write_vtt(
            video / "ef5e_beg_1a_1_listening.vtt",
            "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nAdjacent line\n",
        )
        sub_dir = level / "Teacher's Resources" / "CPT Extras" / "sb" / "subtitle"
        sub_dir.mkdir(parents=True)
        _write_vtt(
            sub_dir / "ef5e_beg_1a_1_listening.vtt",
            "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nCPT must not win\n",
        )
        _write_vtt(
            sub_dir / "ef5e_beg_1b_1_listening.vtt",
            "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nCPT fallback line\n",
        )

        indexer.set_source_root_for_indexing(self.folder)
        entries, *_ = indexer_lower.index_video_lower(str(level))
        indexer_lower._enrich_video_from_cpt(str(level), entries)
        by_id = {entry["id"]: entry for entry in entries}

        self.assertEqual(by_id["ef5e_beg_1a_1_listening"]["transcript"], "Adjacent line")
        self.assertEqual(
            by_id["ef5e_beg_1a_1_listening"]["sub_vtt_rel_path"],
            "03. Pre-intermediate/Video/ef5e_beg_1a_1_listening.vtt",
        )
        self.assertEqual(by_id["ef5e_beg_1b_1_listening"]["transcript"], "CPT fallback line")
        self.assertEqual(
            by_id["ef5e_beg_1b_1_listening"]["sub_vtt_rel_path"],
            "03. Pre-intermediate/Teacher's Resources/CPT Extras/sb/subtitle/"
            "ef5e_beg_1b_1_listening.vtt",
        )

    def test_is_webvtt_source_requires_cue_with_payload(self):
        cases = (
            ("empty.vtt", "WEBVTT\n\n", False),
            ("header_only.vtt", "WEBVTT\n", False),
            ("note_only.vtt", "WEBVTT\n\nNOTE hi\n", False),
            ("style_only.vtt", "WEBVTT\n\nSTYLE\n::cue {}\n", False),
            ("region_only.vtt", "WEBVTT\n\nREGION\nid:x\n", False),
            ("timing_no_payload.vtt", "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\n\n", False),
            ("timing_at_eof.vtt", "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\n", False),
            ("mmss.vtt", "WEBVTT\n\n00:00.000 --> 00:01.000\nText\n", True),
            ("hhmmss.vtt", "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nText\n", True),
            ("id_and_settings.vtt", "WEBVTT\n\nid\n00:00:00.000 --> 00:00:01.000 align:start\nText\n", True),
            ("note_and_cue.vtt", "WEBVTT\n\nNOTE hi\n\n00:00:00.000 --> 00:00:01.000\nText\n", True),
            ("mixed.vtt", "WEBVTT\n\n00:00.000 --> 00:01.000\n\n00:01.000 --> 00:02.000\nText\n", True),
            ("comment.vtt", "WEBVTT\n\nNOTE example\n00:00.000 --> 00:01.000\nText\n", False),
        )
        for name, text, expected in cases:
            path = self.folder / name
            path.write_text(text, encoding="utf-8")
            self.assertIs(
                indexer.is_webvtt_source(path, self.folder),
                expected,
                name,
            )

    def test_empty_adjacent_vtt_does_not_hide_cpt_vtt(self):
        level = self._level("03. Pre-intermediate")
        video = level / "Video"
        (video / "ef5e_beg_1a_1_listening.mp4").write_bytes(b"mp4")
        _write_vtt(video / "ef5e_beg_1a_1_listening.vtt", "WEBVTT\n\n")
        sub_dir = level / "Teacher's Resources" / "CPT Extras" / "sb" / "subtitle"
        sub_dir.mkdir(parents=True)
        _write_vtt(
            sub_dir / "ef5e_beg_1a_1_listening.vtt",
            "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nCPT line\n",
        )

        indexer.set_source_root_for_indexing(self.folder)
        entries, *_ = indexer_lower.index_video_lower(str(level))
        indexer_lower._enrich_video_from_cpt(str(level), entries)
        by_id = {entry["id"]: entry for entry in entries}
        entry = by_id["ef5e_beg_1a_1_listening"]
        self.assertFalse(
            indexer.is_webvtt_source(video / "ef5e_beg_1a_1_listening.vtt", self.folder)
        )
        self.assertEqual(
            entry["sub_vtt_rel_path"],
            "03. Pre-intermediate/Teacher's Resources/CPT Extras/sb/subtitle/"
            "ef5e_beg_1a_1_listening.vtt",
        )
        self.assertEqual(entry["transcript"], "CPT line")

    def test_empty_adjacent_vtt_does_not_block_legacy_sub_vtt(self):
        level = self._level("03. Pre-intermediate")
        video = level / "Video"
        (video / "ef5e_beg_1a_1_listening.mp4").write_bytes(b"mp4")
        (video / "ef5e_beg_1a_1_listening_sub.mp4").write_bytes(b"mp4")
        _write_vtt(video / "ef5e_beg_1a_1_listening.vtt", "WEBVTT\n\n")
        _write_vtt(
            video / "ef5e_beg_1a_1_listening_sub.vtt",
            "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nLegacy sub track\n",
        )

        indexer.set_source_root_for_indexing(self.folder)
        entries, *_ = indexer_lower.index_video_lower(str(level))
        by_id = {entry["id"]: entry for entry in entries}
        entry = by_id["ef5e_beg_1a_1_listening"]
        self.assertEqual(
            entry["sub_rel_path"],
            "03. Pre-intermediate/Video/ef5e_beg_1a_1_listening_sub.mp4",
        )
        self.assertEqual(
            entry["sub_vtt_rel_path"],
            "03. Pre-intermediate/Video/ef5e_beg_1a_1_listening_sub.vtt",
        )
        self.assertEqual(entry["transcript"], "Legacy sub track")

    def test_manifests_include_vtt_for_lower_and_upper_levels(self):
        root = self.folder / "lib"
        fixtures = (
            ("05. Intermediate Plus", "05_intermediate_plus",
             "ef5e_intplus_1a_4_listening", "Higher-level line"),
            ("01. Beginner", "01_beginner",
             "ef5e_beg_1a_1_listening", "Lower-level line"),
        )
        for folder, _level_id, stem, line in fixtures:
            level = self._level(folder, root)
            with pymupdf.open() as doc:
                doc.new_page().insert_text((50, 50), "synthetic")
                doc.save(level / "Student's Book.pdf")
            (level / "Video" / ("%s.mp4" % stem)).write_bytes(b"mp4")
            _write_vtt(
                level / "Video" / ("%s.vtt" % stem),
                "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\n%s\n" % line,
            )

        manifests = self.folder / "manifests"
        with patch.object(indexer, "MANIFESTS_DIR", str(manifests)):
            result = indexer.index_all_levels(root)

        self.assertEqual(
            {item["level_id"] for item in result["indexed"]},
            {"05_intermediate_plus", "01_beginner"},
        )
        for folder, level_id, stem, line in fixtures:
            manifest = json_files.read_index(manifests / ("%s.json" % level_id))
            entry = next(v for v in manifest["video"] if v["id"] == stem)
            self.assertEqual(
                entry["sub_vtt_rel_path"],
                "%s/Video/%s.vtt" % (folder, stem),
            )
            self.assertEqual(entry["transcript"], line)

    def test_media_route_serves_vtt_and_rejects_escape(self):
        root = self.folder / "lib"
        level = root / "05. Intermediate Plus"
        level.mkdir(parents=True)
        _write_vtt(
            level / "clip.vtt",
            "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nServed line\n",
        )
        outside = self.folder / "outside.vtt"
        _write_vtt(outside)
        data_dir = self.folder / "data"
        (data_dir / "manifests").mkdir(parents=True)

        env = dict(
            os.environ,
            EF_SOURCE_ROOT=str(root),
            EF_DATA_DIR=str(data_dir),
            EF_STATE_DB=str(data_dir / "state.db"),
        )
        code = """
from fastapi import HTTPException
from fastapi.testclient import TestClient
from src.server import app, _safe_source_path

with TestClient(app) as client:
    response = client.get('/api/media/05.%20Intermediate%20Plus/clip.vtt')
    assert response.status_code == 200, response.status_code
    assert response.headers['content-type'].split(';')[0] == 'text/vtt', response.headers
    assert response.text.startswith('WEBVTT'), response.text
    assert 'Served line' in response.text, response.text
    try:
        _safe_source_path('../outside.vtt')
    except HTTPException as exc:
        assert exc.status_code == 400, exc.status_code
    else:
        raise AssertionError('path escape was not rejected')
"""
        subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(PROJECT_ROOT),
            env=env,
            check=True,
        )

    def test_missing_pdf_main_header_splits_sections(self):
        import pymupdf

        pdf_path = self.folder / "synthetic_Video.pdf"
        with pymupdf.open() as doc:
            page = doc.new_page()
            # Main 6A heading (bold, >=15pt), body, then omitted 6B main heading
            # represented only by the bold subheading (<15pt).
            page.insert_text((50, 72), "6A Vocabulary", fontname="hebo", fontsize=16)
            page.insert_text((50, 96), "Sleep", fontname="hebo", fontsize=11)
            page.insert_text((50, 118), "First synthetic line.", fontname="helv", fontsize=10)
            page.insert_text((50, 146), "An interview with Isata Kanneh-Mason", fontname="hebo", fontsize=10)
            page.insert_text((50, 168), "Second synthetic line.", fontname="helv", fontsize=10)
            doc.save(str(pdf_path))

        sections = indexer.parse_video_scripts_pdf(str(pdf_path))
        self.assertEqual(len(sections), 2)
        self.assertEqual(sections[0][0], "6A Vocabulary")
        self.assertIn("First synthetic line.", sections[0][2])
        self.assertNotIn("Second synthetic line.", sections[0][2])
        self.assertEqual(sections[1][0], "6B Listening")
        self.assertEqual(sections[1][1], "An interview with Isata Kanneh-Mason")
        self.assertIn("Second synthetic line.", sections[1][2])


if __name__ == "__main__":
    unittest.main()
