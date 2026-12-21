import React, { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  Columns2,
  Eye,
  Layers,
  Loader2,
  Maximize2,
  RefreshCw,
  RotateCcw,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { useAuthenticatedImage } from "../hooks/useAuthenticatedImage.js";
import ImageComparison from "./ImageComparison.jsx";

function IntermediateStageCard({
  job,
  stage,
  seed,
  hasLoadError,
  onMarkError,
  onRetry,
  onInspect,
}) {
  const cacheKey = `${job.run_version}_${seed}`;
  const { url: imgUrl, error: hookError } = useAuthenticatedImage(
    job,
    stage.image_stage_id,
    cacheKey
  );
  const effectiveError = hasLoadError || Boolean(hookError);
  const isShared = stage.timing === "shared" && stage.group;

  return (
    <article className="intermediate-card">
      <div
        className="intermediate-img-wrap"
        role="button"
        tabIndex={0}
        aria-label={`Enlarge Stage ${stage.number}: ${stage.name}`}
        onClick={() => !effectiveError && imgUrl && onInspect(stage, "single")}
        onKeyDown={(e) => {
          if ((e.key === "Enter" || e.key === " ") && !effectiveError && imgUrl) {
            e.preventDefault();
            onInspect(stage, "single");
          }
        }}
      >
        <span className="intermediate-stage-pill">Stage {stage.number}</span>

        {effectiveError ? (
          <div
            className="intermediate-img-error"
            onClick={(e) => e.stopPropagation()}
          >
            <AlertCircle size={20} />
            <span>Failed to load stage image.</span>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => onRetry(stage.id)}
            >
              <RefreshCw size={12} />
              <span>Reload</span>
            </button>
          </div>
        ) : imgUrl ? (
          <img
            src={imgUrl}
            alt={`Stage ${stage.number}: ${stage.name}`}
            loading="lazy"
            decoding="async"
            onError={() => onMarkError(stage.id)}
          />
        ) : (
          <div className="skeleton" style={{ width: "100%", height: "100%" }} />
        )}
      </div>

      <div className="intermediate-body">
        <div className="intermediate-head">
          <span className="intermediate-title">{stage.name}</span>
          <span className="badge badge-success">{stage.status}</span>
        </div>

        <p className="intermediate-desc">{stage.description}</p>

        {isShared && (
          <div className="intermediate-shared-tag">
            <Layers size={11} />
            <span>Shared pass: {stage.group.label}</span>
          </div>
        )}

        <div className="intermediate-footer">
          <span>
            {stage.dimensions
              ? `${stage.dimensions.width} × ${stage.dimensions.height} px`
              : "—"}
          </span>
          <div style={{ display: "inline-flex", gap: 4 }}>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              disabled={effectiveError || !imgUrl}
              onClick={() => onInspect(stage, "single")}
              title="Enlarge image"
            >
              <Maximize2 size={13} />
              <span>Enlarge</span>
            </button>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              disabled={effectiveError || !imgUrl}
              onClick={() => onInspect(stage, "compare")}
              title="Compare with original"
            >
              <Columns2 size={13} />
              <span>Compare</span>
            </button>
          </div>
        </div>
      </div>
    </article>
  );
}

function IntermediateResults({ job, originalUrl }) {
  const [inspectedStage, setInspectedStage] = useState(null);
  const [modalMode, setModalMode] = useState("single"); // single | compare
  const [modalZoom, setModalZoom] = useState(1);
  const [failedImages, setFailedImages] = useState({});
  const [reloadSeeds, setReloadSeeds] = useState({});
  const modalCardRef = useRef(null);
  const closeBtnRef = useRef(null);
  const previousFocusRef = useRef(null);

  // Reset image error states when switching job or run_version
  useEffect(() => {
    setFailedImages({});
    setReloadSeeds({});
    setInspectedStage(null);
  }, [job?.job_id, job?.run_version]);

  // Accessible dialog focus management: trap Tab inside modal, close on Escape, restore focus
  useEffect(() => {
    if (!inspectedStage) return undefined;
    previousFocusRef.current = document.activeElement;
    closeBtnRef.current?.focus();

    const onKeyDown = (e) => {
      if (e.key === "Escape") {
        setInspectedStage(null);
        return;
      }
      if (e.key === "Tab" && modalCardRef.current) {
        const focusable = modalCardRef.current.querySelectorAll(
          'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])'
        );
        if (!focusable.length) return;
        const first = focusable[0];
        const last = focusable[focusable.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      if (previousFocusRef.current && typeof previousFocusRef.current.focus === "function") {
        previousFocusRef.current.focus();
      }
    };
  }, [inspectedStage]);

  const inspectedSeed = inspectedStage ? reloadSeeds[inspectedStage.id] || 0 : 0;
  const { url: inspectedStageUrl } = useAuthenticatedImage(
    inspectedStage ? job : null,
    inspectedStage?.image_stage_id || null,
    inspectedStage && job ? `${job.run_version}_${inspectedSeed}` : ""
  );

  if (!job || !job.stages) return null;

  // Genuine intermediate outputs reported as completed by Flask (distinct from Final Result)
  const readyIntermediates = job.stages.filter(
    (s) =>
      s.status === "completed" &&
      s.image_stage_id &&
      s.image_stage_id !== "original" &&
      s.image_stage_id !== "final"
  );

  const isProcessing = job.status === "queued" || job.status === "processing";
  if (readyIntermediates.length === 0 && !isProcessing) return null;

  const openInspector = (stage, mode = "single") => {
    setModalMode(mode);
    setModalZoom(1);
    setInspectedStage(stage);
  };

  const retryLoadImage = (stageId) => {
    setFailedImages((prev) => ({ ...prev, [stageId]: false }));
    setReloadSeeds((prev) => ({ ...prev, [stageId]: (prev[stageId] || 0) + 1 }));
  };

  return (
    <section className="card" aria-label="Intermediate processing results">
      <div className="card-header">
        <div>
          <h2 className="card-title">
            <Layers size={19} />
            <span>Stage-by-Stage Visual Outputs</span>
          </h2>
          <p className="card-subtitle">
            See how your document transforms at each step. Click any output to enlarge or compare against the original.
          </p>
        </div>

        <span className={`badge ${isProcessing ? "badge-primary" : "badge-success"}`}>
          {readyIntermediates.length} stage output{readyIntermediates.length === 1 ? "" : "s"}
        </span>
      </div>

      {isProcessing && (
        <div className="intermediate-live-banner" role="status" aria-live="polite">
          <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
            <Loader2 size={15} className="spin" />
            <span>
              Generating intermediate outputs in real time… ({readyIntermediates.length} ready so far)
            </span>
          </span>
          <span className="badge badge-primary">{job.progress}%</span>
        </div>
      )}

      {readyIntermediates.length === 0 ? (
        <div className="empty-state">
          <div className="empty-state-title">Waiting for first OpenCV output…</div>
          <p>Each intermediate stage image will appear here the moment it finishes.</p>
        </div>
      ) : (
        <div className="intermediate-grid">
          {readyIntermediates.map((stage) => (
            <IntermediateStageCard
              key={stage.id}
              job={job}
              stage={stage}
              seed={reloadSeeds[stage.id] || 0}
              hasLoadError={Boolean(failedImages[stage.id])}
              onMarkError={(stageId) =>
                setFailedImages((prev) => ({ ...prev, [stageId]: true }))
              }
              onRetry={retryLoadImage}
              onInspect={openInspector}
            />
          ))}
        </div>
      )}

      {/* Inspection & Comparison Modal */}
      {inspectedStage && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label={`Inspect Stage ${inspectedStage.number}: ${inspectedStage.name}`}
          onClick={() => setInspectedStage(null)}
        >
          <div
            ref={modalCardRef}
            className="modal-card"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="card-header">
              <div>
                <h3 className="card-title">
                  Stage {inspectedStage.number}: {inspectedStage.name}
                </h3>
                <p className="card-subtitle">
                  {inspectedStage.description}
                  {inspectedStage.dimensions && (
                    <>
                      {" "}
                      &bull; {inspectedStage.dimensions.width}&times;
                      {inspectedStage.dimensions.height} px
                    </>
                  )}
                </p>
              </div>
              <button
                ref={closeBtnRef}
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => setInspectedStage(null)}
              >
                <X size={15} />
                <span>Close</span>
              </button>
            </div>

            <div className="inspect-toolbar">
              <div className="segmented" role="group" aria-label="Inspection view mode">
                <button
                  type="button"
                  className={`seg-btn ${modalMode === "single" ? "active" : ""}`}
                  onClick={() => setModalMode("single")}
                >
                  <Eye size={13} style={{ display: "inline", marginRight: 5, verticalAlign: "-2px" }} />
                  Enlarged View
                </button>
                <button
                  type="button"
                  className={`seg-btn ${modalMode === "compare" ? "active" : ""}`}
                  onClick={() => setModalMode("compare")}
                >
                  <Columns2 size={13} style={{ display: "inline", marginRight: 5, verticalAlign: "-2px" }} />
                  Compare with Original
                </button>
              </div>

              {modalMode === "single" && (
                <div className="zoom-controls">
                  <button
                    type="button"
                    className="btn btn-secondary btn-icon btn-sm"
                    onClick={() =>
                      setModalZoom((z) => Math.max(0.5, Math.round((z - 0.25) * 100) / 100))
                    }
                    aria-label="Zoom out preview"
                  >
                    <ZoomOut size={14} />
                  </button>
                  <span className="badge text-mono">{Math.round(modalZoom * 100)}%</span>
                  <button
                    type="button"
                    className="btn btn-secondary btn-icon btn-sm"
                    onClick={() =>
                      setModalZoom((z) => Math.min(3, Math.round((z + 0.25) * 100) / 100))
                    }
                    aria-label="Zoom in preview"
                  >
                    <ZoomIn size={14} />
                  </button>
                  {modalZoom !== 1 && (
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      onClick={() => setModalZoom(1)}
                    >
                      <RotateCcw size={13} />
                      <span>Reset</span>
                    </button>
                  )}
                </div>
              )}
            </div>

            {modalMode === "single" ? (
              <div className="inspect-single-frame">
                {inspectedStageUrl && (
                  <img
                    src={inspectedStageUrl}
                    alt={`Stage ${inspectedStage.number}: ${inspectedStage.name}`}
                    style={{ transform: `scale(${modalZoom})` }}
                  />
                )}
              </div>
            ) : (
              <ImageComparison
                beforeUrl={originalUrl}
                afterUrl={inspectedStageUrl || ""}
                beforeLabel="Original (Untouched)"
                afterLabel={`Stage ${inspectedStage.number}: ${inspectedStage.name}`}
                defaultView="side-by-side"
              />
            )}
          </div>
        </div>
      )}
    </section>
  );
}

export default React.memo(IntermediateResults);
