"use strict";

/* Lesson timer — self-contained floating countdown / stopwatch panel.
 *
 * Usage (parent owns the container, the .hidden class and the toggle button):
 *     import { createLessonTimer } from "./lesson_timer.js";
 *     const timer = createLessonTimer(document.getElementById("lesson-timer"));
 *     ...
 *     timer.close();   // stop + reset on presentation exit
 *
 * The parent must supply a wrapper element (e.g. <div id="lesson-timer">) placed
 * inside #workspace-panes. This module only mounts its panel into that element;
 * it never touches the container's visibility, imports or global state.
 *
 * Timing is deadline based (Date.now() anchored) so the countdown stays correct
 * even when the tab is hidden and setInterval is throttled. No interval runs
 * while the timer is paused or stopped. Nothing is persisted.
 */

const PRESETS = [
  { label: "30s", ms: 30 * 1000 },
  { label: "1m", ms: 60 * 1000 },
  { label: "2m", ms: 2 * 60 * 1000 },
  { label: "5m", ms: 5 * 60 * 1000 },
  { label: "10m", ms: 10 * 60 * 1000 },
];
const DEFAULT_PRESET_INDEX = 3; // 5 minutes
const TICK_MS = 200;

let instanceSeq = 0;

export function createLessonTimer(host) {
  if (!host || typeof host.appendChild !== "function") return null;

  const uid = "lt" + (++instanceSeq);

  host.classList.add("lt-host");
  host.replaceChildren();

  const root = document.createElement("div");
  root.className = "lt-panel";
  root.id = uid;
  root.setAttribute("role", "region");
  root.setAttribute("aria-label", "Lesson timer");
  root.innerHTML =
    '<div class="lt-head">' +
    '<span class="lt-title" id="' + uid + '-title">Timer</span>' +
    '<button type="button" class="lt-min" aria-expanded="true" aria-controls="' + uid + '-extras" ' +
    'title="Minimize timer" aria-label="Minimize timer">\u2013</button>' +
    "</div>" +
    '<div class="lt-body">' +
    '<div class="lt-display">' +
    '<span class="lt-time" id="' + uid + '-time" role="timer" aria-live="off">05:00</span>' +
    '<span class="lt-status" id="' + uid + '-status" role="status" aria-live="polite"></span>' +
    "</div>" +
    '<div class="lt-extras" id="' + uid + '-extras">' +
    '<div class="lt-modes" role="group" aria-label="Timer mode">' +
    '<button type="button" data-mode="countdown" class="active" aria-pressed="true">Countdown</button>' +
    '<button type="button" data-mode="stopwatch" aria-pressed="false">Stopwatch</button>' +
    "</div>" +
    '<div class="lt-presets" role="group" aria-label="Countdown presets">' +
    PRESETS.map(function (p, i) {
      return (
        '<button type="button" data-preset="' + i + '" aria-pressed="' +
        (i === DEFAULT_PRESET_INDEX ? "true" : "false") + '">' + p.label + "</button>"
      );
    }).join("") +
    "</div>" +
    '<div class="lt-controls">' +
    '<button type="button" class="lt-start primary">Start</button>' +
    '<button type="button" class="lt-reset">Reset</button>' +
    "</div>" +
    '<label class="lt-chime"><input type="checkbox" class="lt-chime-toggle"> Chime</label>' +
    "</div>" +
    "</div>";

  host.appendChild(root);

  const timeEl = root.querySelector(".lt-time");
  const statusEl = root.querySelector(".lt-status");
  const minBtn = root.querySelector(".lt-min");
  const startBtn = root.querySelector(".lt-start");
  const resetBtn = root.querySelector(".lt-reset");
  const modeBtns = Array.prototype.slice.call(root.querySelectorAll("[data-mode]"));
  const presetBtns = Array.prototype.slice.call(root.querySelectorAll("[data-preset]"));
  const chimeToggle = root.querySelector(".lt-chime-toggle");

  // ---- state --------------------------------------------------------------
  let mode = "countdown"; // "countdown" | "stopwatch"
  let running = false;
  let finished = false;
  let presetIndex = DEFAULT_PRESET_INDEX;
  let remainingMs = PRESETS[presetIndex].ms; // countdown, paused remaining
  let deadline = 0;                          // countdown, running deadline
  let elapsedMs = 0;                         // stopwatch, accumulated
  let startedAt = 0;                         // stopwatch, running start
  let intervalId = null;
  let audioCtx = null;

  function presetMs() {
    return PRESETS[presetIndex].ms;
  }

  function currentMs() {
    if (mode === "countdown") {
      if (running) return Math.max(0, deadline - Date.now());
      return remainingMs;
    }
    if (running) return elapsedMs + (Date.now() - startedAt);
    return elapsedMs;
  }

  function formatTime(ms, roundUp) {
    let secs = ms / 1000;
    secs = roundUp ? Math.ceil(secs) : Math.floor(secs);
    if (!isFinite(secs) || secs < 0) secs = 0;
    const m = Math.floor(secs / 60);
    const s = secs % 60;
    return String(m).padStart(2, "0") + ":" + String(s).padStart(2, "0");
  }

  function render() {
    timeEl.textContent = formatTime(currentMs(), mode === "countdown");
    statusEl.textContent = finished ? "Time\u2019s up" : "";
    root.classList.toggle("lt-finished", finished);
    startBtn.textContent = running ? "Pause" : finished && mode === "countdown" ? "Restart" : "Start";
    startBtn.classList.toggle("active", running);
    startBtn.setAttribute("aria-label", startBtn.textContent + " timer");
  }

  function updatePressed() {
    modeBtns.forEach(function (b) {
      const on = b.dataset.mode === mode;
      b.classList.toggle("active", on);
      b.setAttribute("aria-pressed", String(on));
    });
    presetBtns.forEach(function (b) {
      const on = Number(b.dataset.preset) === presetIndex;
      b.classList.toggle("active", on);
      b.setAttribute("aria-pressed", String(on));
    });
  }

  // ---- timer loop ---------------------------------------------------------
  function startInterval() {
    if (intervalId === null) intervalId = setInterval(tick, TICK_MS);
  }

  function stopInterval() {
    if (intervalId !== null) {
      clearInterval(intervalId);
      intervalId = null;
    }
  }

  function tick() {
    if (running && mode === "countdown" && deadline - Date.now() <= 0) {
      finishCountdown();
      return;
    }
    render();
  }

  function startTimer() {
    if (running) {
      pauseTimer();
      return;
    }
    ensureAudio(); // create/resume the AudioContext on this user gesture
    finished = false;
    if (mode === "countdown") {
      if (remainingMs <= 0) remainingMs = presetMs();
      deadline = Date.now() + remainingMs;
    } else {
      startedAt = Date.now();
    }
    running = true;
    startInterval();
    render();
  }

  function pauseTimer() {
    if (!running) return;
    if (mode === "countdown") {
      remainingMs = Math.max(0, deadline - Date.now());
    } else {
      elapsedMs += Date.now() - startedAt;
    }
    running = false;
    stopInterval();
    render();
  }

  function finishCountdown() {
    running = false;
    stopInterval();
    remainingMs = 0;
    finished = true;
    render();
    playChime();
  }

  function resetTimer() {
    running = false;
    stopInterval();
    finished = false;
    if (mode === "countdown") remainingMs = presetMs();
    else elapsedMs = 0;
    render();
  }

  function setMode(next) {
    if (next !== "countdown" && next !== "stopwatch") return;
    if (next === mode) return;
    running = false;
    stopInterval();
    finished = false;
    mode = next;
    if (mode === "stopwatch") elapsedMs = 0;
    else remainingMs = presetMs();
    updatePressed();
    render();
  }

  function setPreset(index) {
    if (index < 0 || index >= PRESETS.length) return;
    presetIndex = index;
    running = false;
    stopInterval();
    finished = false;
    mode = "countdown";
    remainingMs = presetMs();
    updatePressed();
    render();
  }

  function toggleMinimize() {
    const minimized = root.classList.toggle("lt-minimized");
    minBtn.setAttribute("aria-expanded", String(!minimized));
    minBtn.setAttribute("aria-label", minimized ? "Expand timer" : "Minimize timer");
    minBtn.title = minimized ? "Expand timer" : "Minimize timer";
    minBtn.textContent = minimized ? "+" : "\u2013";
  }

  // ---- optional local WebAudio chime --------------------------------------
  function ensureAudio() {
    if (!chimeToggle.checked) return null;
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return null;
      if (!audioCtx) audioCtx = new Ctx();
      if (audioCtx.state === "suspended") audioCtx.resume();
      return audioCtx;
    } catch (_) {
      return null;
    }
  }

  function playChime() {
    const ctx = ensureAudio();
    if (!ctx) return;
    try {
      const now = ctx.currentTime;
      [880, 1174.66].forEach(function (freq, i) {
        const t = now + i * 0.18;
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "sine";
        osc.frequency.value = freq;
        gain.gain.setValueAtTime(0.0001, t);
        gain.gain.exponentialRampToValueAtTime(0.22, t + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.16);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(t);
        osc.stop(t + 0.18);
      });
    } catch (_) {
      /* audio must never break the timer */
    }
  }

  // ---- wiring -------------------------------------------------------------
  function onVisibility() {
    if (!document.hidden && running) tick();
  }
  document.addEventListener("visibilitychange", onVisibility);

  startBtn.addEventListener("click", startTimer);
  resetBtn.addEventListener("click", resetTimer);
  minBtn.addEventListener("click", toggleMinimize);
  chimeToggle.addEventListener("change", function () {
    if (chimeToggle.checked) ensureAudio();
  });
  modeBtns.forEach(function (b) {
    b.addEventListener("click", function () {
      setMode(b.dataset.mode);
    });
  });
  presetBtns.forEach(function (b) {
    b.addEventListener("click", function () {
      setPreset(Number(b.dataset.preset));
    });
  });

  updatePressed();
  render();

  return {
    host: host,
    element: root,
    /** Stop any running timer, reset to the default countdown and release resources. */
    close: function () {
      running = false;
      stopInterval();
      finished = false;
      mode = "countdown";
      remainingMs = presetMs();
      elapsedMs = 0;
      document.removeEventListener("visibilitychange", onVisibility);
      if (audioCtx) {
        try {
          audioCtx.close();
        } catch (_) {
          /* ignore */
        }
        audioCtx = null;
      }
      if (root.classList.contains("lt-minimized")) toggleMinimize();
      updatePressed();
      render();
    },
  };
}
