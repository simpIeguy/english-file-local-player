"""Synthetic CDP regression test for curtain 409 conflict handling across two sessions."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import test_split_relayout as split  # noqa: E402
from browser_support import _http_get_json, _wait_until  # noqa: E402


def _click_at(cdp, x: float, y: float) -> None:
    """Dispatch a real left mouse click at viewport coordinates."""
    cdp.send("Input.dispatchMouseEvent", {
        "type": "mouseMoved", "x": x, "y": y,
    })
    for event_type, buttons in (("mousePressed", 1), ("mouseReleased", 0)):
        cdp.send("Input.dispatchMouseEvent", {
            "type": event_type,
            "button": "left",
            "buttons": buttons,
            "x": x,
            "y": y,
            "clickCount": 1,
        })


def _enter_curtains_edit_mode(cdp) -> None:
    """Open the drawing toolbar if needed and activate curtain editing."""
    if not cdp.eval("document.getElementById('draw-toolbar').offsetWidth > 0"):
        cdp.eval("document.getElementById('draw-toggle').click(); true")
    _wait_until(cdp, "document.getElementById('draw-toolbar').offsetWidth > 0")
    if not cdp.eval("!!document.querySelector('#pages .curtains-layer.is-editing')"):
        cdp.eval("document.getElementById('lesson-curtains').click(); true")
    _wait_until(cdp, "!!document.querySelector('#pages .curtains-layer.is-editing')")


def _read_dom_curtains(cdp) -> list[dict]:
    """Read rendered curtain percentages and open/closed state from the DOM."""
    return cdp.eval("""[...document.querySelectorAll('#pages .curtain-item')].map((el) => ({
        x: parseFloat(el.style.left) / 100,
        y: parseFloat(el.style.top) / 100,
        w: parseFloat(el.style.width) / 100,
        h: parseFloat(el.style.height) / 100,
        open: el.classList.contains('is-open'),
    }))""")


class CurtainConflictTests(unittest.TestCase):
    setUp = split.SplitRelayoutTests.setUp
    _start_session = split.SplitRelayoutTests._start_session

    def _wait_page_ready(self, cdp) -> None:
        _wait_until(cdp, "document.querySelector('#pages img')?.naturalWidth > 0")
        if cdp.eval("!!document.querySelector('#profiles-modal:not(.hidden) #profiles-close')"):
            cdp.eval("document.querySelector('#profiles-close').click()")
            _wait_until(cdp, "document.getElementById('profiles-modal').classList.contains('hidden')")
        _wait_until(
            cdp,
            "(() => { const l = document.querySelector('#pages .curtains-layer'); "
            "return !!l && !l.classList.contains('is-pending'); })()",
        )

    def test_stale_delete_gets_409_reloads_winner_and_shows_conflict(self):
        """Two sessions load the same closed curtain; session 1 opens it, then
        stale session 2 clicks .curtain-del, receives 409, reloads the winner's
        open curtain, and displays a user-visible conflict message.
        """
        cdp1 = self._start_session()
        self._wait_page_ready(cdp1)

        # Session 1 draws a closed curtain on SB page 1.
        _enter_curtains_edit_mode(cdp1)
        layer_rect = cdp1.eval(
            "document.querySelector('#pages .curtains-layer').getBoundingClientRect().toJSON()"
        )
        start_x = layer_rect["left"] + layer_rect["width"] * 0.25
        start_y = layer_rect["top"] + layer_rect["height"] * 0.25
        for event_type, dx, dy in (
            ("mousePressed", 0, 0),
            ("mouseMoved", 120, 80),
            ("mouseReleased", 120, 80),
        ):
            cdp1.send("Input.dispatchMouseEvent", {
                "type": event_type,
                "button": "left",
                "buttons": int(event_type != "mouseReleased"),
                "x": start_x + dx,
                "y": start_y + dy,
                "clickCount": 1,
            })
        _wait_until(cdp1, "document.querySelectorAll('#pages .curtain-item.is-closed').length === 1")
        _wait_until(cdp1, "!document.querySelector('#pages .curtains-layer').classList.contains('is-pending')")

        # Launch a second Chrome session at the same URL and profile.
        page_url = cdp1.eval("location.href")
        proc2, cdp2 = split._launch_cdp_browser(self.chrome_exe, page_url, self.tmp / "chrome2")
        self.addCleanup(proc2.wait, timeout=8)
        self.addCleanup(cdp2.close)

        self._wait_page_ready(cdp2)
        _wait_until(cdp2, "document.querySelectorAll('#pages .curtain-item.is-closed').length === 1")
        _enter_curtains_edit_mode(cdp2)
        _wait_until(cdp2, "document.querySelector('#pages .curtain-del')?.offsetWidth > 0")

        # Session 1 changes the shared curtain (toggles it open -> revision 2).
        item_rect = cdp1.eval(
            "document.querySelector('#pages .curtain-item').getBoundingClientRect().toJSON()"
        )
        _click_at(
            cdp1,
            item_rect["left"] + item_rect["width"] * 0.5,
            item_rect["top"] + item_rect["height"] * 0.5,
        )
        _wait_until(cdp1, "document.querySelectorAll('#pages .curtain-item.is-open').length === 1")
        _wait_until(cdp1, "!document.querySelector('#pages .curtains-layer').classList.contains('is-pending')")

        # Stale session 2 still has revision 1 and clicks .curtain-del.
        self.assertEqual(
            cdp2.eval("document.querySelectorAll('#pages .curtain-item.is-closed').length"), 1
        )
        del_rect = cdp2.eval(
            "document.querySelector('#pages .curtain-del').getBoundingClientRect().toJSON()"
        )
        self.assertGreater(del_rect["width"], 0)
        self.assertGreater(del_rect["height"], 0)
        _click_at(
            cdp2,
            del_rect["left"] + del_rect["width"] * 0.5,
            del_rect["top"] + del_rect["height"] * 0.5,
        )

        # Verify 409 reload preserves the winner and shows user-visible conflict status.
        _wait_until(
            cdp2,
            "document.querySelector('#viewer-status:not(.hidden)')?.textContent"
            ".includes('Curtains changed elsewhere')",
        )
        _wait_until(cdp2, "!document.querySelector('#pages .curtains-layer').classList.contains('is-pending')")
        _wait_until(cdp2, "document.querySelectorAll('#pages .curtain-item.is-open').length === 1")
        self.assertEqual(
            cdp2.eval("document.querySelectorAll('#pages .curtain-item.is-closed').length"), 0
        )
        status_rect = cdp2.eval(
            "document.getElementById('viewer-status').getBoundingClientRect().toJSON()"
        )
        self.assertGreater(status_rect["width"], 0)
        self.assertGreater(status_rect["height"], 0)

        cdp1.drain(0.3)
        cdp2.drain(0.3)
        self.assertEqual(cdp1.js_errors, [], f"Session 1 JS errors: {cdp1.js_errors}")
        # Chrome also logs the expected HTTP conflict in the console.
        self.assertEqual([msg for msg in cdp2.js_errors if not (
            msg.startswith("Failed to load resource:") and "409 (Conflict)" in msg
        )], [])
        self.assertEqual(cdp1.failed_reqs, [], f"Session 1 failed reqs: {cdp1.failed_reqs}")

        curtain_409s = [
            req for req in cdp2.failed_reqs
            if req[0] == 409 and "/api/curtains/" in str(req[1])
        ]
        self.assertEqual(
            len(curtain_409s), 1,
            f"Expected one 409 on /api/curtains/, got failed_reqs={cdp2.failed_reqs}",
        )
        self.assertEqual(
            len(cdp2.failed_reqs), 1,
            f"Unexpected failed reqs on session 2: {cdp2.failed_reqs}",
        )

        # Compare server state against both browsers.
        base_url = page_url.rstrip("/")
        http_status, server_state = _http_get_json(f"{base_url}/api/curtains/05_intermediate_plus/sb/1")
        self.assertEqual(http_status, 200)
        self.assertEqual(server_state["revision"], 2)
        self.assertEqual(len(server_state["items"]), 1)
        winner_item = server_state["items"][0]
        self.assertTrue(winner_item["open"])

        for label, cdp in (("session 1", cdp1), ("session 2", cdp2)):
            dom_items = _read_dom_curtains(cdp)
            self.assertEqual(len(dom_items), 1, f"{label}: {dom_items}")
            self.assertIs(dom_items[0]["open"], True, f"{label}: {dom_items}")
            for key in ("x", "y", "w", "h"):
                self.assertAlmostEqual(
                    dom_items[0][key], winner_item[key], places=3,
                    msg=f"{label} mismatch on {key}: dom={dom_items[0]} server={winner_item}",
                )


if __name__ == "__main__":
    unittest.main()
