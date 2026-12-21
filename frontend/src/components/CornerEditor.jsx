import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  Check,
  Crop,
  Eye,
  Maximize2,
  RotateCcw,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";

const CORNER_LABELS = ["TL", "TR", "BR", "BL"];
const CORNER_NAMES = ["Top-Left", "Top-Right", "Bottom-Right", "Bottom-Left"];

/**
 * Geometric validation: ensures 4 corners form a strictly convex, non-crossed
 * quadrilateral with positive area and minimum edge lengths.
 */
function cross2d(o, a, b) {
  return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
}

function polygonArea(pts) {
  let sum = 0;
  for (let i = 0; i < 4; i++) {
    const j = (i + 1) % 4;
    sum += pts[i][0] * pts[j][1] - pts[j][0] * pts[i][1];
  }
  return Math.abs(sum) * 0.5;
}

function validateQuad(pts, imgWidth, imgHeight) {
  if (!Array.isArray(pts) || pts.length !== 4) {
    return { valid: false, reason: "Four corner points are required." };
  }

  // Edge length check
  for (let i = 0; i < 4; i++) {
    const p1 = pts[i];
    const p2 = pts[(i + 1) % 4];
    const len = Math.hypot(p2[0] - p1[0], p2[1] - p1[1]);
    if (len < 20) {
      return {
        valid: false,
        reason: "Corners are too close together. Keep edges at least 20 px apart.",
      };
    }
  }

  // Strict convexity & non-crossing check (all 4 consecutive cross products must share the same sign)
  let pos = 0;
  let neg = 0;
  for (let i = 0; i < 4; i++) {
    const z = cross2d(pts[i], pts[(i + 1) % 4], pts[(i + 2) % 4]);
    if (Math.abs(z) < 1e-3) {
      return {
        valid: false,
        reason: "Corners cannot be collinear or form a crossed boundary.",
      };
    }
    if (z > 0) pos++;
    else neg++;
  }
  if (pos > 0 && neg > 0) {
    return {
      valid: false,
      reason: "Invalid boundary: corners cannot cross or form a concave shape.",
    };
  }

  // Minimum area check (at least 0.5% of image area)
  const totalArea = Math.max(1, imgWidth * imgHeight);
  if (polygonArea(pts) < totalArea * 0.005) {
    return {
      valid: false,
      reason: "Selected crop area is too small.",
    };
  }

  return { valid: true, reason: "" };
}

function estimateOutputSize(pts) {
  if (!Array.isArray(pts) || pts.length !== 4) return { width: 0, height: 0 };
  const [tl, tr, br, bl] = pts;
  const w = Math.max(
    1,
    Math.round(Math.max(Math.hypot(br[0] - bl[0], br[1] - bl[1]), Math.hypot(tr[0] - tl[0], tr[1] - tl[1])))
  );
  const h = Math.max(
    1,
    Math.round(Math.max(Math.hypot(tr[0] - br[0], tr[1] - br[1]), Math.hypot(tl[0] - bl[0], tl[1] - bl[1])))
  );
  return { width: w, height: h };
}

/**
 * Solves 8x8 linear system Ax = b via Gaussian elimination with partial pivoting
 * to compute the 3x3 homography mapping destination rectangle -> source quad.
 */
function solveHomography(dstPts, srcPts) {
  const A = [];
  const b = [];
  for (let i = 0; i < 4; i++) {
    const [x, y] = dstPts[i];
    const [u, v] = srcPts[i];
    A.push([x, y, 1, 0, 0, 0, -u * x, -u * y]);
    b.push(u);
    A.push([0, 0, 0, x, y, 1, -v * x, -v * y]);
    b.push(v);
  }

  const n = 8;
  for (let col = 0; col < n; col++) {
    let pivot = col;
    for (let row = col + 1; row < n; row++) {
      if (Math.abs(A[row][col]) > Math.abs(A[pivot][col])) pivot = row;
    }
    if (Math.abs(A[pivot][col]) < 1e-10) return null;
    [A[col], A[pivot]] = [A[pivot], A[col]];
    [b[col], b[pivot]] = [b[pivot], b[col]];

    const div = A[col][col];
    for (let k = col; k < n; k++) A[col][k] /= div;
    b[col] /= div;

    for (let row = 0; row < n; row++) {
      if (row === col) continue;
      const factor = A[row][col];
      for (let k = col; k < n; k++) A[row][k] -= factor * A[col][k];
      b[row] -= factor * b[col];
    }
  }
  return [b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7], 1];
}

function renderWarpedPreview(imgEl, corners, targetCanvas) {
  if (!imgEl || !targetCanvas || !imgEl.naturalWidth || !corners || corners.length !== 4) {
    return;
  }

  const outSize = estimateOutputSize(corners);
  const maxPreview = 440;
  const scale = Math.min(1, maxPreview / Math.max(outSize.width, outSize.height));
  const pw = Math.max(1, Math.round(outSize.width * scale));
  const ph = Math.max(1, Math.round(outSize.height * scale));

  // Read source pixels from an offscreen canvas (capped for speed)
  const srcMax = 1000;
  const srcScale = Math.min(1, srcMax / Math.max(imgEl.naturalWidth, imgEl.naturalHeight));
  const sw = Math.max(1, Math.round(imgEl.naturalWidth * srcScale));
  const sh = Math.max(1, Math.round(imgEl.naturalHeight * srcScale));

  const off = document.createElement("canvas");
  off.width = sw;
  off.height = sh;
  const offCtx = off.getContext("2d");
  offCtx.drawImage(imgEl, 0, 0, sw, sh);
  const srcData = offCtx.getImageData(0, 0, sw, sh).data;

  const scaledSrcPts = corners.map(([x, y]) => [x * srcScale, y * srcScale]);
  const dstPts = [
    [0, 0],
    [pw - 1, 0],
    [pw - 1, ph - 1],
    [0, ph - 1],
  ];
  const H = solveHomography(dstPts, scaledSrcPts);
  if (!H) return;

  targetCanvas.width = pw;
  targetCanvas.height = ph;
  const ctx = targetCanvas.getContext("2d");
  const outImg = ctx.createImageData(pw, ph);
  const dst = outImg.data;

  const [h0, h1, h2, h3, h4, h5, h6, h7] = H;
  for (let y = 0; y < ph; y++) {
    for (let x = 0; x < pw; x++) {
      const denom = h6 * x + h7 * y + 1;
      const sx = (h0 * x + h1 * y + h2) / denom;
      const sy = (h3 * x + h4 * y + h5) / denom;
      const di = (y * pw + x) * 4;
      const ix = Math.round(sx);
      const iy = Math.round(sy);
      if (ix >= 0 && ix < sw && iy >= 0 && iy < sh) {
        const si = (iy * sw + ix) * 4;
        dst[di] = srcData[si];
        dst[di + 1] = srcData[si + 1];
        dst[di + 2] = srcData[si + 2];
        dst[di + 3] = 255;
      } else {
        dst[di] = 24;
        dst[di + 1] = 30;
        dst[di + 2] = 41;
        dst[di + 3] = 255;
      }
    }
  }
  ctx.putImageData(outImg, 0, 0);
}

/**
 * Reusable interactive 4-corner manual boundary editor.
 * Includes independent corner dragging, keyboard nudging, zoom, reset,
 * convex/non-crossing quad validation, real homography crop preview, and confirm/cancel.
 */
export default function CornerEditor({
  imageUrl,
  imgWidth,
  imgHeight,
  corners = [],
  autoCorners = [],
  autoDetected = false,
  cropEnabled = true,
  isProcessing = false,
  onCornersChange,
  onResetCorners,
  onToggleCrop,
  onConfirm,
  onCancel,
}) {
  const imgRef = useRef(null);
  const previewCanvasRef = useRef(null);
  const baseWidthRef = useRef(0);
  const activeDragRef = useRef(null);
  const dragRafRef = useRef(null);
  const latestCornersRef = useRef(corners);
  latestCornersRef.current = corners;

  const [displaySize, setDisplaySize] = useState({ width: 0, height: 0 });
  const [zoom, setZoom] = useState(1);
  const [focusedCorner, setFocusedCorner] = useState(null);
  const [showPreview, setShowPreview] = useState(false);
  const [dragWarning, setDragWarning] = useState("");

  useEffect(() => {
    return () => {
      if (dragRafRef.current) cancelAnimationFrame(dragRafRef.current);
    };
  }, []);

  const measureImage = useCallback(() => {
    const img = imgRef.current;
    if (!img) return;
    const rect = img.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0) {
      if (zoom === 1) baseWidthRef.current = rect.width;
      setDisplaySize({ width: rect.width, height: rect.height });
    }
  }, [zoom]);

  useEffect(() => {
    setZoom(1);
    baseWidthRef.current = 0;
    setShowPreview(false);
    setDragWarning("");
  }, [imageUrl]);

  useEffect(() => {
    measureImage();
    const img = imgRef.current;
    if (!img || typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", measureImage);
      return () => window.removeEventListener("resize", measureImage);
    }
    const observer = new ResizeObserver(measureImage);
    observer.observe(img);
    window.addEventListener("resize", measureImage);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", measureImage);
    };
  }, [measureImage, imageUrl]);

  useEffect(() => {
    const raf = requestAnimationFrame(measureImage);
    return () => cancelAnimationFrame(raf);
  }, [zoom, measureImage]);

  const quadCheck = useMemo(
    () => (cropEnabled ? validateQuad(corners, imgWidth, imgHeight) : { valid: true, reason: "" }),
    [corners, cropEnabled, imgWidth, imgHeight]
  );

  const isManuallyAdjusted = useMemo(() => {
    if (!autoCorners || autoCorners.length !== 4 || corners.length !== 4) return false;
    return corners.some(
      (pt, i) =>
        Math.abs(pt[0] - autoCorners[i][0]) > 0.5 ||
        Math.abs(pt[1] - autoCorners[i][1]) > 0.5
    );
  }, [autoCorners, corners]);

  const estimatedDims = useMemo(() => estimateOutputSize(corners), [corners]);

  // Re-render live perspective crop preview whenever open & corners change
  useEffect(() => {
    if (!showPreview || !cropEnabled || !quadCheck.valid) return;
    const raf = requestAnimationFrame(() => {
      renderWarpedPreview(imgRef.current, corners, previewCanvasRef.current);
    });
    return () => cancelAnimationFrame(raf);
  }, [showPreview, cropEnabled, quadCheck.valid, corners]);

  const imageToDisplay = (pt) => {
    if (!imgWidth || !imgHeight || !displaySize.width || !displaySize.height) {
      return [0, 0];
    }
    return [
      (pt[0] / imgWidth) * displaySize.width,
      (pt[1] / imgHeight) * displaySize.height,
    ];
  };

  const clientToImage = (clientX, clientY) => {
    const img = imgRef.current;
    if (!img || !imgWidth || !imgHeight) return [0, 0];
    const rect = img.getBoundingClientRect();
    const x = Math.max(0, Math.min(rect.width, clientX - rect.left));
    const y = Math.max(0, Math.min(rect.height, clientY - rect.top));
    return [
      Math.round((x / rect.width) * imgWidth * 10) / 10,
      Math.round((y / rect.height) * imgHeight * 10) / 10,
    ];
  };

  const applyProposedCorner = (index, updatedPt) => {
    const candidate = latestCornersRef.current.map((pt, i) =>
      i === index ? updatedPt : pt
    );
    const check = validateQuad(candidate, imgWidth, imgHeight);
    if (!check.valid) {
      setDragWarning(check.reason);
      return;
    }
    setDragWarning("");
    onCornersChange?.(candidate);
  };

  const handlePointerDown = (index) => (e) => {
    if (isProcessing) return;
    e.preventDefault();
    activeDragRef.current = index;
    setFocusedCorner(index);
    setDragWarning("");
    e.currentTarget.setPointerCapture(e.pointerId);
  };

  const handlePointerMove = (e) => {
    if (activeDragRef.current === null || isProcessing) return;
    const idx = activeDragRef.current;
    const clientX = e.clientX;
    const clientY = e.clientY;
    if (dragRafRef.current) cancelAnimationFrame(dragRafRef.current);
    dragRafRef.current = requestAnimationFrame(() => {
      dragRafRef.current = null;
      applyProposedCorner(idx, clientToImage(clientX, clientY));
    });
  };

  const handlePointerUp = () => {
    if (dragRafRef.current) {
      cancelAnimationFrame(dragRafRef.current);
      dragRafRef.current = null;
    }
    activeDragRef.current = null;
  };

  const handleKeyDown = (index) => (e) => {
    if (isProcessing || !corners[index]) return;
    if (e.key === "Escape") {
      e.currentTarget.blur();
      return;
    }

    const step = e.shiftKey ? 10 : 1;
    let dx = 0;
    let dy = 0;
    if (e.key === "ArrowLeft") dx = -step;
    else if (e.key === "ArrowRight") dx = step;
    else if (e.key === "ArrowUp") dy = -step;
    else if (e.key === "ArrowDown") dy = step;
    else return;

    e.preventDefault();
    const [cx, cy] = corners[index];
    const nx = Math.round(Math.max(0, Math.min(imgWidth, cx + dx)) * 10) / 10;
    const ny = Math.round(Math.max(0, Math.min(imgHeight, cy + dy)) * 10) / 10;
    applyProposedCorner(index, [nx, ny]);
  };

  const zoomIn = () => setZoom((z) => Math.min(2.5, Math.round((z + 0.25) * 100) / 100));
  const zoomOut = () => setZoom((z) => Math.max(0.5, Math.round((z - 0.25) * 100) / 100));
  const resetZoom = () => setZoom(1);

  const hasValidCorners = Array.isArray(corners) && corners.length === 4;
  const displayPts = hasValidCorners ? corners.map(imageToDisplay) : [];
  const polyPointsStr = displayPts.map((p) => `${p[0]},${p[1]}`).join(" ");

  const imgStyle =
    zoom === 1 || !baseWidthRef.current
      ? undefined
      : {
          width: `${Math.round(baseWidthRef.current * zoom)}px`,
          maxWidth: "none",
          maxHeight: "none",
          height: "auto",
        };

  return (
    <section className="editor-card" aria-label="Document boundary editor">
      {/* Top Editing Toolbar */}
      <div className="editor-top-toolbar">
        <div className="editor-toolbar-group">
          {isManuallyAdjusted ? (
            <span className="badge badge-primary">Manually adjusted</span>
          ) : (
            <span className={`badge ${autoDetected ? "badge-success" : "badge-warning"}`}>
              {autoDetected ? "Auto-detected" : "Manual fallback"}
            </span>
          )}
          <span className={`badge ${cropEnabled ? "badge-primary" : ""}`}>
            {cropEnabled ? "Perspective Crop On" : "Full Image (No Crop)"}
          </span>
        </div>

        <div className="editor-toolbar-group">
          <button
            type="button"
            className="btn btn-secondary btn-icon btn-sm"
            onClick={zoomOut}
            disabled={zoom <= 0.5}
            aria-label="Zoom out canvas"
            title="Zoom out"
          >
            <ZoomOut size={14} />
          </button>
          <span className="badge text-mono" aria-label="Canvas zoom level">
            {Math.round(zoom * 100)}%
          </span>
          <button
            type="button"
            className="btn btn-secondary btn-icon btn-sm"
            onClick={zoomIn}
            disabled={zoom >= 2.5}
            aria-label="Zoom in canvas"
            title="Zoom in"
          >
            <ZoomIn size={14} />
          </button>
          {zoom !== 1 && (
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={resetZoom}
              title="Reset zoom to fit"
            >
              Fit
            </button>
          )}

          {onToggleCrop && (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              disabled={isProcessing}
              onClick={() => onToggleCrop(!cropEnabled)}
            >
              {cropEnabled ? <Maximize2 size={14} /> : <Crop size={14} />}
              <span>{cropEnabled ? "Full Image" : "Enable Crop"}</span>
            </button>
          )}

          {cropEnabled && (
            <button
              type="button"
              className={`btn btn-sm ${showPreview ? "btn-primary" : "btn-secondary"}`}
              disabled={isProcessing || !quadCheck.valid}
              onClick={() => setShowPreview((v) => !v)}
            >
              <Eye size={14} />
              <span>{showPreview ? "Hide Preview" : "Preview Crop"}</span>
            </button>
          )}

          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={isProcessing || !autoCorners.length || !cropEnabled}
            onClick={() => {
              setDragWarning("");
              onResetCorners?.();
            }}
            title="Restore auto-detected corners"
          >
            <RotateCcw size={14} />
            <span>Reset Corners</span>
          </button>
        </div>
      </div>

      {/* Dark Document Lightbox Canvas */}
      <div className="editor-canvas-viewport">
        <div className="crop-wrapper">
          <img
            ref={imgRef}
            src={imageUrl}
            alt="Original document for manual boundary adjustment"
            crossOrigin="anonymous"
            draggable={false}
            style={imgStyle}
            onLoad={measureImage}
          />
          {cropEnabled && hasValidCorners && displaySize.width > 0 && (
            <svg
              className="crop-overlay"
              viewBox={`0 0 ${displaySize.width} ${displaySize.height}`}
              aria-label="Interactive 4-point document boundary"
            >
              <defs>
                <mask id="doculens-crop-mask">
                  <rect width="100%" height="100%" fill="white" />
                  <polygon points={polyPointsStr} fill="black" />
                </mask>
              </defs>
              <rect
                width="100%"
                height="100%"
                fill="var(--canvas-mask)"
                mask="url(#doculens-crop-mask)"
              />
              <polygon
                points={polyPointsStr}
                className={`crop-polygon ${!quadCheck.valid ? "invalid" : ""}`}
              />

              {displayPts.map(([dx, dy], idx) => (
                <g
                  key={CORNER_LABELS[idx]}
                  className={`handle-group ${focusedCorner === idx ? "focused" : ""}`}
                  transform={`translate(${dx}, ${dy})`}
                  tabIndex={0}
                  role="slider"
                  aria-label={`${CORNER_NAMES[idx]} corner (${CORNER_LABELS[idx]}): X ${Math.round(
                    corners[idx][0]
                  )}, Y ${Math.round(corners[idx][1])}`}
                  aria-valuetext={`X ${Math.round(corners[idx][0])}, Y ${Math.round(
                    corners[idx][1]
                  )}`}
                  onFocus={() => setFocusedCorner(idx)}
                  onBlur={() =>
                    setFocusedCorner((cur) => (cur === idx ? null : cur))
                  }
                  onPointerDown={handlePointerDown(idx)}
                  onPointerMove={handlePointerMove}
                  onPointerUp={handlePointerUp}
                  onPointerCancel={handlePointerUp}
                  onKeyDown={handleKeyDown(idx)}
                >
                  <circle className="handle-hit" r="22" />
                  <circle className="handle-dot" r="9" />
                  <text className="handle-label" dy={idx < 2 ? "-14" : "22"}>
                    {CORNER_LABELS[idx]}
                  </text>
                </g>
              ))}
            </svg>
          )}
        </div>
      </div>

      {/* Invalid / Crossed Corner Warning */}
      {(dragWarning || !quadCheck.valid) && (
        <div className="crop-validation-alert" role="alert">
          <AlertCircle size={15} />
          <span>{dragWarning || quadCheck.reason}</span>
        </div>
      )}

      {/* Live Perspective Crop Preview Drawer */}
      {showPreview && cropEnabled && quadCheck.valid && (
        <div className="crop-preview-drawer" aria-label="Perspective crop preview">
          <div className="crop-preview-head">
            <div>
              <strong style={{ fontSize: 13 }}>Perspective Crop Preview</strong>
              <span className="card-subtitle" style={{ marginLeft: 8 }}>
                Estimated output: {estimatedDims.width}&times;{estimatedDims.height} px
              </span>
            </div>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => setShowPreview(false)}
            >
              <X size={14} />
              <span>Close Preview</span>
            </button>
          </div>
          <div className="crop-preview-canvas-wrap">
            <canvas ref={previewCanvasRef} aria-label="Warped document preview" />
          </div>
        </div>
      )}

      {/* Coordinates & Instructions Footer */}
      <div className="editor-canvas-footer">
        <span className="editor-instructions">
          {cropEnabled
            ? "Drag TL, TR, BR, BL handles or Tab + Arrow keys (Shift for 10px) to refine corners."
            : "Perspective crop is off. The entire image will be enhanced."}
        </span>

        {cropEnabled && hasValidCorners && (
          <div className="coords-inline" aria-label="Corner coordinates">
            {corners.map((pt, idx) => (
              <span
                key={CORNER_LABELS[idx]}
                className={`coord-pill ${focusedCorner === idx ? "active-corner" : ""}`}
              >
                {CORNER_LABELS[idx]}: {Math.round(pt[0])}, {Math.round(pt[1])}
              </span>
            ))}
          </div>
        )}
      </div>

      {/* Confirm / Cancel Manual Adjustment Bar */}
      {(onConfirm || onCancel) && (
        <div className="editor-confirm-bar">
          <span className="card-subtitle" style={{ marginTop: 0 }}>
            {isManuallyAdjusted
              ? "Manual corner coordinates will be applied to the OpenCV perspective warp."
              : "Using automatically detected document corners."}
          </span>
          <div style={{ display: "inline-flex", gap: 8, flexWrap: "wrap" }}>
            {onCancel && (
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                disabled={isProcessing}
                onClick={onCancel}
              >
                <X size={14} />
                <span>Cancel</span>
              </button>
            )}
            {onConfirm && (
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={isProcessing || !quadCheck.valid}
                onClick={onConfirm}
              >
                <Check size={14} />
                <span>Confirm &amp; Enhance</span>
              </button>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
