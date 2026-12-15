"""Synthetic CDP regression tests for the Find (level search) and Words
(vocabulary) study tools at desktop (1280px) and narrow (390px) widths.

The browser/server fixture and synthetic PDF library are reused from
``test_split_relayout`` so this file shares one discovery and startup path
instead of duplicating it.  The tests are hermetic: they use the synthetic
library built by the shared fixture, never the real ``EF_SOURCE_ROOT``, and
the Anki export is captured from the real Blob without writing to disk.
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


class StudyToolsTests(unittest.TestCase):
    setUp = split.SplitRelayoutTests.setUp
    _start_session = split.SplitRelayoutTests._start_session

    def _wait_ready(self, cdp) -> None:
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")

    def _assert_no_horizontal_overflow(self, cdp, label: str) -> None:
        """The document and the open modal box must fit inside the viewport."""
        metrics = cdp.eval("""(() => {
            const box = document.querySelector(
                '#level-search:not(.hidden) .ls-box, ' +
                '#vocabulary-modal:not(.hidden) .vocab-box');
            const rect = box ? box.getBoundingClientRect() : null;
            return {
                doc: document.documentElement.scrollWidth,
                body: document.body.scrollWidth,
                inner: window.innerWidth,
                modalLeft: rect ? rect.left : null,
                modalRight: rect ? rect.right : null,
            };
        })()""")
        self.assertLessEqual(metrics["doc"], metrics["inner"] + 1, f"{label}: {metrics}")
        self.assertLessEqual(metrics["body"], metrics["inner"] + 1, f"{label}: {metrics}")
        if metrics["modalLeft"] is not None:
            self.assertGreaterEqual(metrics["modalLeft"], -1, f"{label}: {metrics}")
            self.assertLessEqual(metrics["modalRight"], metrics["inner"] + 1, f"{label}: {metrics}")

    def test_level_search_find_responsive(self):
        """Find: type 'page 3', get 3 hits, open the Workbook hit, then Esc.

        At both widths the flow starts from SB page 1 so selecting the second
        result is a real cross-book jump to the Workbook's page 3.
        """
        cdp = self._start_session()
        self._wait_ready(cdp)

        for width in (1280, 390):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 720, "deviceScaleFactor": 1, "mobile": False,
            })
            _frame(cdp)
            self.assertEqual(cdp.eval("window.innerWidth"), width)

            # Reset to SB page 1 so the result jump really changes book + page.
            cdp.eval("""document.querySelector('#book-toggle button[data-book="sb"]').click()""")
            _wait_until(cdp, """document.querySelector('#book-toggle button[data-book="sb"]')"""
                               """.classList.contains('active')""")
            _wait_until(cdp, "document.querySelector('#pages .page-wrap')?.dataset.page === '1'")
            self._wait_ready(cdp)

            cdp.eval("document.getElementById('level-search-btn').click()")
            _wait_until(cdp, "!document.getElementById('level-search').classList.contains('hidden')"
                             " && !!document.querySelector('#level-search .ls-input')")
            self._assert_no_horizontal_overflow(cdp, f"find open {width}")

            cdp.eval("document.querySelector('#level-search .ls-input').focus()")
            cdp.send("Input.insertText", {"text": "page 3"})
            self.assertEqual(
                cdp.eval("document.querySelector('#level-search .ls-input').value"), "page 3")
            cdp.eval("document.querySelector('#level-search .ls-submit').click()")
            _wait_until(
                cdp,
                "document.querySelectorAll('#level-search .ls-result').length === 3 && "
                "document.querySelector('#level-search .ls-status').textContent.trim() "
                "=== '3 results'",
                timeout=15.0,
            )
            kinds = cdp.eval(
                "[...document.querySelectorAll('#level-search .ls-result-kind')]"
                ".map((n) => n.textContent)")
            self.assertEqual(kinds, ["Student's Book", "Workbook", "Teacher's Guide"])
            self._assert_no_horizontal_overflow(cdp, f"find results {width}")

            # The second hit is the Workbook copy of page 3.
            cdp.eval("document.querySelectorAll('#level-search .ls-result')[1].click()")
            _wait_until(cdp, "document.getElementById('level-search').classList.contains('hidden')")
            _wait_until(cdp, "document.querySelector('#pages .page-wrap')?.dataset.page === '3'")
            _wait_until(cdp, """document.querySelector('#book-toggle button[data-book="wb"]')"""
                               """.classList.contains('active') === true""")
            _wait_until(cdp, "document.querySelector('#pages img')?.alt === 'WB page 3'")

            # Reopening and pressing Escape closes the dialog again.
            cdp.eval("document.getElementById('level-search-btn').click()")
            _wait_until(cdp, "!document.getElementById('level-search').classList.contains('hidden')")
            _press(cdp, "Escape")
            _wait_until(cdp, "document.getElementById('level-search').classList.contains('hidden')")

            print(f"  [Find] width={width} results=3 selected=WB p.3")

        cdp.drain(0.3)
        self.assertEqual(cdp.js_errors, [], f"JS errors: {cdp.js_errors}")

    def test_private_drafts_on_profile_switch(self):
        cdp = self._start_session()
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")
        other = cdp.eval("""fetch('/api/profiles', {
          method:'POST', headers:{'Content-Type':'application/json'},
          body:JSON.stringify({name:'Other reader'})
        }).then(r => r.json()).then(data => data.id)""")
        self.assertTrue(other)
        for profile, expected in [('default', ''), (other, ''), ('default', 'personal')]:
            cdp.eval(f"import('/static/api.js').then(api => api.setApiProfile('{profile}'))")
            cdp.eval("document.querySelector('#vocabulary-btn').click()")
            _wait_until(cdp, "document.querySelector('.vocab-save')?.disabled === false")
            self.assertEqual(cdp.eval("document.querySelector('.vocab-term').value"), expected)
            cdp.eval("document.querySelector('.vocab-term').value='personal'; document.querySelector('.vocab-close').click()")
            cdp.eval("document.querySelector('#plan-btn').click()")
            _wait_until(cdp, "document.querySelector('.lp-controls')?.offsetWidth > 0")
            self.assertTrue(cdp.eval("document.querySelector('.lp-qform').offsetWidth === 0"))
            cdp.eval("document.querySelector('.lp-btn[aria-expanded]').click()")
            self.assertEqual(cdp.eval("document.querySelectorAll('.lp-textarea')[1].value"), expected)
            cdp.eval("""document.querySelectorAll('.lp-textarea')[1].value='personal';
                        document.querySelector('.lp-close').click()""")
        self.assertEqual(cdp.js_errors, [])
        self.assertEqual(cdp.failed_reqs, [])

    def test_vocabulary_words_responsive(self):
        """Words: create, reopen, edit, export the real Anki TSV Blob, delete.

        No download is written: ``HTMLAnchorElement.prototype.click`` is
        temporarily replaced so the export's Blob URL is fetched and inspected
        through CDP instead of hitting the disk.
        """
        cdp = self._start_session()
        self._wait_ready(cdp)

        term = "synthetic phrase"
        meaning = "first synthetic meaning"
        edited = "edited synthetic meaning"

        for width in (1280, 390):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 720, "deviceScaleFactor": 1, "mobile": False,
            })
            _frame(cdp)
            self.assertEqual(cdp.eval("window.innerWidth"), width)

            if not cdp.eval("document.getElementById('vocabulary-modal')"
                            ".classList.contains('hidden')"):
                _press(cdp, "Escape")
                _wait_until(cdp, "document.getElementById('vocabulary-modal')"
                                 ".classList.contains('hidden')")

            cdp.eval("document.getElementById('vocabulary-btn').click()")
            _wait_until(cdp, "!document.getElementById('vocabulary-modal')"
                             ".classList.contains('hidden')"
                             " && !!document.querySelector('#vocabulary-modal .vocab-term')")
            self._assert_no_horizontal_overflow(cdp, f"words open {width}")

            cdp.eval("""document.querySelector('#vocabulary-modal .vocab-term').value = '';
                        document.querySelector('#vocabulary-modal .vocab-meaning').value = '';""")
            cdp.eval("document.querySelector('#vocabulary-modal .vocab-term').focus()")
            cdp.send("Input.insertText", {"text": term})
            cdp.eval("document.querySelector('#vocabulary-modal .vocab-meaning').focus()")
            cdp.send("Input.insertText", {"text": meaning})
            cdp.eval("document.querySelector('#vocabulary-modal .vocab-save').click()")

            _wait_until(cdp, "document.querySelectorAll('#vocabulary-modal .vocab-item')"
                             ".length === 1")
            _wait_until(cdp, f"""document.querySelector('#vocabulary-modal .vocab-item-term')"""
                               f""".textContent === '{term}'""")
            _wait_until(cdp, "document.querySelector('#vocabulary-modal .vocab-item-meaning')"
                             f"?.textContent === '{meaning}'")
            _wait_until(cdp, "document.querySelector('#vocabulary-modal .vocab-feedback')"
                             "?.textContent === 'Added to vocabulary.'")
            self._assert_no_horizontal_overflow(cdp, f"words created {width}")

            # Close and reopen: the entry must come back from the server.
            _press(cdp, "Escape")
            _wait_until(cdp, "document.getElementById('vocabulary-modal')"
                             ".classList.contains('hidden')")
            cdp.eval("document.getElementById('vocabulary-btn').click()")
            _wait_until(cdp, f"""document.querySelector('#vocabulary-modal .vocab-item-term')"""
                               f"""?.textContent === '{term}'""")
            self._assert_no_horizontal_overflow(cdp, f"words reopened {width}")

            # Edit the meaning through the real form.
            cdp.eval("document.querySelector('#vocabulary-modal .vocab-edit').click()")
            _wait_until(
                cdp,
                f"""document.querySelector('#vocabulary-modal .vocab-term').value === '{term}' && """
                "document.querySelector('#vocabulary-modal .vocab-form-mode') && "
                "!document.querySelector('#vocabulary-modal .vocab-form-mode')"
                ".classList.contains('hidden')",
            )
            cdp.eval("(() => { const t = document.querySelector("
                     "'#vocabulary-modal .vocab-meaning'); t.focus(); "
                     f"t.value = '{edited}'; "
                     "t.dispatchEvent(new Event('input', {bubbles: true})); return t.value; })()")
            cdp.eval("document.querySelector('#vocabulary-modal .vocab-save').click()")
            _wait_until(cdp, "document.querySelector('#vocabulary-modal .vocab-feedback')"
                             "?.textContent === 'Saved changes.'")
            _wait_until(cdp, "document.querySelector('#vocabulary-modal .vocab-item-meaning')"
                             f"?.textContent === '{edited}'")

            # Intercept the download anchor and read the actual Blob over CDP.
            cdp.eval("""(() => {
                window.__anki = {clicks: 0, filename: "", type: "", text: null, error: null};
                window.__ankiOrigClick = HTMLAnchorElement.prototype.click;
                window.__ankiOrigRevoke = URL.revokeObjectURL;
                URL.revokeObjectURL = function () {};
                HTMLAnchorElement.prototype.click = function () {
                    window.__anki.clicks += 1;
                    window.__anki.filename = this.download || "";
                    fetch(this.href)
                        .then((r) => {
                            window.__anki.type = r.headers.get('content-type') || '';
                            return r.text();
                        })
                        .then((t) => { window.__anki.text = t; })
                        .catch((e) => { window.__anki.error = String(e); });
                };
                return true;
            })()""")
            try:
                cdp.eval("document.querySelector('#vocabulary-modal .vocab-export').click()")
                _wait_until(cdp, "window.__anki.text !== null || window.__anki.error !== null")
                export = cdp.eval("({...window.__anki})")
            finally:
                cdp.eval("""(() => {
                    HTMLAnchorElement.prototype.click = window.__ankiOrigClick;
                    URL.revokeObjectURL = window.__ankiOrigRevoke;
                    return true;
                })()""")

            self.assertEqual(export["clicks"], 1, export)
            self.assertIsNone(export["error"], export)
            self.assertIn("text/plain", export["type"], export)
            self.assertTrue(export["filename"].endswith(".tsv"), export)
            tsv_lines = export["text"].splitlines()
            self.assertEqual(tsv_lines[0], "#separator:Tab", tsv_lines)
            self.assertEqual(tsv_lines[1], "#html:false", tsv_lines)
            self.assertIn(f"{term}\t{edited}", tsv_lines)

            # Delete the entry; the list empties and export disables again.
            cdp.eval("document.querySelector('#vocabulary-modal .vocab-del').click()")
            _wait_until(cdp, "!!document.querySelector('#vocabulary-modal .vocab-del-yes')")
            cdp.eval("document.querySelector('#vocabulary-modal .vocab-del-yes').click()")
            _wait_until(cdp, "document.querySelectorAll('#vocabulary-modal .vocab-item')"
                             ".length === 0")
            _wait_until(cdp, "document.querySelector('#vocabulary-modal .vocab-empty')"
                             "?.textContent.includes('No vocabulary saved yet')")
            self.assertTrue(cdp.eval(
                "document.querySelector('#vocabulary-modal .vocab-export').disabled"))
            self._assert_no_horizontal_overflow(cdp, f"words deleted {width}")

            _press(cdp, "Escape")
            _wait_until(cdp, "document.getElementById('vocabulary-modal')"
                             ".classList.contains('hidden')")
            print(f"  [Words] width={width} created/edited/exported/deleted 1 entry")

        cdp.drain(0.3)
        self.assertEqual(cdp.js_errors, [], f"JS errors: {cdp.js_errors}")


if __name__ == "__main__":
    unittest.main()
