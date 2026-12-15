const VALID_MODES = new Set(["laser", "spotlight"]);
const TRAIL_TTL_MS = 280;
const TRAIL_MAX_POINTS = 20;
const SVG_NS = "http://www.w3.org/2000/svg";

function normalizeMode(mode) {
  return VALID_MODES.has(mode) ? mode : null;
}

function wheelScale(deltaMode, pageSize) {
  if (deltaMode === 1) return 40;
  if (deltaMode === 2) return pageSize || 600;
  return 1;
}

export function createLessonPointer(viewer, onChange) {
  if (!viewer) {
    throw new Error("createLessonPointer requires a viewer element");
  }

  const host = viewer.parentElement || viewer;
  const overlay = document.createElement("div");
  overlay.className = "lesson-pointer-overlay";
  overlay.hidden = true;
  overlay.setAttribute("aria-hidden", "true");

  const trailSvg = document.createElementNS(SVG_NS, "svg");
  trailSvg.setAttribute("class", "lesson-pointer-trail");

  const dot = document.createElement("div");
  dot.className = "lesson-pointer-dot";
  dot.hidden = true;

  const spotlight = document.createElement("div");
  spotlight.className = "lesson-pointer-spotlight";
  spotlight.hidden = true;

  overlay.append(trailSvg, dot, spotlight);
  host.appendChild(overlay);

  let mode = null;
  let activePointerId = null;
  let rafId = 0;
  let trail = [];
  let spotPos = null;

  function syncBounds() {
    if (!mode) return;
    if (host === viewer) {
      overlay.style.left = "0px";
      overlay.style.top = "0px";
      overlay.style.width = `${viewer.clientWidth}px`;
      overlay.style.height = `${viewer.clientHeight}px`;
      return;
    }
    const hostRect = host.getBoundingClientRect();
    const viewerRect = viewer.getBoundingClientRect();
    overlay.style.left = `${viewerRect.left - hostRect.left + viewer.clientLeft}px`;
    overlay.style.top = `${viewerRect.top - hostRect.top + viewer.clientTop}px`;
    overlay.style.width = `${viewer.clientWidth}px`;
    overlay.style.height = `${viewer.clientHeight}px`;
  }

  function clearTrail() {
    trail = [];
    if (rafId) {
      cancelAnimationFrame(rafId);
      rafId = 0;
    }
    trailSvg.replaceChildren();
  }

  function renderTrail(now) {
    rafId = 0;
    const cutoff = now - TRAIL_TTL_MS;
    while (trail.length && trail[0].t < cutoff) {
      trail.shift();
    }

    const count = trail.length;
    if (count < 2) {
      trailSvg.replaceChildren();
      if (count === 1 && mode === "laser") {
        rafId = requestAnimationFrame(renderTrail);
      }
      return;
    }

    const frag = document.createDocumentFragment();
    for (let i = 1; i < count; i += 1) {
      const a = trail[i - 1];
      const b = trail[i];
      const life = Math.max(0, 1 - (now - b.t) / TRAIL_TTL_MS);
      const progress = i / (count - 1);
      const alpha = life * progress * 0.72;
      if (alpha <= 0.01) continue;

      const line = document.createElementNS(SVG_NS, "line");
      line.setAttribute("x1", a.x.toFixed(1));
      line.setAttribute("y1", a.y.toFixed(1));
      line.setAttribute("x2", b.x.toFixed(1));
      line.setAttribute("y2", b.y.toFixed(1));
      line.setAttribute("stroke", "#ff3b30");
      line.setAttribute("stroke-opacity", alpha.toFixed(3));
      line.setAttribute("stroke-width", (2 + progress * 4.5).toFixed(2));
      line.setAttribute("stroke-linecap", "round");
      frag.appendChild(line);
    }

    trailSvg.replaceChildren(frag);
    if (mode === "laser") {
      rafId = requestAnimationFrame(renderTrail);
    }
  }

  function scheduleTrail() {
    if (!rafId && mode === "laser") {
      rafId = requestAnimationFrame(renderTrail);
    }
  }

  function getLocalPoint(e) {
    const rect = overlay.getBoundingClientRect();
    return {
      x: Math.max(0, Math.min(rect.width, e.clientX - rect.left)),
      y: Math.max(0, Math.min(rect.height, e.clientY - rect.top)),
    };
  }

  function updateSpotlight(x, y) {
    spotPos = { x, y };
    spotlight.style.setProperty("--spot-x", `${x.toFixed(1)}px`);
    spotlight.style.setProperty("--spot-y", `${y.toFixed(1)}px`);
  }

  function updateLaser(x, y) {
    dot.hidden = false;
    dot.style.transform = `translate3d(${x.toFixed(1)}px, ${y.toFixed(1)}px, 0) translate(-50%, -50%)`;
    const now = performance.now();
    const last = trail[trail.length - 1];
    if (!last || Math.hypot(x - last.x, y - last.y) >= 1.5) {
      trail.push({ x, y, t: now });
      if (trail.length > TRAIL_MAX_POINTS) {
        trail.shift();
      }
    } else {
      last.t = now;
    }
    scheduleTrail();
  }

  function hideLaserDot() {
    dot.hidden = true;
  }

  function onPointerDown(e) {
    if (!mode) return;
    if (e.button !== 0 && e.pointerType === "mouse") return;
    e.preventDefault();
    e.stopPropagation();
    activePointerId = e.pointerId;
    if (e.pointerType !== "mouse") {
      try {
        overlay.setPointerCapture(e.pointerId);
      } catch {
        // Ignore if capture is unsupported or already released.
      }
    }
    const { x, y } = getLocalPoint(e);
    if (mode === "laser") updateLaser(x, y);
    else if (mode === "spotlight") updateSpotlight(x, y);
  }

  function onPointerMove(e) {
    if (!mode) return;
    if (e.pointerType === "touch" && activePointerId !== e.pointerId) return;
    if (activePointerId !== null && activePointerId !== e.pointerId) return;
    e.stopPropagation();
    const { x, y } = getLocalPoint(e);
    if (mode === "laser") updateLaser(x, y);
    else if (mode === "spotlight") updateSpotlight(x, y);
  }

  function onPointerUp(e) {
    if (activePointerId !== e.pointerId) return;
    activePointerId = null;
    if (e.pointerType === "touch" && mode === "laser") {
      hideLaserDot();
    }
  }

  function onPointerLeave(e) {
    if (e.pointerType === "touch") return;
    if (mode === "laser") {
      hideLaserDot();
    }
  }

  function onWheel(e) {
    if (!mode) return;
    e.preventDefault();
    if (e.ctrlKey) {
      viewer.dispatchEvent(
        new WheelEvent("wheel", {
          deltaX: e.deltaX,
          deltaY: e.deltaY,
          deltaZ: e.deltaZ,
          deltaMode: e.deltaMode,
          ctrlKey: true,
          shiftKey: e.shiftKey,
          altKey: e.altKey,
          metaKey: e.metaKey,
          clientX: e.clientX,
          clientY: e.clientY,
          bubbles: false,
          cancelable: true,
        })
      );
      return;
    }
    viewer.scrollBy({
      left: e.deltaX * wheelScale(e.deltaMode, viewer.clientWidth),
      top: e.deltaY * wheelScale(e.deltaMode, viewer.clientHeight),
      behavior: "auto",
    });
  }

  const resizeObserver = new ResizeObserver(() => syncBounds());

  function attachListeners() {
    resizeObserver.observe(viewer);
    if (host !== viewer) resizeObserver.observe(host);
    window.addEventListener("resize", syncBounds, { passive: true });
    viewer.addEventListener("scroll", syncBounds, { passive: true });
    overlay.addEventListener("pointerdown", onPointerDown);
    overlay.addEventListener("pointermove", onPointerMove);
    overlay.addEventListener("pointerup", onPointerUp);
    overlay.addEventListener("pointercancel", onPointerUp);
    overlay.addEventListener("pointerleave", onPointerLeave);
    overlay.addEventListener("wheel", onWheel, { passive: false });
  }

  function detachListeners() {
    resizeObserver.disconnect();
    window.removeEventListener("resize", syncBounds);
    viewer.removeEventListener("scroll", syncBounds);
    overlay.removeEventListener("pointerdown", onPointerDown);
    overlay.removeEventListener("pointermove", onPointerMove);
    overlay.removeEventListener("pointerup", onPointerUp);
    overlay.removeEventListener("pointercancel", onPointerUp);
    overlay.removeEventListener("pointerleave", onPointerLeave);
    overlay.removeEventListener("wheel", onWheel);
  }

  function setMode(nextMode) {
    const normalized = normalizeMode(nextMode);
    if (normalized === mode) return mode;

    const wasActive = mode !== null;
    mode = normalized;
    activePointerId = null;
    clearTrail();
    hideLaserDot();

    if (!mode) {
      overlay.hidden = true;
      overlay.removeAttribute("data-mode");
      spotlight.hidden = true;
      trailSvg.style.display = "none";
      if (wasActive) detachListeners();
    } else {
      overlay.hidden = false;
      overlay.dataset.mode = mode;
      syncBounds();
      if (!wasActive) attachListeners();

      if (mode === "laser") {
        spotlight.hidden = true;
        trailSvg.style.display = "";
      } else {
        trailSvg.style.display = "none";
        spotlight.hidden = false;
        if (spotPos) {
          updateSpotlight(spotPos.x, spotPos.y);
        } else {
          updateSpotlight(viewer.clientWidth / 2, viewer.clientHeight / 2);
        }
      }
    }

    if (typeof onChange === "function") {
      onChange(mode);
    }
    return mode;
  }

  function getMode() {
    return mode;
  }

  return { setMode, getMode };
}
