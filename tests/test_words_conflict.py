"""Synthetic CDP regression tests for Words (vocabulary) conflict handling and
unsaved draft retention across desktop (1280px) and narrow (390px) widths.

The browser/server fixture and synthetic PDF library are reused from
``test_split_relayout`` so this file shares one discovery and startup path
without touching the real ``EF_SOURCE_ROOT`` or working ``data/`` directory.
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


def _press(cdp, key: str) -> None:
    for event in ("keyDown", "keyUp"):
        cdp.send("Input.dispatchKeyEvent", {"type": event, "key": key, "code": key})


def _frame(cdp) -> None:
    cdp.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


class WordsConflictTests(unittest.TestCase):
    setUp = split.SplitRelayoutTests.setUp
    _start_session = split.SplitRelayoutTests._start_session

    def _wait_ready(self, cdp) -> None:
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")

    def _assert_no_horizontal_overflow(self, cdp, label: str) -> None:
        """The document and the open Words modal box must fit inside the viewport."""
        metrics = cdp.eval("""(() => {
            const box = document.querySelector('#vocabulary-modal:not(.hidden) .vocab-box');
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

    def _clear_vocabulary(self, cdp) -> None:
        """Delete all entries for the default profile via the API."""
        cdp.eval("""(async () => {
            const res = await fetch('/api/vocabulary', {
                headers: { 'X-EF-Profile': 'default' },
            });
            if (!res.ok) throw new Error('GET /api/vocabulary failed: ' + res.status);
            const data = await res.json();
            for (const item of (data.items || [])) {
                const url = '/api/vocabulary/' + encodeURIComponent(String(item.id))
                    + '?base_revision=' + encodeURIComponent(String(item.revision));
                const del = await fetch(url, {
                    method: 'DELETE',
                    headers: { 'X-EF-Profile': 'default' },
                });
                if (!del.ok) throw new Error('DELETE failed: ' + del.status);
            }
            return true;
        })()""")

    def test_words_conflict_saves_separate_copy(self):
        """409 on edit keeps typed draft, warns, and next Save creates a separate copy."""
        cdp = self._start_session()
        self._wait_ready(cdp)

        seed_term = "seed conflict term"
        seed_meaning = "initial seeded meaning"
        remote_term = "remote updated term"
        remote_meaning = "newer external meaning"
        draft_term = "local draft term"
        draft_meaning = "unsaved local draft meaning"

        for width in (1280, 390):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 720, "deviceScaleFactor": 1, "mobile": False,
            })
            _frame(cdp)
            self.assertEqual(cdp.eval("window.innerWidth"), width)

            if not cdp.eval("document.getElementById('vocabulary-modal').classList.contains('hidden')"):
                _press(cdp, "Escape")
                _wait_until(cdp, "document.getElementById('vocabulary-modal').classList.contains('hidden')")

            self._clear_vocabulary(cdp)

            seeded = cdp.eval(f"""(async () => {{
                const res = await fetch('/api/vocabulary', {{
                    method: 'POST',
                    headers: {{
                        'Content-Type': 'application/json',
                        'X-EF-Profile': 'default',
                    }},
                    body: JSON.stringify({{
                        term: {json.dumps(seed_term)},
                        meaning: {json.dumps(seed_meaning)},
                    }}),
                }});
                if (!res.ok) throw new Error('Seed POST failed: ' + res.status);
                return await res.json();
            }})()""")
            self.assertEqual(seeded["revision"], 1, seeded)

            # Open Words and enter edit mode for the seeded entry.
            cdp.eval("document.getElementById('vocabulary-btn').click()")
            _wait_until(
                cdp,
                "!document.getElementById('vocabulary-modal').classList.contains('hidden') && "
                "document.querySelectorAll('#vocabulary-modal .vocab-item').length === 1",
            )
            self._assert_no_horizontal_overflow(cdp, f"conflict open {width}")

            cdp.eval("document.querySelector('#vocabulary-modal .vocab-edit').click()")
            _wait_until(
                cdp,
                f"document.querySelector('#vocabulary-modal .vocab-term')?.value === {json.dumps(seed_term)} && "
                "!document.querySelector('#vocabulary-modal .vocab-form-mode').classList.contains('hidden')",
            )

            # Edit both fields in the UI without saving yet.
            cdp.eval(f"""(() => {{
                const termEl = document.querySelector('#vocabulary-modal .vocab-term');
                const meaningEl = document.querySelector('#vocabulary-modal .vocab-meaning');
                termEl.focus();
                termEl.value = {json.dumps(draft_term)};
                termEl.dispatchEvent(new Event('input', {{ bubbles: true }}));
                meaningEl.focus();
                meaningEl.value = {json.dumps(draft_meaning)};
                meaningEl.dispatchEvent(new Event('input', {{ bubbles: true }}));
                return true;
            }})()""")

            # Simulate an external update advancing revision 1 -> 2.
            external = cdp.eval(f"""(async () => {{
                const res = await fetch('/api/vocabulary/' + encodeURIComponent({json.dumps(seeded["id"])}), {{
                    method: 'PUT',
                    headers: {{
                        'Content-Type': 'application/json',
                        'X-EF-Profile': 'default',
                    }},
                    body: JSON.stringify({{
                        term: {json.dumps(remote_term)},
                        meaning: {json.dumps(remote_meaning)},
                        base_revision: 1,
                    }}),
                }});
                if (!res.ok) throw new Error('External PUT failed: ' + res.status);
                return await res.json();
            }})()""")
            self.assertEqual(external["revision"], 2, external)

            # Save the stale edit via UI -> 409 conflict.
            cdp.eval("document.querySelector('#vocabulary-modal .vocab-save').click()")
            _wait_until(
                cdp,
                "(() => {"
                "  const fb = document.querySelector('#vocabulary-modal .vocab-feedback');"
                "  return fb && !fb.classList.contains('hidden') && "
                "    fb.classList.contains('vocab-feedback-warn') && "
                "    fb.textContent.toLowerCase().includes('conflict');"
                "})()",
            )

            # Typed values must be retained and the list refreshed to show the newer entry.
            self.assertEqual(
                cdp.eval("document.querySelector('#vocabulary-modal .vocab-term').value"),
                draft_term,
            )
            self.assertEqual(
                cdp.eval("document.querySelector('#vocabulary-modal .vocab-meaning').value"),
                draft_meaning,
            )
            _wait_until(
                cdp,
                f"document.querySelector('#vocabulary-modal .vocab-item-term')?.textContent === {json.dumps(remote_term)}",
            )
            self._assert_no_horizontal_overflow(cdp, f"conflict shown {width}")

            # Subsequent Save must create a separate copy and never overwrite the newer entry.
            cdp.eval("document.querySelector('#vocabulary-modal .vocab-save').click()")
            _wait_until(
                cdp,
                "document.querySelectorAll('#vocabulary-modal .vocab-item').length === 2",
            )
            _wait_until(
                cdp,
                "document.querySelector('#vocabulary-modal .vocab-term')?.value === '' && "
                "document.querySelector('#vocabulary-modal .vocab-meaning')?.value === '' && "
                "document.querySelector('#vocabulary-modal .vocab-form-mode')?.classList.contains('hidden')",
            )
            self._assert_no_horizontal_overflow(cdp, f"conflict saved copy {width}")

            server_items = cdp.eval("""(async () => {
                const res = await fetch('/api/vocabulary', {
                    headers: { 'X-EF-Profile': 'default' },
                });
                if (!res.ok) throw new Error('GET /api/vocabulary failed: ' + res.status);
                return (await res.json()).items || [];
            })()""")
            self.assertEqual(len(server_items), 2, server_items)

            by_id = {it["id"]: it for it in server_items}
            self.assertIn(seeded["id"], by_id, server_items)
            newer = by_id[seeded["id"]]
            self.assertEqual(newer["term"], remote_term)
            self.assertEqual(newer["meaning"], remote_meaning)
            self.assertEqual(newer["revision"], 2)

            copies = [it for it in server_items if it["id"] != seeded["id"]]
            self.assertEqual(len(copies), 1, server_items)
            self.assertEqual(copies[0]["term"], draft_term)
            self.assertEqual(copies[0]["meaning"], draft_meaning)
            self.assertEqual(copies[0]["revision"], 1)

            _press(cdp, "Escape")
            _wait_until(cdp, "document.getElementById('vocabulary-modal').classList.contains('hidden')")
            self._clear_vocabulary(cdp)
            print(f"  [Words Conflict] width={width} conflict kept draft and saved separate copy")

        cdp.drain(0.3)
        self.assertEqual(len(cdp.failed_reqs), 2, cdp.failed_reqs)
        for code, url, *_ in cdp.failed_reqs:
            self.assertEqual(code, 409)
            self.assertIn("/api/vocabulary/", url)
        self.assertFalse([e for e in cdp.js_errors if not (
            e.startswith("Failed to load resource:") and "409 (Conflict)" in e
        )], cdp.js_errors)

    def test_words_reopen_retains_unsaved_input(self):
        """Closing and reopening Words in the same tab retains unsaved input."""
        cdp = self._start_session()
        self._wait_ready(cdp)

        for width in (1280, 390):
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": width, "height": 720, "deviceScaleFactor": 1, "mobile": False,
            })
            _frame(cdp)
            self.assertEqual(cdp.eval("window.innerWidth"), width)

            if not cdp.eval("document.getElementById('vocabulary-modal').classList.contains('hidden')"):
                _press(cdp, "Escape")
                _wait_until(cdp, "document.getElementById('vocabulary-modal').classList.contains('hidden')")

            unsaved_term = f"unsaved term {width}"
            unsaved_meaning = f"unsaved meaning at {width}px"

            cdp.eval("document.getElementById('vocabulary-btn').click()")
            _wait_until(
                cdp,
                "!document.getElementById('vocabulary-modal').classList.contains('hidden') && "
                "!!document.querySelector('#vocabulary-modal .vocab-term')",
            )
            self._assert_no_horizontal_overflow(cdp, f"reopen initial {width}")

            cdp.eval("""(() => {
                const termEl = document.querySelector('#vocabulary-modal .vocab-term');
                const meaningEl = document.querySelector('#vocabulary-modal .vocab-meaning');
                termEl.value = '';
                meaningEl.value = '';
                termEl.dispatchEvent(new Event('input', { bubbles: true }));
                meaningEl.dispatchEvent(new Event('input', { bubbles: true }));
                return true;
            })()""")
            cdp.eval("document.querySelector('#vocabulary-modal .vocab-term').focus()")
            cdp.send("Input.insertText", {"text": unsaved_term})
            cdp.eval("document.querySelector('#vocabulary-modal .vocab-meaning').focus()")
            cdp.send("Input.insertText", {"text": unsaved_meaning})

            self.assertEqual(
                cdp.eval("document.querySelector('#vocabulary-modal .vocab-term').value"),
                unsaved_term,
            )
            self.assertEqual(
                cdp.eval("document.querySelector('#vocabulary-modal .vocab-meaning').value"),
                unsaved_meaning,
            )

            # Close via close button or Escape, then reopen in the same tab.
            if width == 1280:
                cdp.eval("document.querySelector('#vocabulary-modal .vocab-close').click()")
            else:
                _press(cdp, "Escape")
            _wait_until(cdp, "document.getElementById('vocabulary-modal').classList.contains('hidden')")

            cdp.eval("document.getElementById('vocabulary-btn').click()")
            _wait_until(
                cdp,
                "!document.getElementById('vocabulary-modal').classList.contains('hidden') && "
                "!!document.querySelector('#vocabulary-modal .vocab-term')",
            )
            self.assertEqual(
                cdp.eval("document.querySelector('#vocabulary-modal .vocab-term').value"),
                unsaved_term,
            )
            self.assertEqual(
                cdp.eval("document.querySelector('#vocabulary-modal .vocab-meaning').value"),
                unsaved_meaning,
            )
            self._assert_no_horizontal_overflow(cdp, f"reopen retained {width}")

            # Reset fields before next width iteration.
            cdp.eval("""(() => {
                const termEl = document.querySelector('#vocabulary-modal .vocab-term');
                const meaningEl = document.querySelector('#vocabulary-modal .vocab-meaning');
                termEl.value = '';
                meaningEl.value = '';
                termEl.dispatchEvent(new Event('input', { bubbles: true }));
                meaningEl.dispatchEvent(new Event('input', { bubbles: true }));
                return true;
            })()""")
            _press(cdp, "Escape")
            _wait_until(cdp, "document.getElementById('vocabulary-modal').classList.contains('hidden')")
            print(f"  [Words Reopen] width={width} retained unsaved input across close/reopen")

        cdp.drain(0.3)
        self.assertEqual(cdp.js_errors, [], f"JS errors: {cdp.js_errors}")


if __name__ == "__main__":
    unittest.main()
