import { apiFetch } from "./api.js";

const pages = new WeakMap();
const measure = document.createElement("canvas").getContext("2d");
const observer = new ResizeObserver((entries) => {
  for (const { target } of entries) positionLines(target, pages.get(target));
});

function positionLines(wrap, page) {
  if (!page || page.layer.hidden) return;
  const { clientWidth: width, clientHeight: height } = wrap;
  if (!width || !height) return;
  for (const { element, box, angle } of page.lines) {
    const [left, top, right, bottom] = box;
    const vertical = angle === 90 || angle === 270;
    const horizontalSize = (right - left) * width;
    const verticalSize = (bottom - top) * height;
    const length = vertical ? verticalSize : horizontalSize;
    const lineHeight = vertical ? horizontalSize : verticalSize;
    const font = `${Math.max(1, lineHeight * .82)}px sans-serif`;
    measure.font = font;
    const textWidth = measure.measureText(element.textContent).width;
    element.style.left = `${(angle === 90 || angle === 180 ? right : left) * width}px`;
    element.style.top = `${(angle === 180 || angle === 270 ? bottom : top) * height}px`;
    element.style.font = font;
    element.style.lineHeight = `${lineHeight}px`;
    // Broad OCR lines can overlap smaller labels. Keep the smaller hit target
    // on top while leaving the DOM in reading order for native selection.
    element.style.zIndex = String(Math.max(1, Math.round(10000 / (1 + lineHeight))));
    element.style.transform = `rotate(${angle}deg) scaleX(${textWidth ? length / textWidth : 1})`;
  }
}

export function updateBookText(wrap, enabled, onStatus) {
  let page = pages.get(wrap);
  if (page) {
    page.layer.hidden = !enabled;
    if (enabled) {
      positionLines(wrap, page);
      if (page.message) onStatus(page.message);
    }
    return;
  }
  if (!enabled) return;
  const layer = document.createElement("div");
  layer.className = "pdf-page-text";
  layer.dataset.status = "loading";
  const controller = new AbortController();
  page = { layer, controller, lines: [], message: "" };
  pages.set(wrap, page);
  wrap.appendChild(layer);
  observer.observe(wrap);

  apiFetch(wrap.dataset.bookTextUrl, { signal: controller.signal }).then(async (response) => {
    if (!response.ok) throw new Error("Page text is unavailable.");
    const data = await response.json();
    if (controller.signal.aborted) return;
    const fragment = document.createDocumentFragment();
    for (const item of data.lines) {
      const element = document.createElement("span");
      element.textContent = item.text;
      fragment.appendChild(element);
      page.lines.push({ ...item, element });
    }
    layer.appendChild(fragment);
    layer.dataset.status = data.status;
    const messages = {
      no_text: "This page has no selectable text yet.",
      restricted: "Copying is restricted for this PDF.",
    };
    page.message = messages[data.status] || "";
    if (!layer.hidden && page.message) onStatus(page.message);
    positionLines(wrap, page);
  }).catch((error) => {
    if (controller.signal.aborted) return;
    observer.unobserve(wrap);
    layer.remove();
    pages.delete(wrap);
    if (!layer.hidden) onStatus(error.message);
  });
}

export function clearBookText(container) {
  for (const wrap of container.querySelectorAll("[data-book-text-url]")) {
    const page = pages.get(wrap);
    if (!page) continue;
    observer.unobserve(wrap);
    page.controller.abort();
    pages.delete(wrap);
  }
}
