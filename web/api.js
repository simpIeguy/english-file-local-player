"use strict";

/* Gate 14A (v1.3.0): the single API wrapper.
 *
 * Every request to /api/... must carry the active profile, otherwise the
 * server falls back to the "default" profile and a student would see somebody
 * else's progress.  app.js and overlay.js both go through `apiFetch`, so the
 * `X-EF-Profile` header can never be forgotten in one place.
 */

let activeProfileId = "default";
const ADMIN_TOKEN_KEY = "ef_admin_token_v1";
let adminToken = "";
try {
  adminToken = sessionStorage.getItem(ADMIN_TOKEN_KEY) || "";
} catch (e) { /* ignore */ }

export function setApiProfile(profileId) {
  activeProfileId = String(profileId || "default").trim() || "default";
}

export function getApiProfile() {
  return activeProfileId;
}

export function setAdminToken(token) {
  adminToken = String(token || "").trim();
  try {
    if (adminToken) sessionStorage.setItem(ADMIN_TOKEN_KEY, adminToken);
    else sessionStorage.removeItem(ADMIN_TOKEN_KEY);
  } catch (e) { /* ignore */ }
}

export function getAdminToken() {
  return adminToken;
}

export function apiFetch(url, options = {}) {
  const opts = { ...(options || {}) };
  const headers = new Headers(opts.headers || {});
  if (!headers.has("X-EF-Profile")) {
    headers.set("X-EF-Profile", activeProfileId);
  }
  if (adminToken && !headers.has("X-EF-Admin-Token")) {
    headers.set("X-EF-Admin-Token", adminToken);
  }
  opts.headers = headers;
  return window.fetch(url, opts);
}

// A page can outlive a profile switch while its edits are being saved.
export function pageRequests(profile) {
  return async (url, options = {}) => {
    const headers = new Headers(options.headers);
    headers.set("X-EF-Profile", profile);
    const response = await apiFetch(url, { ...options, headers });
    if (!response.ok) {
      const err = new Error("HTTP " + response.status);
      err.status = response.status;
      try { err.payload = await response.clone().json(); } catch (e) { /* ignore */ }
      throw err;
    }
    return response;
  };
}

/* Backwards-friendly alias: `apiFetch` is what all call sites use. */
export default apiFetch;