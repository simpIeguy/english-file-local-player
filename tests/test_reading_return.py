"""Synthetic CDP regression tests for reading-return state restoration.

Verifies that jumping from SB page 1 (at 300% zoom with non-zero viewer
scroll) to WB page 3 via Find, switching WB zoom to Fit, and clicking
``#back-btn`` restores SB page 1, 300% zoom, scroll position within 2px,
and hides ``#back-btn`` at both desktop (1280px) and narrow (390px) widths.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import test_split_relayout as split  # noqa: E402
from browser_support import _wait_until  # noqa: E402


def _press(cdp, key: str) -> None:
    for event in ("keyDown", "keyUp"):
        cdp.send("Input.dispatchKeyEvent", {"type": event, "key": key, "code": key})


def _frame(cdp) -> None:
    cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


def _click_center(cdp, selector):
    x, y = cdp.eval(f"""(() => {{
        const r = document.querySelector('{selector}').getBoundingClientRect();
        return [r.left + r.width / 2, r.top + r.height / 2];
    }})()""")
    for kind in ("mousePressed", "mouseReleased"):
        cdp.send("Input.dispatchMouseEvent", {
            "type": kind, "x": x, "y": y, "button": "left", "clickCount": 1,
        })


class ReadingReturnTests(unittest.TestCase):
    setUp = split.SplitRelayoutTests.setUp
    _start_session = split.SplitRelayoutTests._start_session

    def _wait_ready(self, cdp) -> None:
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")

    def test_find_jump_and_back_restores_page_zoom_and_scroll(self):
        """SB p.1 (300% + scroll) -> Find 'page 3' WB -> Fit -> #back-btn -> SB p.1."""
        cdp = self._start_session()
        self._wait_ready(cdp)

        for width in (1280, 390):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 720, "deviceScaleFactor": 1, "mobile": False,
            })
            _frame(cdp)
            self.assertEqual(cdp.eval("window.innerWidth"), width)

            # Start cleanly on SB page 1 in Fit zoom.
            cdp.eval("""document.querySelector('#book-toggle button[data-book="sb"]').click()""")
            _wait_until(cdp, """document.querySelector('#book-toggle button[data-book="sb"]')"""
                             """.classList.contains('active')""")
            _wait_until(cdp, "document.querySelector('#pages .page-wrap')?.dataset.page === '1'")
            self._wait_ready(cdp)

            if width == 390:
                cdp.eval("document.querySelector('#topbar-more').click()")
                _wait_until(cdp, "document.querySelector('#zoom-value').offsetWidth > 0")
            cdp.eval("document.getElementById('zoom-fit').click()")
            _wait_until(cdp, "document.getElementById('zoom-fit').classList.contains('active') && "
                             "document.getElementById('zoom-value').textContent.trim() === '100%'")

            # Set zoom to 300% via the zoom readout input.
            cdp.eval("document.getElementById('zoom-value').focus()")
            cdp.eval("document.getElementById('zoom-value').textContent = '300'")
            _press(cdp, "Enter")
            _wait_until(
                cdp,
                "document.getElementById('zoom-value').textContent.trim() === '300%' && "
                "!document.getElementById('zoom-fit').classList.contains('active')",
            )
            _wait_until(
                cdp,
                "(() => { const v = document.getElementById('viewer'); "
                "return v.scrollHeight > v.clientHeight; })()",
            )
            _frame(cdp)

            # Scroll #viewer vertically and horizontally as available.
            if width == 390:
                cdp.eval("document.querySelector('#topbar-more').click()")
            scroll_info = cdp.eval("""(() => {
                const v = document.getElementById('viewer');
                const maxY = Math.max(0, v.scrollHeight - v.clientHeight);
                const maxX = Math.max(0, v.scrollWidth - v.clientWidth);
                const targetY = maxY > 0 ? Math.min(maxY, Math.max(80, Math.round(maxY * 0.45))) : 0;
                const targetX = maxX > 0 ? Math.min(maxX, Math.max(40, Math.round(maxX * 0.35))) : 0;
                v.scrollTop = targetY;
                v.scrollLeft = targetX;
                return {
                    maxY,
                    maxX,
                    targetY,
                    targetX,
                    scrollTop: v.scrollTop,
                    scrollLeft: v.scrollLeft,
                };
            })()""")
            self.assertGreater(scroll_info["maxY"], 0, f"Expected vertical overflow at 300% ({width})")
            self.assertGreater(scroll_info["scrollTop"], 0, f"Expected vertical scroll ({width})")
            if scroll_info["maxX"] > 0:
                self.assertGreater(scroll_info["scrollLeft"], 0, f"Expected horizontal scroll ({width})")
            _frame(cdp)
            saved_top = cdp.eval("document.getElementById('viewer').scrollTop")
            saved_left = cdp.eval("document.getElementById('viewer').scrollLeft")

            # Use Find to jump to 'page 3' in WB.
            if width == 390:
                cdp.eval("if (document.querySelector('#sidebar').inert) document.querySelector('#sidebar-toggle-btn').click()")
                _wait_until(cdp, "document.querySelector('#sidebar-backdrop').offsetWidth > 0")
            cdp.eval("document.getElementById('level-search-btn').click()")
            _wait_until(
                cdp,
                "!document.getElementById('level-search').classList.contains('hidden') && "
                "!!document.querySelector('#level-search .ls-input')",
            )
            cdp.eval("document.querySelector('#level-search .ls-input').focus()")
            cdp.send("Input.insertText", {"text": "page 3"})
            self.assertEqual(
                cdp.eval("document.querySelector('#level-search .ls-input').value"), "page 3"
            )
            cdp.eval("document.querySelector('#level-search .ls-submit').click()")
            _wait_until(
                cdp,
                "document.querySelectorAll('#level-search .ls-result').length === 3 && "
                "document.querySelector('#level-search .ls-status').textContent.trim() "
                "=== '3 results'",
                timeout=15.0,
            )

            # Second result is Workbook page 3.
            cdp.eval("document.querySelectorAll('#level-search .ls-result')[1].click()")
            _wait_until(cdp, "document.getElementById('level-search').classList.contains('hidden')")
            _wait_until(cdp, """document.querySelector('#book-toggle button[data-book="wb"]')"""
                             """.classList.contains('active') === true""")
            _wait_until(cdp, "document.querySelector('#pages .page-wrap')?.dataset.page === '3'")
            _wait_until(cdp, "document.querySelector('#pages img')?.alt === 'WB page 3'")
            self._wait_ready(cdp)
            _wait_until(cdp, "!document.getElementById('back-btn').classList.contains('hidden')")
            self.assertIn("SB", cdp.eval("document.querySelector('#back-btn').textContent"))
            # A floating Back button used to intercept clicks on Previous.
            _frame(cdp)
            _click_center(cdp, "#prev-page")
            _wait_until(cdp, "document.querySelector('#pages img')?.alt === 'WB page 2'")
            _click_center(cdp, "#next-page")
            _wait_until(cdp, "document.querySelector('#pages img')?.alt === 'WB page 3'")
            if width == 390:
                self.assertTrue(cdp.eval("document.querySelector('#sidebar').inert"))
                self.assertFalse(cdp.eval("document.querySelector('#sidebar-backdrop').offsetWidth"))

            # Change zoom to Fit on WB.
            if width == 390:
                cdp.eval("document.querySelector('#topbar-more').click()")
            cdp.eval("document.getElementById('zoom-fit').click()")
            if width == 390:
                cdp.eval("document.querySelector('#topbar-more').click()")
            _wait_until(
                cdp,
                "document.getElementById('zoom-fit').classList.contains('active') && "
                "document.getElementById('zoom-value').textContent.trim() === '100%'",
            )

            # Click #back-btn and verify SB page 1, 300% zoom, scroll restored within 2px, button hidden.
            cdp.eval("document.querySelector('#lesson-timer-toggle').click()")
            _wait_until(cdp, "document.querySelector('.lt-panel')?.offsetWidth > 0")
            self.assertTrue(cdp.eval("""document.querySelector('.lt-panel').getBoundingClientRect().bottom
                < document.querySelector('#back-btn').getBoundingClientRect().top"""))
            _click_center(cdp, "#back-btn")
            cdp.eval("document.querySelector('#lesson-timer-toggle').click()")
            _wait_until(cdp, """document.querySelector('#book-toggle button[data-book="sb"]')"""
                             """.classList.contains('active') === true""")
            _wait_until(cdp, "document.querySelector('#pages .page-wrap')?.dataset.page === '1'")
            _wait_until(cdp, "document.querySelector('#pages img')?.alt === 'SB page 1'")
            self._wait_ready(cdp)
            _wait_until(
                cdp,
                "document.getElementById('zoom-value').textContent.trim() === '300%' && "
                "!document.getElementById('zoom-fit').classList.contains('active')",
            )
            _wait_until(cdp, "document.getElementById('back-btn').classList.contains('hidden')")
            _frame(cdp)
            _wait_until(
                cdp,
                f"(() => {{ const v = document.getElementById('viewer'); "
                f"return Math.abs(v.scrollTop - {saved_top}) <= 2 && "
                f"Math.abs(v.scrollLeft - {saved_left}) <= 2; }})()",
            )

            restored = cdp.eval("""(() => {
                const v = document.getElementById('viewer');
                return {
                    bookSb: document.querySelector('#book-toggle button[data-book="sb"]')
                        .classList.contains('active'),
                    page: document.querySelector('#pages .page-wrap')?.dataset.page,
                    zoomText: document.getElementById('zoom-value').textContent.trim(),
                    zoomFitActive: document.getElementById('zoom-fit').classList.contains('active'),
                    backHidden: document.getElementById('back-btn').classList.contains('hidden'),
                    scrollTop: v.scrollTop,
                    scrollLeft: v.scrollLeft,
                };
            })()""")
            self.assertTrue(restored["bookSb"], f"width={width}: {restored}")
            self.assertEqual(restored["page"], "1", f"width={width}: {restored}")
            self.assertEqual(restored["zoomText"], "300%", f"width={width}: {restored}")
            self.assertFalse(restored["zoomFitActive"], f"width={width}: {restored}")
            self.assertTrue(restored["backHidden"], f"width={width}: {restored}")
            self.assertLessEqual(
                abs(restored["scrollTop"] - saved_top), 2,
                f"width={width}: scrollTop {restored['scrollTop']} vs {saved_top}",
            )
            self.assertLessEqual(
                abs(restored["scrollLeft"] - saved_left), 2,
                f"width={width}: scrollLeft {restored['scrollLeft']} vs {saved_left}",
            )

        cdp.drain(0.3)
        self.assertEqual(cdp.js_errors, [], f"JS errors: {cdp.js_errors}")
        self.assertEqual(cdp.failed_reqs, [], f"Failed requests: {cdp.failed_reqs}")


    def test_nested_plan_returns_and_manual_switch(self):
        cdp = self._start_session()
        self._wait_ready(cdp)
        self.assertEqual(cdp.eval("""fetch('/api/plan/05_intermediate_plus', {
          method:'PUT', headers:{'Content-Type':'application/json'},
          body:JSON.stringify({base_revision:0,items:[
            {kind:'page',book:'sb',page:1},
            {kind:'page',book:'sb',page:3},
            {kind:'page',book:'wb',page:3}]})
        }).then(r => r.status)"""), 200)

        def jump(index, target):
            cdp.eval("document.querySelector('#plan-btn').click()")
            _wait_until(cdp, "document.querySelectorAll('.lp-go').length === 3")
            cdp.eval(f"document.querySelectorAll('.lp-go')[{index}].click()")
            _wait_until(cdp, f"document.querySelector('#pages img').alt === '{target}'")
            self._wait_ready(cdp)

        jump(0, "SB page 1")
        self.assertTrue(cdp.eval("document.querySelector('#back-btn').classList.contains('hidden')"))
        cdp.eval("""document.querySelector('[data-view="2"]').click();
                    document.querySelector('#zoom-width').click()""")
        jump(1, "SB page 3")
        cdp.eval("""document.querySelector('[data-view="1"]').click();
                    document.querySelector('#zoom-fit').click()""")
        jump(2, "WB page 3")
        for expected, count in [('SB page 3', 1), ('SB page 1', 2)]:
            cdp.eval("document.querySelector('#back-btn').click()")
            _wait_until(cdp, f"document.querySelector('#pages img').alt === '{expected}'")
            self.assertEqual(cdp.eval("document.querySelectorAll('#pages img').length"), count)
        self.assertTrue(cdp.eval("document.querySelector('#zoom-width').classList.contains('active')"))
        self.assertTrue(cdp.eval("document.querySelector('#back-btn').classList.contains('hidden')"))
        jump(2, "WB page 3")
        cdp.eval("""document.querySelector('#book-toggle button[data-book="sb"]').click()""")
        self.assertTrue(cdp.eval("document.querySelector('#back-btn').classList.contains('hidden')"))
        self.assertEqual(cdp.js_errors, [])
        self.assertEqual(cdp.failed_reqs, [])


if __name__ == "__main__":
    unittest.main()
