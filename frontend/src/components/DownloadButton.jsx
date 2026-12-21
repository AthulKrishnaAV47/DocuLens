import React, { useEffect, useRef, useState } from "react";
import { AlertCircle, CheckCircle2, Download, Loader2, RotateCcw } from "lucide-react";
import { getAuthRequestHeaders, getDownloadUrl } from "../services/api.js";

/**
 * Downloads the final enhanced image (PNG, JPG, or PDF) from Flask.
 * Includes loading state, visible error messages, success feedback, and retry.
 */
export default function DownloadButton({
  jobId,
  filename,
  preset,
  format = "png",
  primary = false,
  onDownloadError,
}) {
  const [status, setStatus] = useState("idle"); // idle | loading | success | error
  const [errorText, setErrorText] = useState("");
  const resetTimerRef = useRef(null);

  useEffect(() => {
    return () => {
      if (resetTimerRef.current) clearTimeout(resetTimerRef.current);
    };
  }, []);

  const handleDownload = async () => {
    if (!jobId || status === "loading") return;
    if (resetTimerRef.current) clearTimeout(resetTimerRef.current);

    setStatus("loading");
    setErrorText("");

    try {
      const url = getDownloadUrl(jobId, format);
      const headers = await getAuthRequestHeaders("GET");
      const res = await fetch(url, { credentials: "include", headers });
      if (!res.ok) {
        let serverMessage = `Download failed (HTTP ${res.status}).`;
        try {
          const data = await res.json();
          if (data && (data.error || data.message)) {
            serverMessage = data.error || data.message;
          }
        } catch {
          // Non-JSON error body; keep HTTP status message
        }
        throw new Error(serverMessage);
      }

      const blob = await res.blob();
      if (!blob || blob.size === 0) {
        throw new Error("Server returned an empty file.");
      }

      const objUrl = URL.createObjectURL(blob);
      const stem = (filename || "doculens").replace(/\.[^.]+$/, "");
      const a = document.createElement("a");
      a.href = objUrl;
      a.download = `${stem}_${preset}.${format}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(objUrl);

      setStatus("success");
      resetTimerRef.current = setTimeout(() => {
        setStatus("idle");
      }, 3000);
    } catch (err) {
      const msg =
        err instanceof Error && err.message
          ? err.message
          : `Could not download ${format.toUpperCase()}. Please retry.`;
      setStatus("error");
      setErrorText(msg);
      onDownloadError?.(msg);
    }
  };

  const upperFmt = format.toUpperCase();
  const baseVariant = primary ? "btn-primary" : "btn-secondary";
  const stateClass =
    status === "success"
      ? "btn-state-success"
      : status === "error"
      ? "btn-state-error"
      : baseVariant;

  return (
    <div className="download-control">
      <button
        type="button"
        className={`btn ${stateClass}`}
        disabled={status === "loading"}
        aria-busy={status === "loading"}
        onClick={handleDownload}
      >
        {status === "loading" && <Loader2 size={15} className="spin" />}
        {status === "success" && <CheckCircle2 size={15} />}
        {status === "error" && <RotateCcw size={15} />}
        {status === "idle" && <Download size={15} />}
        <span>
          {status === "loading"
            ? `Preparing ${upperFmt}…`
            : status === "success"
            ? `${upperFmt} Downloaded`
            : status === "error"
            ? `Retry ${upperFmt}`
            : `Download ${upperFmt}`}
        </span>
      </button>

      {status === "error" && errorText && (
        <span className="download-feedback error" role="alert">
          <AlertCircle size={12} style={{ display: "inline", verticalAlign: "-2px", marginRight: 4 }} />
          {errorText}
        </span>
      )}
      {status === "success" && (
        <span className="download-feedback success" role="status">
          Saved {upperFmt} successfully.
        </span>
      )}
    </div>
  );
}
