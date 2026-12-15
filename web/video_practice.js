"use strict";

/* Video practice bar — A/B loop for any video, plus WebVTT-backed timed cues,
 * Repeat Cue, Shadowing (pause for cue duration then advance), and Listening
 * (hide words / reveal) modes.
 *
 * Usage (parent mounts host in #video-modal after .modal-controls):
 *     import { createVideoPractice } from "./video_practice.js";
 *     const practice = createVideoPractice(host, video, track, status);
 *     ...
 *     practice.destroy();
 *
 * Reads cues from `track` without modifying `track.track.mode`, `#vm-transcript`,
 * or native CC controls. Nothing is persisted.
 */

const MIN_AB_SPAN_SEC = 0.1;
const MIN_SHADOW_PAUSE_MS = 400;
const MAX_SHADOW_PAUSE_MS = 15000;
const LOOP_TICK_MS = 100;

function formatTime(sec) {
  if (!Number.isFinite(sec) || sec < 0) return "--:--";
  const total = Math.floor(sec);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const pad = (n) => String(n).padStart(2, "0");
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`;
}

function cleanCueText(raw) {
  if (!raw) return "";
  return String(raw)
    .replace(/<[^>]+>/g, "")
    .replace(/\r?\n+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function maskWords(text) {
  if (!text) return "";
  return text.replace(/[\p{L}\p{N}]+(?:['’-][\p{L}\p{N}]+)*/gu, (word) => {
    const len = Math.max(2, Math.min(word.length, 8));
    return "•".repeat(len);
  });
}

function extractCues(trackEl) {
  const list = trackEl?.track?.cues;
  if (!list || list.length === 0) return [];
  const out = [];
  for (let i = 0; i < list.length; i += 1) {
    const c = list[i];
    const start = Number(c.startTime);
    const end = Number(c.endTime);
    const text = cleanCueText(c.text);
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start || !text) continue;
    out.push({ index: out.length, startTime: start, endTime: end, text });
  }
  out.sort((a, b) => a.startTime - b.startTime);
  for (let i = 0; i < out.length; i += 1) {
    out[i].index = i;
  }
  return out;
}

export function createVideoPractice(host, video, track = null, status = null) {
  if (!host || !video) {
    return { destroy() {} };
  }

  const ac = new AbortController();
  const { signal } = ac;

  let destroyed = false;
  let cues = [];
  let trackErrored = false;
  let cuesExpanded = false;

  // Mutually exclusive modes: "none" | "ab" | "repeat" | "shadowing" | "listening"
  let mode = "none";

  // A/B loop state
  let loopA = null;
  let loopB = null;

  // Cue-based mode state
  let activeCueIndex = -1;
  let repeatCueIndex = -1;
  let shadowCueIndex = -1;
  let shadowState = "idle"; // "idle" | "playing" | "pausing"
  let shadowTimer = null;
  let loopInterval = null;
  let isProgrammaticSeek = false;
  let programmaticSeekTimer = null;

  // Listening state
  const revealedCues = new Set();
  let revealAll = false;

  // External status tracking so destroy() only clears its own message
  let lastExternalStatus = null;

  // ------------------------------------------------------------------- DOM
  host.replaceChildren();

  const root = document.createElement("div");
  root.className = "vp-root";

  const bar = document.createElement("div");
  bar.className = "vp-bar";

  // A/B Loop group
  const abGroup = document.createElement("div");
  abGroup.className = "vp-group vp-ab-group";

  const btnSetA = document.createElement("button");
  btnSetA.type = "button";
  btnSetA.className = "vp-btn";
  btnSetA.textContent = "Set A";
  btnSetA.title = "Mark loop start (A) at current time";

  const btnSetB = document.createElement("button");
  btnSetB.type = "button";
  btnSetB.className = "vp-btn";
  btnSetB.textContent = "Set B";
  btnSetB.title = "Mark loop end (B) at current time";

  const btnLoopAB = document.createElement("button");
  btnLoopAB.type = "button";
  btnLoopAB.className = "vp-btn";
  btnLoopAB.textContent = "A–B Loop";
  btnLoopAB.disabled = true;
  btnLoopAB.setAttribute("aria-pressed", "false");

  const btnClearAB = document.createElement("button");
  btnClearAB.type = "button";
  btnClearAB.className = "vp-btn vp-btn-icon";
  btnClearAB.textContent = "×";
  btnClearAB.title = "Clear A/B markers";
  btnClearAB.disabled = true;

  const abReadout = document.createElement("span");
  abReadout.className = "vp-readout";
  abReadout.textContent = "A --:-- · B --:--";

  abGroup.append(btnSetA, btnSetB, btnLoopAB, btnClearAB, abReadout);

  // Cue-based modes group (shown when WebVTT cues are loaded)
  const cueGroup = document.createElement("div");
  cueGroup.className = "vp-group vp-cue-group hidden";

  const btnRepeat = document.createElement("button");
  btnRepeat.type = "button";
  btnRepeat.className = "vp-btn";
  btnRepeat.textContent = "Repeat Cue";
  btnRepeat.setAttribute("aria-pressed", "false");

  const btnShadow = document.createElement("button");
  btnShadow.type = "button";
  btnShadow.className = "vp-btn";
  btnShadow.textContent = "Shadowing";
  btnShadow.setAttribute("aria-pressed", "false");

  const btnListening = document.createElement("button");
  btnListening.type = "button";
  btnListening.className = "vp-btn";
  btnListening.textContent = "Listening";
  btnListening.setAttribute("aria-pressed", "false");

  const btnToggleCues = document.createElement("button");
  btnToggleCues.type = "button";
  btnToggleCues.className = "vp-btn vp-btn-cues";
  btnToggleCues.textContent = "Cues (0)";
  btnToggleCues.setAttribute("aria-expanded", "false");

  cueGroup.append(btnRepeat, btnShadow, btnListening, btnToggleCues);

  const statusBadge = document.createElement("span");
  statusBadge.className = "vp-status";
  statusBadge.setAttribute("role", "status");

  bar.append(abGroup, cueGroup, statusBadge);

  // Active cue card (for Listening / Shadowing / Repeat feedback)
  const cueCard = document.createElement("div");
  cueCard.className = "vp-cue-card hidden";

  const cueCardText = document.createElement("div");
  cueCardText.className = "vp-cue-card-text";

  const cueCardActions = document.createElement("div");
  cueCardActions.className = "vp-cue-card-actions";

  const btnReveal = document.createElement("button");
  btnReveal.type = "button";
  btnReveal.className = "vp-btn hidden";
  btnReveal.textContent = "Reveal";

  const btnRevealAll = document.createElement("button");
  btnRevealAll.type = "button";
  btnRevealAll.className = "vp-btn hidden";
  btnRevealAll.textContent = "Reveal All";

  cueCardActions.append(btnReveal, btnRevealAll);
  cueCard.append(cueCardText, cueCardActions);

  // Collapsible timed cues list
  const cueList = document.createElement("div");
  cueList.className = "vp-cues hidden";
  cueList.setAttribute("role", "list");
  cueList.setAttribute("aria-label", "Timed cues");

  root.append(bar, cueCard, cueList);
  host.appendChild(root);

  const cueRowEls = [];

  // ---------------------------------------------------------------- helpers
  function setStatus(msg, mirrorExternal = false) {
    statusBadge.textContent = msg || "";
    if (mirrorExternal && status && typeof status.textContent === "string") {
      lastExternalStatus = msg || "";
      status.textContent = lastExternalStatus;
    }
  }

  function clearShadowTimer() {
    if (shadowTimer !== null) {
      clearTimeout(shadowTimer);
      shadowTimer = null;
    }
  }

  function stopLoopMonitor() {
    if (loopInterval !== null) {
      clearInterval(loopInterval);
      loopInterval = null;
    }
  }

  function startLoopMonitor() {
    stopLoopMonitor();
    if (destroyed || video.paused) return;
    if (mode === "ab" || mode === "repeat" || mode === "shadowing") {
      loopInterval = setInterval(checkPlaybackBounds, LOOP_TICK_MS);
    }
  }

  function safeSeek(sec) {
    if (destroyed || !Number.isFinite(sec)) return;
    const dur = Number.isFinite(video.duration) ? video.duration : Infinity;
    const target = Math.max(0, Math.min(sec, dur));
    isProgrammaticSeek = true;
    if (programmaticSeekTimer !== null) clearTimeout(programmaticSeekTimer);
    try {
      video.currentTime = target;
    } catch {
      /* ignore */
    }
    programmaticSeekTimer = setTimeout(() => {
      isProgrammaticSeek = false;
      programmaticSeekTimer = null;
    }, 80);
  }

  function safePlay() {
    if (destroyed) return;
    try {
      const p = video.play();
      if (p && typeof p.catch === "function") p.catch(() => {});
    } catch {
      /* ignore */
    }
  }

  function findCueIndexAt(timeSec) {
    if (!cues.length || !Number.isFinite(timeSec)) return -1;
    for (let i = 0; i < cues.length; i += 1) {
      if (timeSec >= cues[i].startTime && timeSec < cues[i].endTime) {
        return i;
      }
    }
    return -1;
  }

  function findNearestCueIndex(timeSec) {
    if (!cues.length) return 0;
    const exact = findCueIndexAt(timeSec);
    if (exact !== -1) return exact;
    for (let i = 0; i < cues.length; i += 1) {
      if (cues[i].startTime >= timeSec) return i;
    }
    return cues.length - 1;
  }

  function hasValidAB() {
    return loopA !== null && loopB !== null && loopB > loopA + MIN_AB_SPAN_SEC;
  }

  function isCueRevealed(idx) {
    return revealAll || revealedCues.has(idx);
  }

  function setMode(nextMode, toggle = true) {
    if (toggle && mode === nextMode) nextMode = "none";

    // Cleanup previous mode
    clearShadowTimer();
    shadowState = "idle";
    stopLoopMonitor();

    if (nextMode !== "listening") {
      revealedCues.clear();
      revealAll = false;
    }

    mode = nextMode;

    if (mode === "repeat") {
      repeatCueIndex = findNearestCueIndex(video.currentTime || 0);
      const cue = cues[repeatCueIndex];
      if (cue && (video.currentTime < cue.startTime || video.currentTime >= cue.endTime)) {
        safeSeek(cue.startTime);
      }
      setStatus(cue ? `Repeating cue ${repeatCueIndex + 1}/${cues.length}` : "");
      startLoopMonitor();
    } else if (mode === "shadowing") {
      shadowCueIndex = findNearestCueIndex(video.currentTime || 0);
      const cue = cues[shadowCueIndex];
      if (cue && (video.currentTime < cue.startTime || video.currentTime >= cue.endTime)) {
        safeSeek(cue.startTime);
      }
      shadowState = video.paused ? "idle" : "playing";
      setStatus(cue ? `Shadowing cue ${shadowCueIndex + 1}/${cues.length}` : "");
      if (video.paused && cue) {
        safePlay();
        shadowState = "playing";
      }
      startLoopMonitor();
    } else if (mode === "listening") {
      setStatus("Listening: words hidden");
    } else if (mode === "ab") {
      if (!hasValidAB()) {
        mode = "none";
      } else {
        if (video.currentTime < loopA || video.currentTime >= loopB) {
          safeSeek(loopA);
        }
        setStatus(`Looping ${formatTime(loopA)} – ${formatTime(loopB)}`);
        startLoopMonitor();
      }
    } else {
      setStatus("");
    }

    renderUI();
  }

  // ----------------------------------------------------------------- render
  function renderABControls() {
    const aText = loopA !== null ? formatTime(loopA) : "--:--";
    const bText = loopB !== null ? formatTime(loopB) : "--:--";
    abReadout.textContent = `A ${aText} · B ${bText}`;

    const valid = hasValidAB();
    btnLoopAB.disabled = !valid;
    btnLoopAB.classList.toggle("active", mode === "ab");
    btnLoopAB.setAttribute("aria-pressed", mode === "ab" ? "true" : "false");
    btnClearAB.disabled = loopA === null && loopB === null;
  }

  function renderModeButtons() {
    const hasCues = cues.length > 0 && !trackErrored;
    cueGroup.classList.toggle("hidden", !hasCues);

    btnRepeat.classList.toggle("active", mode === "repeat");
    btnRepeat.setAttribute("aria-pressed", mode === "repeat" ? "true" : "false");

    btnShadow.classList.toggle("active", mode === "shadowing");
    btnShadow.setAttribute("aria-pressed", mode === "shadowing" ? "true" : "false");

    btnListening.classList.toggle("active", mode === "listening");
    btnListening.setAttribute("aria-pressed", mode === "listening" ? "true" : "false");

    btnToggleCues.textContent = `Cues (${cues.length})`;
    btnToggleCues.classList.toggle("active", cuesExpanded);
    btnToggleCues.setAttribute("aria-expanded", cuesExpanded ? "true" : "false");
  }

  function renderCueCard() {
    const hasCues = cues.length > 0 && !trackErrored;
    if (!hasCues || mode !== "listening") {
      cueCard.classList.add("hidden");
      return;
    }

    cueCard.classList.remove("hidden");
    const idx = activeCueIndex !== -1 ? activeCueIndex : findNearestCueIndex(video.currentTime || 0);
    const cue = cues[idx];
    if (!cue) {
      cueCardText.textContent = "Play video to practice cues.";
      btnReveal.classList.add("hidden");
      btnRevealAll.classList.add("hidden");
      return;
    }

    const revealed = isCueRevealed(idx);
    cueCardText.textContent = revealed ? cue.text : maskWords(cue.text);

    btnReveal.classList.remove("hidden");
    btnReveal.textContent = revealed ? "Hide" : "Reveal";
    btnRevealAll.classList.remove("hidden");
    btnRevealAll.textContent = revealAll ? "Hide All" : "Reveal All";
  }

  function renderCueRows() {
    const showList = cues.length > 0 && !trackErrored && cuesExpanded;
    cueList.classList.toggle("hidden", !showList);
    if (!showList) return;

    for (let i = 0; i < cueRowEls.length; i += 1) {
      const row = cueRowEls[i];
      const cue = cues[i];
      const isActive = i === activeCueIndex;
      row.classList.toggle("is-active", isActive);
      if (isActive) {
        row.setAttribute("aria-current", "true");
      } else {
        row.removeAttribute("aria-current");
      }
      const textSpan = row.lastElementChild;
      if (textSpan) {
        const displayText =
          mode === "listening" && !isCueRevealed(i) ? maskWords(cue.text) : cue.text;
        if (textSpan.textContent !== displayText) {
          textSpan.textContent = displayText;
        }
      }
    }
  }

  function buildCueListDOM() {
    cueList.replaceChildren();
    cueRowEls.length = 0;
    for (let i = 0; i < cues.length; i += 1) {
      const cue = cues[i];
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "vp-cue";
      btn.setAttribute("role", "listitem");
      btn.dataset.cueIndex = String(i);

      const timeEl = document.createElement("span");
      timeEl.className = "vp-cue-time";
      timeEl.textContent = formatTime(cue.startTime);

      const textEl = document.createElement("span");
      textEl.className = "vp-cue-text";
      textEl.textContent = cue.text;

      btn.append(timeEl, textEl);
      cueList.appendChild(btn);
      cueRowEls.push(btn);
    }
  }

  function scrollActiveCueIntoView() {
    if (!cuesExpanded || activeCueIndex < 0 || activeCueIndex >= cueRowEls.length) return;
    const row = cueRowEls[activeCueIndex];
    const top = row.offsetTop;
    const bottom = top + row.offsetHeight;
    const viewTop = cueList.scrollTop;
    const viewBottom = viewTop + cueList.clientHeight;
    if (top < viewTop) {
      cueList.scrollTop = top;
    } else if (bottom > viewBottom) {
      cueList.scrollTop = bottom - cueList.clientHeight;
    }
  }

  function renderUI() {
    if (destroyed) return;
    renderABControls();
    renderModeButtons();
    renderCueCard();
    renderCueRows();
  }

  // ------------------------------------------------------- playback checks
  function updateActiveCue() {
    const nextIdx = findCueIndexAt(video.currentTime || 0);
    if (nextIdx !== activeCueIndex) {
      activeCueIndex = nextIdx;
      renderCueRows();
      renderCueCard();
      scrollActiveCueIntoView();
    } else if (mode === "listening") {
      renderCueCard();
    }
  }

  function triggerShadowPause(cue) {
    clearShadowTimer();
    shadowState = "pausing";
    try {
      video.pause();
    } catch {
      /* ignore */
    }
    const rawMs = Math.round((cue.endTime - cue.startTime) * 1000);
    const pauseMs = Math.max(MIN_SHADOW_PAUSE_MS, Math.min(rawMs, MAX_SHADOW_PAUSE_MS));
    setStatus(`Shadowing: repeat (${(pauseMs / 1000).toFixed(1)}s)…`);

    shadowTimer = setTimeout(() => {
      shadowTimer = null;
      if (destroyed || mode !== "shadowing" || shadowState !== "pausing") return;
      const nextIdx = shadowCueIndex + 1;
      if (nextIdx < cues.length) {
        shadowCueIndex = nextIdx;
        shadowState = "playing";
        safeSeek(cues[nextIdx].startTime);
        safePlay();
        setStatus(`Shadowing cue ${nextIdx + 1}/${cues.length}`);
      } else {
        setMode("none");
        setStatus("Shadowing complete");
      }
    }, pauseMs);
  }

  function checkPlaybackBounds() {
    if (destroyed) return;
    const t = video.currentTime || 0;

    if (mode === "ab" && hasValidAB()) {
      if (t >= loopB) {
        safeSeek(loopA);
        if (video.paused && !video.ended) return;
        if (video.ended) safePlay();
      }
      return;
    }

    if (mode === "repeat") {
      const cue = cues[repeatCueIndex];
      if (!cue) return;
      if (t >= cue.endTime) {
        safeSeek(cue.startTime);
        if (video.ended) safePlay();
      }
      return;
    }

    if (mode === "shadowing" && shadowState === "playing") {
      const cue = cues[shadowCueIndex];
      if (!cue) return;
      if (t >= cue.endTime) {
        triggerShadowPause(cue);
      }
    }
  }

  // -------------------------------------------------------- track loading
  function syncCuesFromTrack() {
    if (destroyed || !track || trackErrored) return;
    if (track.readyState === HTMLTrackElement.ERROR) {
      handleTrackError();
      return;
    }
    const loaded = extractCues(track);
    if (loaded.length === cues.length && loaded.length > 0) {
      // Avoid rebuilding DOM if already populated with same count
      return;
    }
    cues = loaded;
    buildCueListDOM();
    updateActiveCue();
    renderUI();
  }

  function handleTrackError() {
    if (destroyed) return;
    trackErrored = true;
    cues = [];
    cueList.replaceChildren();
    cueRowEls.length = 0;
    if (mode === "repeat" || mode === "shadowing" || mode === "listening") {
      setMode("none");
    }
    setStatus("Subtitles unavailable for practice.");
    renderUI();
  }

  // ------------------------------------------------------- event handlers
  btnSetA.addEventListener("click", () => {
    const t = Number.isFinite(video.currentTime) ? video.currentTime : 0;
    loopA = t;
    if (loopB !== null && loopB <= loopA + MIN_AB_SPAN_SEC) {
      loopB = null;
      if (mode === "ab") setMode("none");
    } else if (hasValidAB()) {
      setMode("ab", false);
    }
    renderUI();
  }, { signal });

  btnSetB.addEventListener("click", () => {
    const t = Number.isFinite(video.currentTime) ? video.currentTime : 0;
    if (loopA !== null && t <= loopA + MIN_AB_SPAN_SEC) {
      setStatus("Set B after A");
      return;
    }
    loopB = t;
    if (hasValidAB()) {
      setMode("ab", false);
    }
    renderUI();
  }, { signal });

  btnLoopAB.addEventListener("click", () => {
    if (!hasValidAB()) return;
    setMode("ab");
  }, { signal });

  btnClearAB.addEventListener("click", () => {
    loopA = null;
    loopB = null;
    if (mode === "ab") {
      setMode("none");
    } else {
      renderUI();
    }
  }, { signal });

  btnRepeat.addEventListener("click", () => setMode("repeat"), { signal });
  btnShadow.addEventListener("click", () => setMode("shadowing"), { signal });
  btnListening.addEventListener("click", () => setMode("listening"), { signal });

  btnToggleCues.addEventListener("click", () => {
    cuesExpanded = !cuesExpanded;
    renderUI();
    if (cuesExpanded) scrollActiveCueIntoView();
  }, { signal });

  btnReveal.addEventListener("click", () => {
    const idx = activeCueIndex !== -1 ? activeCueIndex : findNearestCueIndex(video.currentTime || 0);
    if (idx < 0 || idx >= cues.length) return;
    if (revealAll) {
      revealAll = false;
      revealedCues.clear();
    } else if (revealedCues.has(idx)) {
      revealedCues.delete(idx);
    } else {
      revealedCues.add(idx);
    }
    renderCueCard();
    renderCueRows();
  }, { signal });

  btnRevealAll.addEventListener("click", () => {
    revealAll = !revealAll;
    if (!revealAll) revealedCues.clear();
    renderCueCard();
    renderCueRows();
  }, { signal });

  cueList.addEventListener("click", (e) => {
    const btn = e.target.closest(".vp-cue");
    if (!btn) return;
    const idx = Number(btn.dataset.cueIndex);
    if (!Number.isInteger(idx) || idx < 0 || idx >= cues.length) return;
    const cue = cues[idx];

    if (mode === "repeat") {
      repeatCueIndex = idx;
      setStatus(`Repeating cue ${idx + 1}/${cues.length}`);
    } else if (mode === "shadowing") {
      clearShadowTimer();
      shadowCueIndex = idx;
      shadowState = "playing";
      setStatus(`Shadowing cue ${idx + 1}/${cues.length}`);
    }

    safeSeek(cue.startTime);
    safePlay();
    activeCueIndex = idx;
    renderUI();
  }, { signal });

  video.addEventListener("timeupdate", () => {
    updateActiveCue();
    checkPlaybackBounds();
  }, { signal });

  video.addEventListener("seeking", () => {
    if (isProgrammaticSeek) return;
    const t = video.currentTime || 0;
    if (mode === "repeat") {
      const cue = cues[repeatCueIndex];
      if (cue && (t < cue.startTime - 0.15 || t > cue.endTime + 0.15)) {
        repeatCueIndex = findNearestCueIndex(t);
        setStatus(`Repeating cue ${repeatCueIndex + 1}/${cues.length}`);
      }
    } else if (mode === "shadowing") {
      clearShadowTimer();
      shadowCueIndex = findNearestCueIndex(t);
      shadowState = video.paused ? "idle" : "playing";
      setStatus(`Shadowing cue ${shadowCueIndex + 1}/${cues.length}`);
    }
    updateActiveCue();
  }, { signal });

  video.addEventListener("play", () => {
    if (mode === "shadowing") {
      if (shadowState === "pausing") {
        clearShadowTimer();
      }
      shadowState = "playing";
      if (shadowCueIndex < 0) shadowCueIndex = findNearestCueIndex(video.currentTime || 0);
      setStatus(`Shadowing cue ${shadowCueIndex + 1}/${cues.length}`);
    }
    startLoopMonitor();
  }, { signal });

  video.addEventListener("pause", () => {
    if (mode === "shadowing" && shadowState === "playing") {
      shadowState = "idle";
    }
    stopLoopMonitor();
  }, { signal });

  video.addEventListener("ended", () => {
    if (mode === "ab" && hasValidAB()) {
      safeSeek(loopA);
      safePlay();
      return;
    }
    if (mode === "repeat") {
      const cue = cues[repeatCueIndex];
      if (cue) {
        safeSeek(cue.startTime);
        safePlay();
      }
      return;
    }
    if (mode === "shadowing" && shadowState === "playing") {
      const cue = cues[shadowCueIndex];
      if (cue) {
        triggerShadowPause(cue);
      }
    }
  }, { signal });

  if (track) {
    track.addEventListener("load", syncCuesFromTrack, { signal });
    track.addEventListener("error", handleTrackError, { signal });
    if (track.track) {
      track.track.addEventListener("cuechange", () => {
        if (!cues.length) syncCuesFromTrack();
        updateActiveCue();
      }, { signal });
    }
  }

  if (video.textTracks && typeof video.textTracks.addEventListener === "function") {
    video.textTracks.addEventListener("change", syncCuesFromTrack, { signal });
    video.textTracks.addEventListener("addtrack", syncCuesFromTrack, { signal });
  }

  // Initial sync in case track cues are already loaded
  syncCuesFromTrack();
  renderUI();

  return {
    destroy() {
      if (destroyed) return;
      destroyed = true;
      ac.abort();
      clearShadowTimer();
      stopLoopMonitor();
      if (programmaticSeekTimer !== null) {
        clearTimeout(programmaticSeekTimer);
        programmaticSeekTimer = null;
      }
      if (status && lastExternalStatus !== null && status.textContent === lastExternalStatus) {
        status.textContent = "";
      }
      cues = [];
      cueRowEls.length = 0;
      host.replaceChildren();
    },
  };
}
