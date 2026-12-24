import React, { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  Info,
  Maximize2,
  RefreshCw,
  RotateCcw,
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
 * Aspect-ratio-safe Side-by-Side Before/After Image Comparison component.
 * Provides independent Side-by-Side viewing with natural aspect-ratio preservation
 * (`object-fit: contain`), zoom controls, and Full-Screen inspection.
 */
export default function ImageComparison({
  beforeUrl,
  afterUrl,
  beforeLabel = "Original",
  afterLabel = "Enhanced",
  beforeDimensions = null,
  afterDimensions = null,
  alignmentNote = "",
}) {
  const [zoom, setZoom] = useState(1);
  const [sliderPct, setSliderPct] = useState(50);
  const [dragging, setDragging] = useState(false);
  const [beforeError, setBeforeError] = useState(false);
  const [afterError, setAfterError] = useState(false);
  const [beforeLoaded, setBeforeLoaded] = useState(false);
  const [afterLoaded, setAfterLoaded] = useState(false);
  const [reloadSeed, setReloadSeed] = useState(0);
  const [fullViewTarget, setFullViewTarget] = useState(null); // null | "original" | "enhanced"
  const beforeImgRef = useRef(null);
  const afterImgRef = useRef(null);
  const sliderBoxRef = useRef(null);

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

  const zoomIn = () =>
    setZoom((z) => Math.min(3, Math.round((z + 0.25) * 100) / 100));
  const zoomOut = () =>
    setZoom((z) => Math.max(0.5, Math.round((z - 0.25) * 100) / 100));
  const resetZoom = () => setZoom(1);

  const aspectDiffers = (() => {
    if (!beforeDimensions || !afterDimensions) return false;
    const r1 = beforeDimensions.width / Math.max(1, beforeDimensions.height);
    const r2 = afterDimensions.width / Math.max(1, afterDimensions.height);
    return Math.abs(r1 - r2) / Math.max(r1, r2) > 0.08;
  })();

  const appendSeed = (url) => {
    if (!url || !reloadSeed) return url;
    if (url.startsWith("blob:") || url.startsWith("data:")) return url;
    const sep = url.includes("?") ? "&" : "?";
    return `${url}${sep}r=${reloadSeed}`;
  };

  const resolvedBefore = appendSeed(beforeUrl);
  const resolvedAfter = appendSeed(afterUrl);

  const updateSliderFromClientX = (clientX) => {
    const box = sliderBoxRef.current;
    if (!box) return;
    const rect = box.getBoundingClientRect();
    if (rect.width <= 0) return;
    const pct = ((clientX - rect.left) / rect.width) * 100;
    setSliderPct(Math.max(0, Math.min(100, Math.round(pct * 10) / 10)));
  };

  useEffect(() => {
    if (!dragging) return undefined;
    const onMove = (e) => {
      const clientX = e.touches ? e.touches[0].clientX : e.clientX;
      updateSliderFromClientX(clientX);
    };
    const onUp = () => setDragging(false);
    window.addEventListener("mousemove", onMove);
    window.addEventListener("touchmove", onMove, { passive: true });
    window.addEventListener("mouseup", onUp);
    window.addEventListener("touchend", onUp);
    return () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("touchmove", onMove);
      window.removeEventListener("mouseup", onUp);
      window.removeEventListener("touchend", onUp);
    };
  }, [dragging]);

  return (
    <div className="compare-root">
      <div className="compare-controls">
        <span className="card-subtitle" style={{ marginTop: 0 }}>
          Drag slider to compare {beforeLabel} &amp; {afterLabel} ({Math.round(sliderPct)}%)
        </span>

        <div className="compare-controls-right">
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

      {alignmentNote && (
        <div className="compare-alignment-notice" role="note">
          <Info size={14} aria-hidden="true" />
          <span>{alignmentNote}</span>
        </div>
      )}

      {beforeError || afterError ? (
        <div className="compare-error-box">
          <AlertCircle size={20} />
          <span>Could not load comparison images.</span>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => setReloadSeed((s) => s + 1)}
          >
            <RefreshCw size={13} />
            <span>Reload</span>
          </button>
        </div>
      ) : (
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            width: "100%",
          }}
        >
          <div
            ref={sliderBoxRef}
            onMouseDown={(e) => {
              setDragging(true);
              updateSliderFromClientX(e.clientX);
            }}
            onTouchStart={(e) => {
              setDragging(true);
              if (e.touches?.[0]) updateSliderFromClientX(e.touches[0].clientX);
            }}
            style={{
              position: "relative",
              display: "inline-block",
              maxWidth: "100%",
              overflow: "hidden",
              borderRadius: 12,
              border: "1px solid var(--border-subtle, #e2e8f0)",
              background: "var(--bg-subtle, #f8fafc)",
              cursor: dragging ? "grabbing" : "ew-resize",
              userSelect: "none",
              lineHeight: 0,
            }}
            aria-label="Before and after comparison slider"
          >
            {/* Base layer: Enhanced (After) — defines exact box width & height */}
            {resolvedAfter ? (
              <img
                ref={afterImgRef}
                src={resolvedAfter}
                alt={afterLabel}
                decoding="async"
                draggable={false}
                style={{
                  maxWidth: "100%",
                  maxHeight: 580,
                  width: "auto",
                  height: "auto",
                  display: "block",
                  transform: zoom !== 1 ? `scale(${zoom})` : undefined,
                  opacity: afterLoaded ? 1 : 0,
                }}
                onLoad={() => setAfterLoaded(true)}
                onError={() => setAfterError(true)}
              />
            ) : (
              <div className="skeleton" style={{ width: 320, height: 360 }} />
            )}

            {/* Top clipped layer: Original (Before) — stretched/fitted to exact same image box */}
            {resolvedBefore && (
              <div
                style={{
                  position: "absolute",
                  inset: 0,
                  clipPath: `inset(0 ${100 - sliderPct}% 0 0)`,
                  pointerEvents: "none",
                }}
              >
                <img
                  ref={beforeImgRef}
                  src={resolvedBefore}
                  alt={beforeLabel}
                  decoding="async"
                  draggable={false}
                  style={{
                    width: "100%",
                    height: "100%",
                    objectFit: "contain",
                    display: "block",
                    transform: zoom !== 1 ? `scale(${zoom})` : undefined,
                    opacity: beforeLoaded ? 1 : 0,
                  }}
                  onLoad={() => setBeforeLoaded(true)}
                  onError={() => setBeforeError(true)}
                />
              </div>
            )}

            {/* Corner Labels matching Before / After reference */}
            <span
              style={{
                position: "absolute",
                top: 12,
                left: 12,
                padding: "4px 12px",
                borderRadius: 999,
                fontSize: 12,
                fontWeight: 600,
                lineHeight: 1.3,
                pointerEvents: "none",
                background: "rgba(24, 24, 27, 0.72)",
                color: "#ffffff",
                backdropFilter: "blur(6px)",
              }}
            >
              {beforeLabel}
            </span>
            <span
              style={{
                position: "absolute",
                top: 12,
                right: 12,
                padding: "4px 12px",
                borderRadius: 999,
                fontSize: 12,
                fontWeight: 600,
                lineHeight: 1.3,
                pointerEvents: "none",
                background: "rgba(24, 24, 27, 0.72)",
                color: "#ffffff",
                backdropFilter: "blur(6px)",
              }}
            >
              {afterLabel}
            </span>

            {/* White Vertical Divider Line + Circular Handle */}
            <div
              style={{
                position: "absolute",
                top: 0,
                bottom: 0,
                left: `${sliderPct}%`,
                width: 2.5,
                background: "#ffffff",
                boxShadow: "0 0 10px rgba(0, 0, 0, 0.45)",
                pointerEvents: "none",
                transform: "translateX(-1.25px)",
              }}
            >
              <div
                style={{
                  position: "absolute",
                  top: "50%",
                  left: "50%",
                  transform: "translate(-50%, -50%)",
                  width: 34,
                  height: 34,
                  borderRadius: "50%",
                  background: "#ffffff",
                  color: "#18181b",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  fontWeight: 700,
                  fontSize: 12,
                  letterSpacing: 1,
                  boxShadow: "0 2px 10px rgba(0, 0, 0, 0.35)",
                }}
              >
                ◀▶
              </div>
            </div>
          </div>

          {/* Accessible Range Control matched to image width */}
          <input
            type="range"
            min={0}
            max={100}
            step={0.5}
            value={sliderPct}
            onChange={(e) => setSliderPct(Number(e.target.value))}
            aria-label="Comparison slider position"
            style={{
              width: sliderBoxRef.current?.offsetWidth ? `${sliderBoxRef.current.offsetWidth}px` : "320px",
              maxWidth: "100%",
              marginTop: 10,
              accentColor: "#2563eb",
            }}
          />
        </div>
      )}

      {aspectDiffers && (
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
