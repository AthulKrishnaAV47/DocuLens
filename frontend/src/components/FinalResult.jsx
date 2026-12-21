import React, { useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  Columns2,
  Eye,
  Image as ImageIcon,
  Maximize2,
  Plus,
  RotateCw,
  SlidersHorizontal,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { useAuthenticatedImage } from "../hooks/useAuthenticatedImage.js";
import ImageComparison, { FullViewInspector } from "./ImageComparison.jsx";
import DownloadButton from "./DownloadButton.jsx";

const PRESETS = [
  { id: "color_scan", label: "Color Scan" },
  { id: "bw_crisp", label: "Crisp B&W" },
  { id: "original", label: "Original" },
];

function dimensionsAligned(origDims, finalDims) {
  if (!origDims || !finalDims) return false;
  const dw = Math.abs(origDims.width - finalDims.width) / Math.max(1, origDims.width);
  const dh = Math.abs(origDims.height - finalDims.height) / Math.max(1, origDims.height);
  return dw <= 0.02 && dh <= 0.02;
}

/**
 * Dedicated Full-Width Final Result & Comparison Workspace.
 * Provides Original, Enhanced, Side by Side (default), and coordinate-guarded
 * Before/After Slider views, plus Full-Screen inspection, preset switching,
 * Manual Crop / Advanced Edit, and PNG / JPG / PDF downloads.
 */
function FinalResult({
  job,
  originalUrl,
  defaultCompareView = "side-by-side",
  isProcessing = false,
  onPresetQuickSwitch,
  onOpenAdvancedEdit,
  onProcessAnother,
}) {
  const dims = job?.final_dimensions || null;
  const origDims =
    job?.width && job?.height ? { width: job.width, height: job.height } : null;

  // Before/After Slider is ONLY valid when Original and Enhanced share the same coordinate system
  const sliderAligned = Boolean(job && !job.cropped && dimensionsAligned(origDims, dims));
  const sliderDisabledReason = sliderAligned
    ? ""
    : "Before/After Slider is disabled because perspective cropping changed the document's coordinate geometry. Use Side by Side to compare accurately without pixel misalignment.";

  const resolveInitialMode = (pref) => {
    if (pref === "original" || pref === "enhanced" || pref === "side-by-side") {
      return pref;
    }
    if (pref === "slider") {
      return sliderAligned ? "slider" : "side-by-side";
    }
    return "side-by-side";
  };

  const [viewMode, setViewMode] = useState(() => resolveInitialMode(defaultCompareView));
  const [zoom, setZoom] = useState(1);
  const [rotation, setRotation] = useState(0);
  const [imgLoaded, setImgLoaded] = useState(false);
  const [naturalSize, setNaturalSize] = useState(null);
  const [stageSize, setStageSize] = useState({ width: 0, height: 0 });
  const [fullViewOpen, setFullViewOpen] = useState(false);
  const singleImgRef = useRef(null);
  const stageRef = useRef(null);

  const { url: resolvedFinalUrl } = useAuthenticatedImage(
    job,
    "final",
    job ? `${job.run_version}` : ""
  );
  const finalUrl = resolvedFinalUrl || "";

  // Observe available viewport dimensions so 90°/270° rotations recalculate exact fit scale
  useEffect(() => {
    const el = stageRef.current;
    if (!el) return undefined;

    const measure = () => {
      const style = window.getComputedStyle(el);
      const padX =
        (parseFloat(style.paddingLeft) || 0) + (parseFloat(style.paddingRight) || 0);
      const padY =
        (parseFloat(style.paddingTop) || 0) + (parseFloat(style.paddingBottom) || 0);
      const nextW = Math.max(0, el.clientWidth - padX);
      const nextH = Math.max(0, el.clientHeight - padY);
      setStageSize((prev) =>
        Math.abs(prev.width - nextW) < 1 && Math.abs(prev.height - nextH) < 1
          ? prev
          : { width: nextW, height: nextH }
      );
    };

    measure();
    if (typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", measure);
      return () => window.removeEventListener("resize", measure);
    }
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [viewMode, job?.job_id, job?.run_version]);

  useEffect(() => {
    setZoom(1);
    setRotation(0);
    const imgEl = singleImgRef.current;
    const alreadyComplete = Boolean(
      imgEl && imgEl.complete && imgEl.naturalWidth > 0 && imgEl.naturalHeight > 0
    );
    setImgLoaded(alreadyComplete);
    if (alreadyComplete) {
      setNaturalSize({ width: imgEl.naturalWidth, height: imgEl.naturalHeight });
    } else {
      setNaturalSize(null);
    }
  }, [job?.job_id, job?.run_version, viewMode]);

  // If the current job becomes cropped (e.g. after Manual Crop) while on Slider, fall back cleanly to Side by Side
  useEffect(() => {
    if (!sliderAligned && viewMode === "slider") {
      setViewMode("side-by-side");
    }
  }, [sliderAligned, viewMode]);

  // Strictly render ONLY after backend confirms processing completed
  if (!job || job.status !== "completed") return null;

  const activePresetLabel =
    PRESETS.find((p) => p.id === job.preset)?.label || job.preset;

  const zoomIn = () =>
    setZoom((z) => Math.min(3, Math.round((z + 0.25) * 100) / 100));
  const zoomOut = () =>
    setZoom((z) => Math.max(0.5, Math.round((z - 0.25) * 100) / 100));
  const fitToScreen = () => {
    setZoom(1);
    setRotation(0);
  };
  const rotate90 = () => setRotation((r) => (r + 90) % 360);

  const isSingleView = viewMode === "original" || viewMode === "enhanced";
  const singleUrl = viewMode === "original" ? originalUrl : finalUrl;
  const singleAlt =
    viewMode === "original"
      ? `Original ${job.filename}`
      : `Enhanced ${job.filename}`;

  const fallbackNat = viewMode === "original" ? origDims : dims;
  const natW = naturalSize?.width || fallbackNat?.width || 0;
  const natH = naturalSize?.height || fallbackNat?.height || 0;
  const isQuarterTurn = rotation === 90 || rotation === 270;

  let rotatedGeometry = null;
  if (natW > 0 && natH > 0 && stageSize.width > 0 && stageSize.height > 0) {
    const effW = isQuarterTurn ? natH : natW;
    const effH = isQuarterTurn ? natW : natH;
    const fitScale = Math.min(stageSize.width / effW, stageSize.height / effH, 1);
    const displayW = Math.max(1, Math.round(natW * fitScale * zoom));
    const displayH = Math.max(1, Math.round(natH * fitScale * zoom));
    rotatedGeometry = {
      displayW,
      displayH,
      boxW: isQuarterTurn ? displayH : displayW,
      boxH: isQuarterTurn ? displayW : displayH,
    };
  }

  return (
    <div
      id="final-result-section"
      className="result-hero-shell"
      aria-label="Final enhanced document and comparison workspace"
    >
      {/* Top Action Bar */}
      <div className="result-topbar">
        <div className="result-topbar-left">
          <CheckCircle2 size={18} color="var(--color-success)" aria-hidden="true" />
          <span className="result-doc-name" title={job.filename}>
            Final Result &mdash; {job.filename}
          </span>
          <span className="badge badge-success">Completed</span>
        </div>

        <div className="result-topbar-right">
          {onPresetQuickSwitch && (
            <div className="segmented" role="group" aria-label="Enhancement preset">
              {PRESETS.map((p) => (
                <button
                  key={p.id}
                  type="button"
                  className={`seg-btn ${job.preset === p.id ? "active" : ""}`}
                  disabled={isProcessing}
                  onClick={() => p.id !== job.preset && onPresetQuickSwitch(p.id)}
                >
                  {p.label}
                </button>
              ))}
            </div>
          )}

          {originalUrl && finalUrl && (
            <button
              type="button"
              className={`btn btn-sm ${
                viewMode === "side-by-side" || viewMode === "slider"
                  ? "btn-primary"
                  : "btn-secondary"
              }`}
              aria-pressed={viewMode === "side-by-side" || viewMode === "slider"}
              onClick={() =>
                setViewMode((prev) =>
                  prev === "side-by-side" || prev === "slider"
                    ? "enhanced"
                    : "side-by-side"
                )
              }
            >
              {viewMode === "side-by-side" || viewMode === "slider" ? (
                <>
                  <Eye size={14} aria-hidden="true" />
                  <span>Back to Enhanced</span>
                </>
              ) : (
                <>
                  <Columns2 size={14} aria-hidden="true" />
                  <span>Compare</span>
                </>
              )}
            </button>
          )}

          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={onOpenAdvancedEdit}
          >
            <SlidersHorizontal size={14} />
            <span>Manual Crop &amp; Edit</span>
          </button>

          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={onProcessAnother}
          >
            <Plus size={14} />
            <span>New Scan</span>
          </button>
        </div>
      </div>

      {/* Primary Full-Width Document & Comparison Stage */}
      <section className="result-stage-card">
        <div className="result-viewer-bar">
          <div className="segmented" role="group" aria-label="Document comparison mode">
            <button
              type="button"
              className={`seg-btn ${viewMode === "original" ? "active" : ""}`}
              onClick={() => setViewMode("original")}
            >
              <ImageIcon
                size={13}
                style={{ display: "inline", marginRight: 5, verticalAlign: "-2px" }}
              />
              Original
            </button>
            <button
              type="button"
              className={`seg-btn ${viewMode === "enhanced" ? "active" : ""}`}
              onClick={() => setViewMode("enhanced")}
            >
              <Eye
                size={13}
                style={{ display: "inline", marginRight: 5, verticalAlign: "-2px" }}
              />
              Enhanced
            </button>
            <button
              type="button"
              className={`seg-btn ${viewMode === "side-by-side" ? "active" : ""}`}
              disabled={!originalUrl || !finalUrl}
              onClick={() => setViewMode("side-by-side")}
            >
              <Columns2
                size={13}
                style={{ display: "inline", marginRight: 5, verticalAlign: "-2px" }}
              />
              Compare (Side by Side)
            </button>
            <button
              type="button"
              className={`seg-btn ${viewMode === "slider" ? "active" : ""}`}
              disabled={!sliderAligned}
              aria-disabled={!sliderAligned}
              title={
                sliderAligned
                  ? "Before/After overlay slider"
                  : sliderDisabledReason
              }
              onClick={() => sliderAligned && setViewMode("slider")}
            >
              <SlidersHorizontal
                size={13}
                style={{ display: "inline", marginRight: 5, verticalAlign: "-2px" }}
              />
              Before / After Slider
            </button>
          </div>

          {isSingleView && (
            <div className="result-viewer-controls">
              <button
                type="button"
                className="btn btn-secondary btn-icon btn-sm"
                onClick={zoomOut}
                disabled={zoom <= 0.5}
                aria-label="Zoom out"
                title="Zoom out"
              >
                <ZoomOut size={14} />
              </button>
              <span className="badge text-mono" aria-label="Zoom level">
                {Math.round(zoom * 100)}%
              </span>
              <button
                type="button"
                className="btn btn-secondary btn-icon btn-sm"
                onClick={zoomIn}
                disabled={zoom >= 3}
                aria-label="Zoom in"
                title="Zoom in"
              >
                <ZoomIn size={14} />
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={rotate90}
                aria-label="Rotate preview 90 degrees"
                title="Rotate 90°"
              >
                <RotateCw size={14} />
                <span>Rotate{rotation ? ` (${rotation}°)` : ""}</span>
              </button>
              {(zoom !== 1 || rotation !== 0) && (
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={fitToScreen}
                >
                  Fit
                </button>
              )}
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => setFullViewOpen(true)}
                title="Open full-screen zoom and pan inspector"
              >
                <Maximize2 size={13} />
                <span>Full Screen</span>
              </button>
            </div>
          )}
        </div>

        {/* Viewer Body */}
        {isSingleView ? (
          <div
            ref={stageRef}
            className={`result-single-stage ${zoom > 1 ? "zoomed" : ""}`}
          >
            {!imgLoaded && (
              <div
                className="skeleton"
                aria-label="Loading document preview"
                style={{ position: "absolute", inset: 24 }}
              />
            )}
            {singleUrl && (
              <div
                className="result-rotated-frame"
                style={
                  rotatedGeometry
                    ? {
                        width: `${rotatedGeometry.boxW}px`,
                        height: `${rotatedGeometry.boxH}px`,
                      }
                    : undefined
                }
              >
                <img
                  ref={singleImgRef}
                  src={singleUrl}
                  alt={singleAlt}
                  decoding="async"
                  onLoad={(e) => {
                    const img = e.currentTarget;
                    if (img.naturalWidth > 0 && img.naturalHeight > 0) {
                      setNaturalSize({
                        width: img.naturalWidth,
                        height: img.naturalHeight,
                      });
                    }
                    setImgLoaded(true);
                  }}
                  style={{
                    width: rotatedGeometry ? `${rotatedGeometry.displayW}px` : undefined,
                    height: rotatedGeometry ? `${rotatedGeometry.displayH}px` : undefined,
                    maxWidth: rotatedGeometry ? "none" : "100%",
                    maxHeight: rotatedGeometry ? "none" : "100%",
                    transform: rotation !== 0 ? `rotate(${rotation}deg)` : undefined,
                    opacity: imgLoaded ? 1 : 0,
                  }}
                />
              </div>
            )}
          </div>
        ) : (
          <div className="result-compare-body">
            <ImageComparison
              key={`${viewMode}_${sliderAligned}`}
              beforeUrl={originalUrl}
              afterUrl={finalUrl}
              beforeLabel="Original"
              afterLabel={`Enhanced (${activePresetLabel})`}
              beforeDimensions={origDims}
              afterDimensions={dims}
              defaultView={viewMode}
              hideModeToggle
              sliderDisabled={!sliderAligned}
              sliderDisabledReason={sliderDisabledReason}
            />
          </div>
        )}

        {/* Footer Metadata & Download Actions */}
        <div className="result-footer-bar">
          <div className="result-meta-pills">
            {dims && (
              <span className="badge text-mono">
                {dims.width} &times; {dims.height} px
              </span>
            )}
            <span className="badge">{activePresetLabel}</span>
            <span
              className={`badge ${
                job.crop_mode === "manual" ? "badge-primary" : ""
              }`}
            >
              {job.crop_mode === "manual"
                ? "Manual crop"
                : job.crop_mode === "none" || !job.cropped
                ? "Full image"
                : "Auto-cropped"}
            </span>
            {job.processing_elapsed_ms != null && (
              <span className="badge text-mono">
                {job.processing_elapsed_ms} ms
              </span>
            )}
          </div>

          <div className="result-download-group">
            <DownloadButton
              jobId={job.job_id}
              filename={job.filename}
              preset={job.preset}
              format="png"
              primary
            />
            <DownloadButton
              jobId={job.job_id}
              filename={job.filename}
              preset={job.preset}
              format="jpg"
            />
            <DownloadButton
              jobId={job.job_id}
              filename={job.filename}
              preset={job.preset}
              format="pdf"
            />
          </div>
        </div>
      </section>

      <FullViewInspector
        open={fullViewOpen}
        initialTarget={viewMode === "original" ? "original" : "enhanced"}
        initialRotation={rotation}
        originalUrl={originalUrl}
        enhancedUrl={finalUrl}
        originalLabel="Original"
        enhancedLabel={`Enhanced (${activePresetLabel})`}
        onClose={() => setFullViewOpen(false)}
      />
    </div>
  );
}

export default React.memo(FinalResult);
