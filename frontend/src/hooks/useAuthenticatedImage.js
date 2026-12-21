import React, { useEffect, useState } from "react";
import { getAuthRequestHeaders, getStageImageUrl } from "../services/api.js";
import { fetchStorageObjectBlob, isFirebaseAuthMode } from "../services/firebase.js";

/**
 * Resolves an authenticated stage image URL cleanly for all auth/storage modes:
 * - OpenAuth mode (`VITE_AUTH_PROVIDER=openauth`): returns the existing
 *   `/api/jobs/<id>/results/<stage>` URL synchronously (HttpOnly cookie auth).
 * - Firebase mode (`VITE_AUTH_PROVIDER=firebase`) with `job.storage_paths[stageId]`:
 *   loads the private object via Firebase Storage SDK `getBlob()` (enforced by
 *   storage.rules + CORS), creates an in-memory `blob:` URL, and revokes it cleanly
 *   on unmount or path change. NEVER uses public `getDownloadURL()` tokens.
 * - Firebase mode with local Flask storage fallback (no `storage_paths`): fetches
 *   `/api/jobs/<id>/results/<stage>` with `Authorization: Bearer <idToken>` and
 *   exposes an in-memory `blob:` URL with automatic revocation.
 */
export function useAuthenticatedImage(job, stageId, cacheBust = "") {
  const firebaseMode = isFirebaseAuthMode();
  const jobId = job?.job_id || null;
  const hasStoragePathsMap = Boolean(
    job && job.storage_paths && typeof job.storage_paths === "object"
  );
  const storagePath = hasStoragePathsMap ? job.storage_paths[stageId] || null : null;

  const openAuthUrl =
    !firebaseMode && jobId && stageId
      ? getStageImageUrl(jobId, stageId, cacheBust)
      : null;

  const requestKey = firebaseMode
    ? `${jobId || ""}|${stageId || ""}|${storagePath || ""}|${cacheBust || ""}`
    : "";

  const [blobState, setBlobState] = useState({ key: "", url: null });
  const [loading, setLoading] = useState(false);
  const [errorState, setErrorState] = useState({ key: "", message: null });

  useEffect(() => {
    if (!firebaseMode) {
      setBlobState({ key: "", url: null });
      setLoading(false);
      setErrorState({ key: "", message: null });
      return undefined;
    }

    if (!storagePath && (!jobId || !stageId)) {
      setBlobState({ key: requestKey, url: null });
      setLoading(false);
      setErrorState({ key: requestKey, message: null });
      return undefined;
    }

    // In Firebase Storage mode (job.storage_paths is present), wait cleanly for
    // job.storage_paths[stageId] instead of issuing a local Flask /results/<stage>
    // request that would transiently 404 while the worker is still uploading.
    if (hasStoragePathsMap && !storagePath) {
      setBlobState({ key: requestKey, url: null });
      setLoading(true);
      setErrorState({ key: requestKey, message: null });
      return undefined;
    }

    let cancelled = false;
    let createdUrl = null;
    const controller = new AbortController();
    setBlobState({ key: requestKey, url: null });
    setLoading(true);
    setErrorState({ key: requestKey, message: null });

    const loadBlob = async () => {
      if (storagePath) {
        return fetchStorageObjectBlob(storagePath);
      }
      const headers = await getAuthRequestHeaders("GET");
      const res = await fetch(getStageImageUrl(jobId, stageId, cacheBust), {
        credentials: "include",
        headers,
        signal: controller.signal,
      });
      if (!res.ok) {
        throw new Error(`Image request failed (HTTP ${res.status}).`);
      }
      return res.blob();
    };

    loadBlob()
      .then((blob) => {
        if (cancelled) return;
        createdUrl = URL.createObjectURL(blob);
        setBlobState({ key: requestKey, url: createdUrl });
        setLoading(false);
      })
      .catch((err) => {
        if (cancelled || err?.name === "AbortError") return;
        setBlobState({ key: requestKey, url: null });
        setLoading(false);
        setErrorState({
          key: requestKey,
          message: err?.message || "Could not load authenticated preview.",
        });
      });

    return () => {
      cancelled = true;
      controller.abort();
      if (createdUrl) {
        URL.revokeObjectURL(createdUrl);
      }
    };
  }, [firebaseMode, hasStoragePathsMap, storagePath, jobId, stageId, cacheBust, requestKey]);

  const activeBlobUrl =
    firebaseMode && blobState.key === requestKey ? blobState.url : null;
  const activeError =
    firebaseMode && errorState.key === requestKey ? errorState.message : null;

  return {
    url: firebaseMode ? activeBlobUrl : openAuthUrl,
    loading: firebaseMode ? loading : false,
    error: firebaseMode ? activeError : null,
  };
}

/**
 * Reusable <img> wrapper for list/grid components (Dashboard, ProcessingHistory,
 * IntermediateResults, ProcessingStage) so each item manages its own blob: URL lifecycle.
 */
export function AuthenticatedStageImage({
  job,
  stageId,
  cacheBust = "",
  alt = "",
  className,
  style,
  loadingAttr = "lazy",
  onError,
  fallback = null,
}) {
  const { url, error } = useAuthenticatedImage(job, stageId, cacheBust);

  useEffect(() => {
    if (error && onError) {
      onError();
    }
  }, [error, onError]);

  if (!url || error) {
    return fallback;
  }

  return React.createElement("img", {
    src: url,
    alt,
    className,
    style,
    loading: loadingAttr,
    decoding: "async",
    onError,
  });
}
