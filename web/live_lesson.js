"use strict";

import { apiFetch } from "./api.js";

const LIVE_URL = "/api/live";
const HEARTBEAT_MS = 3000;
const POLL_MS = 1000;

function isValidPage(p) {
  return Boolean(p && p.level_id && p.book && String(p.book).toLowerCase() !== "tg" && Number(p.page) >= 1);
}

function pageKey(p) { return `${p.level_id}|${p.book}|${p.page}|${p.epoch ?? 0}`; }

function pageImageUrl(p) {
  return `/api/levels/${encodeURIComponent(p.level_id)}/books/${encodeURIComponent(p.book)}/page/${encodeURIComponent(p.page)}?scale=1.5&v=${encodeURIComponent(p.epoch ?? 0)}&r=2`;
}

function postControl(payload, keepalive = false) {
  return apiFetch(LIVE_URL, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-EF-Live": "control" },
    body: JSON.stringify(payload),
    keepalive,
  });
}

export function createLiveLesson(button, root, getPage, status) {
  const notify = typeof status === "function" ? status : () => {};
  const readPage = typeof getPage === "function" ? getPage : () => null;

  let lanMode = false;
  let isLocalClient = false;
  let isSharing = false;
  let hostToken = null;
  let hostSeq = 0;
  let heartbeatTimer = null;
  let hostChain = Promise.resolve();

  let isOpen = false;
  let pollSeq = 0;
  let imgSeq = 0;
  let pollTimer = null;
  let pollInFlight = false;
  let pollAbort = null;
  let shownKey = "";
  let loadingKey = "";
  let latestCurtains = [];

  root.innerHTML =
    '<div class="modal-box ll-box" role="dialog" aria-modal="true" aria-labelledby="ll-title">' +
      '<div class="modal-head ll-head">' +
        '<div class="ll-title-wrap"><span id="ll-title">Live Lesson</span><span class="ll-meta muted"></span></div>' +
        '<button type="button" class="ll-close" title="Close (Esc)" aria-label="Close">\u2715</button>' +
      '</div>' +
      '<div class="ll-error hidden" role="alert"></div>' +
      '<div class="ll-body">' +
        '<div class="ll-empty muted">Waiting for teacher to share a page\u2026</div>' +
        '<div class="ll-page-frame hidden"><img class="ll-page-img" alt="Shared lesson page" draggable="false"><div class="ll-curtains"></div></div>' +
      '</div>' +
    '</div>';

  const metaEl = root.querySelector(".ll-meta");
  const closeBtn = root.querySelector(".ll-close");
  const errorEl = root.querySelector(".ll-error");
  const emptyEl = root.querySelector(".ll-empty");
  const frameEl = root.querySelector(".ll-page-frame");
  const imgEl = root.querySelector(".ll-page-img");
  const curtainsEl = root.querySelector(".ll-curtains");

  function syncButton() {
    button.classList.toggle("hidden", !lanMode);
    if (!lanMode) {
      button.classList.remove("active");
      button.setAttribute("aria-pressed", "false");
      return;
    }
    const active = isLocalClient ? isSharing : isOpen;
    button.textContent = isLocalClient ? (isSharing ? "Stop sharing" : "Share page") : "Follow";
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", String(active));
  }

  function setStudentError(msg) {
    errorEl.textContent = msg || "";
    errorEl.classList.toggle("hidden", !msg);
  }

  function clearHeartbeat() {
    if (heartbeatTimer !== null) { clearInterval(heartbeatTimer); heartbeatTimer = null; }
  }

  function sendStopKeepalive(token) {
    if (token) postControl({ action: "stop", token }, true).catch(() => {});
  }

  function stopSharing(sendStop = true) {
    const token = hostToken;
    isSharing = false;
    hostToken = null;
    hostSeq++;
    clearHeartbeat();
    syncButton();
    if (sendStop && token) sendStopKeepalive(token);
  }

  const enqueueHost = (fn) => { hostChain = hostChain.then(fn, fn); return hostChain; };

  function startSharing() {
    const p = readPage();
    if (!isValidPage(p)) {
      notify(p && String(p.book).toLowerCase() === "tg"
        ? "Teacher's Guide cannot be shared."
        : "Open a page before sharing.");
      return;
    }
    isSharing = true;
    hostToken = null;
    const mySeq = ++hostSeq;
    clearHeartbeat();
    syncButton();

    enqueueHost(async () => {
      if (!isSharing || mySeq !== hostSeq) return;
      const cur = readPage();
      if (!isValidPage(cur)) { stopSharing(false); return; }
      try {
        const res = await postControl({ action: "start", ...cur });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        const tok = data && data.token;
        if (!tok) throw new Error("Missing live token");
        if (!isSharing || mySeq !== hostSeq) { sendStopKeepalive(tok); return; }
        hostToken = tok;
        heartbeatTimer = setInterval(() => sendUpdate(), HEARTBEAT_MS);
      } catch (err) {
        if (mySeq === hostSeq && isSharing) {
          stopSharing(false);
          notify(`Live share failed: ${err.message || err}`);
        }
      }
    });
  }

  function sendUpdate() {
    if (!isSharing) return;
    const mySeq = hostSeq;
    enqueueHost(async () => {
      if (!isSharing || mySeq !== hostSeq || !hostToken) return;
      const cur = readPage();
      if (!isValidPage(cur)) { stopSharing(true); return; }
      try {
        const res = await postControl({ action: "update", ...cur, token: hostToken });
        if (!res.ok) {
          if ([401, 403, 404, 409, 422].includes(res.status)) {
            if (mySeq === hostSeq && isSharing) { stopSharing(false); notify("Live session ended."); }
            return;
          }
          throw new Error(`HTTP ${res.status}`);
        }
      } catch (err) {
        if (mySeq === hostSeq && isSharing) notify(`Live update failed: ${err.message || err}`);
      }
    });
  }

  function renderCurtains(list) {
    curtainsEl.replaceChildren();
    if (!Array.isArray(list)) return;
    for (const c of list) {
      if (!c) continue;
      const x = Number(c.x), y = Number(c.y), w = Number(c.w), h = Number(c.h);
      if (![x, y, w, h].every(Number.isFinite) || w <= 0 || h <= 0) continue;
      const node = document.createElement("div");
      node.className = "ll-curtain";
      node.style.cssText = `left:${x * 100}%;top:${y * 100}%;width:${w * 100}%;height:${h * 100}%`;
      curtainsEl.append(node);
    }
  }

  function applyLiveState(data, myPollSeq) {
    if (!isOpen || myPollSeq !== pollSeq) return;
    if (!data || data.active !== true) {
      imgSeq++; shownKey = loadingKey = ""; metaEl.textContent = "";
      imgEl.removeAttribute("src");
      frameEl.classList.add("hidden"); emptyEl.classList.remove("hidden"); curtainsEl.replaceChildren();
      return;
    }
    const key = pageKey(data);
    const label = `${String(data.book || "").toUpperCase()} · PDF ${data.page}`;
    latestCurtains = data.curtains;
    if (key === loadingKey) return;
    if (key === shownKey) {
      imgSeq++;
      loadingKey = "";
      renderCurtains(latestCurtains);
      return;
    }
    loadingKey = key;
    const myImgSeq = ++imgSeq;
    const url = pageImageUrl(data);
    const loader = new Image();
    loader.onload = () => {
      if (!isOpen || myPollSeq !== pollSeq || myImgSeq !== imgSeq) return;
      loadingKey = "";
      shownKey = key; imgEl.src = url; metaEl.textContent = label;
      renderCurtains(latestCurtains);
      emptyEl.classList.add("hidden"); frameEl.classList.remove("hidden"); setStudentError("");
    };
    loader.onerror = () => {
      if (isOpen && myPollSeq === pollSeq && myImgSeq === imgSeq) {
        loadingKey = "";
        setStudentError("Failed to load shared page image.");
      }
    };
    loader.src = url;
  }

  async function pollOnce(myPollSeq) {
    if (!isOpen || myPollSeq !== pollSeq || pollInFlight) return;
    pollInFlight = true;
    pollAbort = new AbortController();
    try {
      const res = await apiFetch(LIVE_URL, { signal: pollAbort.signal });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (!isOpen || myPollSeq !== pollSeq) return;
      setStudentError("");
      applyLiveState(data, myPollSeq);
    } catch (err) {
      if (err && err.name === "AbortError") return;
      if (isOpen && myPollSeq === pollSeq) {
        applyLiveState(null, myPollSeq);
        setStudentError(`Connection error: ${err.message || err}`);
      }
    } finally {
      if (myPollSeq === pollSeq) { pollInFlight = false; pollAbort = null; }
    }
  }

  function openModal() {
    if (isOpen) return;
    isOpen = true;
    const myPollSeq = ++pollSeq;
    setStudentError("");
    root.classList.remove("hidden");
    syncButton();
    pollOnce(myPollSeq);
    pollTimer = setInterval(() => pollOnce(myPollSeq), POLL_MS);
  }

  function closeModal() {
    if (!isOpen && root.classList.contains("hidden")) return;
    applyLiveState(null, pollSeq);
    pollInFlight = false;
    isOpen = false;
    pollSeq++;
    imgSeq++;
    if (pollTimer !== null) { clearInterval(pollTimer); pollTimer = null; }
    if (pollAbort) { pollAbort.abort(); pollAbort = null; }
    root.classList.add("hidden");
    syncButton();
  }

  button.addEventListener("click", () => {
    if (!lanMode) return;
    if (isLocalClient) { if (isSharing) stopSharing(true); else startSharing(); }
    else if (isOpen) closeModal();
    else openModal();
  });
  closeBtn.addEventListener("click", () => closeModal());
  root.addEventListener("click", (e) => { if (e.target === root) closeModal(); });
  window.addEventListener("pagehide", () => { if (isSharing) stopSharing(true); });

  return {
    configure(setup) {
      const nextLan = Boolean(setup && setup.lan_mode === true);
      const nextLocal = Boolean(setup && setup.is_local_client === true);
      if (!nextLan || nextLocal !== isLocalClient) {
        if (isSharing) stopSharing(true);
        if (isOpen) closeModal();
      }
      lanMode = nextLan; isLocalClient = nextLocal; syncButton();
    },
    pageChanged() { if (lanMode && isLocalClient && isSharing) sendUpdate(); },
    close() { if (isSharing) stopSharing(true); if (isOpen) closeModal(); },
  };
}
