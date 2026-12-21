import React, { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  Columns2,
  Info,
  Maximize2,
  RefreshCw,
  RotateCcw,
  SlidersHorizontal,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";

/**
 * Full-Screen Image Inspection Modal with Zoom (50%–400%), Fit to Screen,
 * Click-and-Drag Pan, Original/Enhanced switcher, and Keyboard shortcuts
 * (+ / - zoom, 0 fit/reset, Esc close).
 */
export function FullViewInspector({
  open,
  initialTarget = "enhanced", // "original" | "enhanced"
  initialRotation = 0,
  originalUrl,
  enhancedUrl,
  originalLabel = "Original",
  enhancedLabel = "Enhanced",
  onClose,
}) {
  const [target, setTarget] = useState(initialTarget);
  const [rotation, setRotation] = useState(initialRotation);
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [panning, setPanning] = useState(false);
  const [naturalSize, setNaturalSize] = useState(null);
  const [stageSize, setStageSize] = useState({ width: 0, height: 0 });
  const panStartRef = useRef(null);
  const closeBtnRef = useRef(null);
  const stageRef = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    setTarget(initialTarget);
    setRotation(initialRotation);
    setZoom(1);
    setPan({ x: 0, y: 0 });
    const prevFocus = document.activeElement;
    closeBtnRef.current?.focus();

    const onKeyDown = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose?.();
      } else if (e.key === "+" || e.key === "=") {
        e.preventDefault();
        setZoom((z) => Math.min(4, Math.round((z + 0.5) * 100) / 100));
      } else if (e.key === "-") {
        e.preventDefault();
        setZoom((z) => {
          const next = Math.max(0.5, Math.round((z - 0.5) * 100) / 100);
          if (next <= 1) setPan({ x: 0, y: 0 });
          return next;
        });
      } else if (e.key === "0") {
        e.preventDefault();
        setZoom(1);
        setPan({ x: 0, y: 0 });
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      if (prevFocus && typeof prevFocus.focus === "function") prevFocus.focus();
    };
  }, [open, initialTarget, initialRotation, onClose]);

  useEffect(() => {
    if (!open || !stageRef.current) return undefined;
    const el = stageRef.current;
    const measure = () => {
      const style = window.getComputedStyle(el);
      const padX =
        (parseFloat(style.paddingLeft) || 0) + (parseFloat(style.paddingRight) || 0);
      const padY =
        (parseFloat(style.paddingTop) || 0) + (parseFloat(style.paddingBottom) || 0);
      setStageSize({
        width: Math.max(0, el.clientWidth - padX),
        height: Math.max(0, el.clientHeight - padY),
      });
    };
    measure();
    if (typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", measure);
      return () => window.removeEventListener("resize", measure);
    }
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [open]);

  if (!open) return null;

  const activeUrl = target === "original" ? originalUrl : enhancedUrl;
  const activeLabel = target === "original" ? originalLabel : enhancedLabel;
  const isQuarterTurn = rotation === 90 || rotation === 270;

  let fullFit = null;
  if (
    naturalSize &&
    naturalSize.width > 0 &&
    naturalSize.height > 0 &&
    stageSize.width > 0 &&
    stageSize.height > 0
  ) {
    const effW = isQuarterTurn ? naturalSize.height : naturalSize.width;
    const effH = isQuarterTurn ? naturalSize.width : naturalSize.height;
    const fitScale = Math.min(stageSize.width / effW, stageSize.height / effH, 1);
    fullFit = {
      width: Math.max(1, Math.round(naturalSize.width * fitScale)),
      height: Math.max(1, Math.round(naturalSize.height * fitScale)),
    };
  }

  const zoomIn = () => setZoom((z) => Math.min(4, Math.round((z + 0.5) * 100) / 100));
  const zoomOut = () => {
    setZoom((z) => {
      const next = Math.max(0.5, Math.round((z - 0.5) * 100) / 100);
      if (next <= 1) setPan({ x: 0, y: 0 });
      return next;
    });
  };
  const resetView = () => {
    setZoom(1);
    setPan({ x: 0, y: 0 });
  };

  const handlePointerDown = (e) => {
    if (zoom <= 1) return;
    e.preventDefault();
    setPanning(true);
    panStartRef.current = { x: e.clientX - pan.x, y: e.clientY - pan.y };
    e.currentTarget.setPointerCapture(e.pointerId);
  };

  const handlePointerMove = (e) => {
    if (!panning || !panStartRef.current) return;
    setPan({
      x: e.clientX - panStartRef.current.x,
      y: e.clientY - panStartRef.current.y,
    });
  };

  const handlePointerUp = () => {
    setPanning(false);
    panStartRef.current = null;
  };

  return (
    <div
      className="fullview-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={`Full-screen inspection: ${activeLabel}`}
      onClick={onClose}
    >
      <div className="fullview-topbar" onClick={(e) => e.stopPropagation()}>
        <div className="segmented" role="group" aria-label="Inspected document version">
          <button
            type="button"
            className={`seg-btn ${target === "original" ? "active" : ""}`}
            onClick={() => setTarget("original")}
          >
            {originalLabel}
          </button>
          <button
            type="button"
            className={`seg-btn ${target === "enhanced" ? "active" : ""}`}
            onClick={() => setTarget("enhanced")}
          >
            {enhancedLabel}
          </button>
        </div>

        <div className="zoom-controls" aria-label="Full-screen zoom controls">
          <button
            type="button"
            className="btn btn-secondary btn-icon btn-sm"
            onClick={zoomOut}
            disabled={zoom <= 0.5}
            aria-label="Zoom out full view"
            title="Zoom out (-)"
          >
            <ZoomOut size={14} />
          </button>
          <span className="badge text-mono" aria-label="Full view zoom level">
            {Math.round(zoom * 100)}%
          </span>
          <button
            type="button"
            className="btn btn-secondary btn-icon btn-sm"
            onClick={zoomIn}
            disabled={zoom >= 4}
            aria-label="Zoom in full view"
            title="Zoom in (+)"
          >
            <ZoomIn size={14} />
          </button>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={resetView}
            disabled={zoom === 1 && pan.x === 0 && pan.y === 0}
            title="Fit to screen (0)"
          >
            <RotateCcw size={13} />
            <span>Fit / Reset</span>
          </button>
          <button
            ref={closeBtnRef}
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={onClose}
          >
            <X size={15} />
            <span>Close</span>
          </button>
        </div>
      </div>

      <div
        ref={stageRef}
        className={`fullview-stage ${zoom > 1 ? "pannable" : ""} ${
          panning ? "panning" : ""
        }`}
        onClick={(e) => e.stopPropagation()}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={handlePointerUp}
      >
        <img
          src={activeUrl}
          alt={activeLabel}
          draggable={false}
          onLoad={(e) => {
            const img = e.currentTarget;
            if (img.naturalWidth > 0 && img.naturalHeight > 0) {
              setNaturalSize({ width: img.naturalWidth, height: img.naturalHeight });
            }
          }}
          style={{
            width: fullFit ? `${fullFit.width}px` : undefined,
            height: fullFit ? `${fullFit.height}px` : undefined,
            maxWidth: fullFit ? "none" : "100%",
            maxHeight: fullFit ? "none" : "100%",
            transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom}) rotate(${rotation}deg)`,
            transformOrigin: "center center",
          }}
        />
        <span className="fullview-hint">
          {zoom > 1
            ? "Drag to pan · +/- zoom · 0 fit · Esc close"
            : "+/- zoom · 0 fit · Esc close"}
        </span>
      </div>
    </div>
  );
}

/**
 * Aspect-ratio-safe Before/After Image Comparison component.
 * Defaults to independent Side-by-Side viewing with zero internal scrollbars at 100% zoom,
 * natural aspect-ratio preservation (`object-fit: contain`), and coordinate-alignment
 * guarding for the Before/After Slider.
 */
export default function ImageComparison({
  beforeUrl,
  afterUrl,
  beforeLabel = "Original",
  afterLabel = "Enhanced",
  beforeDimensions = null,
  afterDimensions = null,
  defaultView = "side-by-side",
  hideModeToggle = false,
  sliderDisabled = false,
  sliderDisabledReason = "",
}) {
  const initialMode =
    defaultView === "slider" && !sliderDisabled ? "slider" : "side-by-side";
  const [viewMode, setViewMode] = useState(initialMode);
  const [sliderPos, setSliderPos] = useState(50);
  const [zoom, setZoom] = useState(1);
  const [beforeError, setBeforeError] = useState(false);
  const [afterError, setAfterError] = useState(false);
  const [beforeLoaded, setBeforeLoaded] = useState(false);
  const [afterLoaded, setAfterLoaded] = useState(false);
  const [reloadSeed, setReloadSeed] = useState(0);
  const [fullViewTarget, setFullViewTarget] = useState(null); // null | "original" | "enhanced"
  const beforeImgRef = useRef(null);
  const afterImgRef = useRef(null);

  useEffect(() => {
    setViewMode(
      defaultView === "slider" && !sliderDisabled ? "slider" : "side-by-side"
    );
  }, [defaultView, sliderDisabled]);

  useEffect(() => {
    setBeforeError(false);
    setAfterError(false);
    const bComplete = Boolean(
      beforeImgRef.current &&
        beforeImgRef.current.complete &&
        beforeImgRef.current.naturalWidth > 0
    );
    const aComplete = Boolean(
      afterImgRef.current &&
        afterImgRef.current.complete &&
        afterImgRef.current.naturalWidth > 0
    );
    setBeforeLoaded(bComplete);
    setAfterLoaded(aComplete);
  }, [beforeUrl, afterUrl, reloadSeed]);

  const effectiveMode = sliderDisabled && viewMode === "slider" ? "side-by-side" : viewMode;

  const zoomIn = () =>
    setZoom((z) => Math.min(3, Math.round((z + 0.25) * 100) / 100));
  const zoomOut = () =>
    setZoom((z) => Math.max(0.5, Math.round((z - 0.25) * 100) / 100));
  const resetZoom = () => setZoom(1);
  const resetSlider = () => setSliderPos(50);

  const aspectDiffers = (() => {
    if (!beforeDimensions || !afterDimensions) return false;
    const r1 = beforeDimensions.width / Math.max(1, beforeDimensions.height);
    const r2 = afterDimensions.width / Math.max(1, afterDimensions.height);
    return Math.abs(r1 - r2) / Math.max(r1, r2) > 0.08;
  })();

  const appendSeed = (url) => {
    if (!url || !reloadSeed) return url;
    const sep = url.includes("?") ? "&" : "?";
    return `${url}${sep}r=${reloadSeed}`;
  };

  const resolvedBefore = appendSeed(beforeUrl);
  const resolvedAfter = appendSeed(afterUrl);

  return (
    <div className="compare-root">
      <div className="compare-controls">
        {!hideModeToggle ? (
          <div className="segmented" role="group" aria-label="Comparison view mode">
            <button
              type="button"
              className={`seg-btn ${effectiveMode === "side-by-side" ? "active" : ""}`}
              onClick={() => setViewMode("side-by-side")}
            >
              <Columns2
                size={13}
                style={{ display: "inline", marginRight: 5, verticalAlign: "-2px" }}
              />
              Side by Side
            </button>
            <button
              type="button"
              className={`seg-btn ${effectiveMode === "slider" ? "active" : ""}`}
              disabled={sliderDisabled}
              aria-disabled={sliderDisabled}
              title={
                sliderDisabled
                  ? sliderDisabledReason ||
                    "Slider disabled because image boundaries do not share the same coordinate system"
                  : "Overlay before/after slider"
              }
              onClick={() => !sliderDisabled && setViewMode("slider")}
            >
              <SlidersHorizontal
                size={13}
                style={{ display: "inline", marginRight: 5, verticalAlign: "-2px" }}
              />
              Before / After Slider
            </button>
          </div>
        ) : (
          <span className="card-subtitle" style={{ marginTop: 0 }}>
            {effectiveMode === "slider"
              ? "Drag divider to compare aligned Original vs. Enhanced"
              : "Independent Side-by-Side Inspection"}
          </span>
        )}

        <div className="compare-controls-right">
          {effectiveMode === "slider" && sliderPos !== 50 && (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={resetSlider}
              title="Reset slider to 50%"
            >
              <RotateCcw size={13} />
              <span>Reset Split (50%)</span>
            </button>
          )}

          <div className="zoom-controls" aria-label="Comparison zoom controls">
            <button
              type="button"
              className="btn btn-secondary btn-icon btn-sm"
              onClick={zoomOut}
              disabled={zoom <= 0.5}
              aria-label="Zoom out comparison"
              title="Zoom out"
            >
              <ZoomOut size={14} />
            </button>
            <span className="badge text-mono" aria-label="Comparison zoom level">
              {Math.round(zoom * 100)}%
            </span>
            <button
              type="button"
              className="btn btn-secondary btn-icon btn-sm"
              onClick={zoomIn}
              disabled={zoom >= 3}
              aria-label="Zoom in comparison"
              title="Zoom in"
            >
              <ZoomIn size={14} />
            </button>
            {zoom !== 1 && (
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={resetZoom}
                title="Reset zoom to 100%"
              >
                Fit
              </button>
            )}
          </div>

          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => setFullViewTarget("enhanced")}
            title="Inspect full-screen with zoom and pan"
          >
            <Maximize2 size={13} />
            <span>Full Screen</span>
          </button>
        </div>
      </div>

      {sliderDisabled && sliderDisabledReason && (
        <div className="compare-alignment-notice" role="note">
          <Info size={14} aria-hidden="true" />
          <span>{sliderDisabledReason}</span>
        </div>
      )}

      {effectiveMode === "side-by-side" ? (
        <div className="compare-side-grid">
          <div className="compare-pane">
            <div className="compare-pane-head">
              <span>{beforeLabel}</span>
              <div style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                {beforeDimensions && (
                  <span className="text-mono">
                    {beforeDimensions.width}&times;{beforeDimensions.height} px
                  </span>
                )}
                <button
                  type="button"
                  className="btn btn-ghost btn-icon btn-sm"
                  onClick={() => setFullViewTarget("original")}
                  aria-label="Open original image full screen"
                  title="Full screen"
                >
                  <Maximize2 size={13} />
                </button>
              </div>
            </div>
            <div className={`compare-scroll ${zoom > 1 ? "zoomed" : ""}`}>
              {beforeError ? (
                <div className="compare-error-box">
                  <AlertCircle size={20} />
                  <span>Could not load original image.</span>
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    onClick={() => setReloadSeed((s) => s + 1)}
                  >
                    <RefreshCw size={13} />
                    <span>Reload</span>
                  </button>
                </div>
              ) : resolvedBefore ? (
                <img
                  ref={beforeImgRef}
                  src={resolvedBefore}
                  alt={beforeLabel}
                  decoding="async"
                  style={{
                    transform: zoom !== 1 ? `scale(${zoom})` : undefined,
                    opacity: beforeLoaded ? 1 : 0,
                  }}
                  onLoad={() => setBeforeLoaded(true)}
                  onError={() => setBeforeError(true)}
                />
              ) : (
                <div className="skeleton" style={{ width: "100%", height: 280 }} aria-label="Loading original image" />
              )}
            </div>
          </div>

          <div className="compare-pane">
            <div className="compare-pane-head">
              <span>{afterLabel}</span>
              <div style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                {afterDimensions && (
                  <span className="text-mono">
                    {afterDimensions.width}&times;{afterDimensions.height} px
                  </span>
                )}
                <button
                  type="button"
                  className="btn btn-ghost btn-icon btn-sm"
                  onClick={() => setFullViewTarget("enhanced")}
                  aria-label="Open enhanced image full screen"
                  title="Full screen"
                >
                  <Maximize2 size={13} />
                </button>
              </div>
            </div>
            <div className={`compare-scroll ${zoom > 1 ? "zoomed" : ""}`}>
              {afterError ? (
                <div className="compare-error-box">
                  <AlertCircle size={20} />
                  <span>Could not load enhanced image.</span>
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    onClick={() => setReloadSeed((s) => s + 1)}
                  >
                    <RefreshCw size={13} />
                    <span>Reload</span>
                  </button>
                </div>
              ) : resolvedAfter ? (
                <img
                  ref={afterImgRef}
                  src={resolvedAfter}
                  alt={afterLabel}
                  decoding="async"
                  style={{
                    transform: zoom !== 1 ? `scale(${zoom})` : undefined,
                    opacity: afterLoaded ? 1 : 0,
                  }}
                  onLoad={() => setAfterLoaded(true)}
                  onError={() => setAfterError(true)}
                />
              ) : (
                <div className="skeleton" style={{ width: "100%", height: 280 }} aria-label="Loading enhanced image" />
              )}
            </div>
          </div>
        </div>
      ) : (
        <div className="slider-viewport-outer">
          {beforeError || afterError ? (
            <div className="compare-error-box">
              <AlertCircle size={20} />
              <span>Failed to load comparison image.</span>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => setReloadSeed((s) => s + 1)}
              >
                <RefreshCw size={13} />
                <span>Reload Images</span>
              </button>
            </div>
          ) : (
            <div className="slider-viewport">
              {(!beforeLoaded || !afterLoaded) && (
                <div
                  className="skeleton"
                  aria-label="Loading comparison images"
                  style={{ position: "absolute", inset: 16, zIndex: 1 }}
                />
              )}

              <div className="slider-layer" aria-hidden="true">
                <img
                  src={resolvedAfter}
                  alt={afterLabel}
                  decoding="async"
                  draggable={false}
                  style={{ transform: zoom !== 1 ? `scale(${zoom})` : undefined }}
                  onLoad={() => setAfterLoaded(true)}
                  onError={() => setAfterError(true)}
                />
              </div>

              <div
                className="slider-layer"
                style={{
                  clipPath: `inset(0 ${100 - sliderPos}% 0 0)`,
                  zIndex: 2,
                }}
                aria-hidden="true"
              >
                <img
                  src={resolvedBefore}
                  alt={beforeLabel}
                  decoding="async"
                  draggable={false}
                  style={{ transform: zoom !== 1 ? `scale(${zoom})` : undefined }}
                  onLoad={() => setBeforeLoaded(true)}
                  onError={() => setBeforeError(true)}
                />
              </div>

              <div className="slider-divider" style={{ left: `${sliderPos}%` }}>
                <div className="slider-knob" aria-hidden="true">
                  &harr;
                </div>
              </div>

              <span className="slider-tag left">{beforeLabel}</span>
              <span className="slider-tag right">{afterLabel}</span>

              <input
                type="range"
                min="0"
                max="100"
                value={sliderPos}
                onChange={(e) => setSliderPos(Number(e.target.value))}
                className="slider-input"
                aria-label="Slide to compare original and enhanced image"
                aria-valuetext={`${sliderPos}% original, ${100 - sliderPos}% enhanced`}
              />
            </div>
          )}
        </div>
      )}

      {aspectDiffers && !sliderDisabled && (
        <p className="compare-aspect-note">
          Original ({beforeDimensions.width}&times;{beforeDimensions.height}) and output (
          {afterDimensions.width}&times;{afterDimensions.height}) have different aspect ratios
          &mdash; both are centered at their natural proportions without distortion.
        </p>
      )}

      <FullViewInspector
        open={Boolean(fullViewTarget)}
        initialTarget={fullViewTarget || "enhanced"}
        originalUrl={resolvedBefore}
        enhancedUrl={resolvedAfter}
        originalLabel={beforeLabel}
        enhancedLabel={afterLabel}
        onClose={() => setFullViewTarget(null)}
      />
    </div>
  );
}
