"""Synthetic browser CDP regression tests for Lesson Plan recovery.

Reuses the browser/server fixture and synthetic library from
``test_split_relayout`` (same discovery and startup path as
``tests/test_study_tools.py``).  The tests are hermetic: the synthetic library
is built by the shared fixture, the real ``EF_SOURCE_ROOT`` is never touched and
no file is written outside the temporary directory.

Two recovery scenarios are covered:

1. ``test_unavailable_steps_are_not_navigable``
   A *saved* plan (served by an injected GET-only ``window.fetch`` mock) can
   contain steps that are no longer usable after the library changed: a page
   beyond the book's page count and a media id the level no longer provides.
   Such steps must not close the dialog or navigate anywhere: the ``.lp-go``
   control is disabled and the plan stays open.  A valid step stays enabled.

2. ``test_conflict_keeps_question_draft_and_external_step``
   A real conflict: while the plan is open here, another writer PUTs a new step
   through the real server.  Adding a question through the UI then uses the
   now-stale ``base_revision`` and gets HTTP 409.  The typed draft must survive
   (input recovery), the external step must be preserved (the other version is
   never overwritten), and closing/reopening the plan in the same tab must
   restore the typed question while the external step is still there.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import test_split_relayout as split  # noqa: E402
from browser_support import _wait_until  # noqa: E402

LEVEL_ID = "05_intermediate_plus"
PLAN_URL = "/api/plan/" + LEVEL_ID

# The synthetic fixture in test_split_relayout builds books with 4 PDF pages.
BOOK_PAGES = 4


def _frame(cdp) -> None:
    cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


class PlanRecoveryTests(unittest.TestCase):
    setUp = split.SplitRelayoutTests.setUp
    _start_session = split.SplitRelayoutTests._start_session

    def _wait_ready(self, cdp) -> None:
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")

    def _open_plan(self, cdp) -> None:
        cdp.eval("document.getElementById('plan-btn').click()")
        _wait_until(cdp, "!document.getElementById('plan-modal').classList.contains('hidden')")

    def _close_plan(self, cdp) -> None:
        cdp.eval("document.querySelector('#plan-modal .lp-close').click()")
        _wait_until(cdp, "document.getElementById('plan-modal').classList.contains('hidden')")

    def _plan_textareas(self, cdp) -> dict:
        return cdp.eval("""(() => {
            const [q, a] = document.querySelectorAll('#plan-modal .lp-textarea');
            return {question: q.value, answer: a.value};
        })()""")

    def _plan_rows(self, cdp) -> dict:
        return cdp.eval("""(() => {
            const items = [...document.querySelectorAll('#plan-modal .lp-item')];
            return {
                count: items.length,
                badges: items.map((r) => r.querySelector('.lp-badge')?.textContent || ''),
                questions: document.querySelectorAll('#plan-modal .lp-qtext').length,
                goText: document.querySelector('#plan-modal .lp-go')?.textContent || '',
            };
        })()""")

    def test_unavailable_steps_are_not_navigable(self):
        """Saved but stale steps (page past the book, missing media) stay put.

        The plan is served by a GET-only ``window.fetch`` mock so a "saved" plan
        can contain steps the current level no longer supports.  Non-GET
        requests keep going to the real server untouched.
        """
        cdp = self._start_session()
        self._wait_ready(cdp)

        cdp.eval("""(() => {
            const original = window.fetch;
            window.__planMock = {get: 0, passthrough: 0};
            window.fetch = function (input, init) {
                const url = typeof input === 'string' ? input : (input && input.url) || '';
                const method = String((init && init.method) || 'GET').toUpperCase();
                if (method === 'GET' && url.indexOf('/api/plan/') !== -1) {
                    window.__planMock.get += 1;
                    const body = JSON.stringify({
                        items: [
                            {kind: 'page', book: 'sb', page: __BAD_PAGE__},
                            {kind: 'audio', id: 'missing-track'},
                            {kind: 'page', book: 'sb', page: 2}
                        ],
                        revision: 3,
                        editable: true
                    });
                    return Promise.resolve(new Response(body, {
                        status: 200,
                        headers: {'Content-Type': 'application/json'}
                    }));
                }
                window.__planMock.passthrough += 1;
                return original.apply(this, arguments);
            };
            return true;
        })()""".replace("__BAD_PAGE__", str(BOOK_PAGES + 95)))

        self._open_plan(cdp)
        _wait_until(cdp, "document.querySelectorAll('#plan-modal .lp-item').length === 3")

        rows = cdp.eval("""[...document.querySelectorAll('#plan-modal .lp-item')].map((row) => {
            const go = row.querySelector('.lp-go');
            return {
                badge: row.querySelector('.lp-badge')?.textContent || '',
                label: go ? go.textContent : '',
                disabled: go ? !!go.disabled : null,
                goCount: row.querySelectorAll('.lp-go').length
            };
        })""")

        self.assertEqual(len(rows), 3, rows)
        # 1) A page past the end of the book must not be navigable.
        self.assertEqual(rows[0]["badge"], "Page", rows)
        self.assertEqual(rows[0]["goCount"], 1, rows)
        self.assertTrue(rows[0]["disabled"], rows)
        # 2) A media step whose id the level no longer provides is unavailable.
        self.assertEqual(rows[1]["badge"], "Audio", rows)
        self.assertEqual(rows[1]["goCount"], 1, rows)
        self.assertIn("unavailable", rows[1]["label"].lower(), rows)
        self.assertTrue(rows[1]["disabled"], rows)
        # 3) A valid step stays navigable (the guard is selective).
        self.assertEqual(rows[2]["badge"], "Page", rows)
        self.assertEqual(rows[2]["goCount"], 1, rows)
        self.assertFalse(rows[2]["disabled"], rows)

        self.assertGreaterEqual(cdp.eval("window.__planMock.get"), 1,
                                "the mocked plan GET was not used")

        before = cdp.eval("""({
            page: document.querySelector('#pages .page-wrap').dataset.page,
            book: document.querySelector('#book-toggle button.active').dataset.book
        })""")
        cdp.eval("""(() => {
            const buttons = document.querySelectorAll('#plan-modal .lp-go');
            buttons[0].click();
            buttons[1].click();
        })()""")
        _frame(cdp)

        self.assertFalse(cdp.eval("document.getElementById('plan-modal').classList.contains('hidden')"),
                         "clicking an unavailable step closed the plan")
        self.assertTrue(cdp.eval("document.getElementById('plan-modal').offsetWidth > 0"))
        after = cdp.eval("""({
            page: document.querySelector('#pages .page-wrap').dataset.page,
            book: document.querySelector('#book-toggle button.active').dataset.book
        })""")
        self.assertEqual(after, before, "an unavailable step navigated the reader")
        print(f"  [Plan guard] disabled=2 valid=1 page/book unchanged={after}")

        cdp.drain(0.2)
        self.assertEqual(cdp.js_errors, [], f"JS errors: {cdp.js_errors}")
        self.assertEqual(cdp.failed_reqs, [], f"Failed HTTP reqs: {cdp.failed_reqs}")

    def test_conflict_keeps_question_draft_and_external_step(self):
        """A real 409 preserves the draft and the other writer's version.

        Sequence: open the (empty) plan -> another writer PUTs a page step with
        the real server -> type a question through the UI and submit it -> the
        UI's stale ``base_revision`` produces HTTP 409 -> the typed draft is
        still in the form, the external step is the reloaded list, and no
        question was written.  Closing and reopening the plan in the same tab
        restores the typed question.
        """
        cdp = self._start_session()
        self._wait_ready(cdp)
        self._open_plan(cdp)
        _wait_until(cdp, "(() => { const c = document.querySelector('#plan-modal .lp-controls');"
                         "return !!c && !c.classList.contains('hidden'); })()")
        _wait_until(cdp, "document.querySelector('#plan-modal .lp-empty')"
                         "?.textContent.includes('No items')")

        # Another writer changes the plan while this tab still has revision 0.
        external = cdp.eval("""(async () => {
            const res = await fetch(__URL__, {
                method: 'PUT',
                headers: {'Content-Type': 'application/json', 'X-EF-Profile': 'default'},
                body: JSON.stringify({
                    items: [{kind: 'page', book: 'sb', page: 2}],
                    base_revision: 0
                })
            });
            return {status: res.status, body: await res.json()};
        })()""".replace("__URL__", json.dumps(PLAN_URL)))
        self.assertEqual(external["status"], 200, external)
        self.assertEqual(external["body"]["revision"], 1, external)

        question = "Recovered synthetic question"
        answer = "Recovered synthetic answer"

        # Open the question form and type the draft, but do not submit yet.
        cdp.eval("document.querySelector('#plan-modal .lp-controls .lp-btn[aria-expanded]').click()")
        _wait_until(cdp, "!document.querySelector('#plan-modal .lp-qform').classList.contains('hidden')")
        cdp.eval("""(() => {
            const [q, a] = document.querySelectorAll('#plan-modal .lp-textarea');
            q.value = __QUESTION__;
            a.value = __ANSWER__;
            q.dispatchEvent(new Event('input', {bubbles: true}));
            a.dispatchEvent(new Event('input', {bubbles: true}));
        })()""".replace("__QUESTION__", json.dumps(question))
                    .replace("__ANSWER__", json.dumps(answer)))
        self.assertEqual(self._plan_textareas(cdp),
                         {"question": question, "answer": answer})

        # Submit with the stale revision: the server answers 409.
        cdp.eval("document.querySelector('#plan-modal .lp-qform').requestSubmit()")
        _wait_until(cdp, "document.querySelector('#plan-modal .lp-banner')"
                         "?.textContent.includes('Conflict')")

        # Input recovery: the typed draft survived the failed save.
        self.assertEqual(self._plan_textareas(cdp),
                         {"question": question, "answer": answer},
                         "the typed draft was lost after the conflict")

        # The other writer's version is preserved and no question was written.
        _wait_until(cdp, "document.querySelectorAll('#plan-modal .lp-item').length === 1 && !document.querySelector('.lp-act-del').disabled")
        rows = self._plan_rows(cdp)
        self.assertEqual(rows["count"], 1, rows)
        self.assertEqual(rows["badges"], ["Page"], rows)
        self.assertEqual(rows["questions"], 0, rows)
        self.assertIn("SB", rows["goText"], rows)

        # Closing and reopening the plan in the same tab restores the question.
        self._close_plan(cdp)
        self._open_plan(cdp)
        _wait_until(cdp, "document.querySelectorAll('#plan-modal .lp-item').length === 1")
        self.assertEqual(self._plan_textareas(cdp)["question"], question,
                         "the typed question was not restored after reopening")
        reopened = self._plan_rows(cdp)
        self.assertEqual(reopened["count"], 1, reopened)
        self.assertEqual(reopened["badges"], ["Page"], reopened)
        self.assertEqual(reopened["questions"], 0, reopened)
        self.assertIn("SB", reopened["goText"], reopened)
        print(f"  [Plan conflict] draft retained/restored, external step kept={reopened['goText']!r}")

        cdp.drain(0.3)
        # The stale PUT is expected to fail with 409; nothing else may fail.
        self.assertFalse([e for e in cdp.js_errors if not (
            e.startswith("Failed to load resource:") and "409 (Conflict)" in e
        )], cdp.js_errors)
        self.assertEqual(len(cdp.failed_reqs), 1, cdp.failed_reqs)
        unexpected = [r for r in cdp.failed_reqs
                      if not (r[0] == 409 and PLAN_URL in str(r[1]))]
        self.assertEqual(unexpected, [], f"Unexpected failed HTTP reqs: {unexpected}")


if __name__ == "__main__":
    unittest.main()
