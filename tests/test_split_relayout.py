"""Browser measurement & regression tests for Split-View relayout and book_text.js."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import pymupdf

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src import json_files  # noqa: E402

from browser_support import (
    _find_browser, _free_port, _http_get_json, _launch_cdp_browser, _wait_until,
)


def _build_split_library(root: Path) -> None:
    lvl_dir = root / "05. Intermediate Plus"
    lvl_dir.mkdir(parents=True, exist_ok=True)
    for fname, title in (
        ("Student's Book.pdf", "SB"),
        ("Workbook.pdf", "WB"),
        ("Teacher's Guide.pdf", "TG"),
    ):
        with pymupdf.open() as doc:
            for pno in range(1, 5):
                page = doc.new_page(width=595, height=842)
                page.insert_text((72, 90), f"{title} Page {pno}", fontname="hebo", fontsize=22)
                page.insert_text((72, 140), f"Line A {pno}", fontname="helv", fontsize=14)
                page.insert_text((72, 175), f"Line B {pno}", fontname="helv", fontsize=14)
            doc.save(lvl_dir / fname)


class SplitRelayoutTests(unittest.TestCase):
    def setUp(self):
        chrome = _find_browser()
        if not chrome:
            self.skipTest("Chrome/Edge not installed on host")
        self.chrome_exe = chrome
        cache = PROJECT_ROOT / "build_cache"
        cache.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=cache)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def _start_session(self):
        src_root = self.tmp / "lib"
        _build_split_library(src_root)
        data_dir = self.tmp / "data"
        (data_dir / "manifests").mkdir(parents=True, exist_ok=True)
        json_files.write_json(
            data_dir / "manifests" / "05_intermediate_plus.json",
            {
                "level_id": "05_intermediate_plus",
                "display_name": "Intermediate Plus",
                "folder_name": "05. Intermediate Plus",
                "books": {
                    "sb": {"rel_path": "05. Intermediate Plus/Student's Book.pdf", "pages": 4},
                    "wb": {"rel_path": "05. Intermediate Plus/Workbook.pdf", "pages": 4},
                    "tg": {"rel_path": "05. Intermediate Plus/Teacher's Guide.pdf", "pages": 4},
                },
                "units": [
                    {
                        "unit_id": "1A",
                        "title": "Synthetic Unit",
                        "sb_page_start": 1,
                        "sb_page_end": 4,
                        "wb_page_start": 1,
                        "audio_ids": [],
                        "video_ids": [],
                    }
                ],
                "audio": [],
                "video": [],
            },
        )
        json_files.write_json(data_dir / "app_settings.json", {"source_root": str(src_root)})
        port = _free_port(19110)
        env = dict(
            os.environ,
            EF_SOURCE_ROOT=str(src_root),
            EF_DATA_DIR=str(data_dir),
            EF_STATE_DB=str(data_dir / "state.db"),
            EF_HOST="127.0.0.1",
            EF_PORT=str(port),
        )
        srv = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "src.server:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "warning",
            ],
            cwd=str(PROJECT_ROOT),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        state = {"srv": srv, "chrome": None, "cdp": None}

        def _cleanup():
            if state["cdp"]:
                state["cdp"].close()
            if state["chrome"]:
                try:
                    state["chrome"].wait(timeout=3)
                except Exception:
                    state["chrome"].terminate()
                    state["chrome"].wait(timeout=5)
            srv.terminate()
            srv.wait(timeout=5)

        self.addCleanup(_cleanup)

        deadline = time.time() + 15.0
        while time.time() < deadline:
            try:
                if _http_get_json(f"http://127.0.0.1:{port}/api/setup/status")[0] == 200:
                    break
            except Exception:
                time.sleep(0.1)
        else:
            raise AssertionError("uvicorn did not become ready")

        chrome_proc, cdp = _launch_cdp_browser(
            self.chrome_exe, f"http://127.0.0.1:{port}/", self.tmp / "chrome"
        )
        state["chrome"] = chrome_proc
        state["cdp"] = cdp
        return cdp

    def test_split_relayout_counts_and_modes(self):
        cdp = self._start_session()
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")

        # Install lightweight spies on zoom readouts, setProperty('--page-w'), and measureText (positionLines).
        cdp.eval("""(() => {
            const c = window.__relayoutCounters = {
                relayoutCalls: 0,
                relayoutSplitCalls: 0,
                mainScaleWrites: 0,
                splitScaleWrites: 0,
                textPosCalls: 0,
                roLoops: 0,
                reset() {
                    this.relayoutCalls = 0;
                    this.relayoutSplitCalls = 0;
                    this.mainScaleWrites = 0;
                    this.splitScaleWrites = 0;
                    this.textPosCalls = 0;
                }
            };
            window.addEventListener('error', (e) => {
                if (String(e.message || '').includes('ResizeObserver')) c.roLoops++;
            });
            const tcDesc = Object.getOwnPropertyDescriptor(Node.prototype, 'textContent');
            for (const [id, key] of [['zoom-value', 'relayoutCalls'], ['split-zoom-value', 'relayoutSplitCalls']]) {
                const node = document.getElementById(id);
                Object.defineProperty(node, 'textContent', {
                    configurable: true,
                    get() { return tcDesc.get.call(this); },
                    set(v) { c[key]++; return tcDesc.set.call(this, v); }
                });
            }
            const origMeasureText = CanvasRenderingContext2D.prototype.measureText;
            CanvasRenderingContext2D.prototype.measureText = function(text) {
                c.textPosCalls++;
                return origMeasureText.call(this, text);
            };
            const origSetProp = CSSStyleDeclaration.prototype.setProperty;
            CSSStyleDeclaration.prototype.setProperty = function(prop, val, prio) {
                if (prop === '--page-w') {
                    for (const w of document.querySelectorAll('#pages .page-wrap')) {
                        if (w.style === this) c.mainScaleWrites++;
                    }
                    for (const w of document.querySelectorAll('#split-pages .page-wrap')) {
                        if (w.style === this) c.splitScaleWrites++;
                    }
                }
                return origSetProp.call(this, prop, val, prio);
            };
            window.__watchWraps = () => {};
        })()""")

        # Open Split-View and enable text layer so book_text.js:positionLines is active
        cdp.eval("document.getElementById('split-toggle').click(); true")
        try:
            _wait_until(cdp, "document.querySelector('#split-pages img')?.naturalWidth > 0", timeout=8.0)
        except AssertionError as exc:
            dbg = cdp.eval("({splitActive: !document.getElementById('split-pane').classList.contains('hidden'), html: document.getElementById('split-pages').innerHTML})")
            raise AssertionError(f"{exc}; dbg={dbg}, js_errors={cdp.js_errors}, failed_reqs={cdp.failed_reqs}")
        cdp.eval("document.getElementById('pdf-text-toggle').click(); true")
        _wait_until(cdp, "document.querySelectorAll('.pdf-page-text span').length >= 6")
        cdp.eval("window.__watchWraps(); true")
        cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")

        # 1) Window resize while Split-View is active -> 1 main + 1 split (not 2 split!)
        cdp.eval("window.__relayoutCounters.reset(); window.dispatchEvent(new Event('resize')); true")
        cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        resize_counts = cdp.eval("({...window.__relayoutCounters})")

        # 2) Rapid splitter drag burst (6 pointermoves + pointerup, large enough to resize page width for positionLines)
        cdp.eval("""(() => {
            window.__relayoutCounters.reset();
            const h = document.getElementById('split-handle');
            const rect = h.getBoundingClientRect();
            const x0 = rect.left + rect.width / 2;
            const y0 = rect.top + rect.height / 2;
            h.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, pointerId: 1, button: 0, clientX: x0, clientY: y0}));
            for (let i = 1; i <= 6; i++) {
                h.dispatchEvent(new PointerEvent('pointermove', {bubbles: true, pointerId: 1, clientX: x0 - i * 30, clientY: y0}));
            }
            h.dispatchEvent(new PointerEvent('pointerup', {bubbles: true, pointerId: 1, clientX: x0 - 180, clientY: y0}));
        })()""")
        cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(r))))")
        drag_counts = cdp.eval("({...window.__relayoutCounters})")

        # 2b) Rapid sidebar resize drag burst (6 pointermoves + pointerup) while Split-View is active
        cdp.eval("""(() => {
            window.__relayoutCounters.reset();
            const h = document.getElementById('sidebar-handle');
            const rect = h.getBoundingClientRect();
            const x0 = rect.left + rect.width / 2;
            const y0 = rect.top + rect.height / 2;
            h.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, pointerId: 2, button: 0, clientX: x0, clientY: y0}));
            for (let i = 1; i <= 6; i++) {
                h.dispatchEvent(new PointerEvent('pointermove', {bubbles: true, pointerId: 2, clientX: x0 - i * 15, clientY: y0}));
            }
            h.dispatchEvent(new PointerEvent('pointerup', {bubbles: true, pointerId: 2, clientX: x0 - 90, clientY: y0}));
        })()""")
        cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(r))))")
        sidebar_drag_counts = cdp.eval("({...window.__relayoutCounters})")

        # 3) Close Split-View (hidden split panel with existing DOM child) & resize in 1P and 2P
        cdp.eval("document.getElementById('split-toggle').click(); true")
        cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        cdp.eval("window.__relayoutCounters.reset(); window.dispatchEvent(new Event('resize')); true")
        cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        hidden_1p = cdp.eval("({...window.__relayoutCounters})")

        cdp.eval('document.querySelector(\'#view-toggle button[data-view="2"]\').click(); true')
        _wait_until(cdp, "document.querySelectorAll('#pages .page-wrap').length === 2")
        cdp.eval("window.__watchWraps(); true")
        cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        cdp.eval("window.__relayoutCounters.reset(); window.dispatchEvent(new Event('resize')); true")
        cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        hidden_2p = cdp.eval("({...window.__relayoutCounters})")

        # 4) Narrow viewport (390px) with Split-View active: no errors or RO loops
        cdp.send("Emulation.setDeviceMetricsOverride", {
            "width": 390, "height": 720, "deviceScaleFactor": 1, "mobile": False,
        })
        cdp.eval("document.getElementById('split-toggle').click(); true")
        _wait_until(cdp, "!document.getElementById('split-pane').classList.contains('hidden')")
        cdp.eval("""(() => {
            const toggle = document.getElementById('sidebar-toggle-btn');
            if (toggle.getAttribute('aria-expanded') === 'true') toggle.click();
        })()""")
        cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        narrow_zoom = cdp.eval("({main: document.getElementById('zoom-value').textContent, split: document.getElementById('split-zoom-value').textContent})")
        # Drag along the vertical axis without changing the horizontal coordinate.
        handle = cdp.eval("""(() => {
            const r = document.getElementById('split-handle').getBoundingClientRect();
            const x = r.left + r.width / 2, y = r.top + r.height / 2;
            return {x, y, target: document.elementFromPoint(x, y)?.id,
                    element: document.elementFromPoint(x, y)?.outerHTML.slice(0, 100)};
        })()""")
        before = cdp.eval("document.getElementById('viewer').getBoundingClientRect().height")
        x, y = handle["x"], handle["y"]
        self.assertEqual(handle["target"], "split-handle", handle)
        cdp.send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y,
                                             "button": "left", "clickCount": 1})
        cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y + 60,
                                             "button": "left", "buttons": 1})
        cdp.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y + 60,
                                             "button": "left", "clickCount": 1})
        after = cdp.eval("document.getElementById('viewer').getBoundingClientRect().height")
        self.assertGreater(after, before + 30)
        new_y = cdp.eval("""(() => {
            const r = document.getElementById('split-handle').getBoundingClientRect();
            return r.top + r.height / 2;
        })()""")
        for event, points in (
            ("touchStart", [{"x": x, "y": new_y}]),
            ("touchMove", [{"x": x, "y": new_y - 60}]),
            ("touchEnd", []),
        ):
            cdp.send("Input.dispatchTouchEvent", {"type": event, "touchPoints": points})
        after_touch = cdp.eval("document.getElementById('viewer').getBoundingClientRect().height")
        self.assertLess(after_touch, after - 25)
        self.assertFalse(cdp.eval("document.body.classList.contains('row-resizing')"))

        print(
            f"  [Split Relayout] resize={resize_counts} | drag6={drag_counts} | "
            f"sidebar_drag6={sidebar_drag_counts} | hidden_1p={hidden_1p} | hidden_2p={hidden_2p} | narrow={narrow_zoom}"
        )

        cdp.drain(0.2)
        self.assertEqual(cdp.js_errors, [], f"JS errors: {cdp.js_errors}")
        self.assertEqual(cdp.failed_reqs, [], f"Failed HTTP reqs: {cdp.failed_reqs}")
        self.assertEqual(resize_counts["roLoops"], 0)
        self.assertEqual(resize_counts["relayoutCalls"], 1, resize_counts)
        self.assertEqual(resize_counts["relayoutSplitCalls"], 1, resize_counts)
        self.assertEqual(resize_counts["mainScaleWrites"], 1, resize_counts)
        self.assertEqual(resize_counts["splitScaleWrites"], 1, resize_counts)
        self.assertLessEqual(drag_counts["relayoutCalls"], 2, drag_counts)
        self.assertLessEqual(drag_counts["relayoutSplitCalls"], 2, drag_counts)
        self.assertGreater(drag_counts["textPosCalls"], 0, drag_counts)
        self.assertLessEqual(sidebar_drag_counts["relayoutCalls"], 2, sidebar_drag_counts)
        self.assertLessEqual(sidebar_drag_counts["relayoutSplitCalls"], 2, sidebar_drag_counts)
        self.assertEqual(hidden_1p["relayoutSplitCalls"], 0, hidden_1p)
        self.assertEqual(hidden_1p["splitScaleWrites"], 0, hidden_1p)
        self.assertEqual(hidden_2p["relayoutSplitCalls"], 0, hidden_2p)
        self.assertEqual(hidden_2p["splitScaleWrites"], 0, hidden_2p)
