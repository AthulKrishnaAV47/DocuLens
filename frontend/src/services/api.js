/**
 * Centralized Flask & Auth API client for DocuLens.
 * - Supports both Firebase Auth (`VITE_AUTH_PROVIDER=firebase` -> Authorization: Bearer <idToken>)
 *   and legacy OpenAuth (`VITE_AUTH_PROVIDER=openauth` -> HttpOnly session cookie + in-memory CSRF).
 * - Never stores authentication tokens in localStorage or sessionStorage.
 */
import { getFirebaseIdToken, isFirebaseAuthMode } from "./firebase.js";

const API_BASE = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/+$/, "");

let _csrfToken = "";
let _unauthorizedHandler = null;

export function setCsrfToken(token) {
  _csrfToken = typeof token === "string" ? token : "";
}

export function clearCsrfToken() {
  _csrfToken = "";
}

export function setUnauthorizedHandler(fn) {
  _unauthorizedHandler = typeof fn === "function" ? fn : null;
}

function buildUrl(path) {
  return `${API_BASE}${path}`;
}

export async function getAuthRequestHeaders(method = "GET") {
  const headers = {};
  if (isFirebaseAuthMode()) {
    const idToken = await getFirebaseIdToken(false);
    if (idToken) {
      headers.Authorization = `Bearer ${idToken}`;
    }
  } else if (method !== "GET" && method !== "HEAD" && _csrfToken) {
    headers["X-CSRF-Token"] = _csrfToken;
  }
  return headers;
}

async function requestJson(path, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const authHeaders = await getAuthRequestHeaders(method);
  const headers = { ...authHeaders, ...(options.headers || {}) };

  let response;
  try {
    response = await fetch(buildUrl(path), {
      ...options,
      method,
      headers,
      credentials: "include",
    });
  } catch (err) {
    if (err && err.name === "AbortError") {
      throw err;
    }
    throw new Error(
      "Cannot reach the DocuLens server. Make sure the backend is running."
    );
  }

  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }

  if (response.status === 401 && !options.skipUnauthorizedHandler) {
    clearCsrfToken();
    if (_unauthorizedHandler) {
      _unauthorizedHandler(
        (data && data.error) || "Your session has expired. Please sign in again."
      );
    }
  }

  if (!response.ok) {
    const message =
      (data && (data.error || data.message)) ||
      `Request failed with status ${response.status}`;
    const err = new Error(message);
    err.status = response.status;
    throw err;
  }

  return data;
}

/* ---- Legacy OpenAuth Helpers (preserved when VITE_AUTH_PROVIDER=openauth) ---- */

export function getGoogleLoginUrl() {
  return buildUrl("/auth/google/login");
}

export async function getAuthSession() {
  let response;
  try {
    response = await fetch(buildUrl("/auth/session"), {
      method: "GET",
      credentials: "include",
      headers: { Accept: "application/json" },
    });
  } catch {
    return {
      authenticated: false,
      serviceUnavailable: true,
      error: "Cannot reach the authentication service.",
    };
  }

  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }

  if (response.ok && data?.authenticated && data?.user) {
    setCsrfToken(data.csrf_token || "");
    return {
      authenticated: true,
      user: data.user,
      expiresAt: data.expires_at,
      googleConfigured: data.google_configured !== false,
    };
  }

  clearCsrfToken();
  return {
    authenticated: false,
    googleConfigured: data?.google_configured !== false,
    serviceUnavailable: response.status >= 500,
    error: data?.error || null,
  };
}

export async function logoutSession() {
  try {
    await requestJson("/auth/logout", {
      method: "POST",
      skipUnauthorizedHandler: true,
    });
  } finally {
    clearCsrfToken();
  }
}

/* ---- Flask Document Processing API ---- */

export async function checkHealth() {
  return requestJson("/api/health", { skipUnauthorizedHandler: true });
}

export async function listSamples() {
  const data = await requestJson("/api/samples");
  return (data.samples || []).map((sample) => ({
    ...sample,
    url: buildUrl(sample.url),
  }));
}

export async function fetchSampleAsFile(sample) {
  const headers = await getAuthRequestHeaders("GET");
  const response = await fetch(sample.url, { credentials: "include", headers });
  if (!response.ok) {
    throw new Error(`Failed to fetch sample image ${sample.name}`);
  }
  const blob = await response.blob();
  return new File([blob], sample.name, { type: blob.type || "image/jpeg" });
}

/**
 * Uploads an image with optional XMLHttpRequest progress callback.
 * Attaches Firebase Bearer ID token (Firebase mode) or HttpOnly cookie + CSRF (OpenAuth mode).
 */
export async function uploadImage(file, onProgress) {
  const authHeaders = await getAuthRequestHeaders("POST");

  return new Promise((resolve, reject) => {
    const form = new FormData();
    form.append("file", file);

    const xhr = new XMLHttpRequest();
    xhr.open("POST", buildUrl("/api/upload"));
    xhr.withCredentials = true;
    for (const [k, v] of Object.entries(authHeaders)) {
      xhr.setRequestHeader(k, v);
    }

    if (typeof onProgress === "function" && xhr.upload) {
      xhr.upload.addEventListener("progress", (evt) => {
        if (evt.lengthComputable) {
          onProgress(Math.round((evt.loaded / evt.total) * 100));
        }
      });
    }

    xhr.onload = () => {
      let data = null;
      try {
        data = JSON.parse(xhr.responseText || "{}");
      } catch {
        data = null;
      }

      if (xhr.status === 401) {
        clearCsrfToken();
        if (_unauthorizedHandler) {
          _unauthorizedHandler(
            (data && data.error) || "Your session has expired. Please sign in again."
          );
        }
      }

      if (xhr.status >= 200 && xhr.status < 300 && data) {
        resolve(data);
      } else {
        reject(
          new Error(
            (data && (data.error || data.message)) ||
              `Upload failed with status ${xhr.status}`
          )
        );
      }
    };

    xhr.onerror = () => {
      reject(
        new Error(
          "Upload failed: cannot connect to the Flask backend. Ensure it is running."
        )
      );
    };

    xhr.send(form);
  });
}

export async function startProcessing(jobId, { preset, crop, corners }) {
  return requestJson(`/api/jobs/${encodeURIComponent(jobId)}/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      preset,
      crop: Boolean(crop),
      corners: crop && Array.isArray(corners) && corners.length === 4 ? corners : null,
    }),
  });
}

export async function getJobStatus(jobId, { signal } = {}) {
  return requestJson(`/api/jobs/${encodeURIComponent(jobId)}/status`, { signal });
}

export async function getJobResults(jobId, { signal } = {}) {
  return requestJson(`/api/jobs/${encodeURIComponent(jobId)}/results`, { signal });
}

export async function listJobs() {
  const data = await requestJson("/api/jobs");
  return data.jobs || [];
}

export async function deleteJob(jobId) {
  return requestJson(`/api/jobs/${encodeURIComponent(jobId)}`, {
    method: "DELETE",
    headers: {
      "X-Requested-With": "DocuLens",
    },
  });
}

export function getStageImageUrl(jobId, stageId, cacheBust = "") {
  const qs = cacheBust ? `?v=${encodeURIComponent(cacheBust)}` : "";
  return buildUrl(
    `/api/jobs/${encodeURIComponent(jobId)}/results/${encodeURIComponent(stageId)}${qs}`
  );
}

export async function extractJobOcr(jobId) {
  return requestJson(`/api/jobs/${encodeURIComponent(jobId)}/ocr`);
}

export function getDownloadUrl(jobId, format = "png") {
  return buildUrl(
    `/api/jobs/${encodeURIComponent(jobId)}/download?format=${encodeURIComponent(format)}`
  );
}
