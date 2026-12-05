"""P2 regression tests for OCR pin detection on non-copyrighted synthetic PDFs.

Evaluates track/marker selection accuracy separately from normalized coordinate
error across:
  1. Confusable exercise/track numbering (``1.1`` vs ``1.10``/``1.105``/``11.1``)
     and plain unbadged numbering false-positive rejection.
  2. Non-standard page dimensions, tight edge margins, and built-in PDF
     page rotation (90° and 270°).
  3. Video capsule detection & heading assignment, plus jump/bank references
     (including skipping printed page ranges like ``p.20-21``).
  4. Schema/range compatibility check against shipped ``src/default_pins.json``.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import pymupdf

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_default_pins as bdp  # noqa: E402


def _draw_audio_item(
    page: pymupdf.Page,
    x_pt: float,
    y_pt: float,
    label: str,
    with_badge: bool = True,
    fontsize: float = 13.0,
    rot: int = 0,
) -> tuple[float, float] | None:
    """Draw a synthetic audio track item at visual coordinates ``(x_pt, y_pt)``.

    When ``rot`` is 90 or 270, temporarily resolves ``derotation_matrix`` so the
    item ends up upright once ``page.set_rotation(rot)`` is applied. Returns the
    ground-truth badge center in *normalized visual* ``[0, 1]`` coords.
    """
    badge_side = fontsize * 1.15
    text_x = x_pt + (badge_side + 5.0 if with_badge else 0.0)
    gt = None
    if rot:
        page.set_rotation(rot)
        inv = page.derotation_matrix
        vw, vh = page.rect.width, page.rect.height
        page.set_rotation(0)
    else:
        inv = pymupdf.Identity
        vw, vh = page.rect.width, page.rect.height

    if with_badge:
        bx0 = x_pt
        by0 = y_pt - badge_side * 0.5
        vrect = pymupdf.Rect(bx0, by0, bx0 + badge_side, by0 + badge_side)
        drect = pymupdf.Rect(pymupdf.Point(vrect.x0, vrect.y0) * inv,
                             pymupdf.Point(vrect.x1, vrect.y1) * inv)
        drect.normalize()
        page.draw_rect(drect, color=(0.95, 0.45, 0.08), fill=(0.98, 0.48, 0.10))
        gt = ((bx0 + badge_side * 0.5) / vw, y_pt / vh)
    text_pt = pymupdf.Point(text_x, y_pt + fontsize * 0.35) * inv
    page.insert_text(
        text_pt,
        label,
        fontname="helv",
        fontsize=fontsize,
        color=(0.08, 0.08, 0.08),
        rotate=rot,
    )
    return gt


def _draw_video_marker(
    page: pymupdf.Page,
    x_pt: float,
    y_pt: float,
    section_heading: str,
    fontsize: float = 12.0,
) -> tuple[float, float]:
    """Draw a section heading + saturated circle + dark 'Video' capsule."""
    page.insert_text(
        (x_pt, y_pt - 24.0),
        section_heading,
        fontname="hebo",
        fontsize=14.0,
        color=(0.1, 0.1, 0.1),
    )
    radius = 8.5
    cx = x_pt + radius
    cy = y_pt
    page.draw_circle((cx, cy), radius, color=(0.90, 0.15, 0.45), fill=(0.95, 0.20, 0.50))
    cap_rect = pymupdf.Rect(cx + radius + 3.0, cy - 8.5, cx + radius + 44.0, cy + 8.5)
    page.draw_rect(cap_rect, color=(0.10, 0.10, 0.10), fill=(0.10, 0.10, 0.10))
    page.insert_text(
        (cap_rect.x0 + 6.0, cy + 4.0),
        "Video",
        fontname="hebo",
        fontsize=fontsize * 0.85,
        color=(1.0, 1.0, 1.0),
    )
    return (cx, cy)


def _to_visual_norm(page: pymupdf.Page, pt: tuple[float, float]) -> tuple[float, float]:
    """Map an unrotated PDF point to normalized [0, 1] visual page coords."""
    vis = pymupdf.Point(pt) * page.rotation_matrix
    rect = page.rect
    return (vis.x / rect.width, vis.y / rect.height)


class SyntheticOCRRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = bdp.make_engine()
        cls.cache_dir = PROJECT_ROOT / "build_cache"
        cls.cache_dir.mkdir(exist_ok=True)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=self.cache_dir)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def _run_audio_on_page(self, book: bdp.PdfBook, page_num: int, tracks: list[dict]):
        img = book.render(page_num)
        boxes = bdp.ocr_page(self.engine, img)
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        mask = bdp.saturated_mask(hsv)
        findings = bdp.find_audio_pins(img, hsv, mask, boxes, tracks)
        return img, boxes, findings

    def test_confusable_numbers_and_unbadged_rejection(self):
        pdf_path = self.tmp / "confusable.pdf"
        with pymupdf.open() as doc:
            page = doc.new_page(width=595, height=842)
            # Plain unbadged distractions that look similar to valid tracks
            _draw_audio_item(page, 60, 110, "1.2 Exercise A", with_badge=False)
            _draw_audio_item(page, 60, 155, "Item 1.105 ref", with_badge=False)
            _draw_audio_item(page, 60, 200, "Unit 11.1 review", with_badge=False)
            _draw_audio_item(page, 60, 245, "Code 1.120 extra", with_badge=False)

            # Real badged audio tracks (_draw_audio_item already returns visual norm coords)
            gt_norm = {
                "1.1": _draw_audio_item(page, 90, 330, "1.1", with_badge=True),
                "1.10": _draw_audio_item(page, 320, 330, "1.10", with_badge=True),
                "2.12": _draw_audio_item(page, 90, 480, "2.12", with_badge=True),
                "10.1": _draw_audio_item(page, 320, 480, "10.1", with_badge=True),
            }
            doc.save(pdf_path)

        tracks = [{"id": f"t_{lbl}", "label": lbl} for lbl in ("1.1", "1.10", "2.12", "10.1", "1.2")]
        book = bdp.PdfBook(pdf_path)
        self.addCleanup(book.close)
        img, _boxes, findings = self._run_audio_on_page(book, 1, tracks)
        h_img, w_img = img.shape[:2]

        # 1) Track selection evaluation
        matched_badged = {lbl for lbl, f in findings.items() if f and f["colour_ok"]}
        self.assertEqual(matched_badged, {"1.1", "1.10", "2.12", "10.1"}, findings)

        # 2) Separate coordinate error evaluation
        max_dx, max_dy = 0.0, 0.0
        for lbl, expected_xy in gt_norm.items():
            f = findings[lbl]
            self.assertTrue(f["badge_snapped"], f"Expected badge snap for {lbl}: {f}")
            pred_x = f["x"] / w_img
            pred_y = f["y"] / h_img
            dx = abs(pred_x - expected_xy[0])
            dy = abs(pred_y - expected_xy[1])
            max_dx = max(max_dx, dx)
            max_dy = max(max_dy, dy)
            self.assertLess(dx, 0.035, f"{lbl} dx={dx:.4f} pred={pred_x:.4f} gt={expected_xy[0]:.4f}")
            self.assertLess(dy, 0.025, f"{lbl} dy={dy:.4f} pred={pred_y:.4f} gt={expected_xy[1]:.4f}")
        print(f"  [OCR confusable] 4/4 precision & recall; max coord err dx={max_dx:.4f}, dy={max_dy:.4f}")

    def test_custom_margins_and_builtin_pdf_rotations(self):
        pdf_path = self.tmp / "rotated_margins.pdf"
        gt_by_page = {}
        with pymupdf.open() as doc:
            # Page 1: non-standard wide landscape proportions + tight corner margins
            p1 = doc.new_page(width=720, height=500)
            gt_by_page[1] = {
                "3.1": _draw_audio_item(p1, 22, 42, "3.1", with_badge=True, fontsize=12.0),
                "3.14": _draw_audio_item(p1, 595, 455, "3.14", with_badge=True, fontsize=12.0),
            }

            # Page 2: 90-degree built-in rotation (/Rotate 90 on landscape MediaBox)
            p2 = doc.new_page(width=842, height=595)
            gt_by_page[2] = {
                "4.5": _draw_audio_item(p2, 120, 220, "4.5", with_badge=True, rot=90),
                "4.15": _draw_audio_item(p2, 360, 620, "4.15", with_badge=True, rot=90),
            }
            p2.set_rotation(90)

            # Page 3: 270-degree built-in rotation (/Rotate 270 on landscape MediaBox)
            p3 = doc.new_page(width=842, height=595)
            gt_by_page[3] = {
                "5.8": _draw_audio_item(p3, 140, 260, "5.8", with_badge=True, rot=270),
            }
            p3.set_rotation(270)
            doc.save(pdf_path)

        book = bdp.PdfBook(pdf_path)
        self.addCleanup(book.close)

        max_dx, max_dy = 0.0, 0.0
        for pno, expected in gt_by_page.items():
            tracks = [{"id": f"t_{k}", "label": k} for k in expected]
            img, _boxes, findings = self._run_audio_on_page(book, pno, tracks)
            h_img, w_img = img.shape[:2]
            for lbl, gt_xy in expected.items():
                f = findings.get(lbl)
                self.assertIsNotNone(f, f"Missing track {lbl} on page {pno}")
                self.assertTrue(f["colour_ok"], f"Lost colour proof on page {pno} {lbl}: {f}")
                pred_x = f["x"] / w_img
                pred_y = f["y"] / h_img
                dx = abs(pred_x - gt_xy[0])
                dy = abs(pred_y - gt_xy[1])
                max_dx = max(max_dx, dx)
                max_dy = max(max_dy, dy)
                self.assertLess(dx, 0.04, f"p{pno} {lbl} dx={dx:.4f} gt={gt_xy} pred={(pred_x, pred_y)}")
                self.assertLess(dy, 0.04, f"p{pno} {lbl} dy={dy:.4f} gt={gt_xy} pred={(pred_x, pred_y)}")
        print(f"  [OCR margins+rotation] 5/5 tracked across landscape/90deg/270deg; max dx={max_dx:.4f}, dy={max_dy:.4f}")

    def test_video_assignment_and_jump_pin_filtering(self):
        pdf_path = self.tmp / "video_and_jumps.pdf"
        with pymupdf.open() as doc:
            page = doc.new_page(width=595, height=842)
            gt_v1 = _draw_video_marker(page, 85, 190, "1 VOCABULARY")
            gt_v2 = _draw_video_marker(page, 85, 430, "2 GRAMMAR")
            page.insert_text((85, 560), "Grammar Bank 2A p.140", fontname="helv", fontsize=12, color=(0.1, 0.1, 0.1))
            page.insert_text((85, 600), "See p.14 for photos", fontname="helv", fontsize=12, color=(0.1, 0.1, 0.1))
            page.insert_text((85, 640), "Homework p.20-21", fontname="helv", fontsize=12, color=(0.1, 0.1, 0.1))
            gt_v2_norm = _to_visual_norm(page, gt_v2)
            _ = gt_v1
            doc.save(pdf_path)

        book = bdp.PdfBook(pdf_path)
        self.addCleanup(book.close)
        img = book.render(1)
        boxes = bdp.ocr_page(self.engine, img)
        h_img, w_img = img.shape[:2]

        markers = bdp.find_video_markers(self.engine, img, boxes)
        for m in markers:
            m["heading"] = bdp.nearest_heading(boxes, m["y"], m["h"], m["x"], w_img)
        self.assertGreaterEqual(len(markers), 2, markers)
        videos = [
            {"id": "v_gram", "title": "2B · 2 Grammar", "section": "grammar", "label": "2B · 2 Grammar"},
        ]
        assigned = bdp.assign_videos(videos, markers)
        self.assertEqual(len(assigned), 1, assigned)
        _, chosen_marker, score = assigned[0]
        self.assertGreater(score, 0, chosen_marker)
        dx = abs(chosen_marker["x"] / w_img - gt_v2_norm[0])
        dy = abs(chosen_marker["y"] / h_img - gt_v2_norm[1])
        self.assertLess(dx, 0.04, chosen_marker)
        self.assertLess(dy, 0.04, chosen_marker)

        jumps = bdp.find_jump_pins(boxes, offset=2, page_num=5, page_count=170)
        jump_ids = {j["media_id"]: j["label"] for j in jumps}
        self.assertEqual(jump_ids, {"p_142": "↪ p.140", "p_16": "↪ p.14"}, jumps)
        self.assertNotIn("p_22", jump_ids)  # p.20-21 range must be ignored

        bank_refs = bdp.find_bank_refs(boxes, offset=2, page_h=h_img)
        self.assertIn(142, bank_refs, bank_refs)
        print(f"  [OCR video+jump] Video dx={dx:.4f}, dy={dy:.4f}; jumps={jump_ids}")

    def test_existing_default_pins_compatibility(self):
        pins_path = PROJECT_ROOT / "src" / "default_pins.json"
        upgrades_path = PROJECT_ROOT / "src" / "default_pin_upgrades.json"
        pins_data = json.loads(pins_path.read_text(encoding="utf-8"))
        upgrades_data = json.loads(upgrades_path.read_text(encoding="utf-8"))

        levels = [k for k in pins_data if not k.startswith("_")]
        self.assertEqual(len(levels), 8, levels)
        total_pins = 0
        for lvl in levels:
            sb = pins_data[lvl]["sb"]
            for page_str, items in sb.items():
                self.assertTrue(page_str.isdigit(), f"{lvl} invalid page key {page_str!r}")
                for item in items:
                    self.assertIn(item["media_type"], ("audio", "video", "jump"))
                    self.assertTrue(0.0 <= float(item["x"]) <= 1.0, item)
                    self.assertTrue(0.0 <= float(item["y"]) <= 1.0, item)
                    self.assertTrue(str(item["media_id"]).strip(), item)
                    total_pins += 1
        self.assertGreater(total_pins, 500)
        self.assertGreaterEqual(len(upgrades_data), 7)
        for lvl, entry in upgrades_data.items():
            self.assertIn("from", entry, lvl)
            self.assertIn("to", entry, lvl)
            self.assertIn("added", entry, lvl)


if __name__ == "__main__":
    unittest.main(verbosity=2)
