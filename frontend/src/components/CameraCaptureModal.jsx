import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  Camera,
  Check,
  Loader2,
  RotateCcw,
  Video,
  X,
} from "lucide-react";

function mapCameraError(err) {
  const name = err?.name || "";
  if (name === "NotAllowedError" || name === "PermissionDeniedError") {
    return "Camera permission was denied. Allow camera access in your browser site settings, then click Start Camera to try again.";
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError") {
    return "No camera was detected on this device. Connect a camera and click Start Camera to try again.";
  }
  if (name === "NotReadableError" || name === "TrackStartError") {
    return "Your camera is currently busy or could not be started. Close other apps using the camera and click Start Camera to try again.";
  }
  if (name === "SecurityError") {
    return "Camera access was blocked by browser security settings. Ensure DocuLens is opened over HTTPS or localhost.";
  }
  return err?.message || "Unable to access the device camera. Please check camera permissions and try again.";
}

function buildCaptureFilename() {
  const now = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(
    now.getHours()
  )}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
  return `camera-capture-${stamp}.jpg`;
}

/**
 * Live Camera Capture Modal using the browser MediaDevices API (getUserMedia).
 * Never falls back to the local file picker.
 * Stops all active camera media tracks on Capture, Retake, Cancel, Close, Use Photo, or unmount.
 */
export default function CameraCaptureModal({ open, onCaptureFile, onClose }) {
  const [status, setStatus] = useState("idle"); // idle | starting | live | captured | error
  const [errorMsg, setErrorMsg] = useState("");
  const [capturedUrl, setCapturedUrl] = useState(null);
  const [capturedFile, setCapturedFile] = useState(null);
  const [capturingFrame, setCapturingFrame] = useState(false);

  const videoRef = useRef(null);
  const streamRef = useRef(null);
  const requestSeqRef = useRef(0);
  const closeBtnRef = useRef(null);

  const stopTracks = useCallback(() => {
    const stream = streamRef.current;
    if (stream) {
      stream.getTracks().forEach((track) => {
        try {
          track.stop();
        } catch {
          // Ignore track stop errors
        }
      });
      streamRef.current = null;
    }
    if (videoRef.current) {
      try {
        videoRef.current.pause();
      } catch {
        // Ignore pause errors
      }
      videoRef.current.srcObject = null;
    }
  }, []);

  const clearCaptured = useCallback(() => {
    setCapturedUrl((prev) => {
      if (prev) URL.revokeObjectURL(prev);
      return null;
    });
    setCapturedFile(null);
  }, []);

  const startCamera = useCallback(async () => {
    stopTracks();
    clearCaptured();
    setErrorMsg("");

    if (typeof window !== "undefined" && window.isSecureContext === false) {
      setStatus("error");
      setErrorMsg(
        "Camera access requires a secure context (HTTPS or localhost). Open DocuLens over HTTPS or localhost to use the camera."
      );
      return;
    }

    if (
      typeof navigator === "undefined" ||
      !navigator.mediaDevices ||
      typeof navigator.mediaDevices.getUserMedia !== "function"
    ) {
      setStatus("error");
      setErrorMsg(
        "Your browser does not support direct camera access (MediaDevices API). Use a modern browser such as Chrome, Edge, Firefox, or Safari."
      );
      return;
    }

    const reqId = ++requestSeqRef.current;
    setStatus("starting");

    let stream = null;
    try {
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          video: {
            facingMode: { ideal: "environment" },
            width: { ideal: 1920 },
            height: { ideal: 1080 },
          },
          audio: false,
        });
      } catch (constraintErr) {
        if (
          constraintErr?.name === "OverconstrainedError" ||
          constraintErr?.name === "ConstraintNotSatisfiedError"
        ) {
          stream = await navigator.mediaDevices.getUserMedia({
            video: true,
            audio: false,
          });
        } else {
          throw constraintErr;
        }
      }

      // If modal closed or a newer request superseded this one while awaiting permission, stop tracks immediately
      if (requestSeqRef.current !== reqId) {
        stream.getTracks().forEach((t) => t.stop());
        return;
      }

      streamRef.current = stream;
      setStatus("live");
    } catch (err) {
      if (requestSeqRef.current !== reqId) return;
      setStatus("error");
      setErrorMsg(mapCameraError(err));
    }
  }, [clearCaptured, stopTracks]);

  // Attach active MediaStream to the <video> element once rendered in "live" state
  useEffect(() => {
    if (status !== "live" || !streamRef.current || !videoRef.current) return;
    const videoEl = videoRef.current;
    videoEl.srcObject = streamRef.current;
    const playPromise = videoEl.play?.();
    if (playPromise && typeof playPromise.catch === "function") {
      playPromise.catch(() => {
        // Autoplay policies rarely block muted inline streams; user can still capture once ready
      });
    }
  }, [status]);

  // Auto-start camera when modal opens; guarantee cleanup on close or unmount
  useEffect(() => {
    if (!open) {
      requestSeqRef.current += 1;
      stopTracks();
      clearCaptured();
      setStatus("idle");
      setErrorMsg("");
      return undefined;
    }

    const prevFocus = document.activeElement;
    closeBtnRef.current?.focus();
    startCamera();

    const onKeyDown = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        requestSeqRef.current += 1;
        stopTracks();
        clearCaptured();
        onClose?.();
      }
    };
    window.addEventListener("keydown", onKeyDown);

    return () => {
      window.removeEventListener("keydown", onKeyDown);
      requestSeqRef.current += 1;
      stopTracks();
      clearCaptured();
      if (prevFocus && typeof prevFocus.focus === "function") {
        prevFocus.focus();
      }
    };
  }, [open, startCamera, stopTracks, clearCaptured, onClose]);

  if (!open) return null;

  const handleCancel = () => {
    requestSeqRef.current += 1;
    stopTracks();
    clearCaptured();
    onClose?.();
  };

  const handleCapture = () => {
    const videoEl = videoRef.current;
    if (!videoEl || capturingFrame) return;

    const width = videoEl.videoWidth || 1280;
    const height = videoEl.videoHeight || 720;
    if (!width || !height) {
      setErrorMsg("Camera video frame is not ready yet. Please wait a moment and try again.");
      return;
    }

    setCapturingFrame(true);
    setErrorMsg("");

    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(videoEl, 0, 0, width, height);

    canvas.toBlob(
      (blob) => {
        setCapturingFrame(false);
        if (!blob) {
          setErrorMsg("Failed to capture image from the camera stream. Please try again.");
          return;
        }
        const file = new File([blob], buildCaptureFilename(), {
          type: "image/jpeg",
          lastModified: Date.now(),
        });
        const previewUrl = URL.createObjectURL(blob);

        // Immediately release the camera hardware once frame is captured
        requestSeqRef.current += 1;
        stopTracks();

        setCapturedFile(file);
        setCapturedUrl(previewUrl);
        setStatus("captured");
      },
      "image/jpeg",
      0.94
    );
  };

  const handleRetake = () => {
    startCamera();
  };

  const handleUsePhoto = () => {
    if (!capturedFile) return;
    const fileToEmit = capturedFile;
    requestSeqRef.current += 1;
    stopTracks();
    clearCaptured();
    onClose?.();
    onCaptureFile?.(fileToEmit);
  };

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="camera-modal-title"
      onClick={handleCancel}
    >
      <div
        className="modal-card camera-modal-card"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="camera-modal-head">
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <span className="camera-modal-icon" aria-hidden="true">
              <Camera size={18} />
            </span>
            <div>
              <h2 id="camera-modal-title" className="card-title" style={{ margin: 0 }}>
                Capture Document Photo
              </h2>
              <p className="card-subtitle" style={{ marginTop: 2 }}>
                Position your document clearly inside the frame and capture a photo.
              </p>
            </div>
          </div>

          <button
            ref={closeBtnRef}
            type="button"
            className="btn btn-ghost btn-icon btn-sm"
            onClick={handleCancel}
            aria-label="Close camera"
            title="Close"
          >
            <X size={16} />
          </button>
        </div>

        <div className="camera-viewport">
          {status === "live" && (
            <video
              ref={videoRef}
              className="camera-video"
              autoPlay
              playsInline
              muted
              aria-label="Live camera preview"
            />
          )}

          {status === "captured" && capturedUrl && (
            <img
              src={capturedUrl}
              alt="Captured document preview"
              className="camera-captured-img"
            />
          )}

          {status === "starting" && (
            <div className="camera-placeholder" role="status" aria-live="polite">
              <Loader2 size={26} className="spin" color="var(--color-primary)" />
              <strong>Starting camera…</strong>
              <span>Approve camera access in your browser prompt if asked.</span>
            </div>
          )}

          {status === "idle" && (
            <div className="camera-placeholder">
              <Video size={26} color="var(--color-text-3)" />
              <strong>Camera Ready</strong>
              <span>Click Start Camera to activate your device camera.</span>
            </div>
          )}

          {status === "error" && (
            <div className="camera-placeholder error" role="alert">
              <AlertCircle size={26} color="var(--color-error)" />
              <strong>Camera Unavailable</strong>
              <span>{errorMsg}</span>
            </div>
          )}
        </div>

        {errorMsg && status !== "error" && (
          <div className="alert alert-error" role="alert">
            <div className="alert-left">
              <AlertCircle size={16} />
              <span>{errorMsg}</span>
            </div>
          </div>
        )}

        <div className="camera-modal-actions">
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={handleCancel}
          >
            Cancel
          </button>

          <div className="camera-modal-actions-right">
            {(status === "idle" || status === "error") && (
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={startCamera}
              >
                <Video size={15} />
                <span>Start Camera</span>
              </button>
            )}

            {status === "live" && (
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={capturingFrame}
                onClick={handleCapture}
              >
                <Camera size={15} />
                <span>{capturingFrame ? "Capturing…" : "Capture"}</span>
              </button>
            )}

            {status === "captured" && (
              <>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={handleRetake}
                >
                  <RotateCcw size={14} />
                  <span>Retake</span>
                </button>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={handleUsePhoto}
                >
                  <Check size={15} />
                  <span>Use Photo</span>
                </button>
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
