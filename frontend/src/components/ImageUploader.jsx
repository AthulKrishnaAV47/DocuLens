import React, { useEffect, useRef, useState } from "react";
import { AlertCircle, Camera, ImagePlus, UploadCloud } from "lucide-react";
import { getAuthRequestHeaders } from "../services/api.js";
import { isFirebaseAuthMode } from "../services/firebase.js";
import LoadingIndicator from "./LoadingIndicator.jsx";
import CameraCaptureModal from "./CameraCaptureModal.jsx";

function SampleThumbnail({ sample }) {
  const firebaseMode = isFirebaseAuthMode();
  const [blobUrl, setBlobUrl] = useState(null);

  useEffect(() => {
    if (!firebaseMode || !sample?.url) {
      setBlobUrl(null);
      return undefined;
    }
    let cancelled = false;
    let createdUrl = null;
    const controller = new AbortController();

    (async () => {
      try {
        const headers = await getAuthRequestHeaders("GET");
        const res = await fetch(sample.url, {
          credentials: "include",
          headers,
          signal: controller.signal,
        });
        if (!res.ok) return;
        const blob = await res.blob();
        if (cancelled) return;
        createdUrl = URL.createObjectURL(blob);
        setBlobUrl(createdUrl);
      } catch {
        // Ignore transient or aborted thumbnail fetches
      }
    })();

    return () => {
      cancelled = true;
      controller.abort();
      if (createdUrl) URL.revokeObjectURL(createdUrl);
    };
  }, [firebaseMode, sample?.url]);

  const src = firebaseMode ? blobUrl : sample?.url;
  if (!src) {
    return <div className="skeleton" style={{ width: "100%", aspectRatio: "4 / 3" }} aria-hidden="true" />;
  }
  return <img src={src} alt={sample.name} loading="lazy" decoding="async" />;
}

const ALLOWED_TYPES = ["image/jpeg", "image/png", "image/webp", "image/bmp"];
const MAX_SIZE_BYTES = 20 * 1024 * 1024;

function formatBytes(bytes) {
  if (!bytes) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export default function ImageUploader({
  samples = [],
  uploading = false,
  uploadProgress = 0,
  onFileSelected,
  onSampleSelected,
  onValidationError,
}) {
  const [dragOver, setDragOver] = useState(false);
  const [localError, setLocalError] = useState("");
  const [selectedPreview, setSelectedPreview] = useState(null);
  const [cameraOpen, setCameraOpen] = useState(false);
  const fileInputRef = useRef(null);

  useEffect(() => {
    return () => {
      if (selectedPreview?.url) URL.revokeObjectURL(selectedPreview.url);
    };
  }, [selectedPreview]);

  const validateAndEmit = (file) => {
    if (!file) return;
    setLocalError("");

    if (file.type && !ALLOWED_TYPES.includes(file.type)) {
      const msg = `Unsupported format (${file.type}). Allowed formats: JPG, PNG, WEBP, BMP.`;
      setLocalError(msg);
      onValidationError?.(msg);
      return;
    }

    if (file.size === 0) {
      const msg = "The selected file is empty. Please choose a valid image.";
      setLocalError(msg);
      onValidationError?.(msg);
      return;
    }

    if (file.size > MAX_SIZE_BYTES) {
      const msg = `File exceeds the 20 MB limit (${(file.size / (1024 * 1024)).toFixed(1)} MB).`;
      setLocalError(msg);
      onValidationError?.(msg);
      return;
    }

    if (selectedPreview?.url) URL.revokeObjectURL(selectedPreview.url);
    const objUrl = URL.createObjectURL(file);
    setSelectedPreview({
      url: objUrl,
      name: file.name,
      size: file.size,
      width: null,
      height: null,
    });

    const probe = new Image();
    probe.onload = () => {
      setSelectedPreview((prev) =>
        prev && prev.url === objUrl
          ? { ...prev, width: probe.naturalWidth, height: probe.naturalHeight }
          : prev
      );
    };
    probe.src = objUrl;

    onFileSelected(file);
  };

  const handleDrop = (e) => {
    e.preventDefault();
    setDragOver(false);
    const file = e.dataTransfer?.files?.[0];
    if (file) validateAndEmit(file);
  };

  return (
    <section className="card">
      <div
        className={`dropzone ${dragOver ? "drag-over" : ""}`}
        role="button"
        tabIndex={0}
        aria-label="Drop a document image or click to browse"
        onDragOver={(e) => {
          e.preventDefault();
          setDragOver(true);
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={handleDrop}
        onClick={() => !uploading && fileInputRef.current?.click()}
        onKeyDown={(e) => {
          if ((e.key === "Enter" || e.key === " ") && !uploading) {
            e.preventDefault();
            fileInputRef.current?.click();
          }
        }}
      >
        <div className="dropzone-icon" aria-hidden="true">
          <UploadCloud size={24} />
        </div>
        <h2>Drop a document photo here</h2>
        <p className="card-subtitle">
          Automatically straightens, crops, and enhances your document right after upload.
        </p>

        <div className="uploader-formats" aria-label="Supported file formats">
          <span className="badge">JPG</span>
          <span className="badge">PNG</span>
          <span className="badge">WEBP</span>
          <span className="badge">BMP</span>
          <span className="badge">Up to 20 MB</span>
        </div>

        <div className="upload-actions" onClick={(e) => e.stopPropagation()}>
          <button
            type="button"
            className="btn btn-primary"
            disabled={uploading}
            onClick={() => fileInputRef.current?.click()}
          >
            <ImagePlus size={16} />
            <span>Browse Files</span>
          </button>
          <button
            type="button"
            className="btn btn-secondary"
            disabled={uploading}
            onClick={() => {
              setLocalError("");
              setCameraOpen(true);
            }}
          >
            <Camera size={16} />
            <span>Capture Photo</span>
          </button>
        </div>

        <input
          ref={fileInputRef}
          type="file"
          accept="image/jpeg,image/png,image/webp,image/bmp"
          hidden
          onChange={(e) => {
            if (e.target.files?.[0]) validateAndEmit(e.target.files[0]);
            e.target.value = "";
          }}
        />

        {selectedPreview && (
          <div
            className="uploader-preview-strip"
            onClick={(e) => e.stopPropagation()}
          >
            <img
              src={selectedPreview.url}
              alt={selectedPreview.name}
              className="uploader-preview-thumb"
            />
            <div className="uploader-preview-meta">
              <div className="uploader-preview-name" title={selectedPreview.name}>
                {selectedPreview.name}
              </div>
              <div className="uploader-preview-stats">
                {formatBytes(selectedPreview.size)}
                {selectedPreview.width && selectedPreview.height
                  ? ` · ${selectedPreview.width} × ${selectedPreview.height} px`
                  : ""}
              </div>
            </div>
            {uploading && (
              <span className="badge badge-primary">{uploadProgress}%</span>
            )}
          </div>
        )}

        {uploading && (
          <div className="upload-progress">
            <LoadingIndicator
              message={
                uploadProgress < 100
                  ? `Uploading document (${uploadProgress}%)…`
                  : "Detecting document boundaries…"
              }
            />
            <div className="progress-track" style={{ marginTop: 10 }}>
              <div
                className="progress-fill"
                style={{ width: `${uploadProgress}%` }}
              />
            </div>
          </div>
        )}
      </div>

      {localError && (
        <div
          className="alert alert-error"
          role="alert"
          style={{ marginTop: 12 }}
        >
          <div className="alert-left">
            <AlertCircle size={16} />
            <span>{localError}</span>
          </div>
        </div>
      )}

      {samples.length > 0 && (
        <div className="samples-block">
          <div className="card-subtitle" style={{ fontWeight: 500 }}>
            Or try a sample document:
          </div>
          <div className="samples-grid">
            {samples.map((sample) => (
              <button
                key={sample.name}
                type="button"
                className="sample-card"
                disabled={uploading}
                onClick={() => {
                  setLocalError("");
                  onSampleSelected(sample);
                }}
              >
                <SampleThumbnail sample={sample} />
                <span>{sample.name}</span>
              </button>
            ))}
          </div>
        </div>
      )}
      <CameraCaptureModal
        open={cameraOpen}
        onCaptureFile={(file) => validateAndEmit(file)}
        onClose={() => setCameraOpen(false)}
      />
    </section>
  );
}
