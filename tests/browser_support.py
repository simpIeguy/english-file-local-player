"""Chromium and loopback helpers shared by browser regression tests."""
import json
import inspect
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

_LOOPBACK = urllib.request.build_opener(urllib.request.ProxyHandler({}))

CHROME_CANDIDATES = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)


def _find_browser() -> str | None:
    if sys.platform == "win32":
        paths = CHROME_CANDIDATES
    elif sys.platform == "darwin":
        paths = (
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        )
    else:
        paths = ()
    installed = next((path for path in paths if os.access(path, os.X_OK)), None)
    if installed:
        return installed
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
                 "microsoft-edge", "microsoft-edge-stable", "chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _free_port(start: int = 18910) -> int:
    for port in range(start, start + 150):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("No free localhost port")


def _http_get_json(url: str) -> tuple[int, dict | list]:
    with _LOOPBACK.open(url, timeout=5) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


class _CDP:
    def __init__(self, ws_url: str):
        from websockets.sync.client import connect
        kw = {"max_size": None}
        parameters = inspect.signature(connect).parameters
        if "legacy" in parameters:
            kw["legacy"] = True
        if "proxy" in parameters:
            kw["proxy"] = None
        self.ws = connect(ws_url, **kw)
        self.seq = 0
        self.js_errors: list[str] = []
        self.failed_reqs: list[tuple] = []

    def _record(self, msg: dict) -> None:
        m = msg.get("method")
        p = msg.get("params", {})
        if m == "Runtime.exceptionThrown":
            self.js_errors.append(str(p.get("exceptionDetails", p)))
        elif m == "Log.entryAdded":
            ent = p.get("entry", {})
            if ent.get("level") == "error":
                self.js_errors.append(str(ent.get("text", "")))
        elif m == "Network.responseReceived":
            resp = p.get("response", {})
            if resp.get("status", 200) >= 400:
                self.failed_reqs.append((resp.get("status"), resp.get("url")))
        elif m == "Network.loadingFailed" and not p.get("canceled"):
            self.failed_reqs.append(("FAILED", p.get("errorText")))

    def send(self, method: str, params: dict | None = None) -> dict:
        self.seq += 1
        mid = self.seq
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv(timeout=20))
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(f"CDP error on {method}: {msg['error']}")
                return msg.get("result", {})
            self._record(msg)

    def drain(self, seconds: float = 0.25) -> None:
        end = time.time() + seconds
        while time.time() < end:
            try:
                msg = json.loads(self.ws.recv(timeout=0.05))
                self._record(msg)
            except Exception:
                break

    def eval(self, expr: str):
        res = self.send(
            "Runtime.evaluate",
            {"expression": expr, "returnByValue": True, "awaitPromise": True},
        )
        if "exceptionDetails" in res:
            raise RuntimeError(f"Eval exception: {res['exceptionDetails']}")
        return res.get("result", {}).get("value")

    def close(self) -> None:
        try:
            self.send("Browser.close")
        except Exception:
            pass
        try:
            self.ws.close()
        except Exception:
            pass


def _launch_cdp_browser(chrome_exe: str, url: str, prof_dir: Path):
    prof_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [
            chrome_exe,
            "--headless=new",
            "--disable-gpu",
            "--enable-precise-memory-info",
            f"--user-data-dir={prof_dir}",
            "--remote-debugging-port=0",
            "--no-first-run",
            "--no-default-browser-check",
            "--window-size=1280,720",
            url,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    dp_file = prof_dir / "DevToolsActivePort"
    dp = None
    for _ in range(120):
        try:
            lines = dp_file.read_text(encoding="utf-8", errors="ignore").splitlines()
        except (FileNotFoundError, PermissionError):
            # Chrome can create the file before releasing its write handle.
            lines = []
        if lines and lines[0].isdigit():
            dp = int(lines[0])
            break
        time.sleep(0.05)
    if not dp:
        proc.kill()
        raise RuntimeError("DevToolsActivePort missing")
    ws_url = None
    for _ in range(80):
        try:
            with _LOOPBACK.open(f"http://127.0.0.1:{dp}/json/list", timeout=2) as r:
                for tgt in json.load(r):
                    if tgt.get("type") == "page":
                        ws_url = tgt["webSocketDebuggerUrl"]
                        break
            if ws_url:
                break
        except Exception:
            pass
        time.sleep(0.05)
    if not ws_url:
        proc.kill()
        raise RuntimeError("No page CDP target")
    cdp = _CDP(ws_url)
    cdp.send("Runtime.enable")
    cdp.send("Log.enable")
    cdp.send("Network.enable")
    return proc, cdp


def _wait_until(cdp: _CDP, expr: str, timeout: float = 15.0):
    end = time.perf_counter() + timeout
    last = None
    while time.perf_counter() < end:
        try:
            last = cdp.eval(expr)
            if last:
                return last
        except Exception:
            pass
        time.sleep(0.05)
    raise AssertionError(f"Timeout waiting for {expr}; last={last!r}")
