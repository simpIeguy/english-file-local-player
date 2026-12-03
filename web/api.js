"use strict";

/* Gate 14A (v1.3.0): the single API wrapper.
 *
 * Every request to /api/... must carry the active profile, otherwise the
 * server falls back to the "default" profile and a student would see somebody
 * else's progress.  app.js and overlay.js both go through `apiFetch`, so the
 * `X-EF-Profile` header can never be forgotten in one place.
 */

let activeProfileId = "default";

export function setApiProfile(profileId) {
  activeProfileId = String(profileId || "default").trim() || "default";
}

export function getApiProfile() {
  return activeProfileId;
}

export function apiFetch(url, options = {}) {
  const opts = { ...(options || {}) };
  const headers = new Headers(opts.headers || {});
  if (!headers.has("X-EF-Profile")) {
    headers.set("X-EF-Profile", activeProfileId);
  }
  opts.headers = headers;
  return window.fetch(url, opts);
}

/* Backwards-friendly alias: `apiFetch` is what all call sites use. */
export default apiFetch;