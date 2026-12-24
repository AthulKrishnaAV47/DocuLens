import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Clock,
  Layers,
  Loader2,
  Maximize2,
  MinusCircle,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  SkipForward,
  Workflow,
} from "lucide-react";
import { useAuthenticatedImage } from "../hooks/useAuthenticatedImage.js";
import { StageStatusIcon } from "./ProcessingStage.jsx";
import { FullViewInspector } from "./ImageComparison.jsx";

/**
 * Maximum brief settle delay (ms) when transitioning from live background
 * processing to the final result (never applied when viewing history).
 */
export const TRANSITION_MAX_MS = 1500;

const PRESET_NAMES = {
  color_scan: "Color Scan",
  bw_crisp: "Crisp B&W",
  original: "Original",
};

/**
 * Honest, plain-language explanations strictly grounded in
 * backend/pipeline_runner.py's actual OpenCV operations.
 */
function getStageNarrative(stage, job) {
  const preset = job?.preset || "color_scan";
  const isCropped = Boolean(job?.cropped);
  const id = stage?.id;

  switch (id) {
    case "upload":
      return {
        what: "Your original document photo was validated for format, file size, and safe pixel dimensions, then saved untouched.",
        why: "Keeping an unaltered master copy ensures you can re-crop, switch presets, or compare against the original at any time.",
        changed: "Baseline input image established for all downstream OpenCV stages.",
      };
    case "analysis":
      return {
        what: "OpenCV measured image sharpness (Laplacian variance), tonal contrast, glare ratio, and average brightness.",
        why: "Objective quality metrics verify capture clarity and document capture conditions without guessing.",
        changed: "Image pixels remain untouched; diagnostic quality metrics were recorded for this document.",
      };
    case "grayscale_blurred":
      return {
        what: "Converted the image to Lab luminance, suppressed fine text strokes morphologically, and applied Gaussian smoothing.",
        why: "Smoothing away text and paper grain prevents internal words from being mistaken for outer page edges.",
        changed: "Color and fine text detail were simplified into a clean luminance surface ready for edge detection.",
      };
    case "edge_map":
      return {
        what: "Computed multi-cue Lab gradients, Canny edge contours, Otsu thresholding, and a foreground segmentation mask.",
        why: "Combining multiple edge and foreground cues reliably separates the paper sheet from desk backgrounds and shadows.",
        changed: "The smoothed luminance image became a high-contrast binary edge and foreground mask.",
      };
    case "detected_contour":
      return {
        what: "Identified the 4-corner document polygon (automatic or manually adjusted) and drew the boundary overlay on the original photo.",
        why: "Visualizing the exact 4-point quadrilateral confirms which region of the photo will be straightened.",
        changed: "The active 4-corner document boundary was overlaid onto the original photo for verification.",
      };
    case "warped":
      if (stage.status === "skipped" || !isCropped) {
        return {
          what: "Perspective cropping was skipped because Full Image mode was selected.",
          why: "When a photo is already flat or you want the entire frame preserved, skipping warp avoids trimming edges.",
          changed: "No geometric transformation applied; the full original frame passed directly to enhancement.",
        };
      }
      return {
        what: "Applied a 4-point perspective transform (OpenCV INTER_CUBIC) using the selected corner coordinates.",
        why: "Removes camera tilt and trapezoidal skew so the page looks flat and rectangular like a flatbed scan.",
        changed: "Angled background areas were removed and the document was flattened into a rectangular page.",
      };
    case "illumination_cleanup":
      if (stage.status === "skipped" || preset === "original") {
        return {
          what: "Illumination normalization was skipped because the Original preset preserves native tones.",
          why: "Original mode keeps your photo's natural lighting and colors intact.",
          changed: "Pixel colors and lighting passed through unmodified.",
        };
      }
      if (preset === "bw_crisp") {
        return {
          what: "Applied division-based shadow removal and bilateral smoothing to even out lighting across the page.",
          why: "Uneven shadows cause patchy dark blobs during black-and-white thresholding if not neutralized first.",
          changed: "Shadows and sensor noise were flattened while preserving sharp ink edges.",
        };
      }
      return {
        what: "Normalized per-channel paper illumination and applied bilateral noise filtering.",
        why: "Evens out uneven room lighting and desk shadows while keeping colored ink, stamps, and logos intact.",
        changed: "Uneven lighting gradients and background noise were reduced across the page.",
      };
    case "final":
      if (preset === "bw_crisp") {
        return {
          what: "Applied vectorized Sauvola local adaptive thresholding to produce high-contrast black-and-white text.",
          why: "Local adaptive thresholding keeps fine print crisp and legible across subtle brightness variations.",
          changed: "Cleaned tones were converted into a crisp, high-contrast black-and-white scan.",
        };
      }
      if (preset === "original") {
        return {
          what: "Finalized the document output without applying color or tone enhancement filters.",
          why: "Gives you a clean, straightened copy with completely faithful original colors.",
          changed: "Final export-ready image generated in PNG, JPG, and PDF formats.",
        };
      }
      return {
        what: "Applied Lab soft-knee white-point lift, ink contrast deepening, and subtle chroma cleanup.",
        why: "Produces a bright, clean white paper background while keeping text sharp and colored elements natural.",
        changed: "Paper background brightened and ink contrast deepened into the final polished scan.",
      };
    default:
      return {
        what: stage?.description || "OpenCV processing stage.",
        why: "Part of the sequential traditional computer-vision document pipeline.",
        changed: "Intermediate output generated by the Flask OpenCV backend.",
      };
  }
}

function formatStatusLabel(status) {
  switch (status) {
    case "completed":
      return "Completed";
    case "running":
      return "Running";
    case "skipped":
      return "Skipped";
    case "failed":
      return "Failed";
    default:
      return "Pending";
  }
}

function formatSeconds(ms) {
  const secs = Math.max(0, ms) / 1000;
  return `${secs.toFixed(1)}s`;
}

function PresentationStageSlide({ stage, totalSteps, job, originalUrl, onInspect }) {
  const [imgError, setImgError] = useState(false);
  const [reloadSeed, setReloadSeed] = useState(0);

  useEffect(() => {
    setImgError(false);
    setReloadSeed(0);
  }, [stage?.id, job?.job_id, job?.run_version]);

  const stageImageId =
    stage.status === "completed" && stage.image_stage_id
      ? stage.image_stage_id
      : stage.id === "analysis" && stage.status === "completed"
      ? "original"
      : null;

  const { url: resolvedStageUrl, error: hookError } = useAuthenticatedImage(
    stageImageId ? job : null,
    stageImageId,
    job ? `${job.run_version}_${reloadSeed}` : ""
  );

  const stageImgUrl =
    stageImageId === "original" && originalUrl ? originalUrl : resolvedStageUrl;

  useEffect(() => {
    setImgError(false);
  }, [stageImgUrl]);

  const effectiveImgError = imgError || Boolean(hookError);

  const narrative = useMemo(() => getStageNarrative(stage, job), [stage, job]);
  const isShared = stage.timing === "shared" && stage.group;
  const analysis = stage.id === "analysis" ? job?.initial_analysis : null;

  return (
    <article
      key={`${job.job_id}_${job.run_version}_${stage.id}`}
      className="pres-slide-stage"
      style={{
        animationDuration: "250ms",
      }}
      aria-label={`Step ${stage.number} of ${totalSteps}: ${stage.name}`}
    >
      <div className="pres-step-head">
        <div className="pres-step-title-group">
          <span className="badge badge-primary">
            Step {stage.number} of {totalSteps}
          </span>
          <StageStatusIcon status={stage.status} size={17} />
          <h3 className="pres-step-title">{stage.name}</h3>
        </div>

        <div className="stage-meta-row">
          <span
            className={`badge ${
              stage.status === "completed"
                ? "badge-success"
                : stage.status === "running"
                ? "badge-primary"
                : stage.status === "failed"
                ? "badge-error"
                : ""
            }`}
          >
            {formatStatusLabel(stage.status)}
          </span>

          {stage.dimensions && (
            <span className="badge text-mono">
              {stage.dimensions.width}&times;{stage.dimensions.height} px
            </span>
          )}

          {stage.status === "completed" && stage.elapsed_ms != null && (
            <span
              className="badge text-mono"
              title={
                isShared
                  ? `Single measured OpenCV pass shared across ${stage.group.label}`
                  : "Measured execution duration for this stage"
              }
            >
              {isShared ? (
                <>
                  <Layers size={11} style={{ marginRight: 4 }} />
                  {stage.elapsed_ms} ms (shared: {stage.group.label})
                </>
              ) : (
                `${stage.elapsed_ms} ms`
              )}
            </span>
          )}
        </div>
      </div>

      <div className="pres-step-body">
        {/* Actual Backend Stage Output Image */}
        <div className="pres-step-media">
          {stage.status === "skipped" ? (
            <div className="stage-state-placeholder">
              <MinusCircle size={26} color="var(--color-text-3)" />
              <strong>Stage Skipped</strong>
              <p>{stage.description}</p>
            </div>
          ) : stage.status === "failed" ? (
            <div className="stage-state-placeholder error">
              <AlertCircle size={26} color="var(--color-error)" />
              <strong>Stage Failed</strong>
              <p>{job.error || "Processing failed during this step."}</p>
            </div>
          ) : effectiveImgError ? (
            <div className="stage-state-placeholder error">
              <AlertCircle size={22} color="var(--color-error)" />
              <strong>Could not load stage image</strong>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => {
                  setImgError(false);
                  setReloadSeed((s) => s + 1);
                }}
              >
                <RefreshCw size={13} />
                <span>Reload</span>
              </button>
            </div>
          ) : stageImgUrl ? (
            <>
              <img
                src={stageImgUrl}
                alt={`Step ${stage.number}: ${stage.name}`}
                decoding="async"
                onError={() => setImgError(true)}
              />
              <button
                type="button"
                className="btn btn-secondary btn-sm pres-step-enlarge"
                onClick={() => onInspect(stage, stageImgUrl)}
                aria-label={`Inspect Step ${stage.number}: ${stage.name} full screen`}
              >
                <Maximize2 size={13} />
                <span>Full Screen</span>
              </button>
            </>
          ) : (
            <div className="stage-state-placeholder">
              <Loader2 size={22} className="spin" color="var(--color-primary)" />
              <strong>Loading stage output…</strong>
            </div>
          )}
        </div>

        {/* Structured Details & Real Backend Metrics */}
        <div className="pres-step-details">
          <div className="stage-qa-block">
            <div className="stage-qa-label">What happened?</div>
            <p>{narrative.what}</p>
          </div>

          <div className="stage-qa-block">
            <div className="stage-qa-label">Why is it needed?</div>
            <p>{narrative.why}</p>
          </div>

          <div className="stage-qa-block">
            <div className="stage-qa-label">What changed?</div>
            <p>{narrative.changed}</p>
          </div>

          {analysis && (
            <div
              className="stage-analysis-metrics"
              style={{ borderTop: "none", padding: 0, background: "transparent" }}
              aria-label="Measured OpenCV image quality metrics"
            >
              <div className="stage-metric-chip">
                <span>Resolution</span>
                <strong className="text-mono">
                  {analysis.width}&times;{analysis.height} px
                </strong>
              </div>
              <div className="stage-metric-chip">
                <span>Brightness</span>
                <strong className="text-mono">{analysis.mean_brightness} / 255</strong>
              </div>
              {analysis.raw?.laplacian_var != null && (
                <div className="stage-metric-chip">
                  <span>Sharpness (Laplacian)</span>
                  <strong className="text-mono">
                    {Number(analysis.raw.laplacian_var).toFixed(1)}
                  </strong>
                </div>
              )}
              {analysis.raw?.std_dev != null && (
                <div className="stage-metric-chip">
                  <span>Contrast Std-Dev</span>
                  <strong className="text-mono">
                    {Number(analysis.raw.std_dev).toFixed(1)}
                  </strong>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </article>
  );
}

/**
 * Live Processing Output & Step-by-Step Progression:
 * - Displays the current step's output photo front-and-center as processing runs,
 *   advancing to the next photo in at most 1.5s (only during an active run, never
 *   when opening completed history items).
 * - Keeps the processing step list/status in the background below the photo.
 * - No Next/Previous/Pause slideshow buttons and no 3s/5s timer.
 */
function ProcessingPipeline({
  job,
  originalUrl = null,
  finalResultNode = null,
  onRetry,
}) {
  const stages = job?.stages || [];
  const totalStages = stages.length;
  const isCompleted = job?.status === "completed" && totalStages > 0;
  const jobRunKey = `${job?.job_id || ""}:${job?.run_version ?? 0}`;

  const [displayIdx, setDisplayIdx] = useState(0);
  const [showFinal, setShowFinal] = useState(false);
  const [showAllPhases, setShowAllPhases] = useState(false);
  const [inspected, setInspected] = useState(null);
  const wasActiveRef = useRef(false);
  const advanceTimerRef = useRef(null);

  const clearAdvanceTimer = useCallback(() => {
    if (advanceTimerRef.current !== null) {
      clearTimeout(advanceTimerRef.current);
      advanceTimerRef.current = null;
    }
  }, []);

  // Initialize on job/run change: if already completed (e.g. history), jump straight to Final Result
  useEffect(() => {
    clearAdvanceTimer();
    setInspected(null);
    setShowAllPhases(false);
    const active = job?.status === "queued" || job?.status === "processing";
    wasActiveRef.current = active;
    if (isCompleted && !active) {
      setDisplayIdx(totalStages);
      setShowFinal(true);
    } else {
      setDisplayIdx(0);
      setShowFinal(false);
    }
    return () => clearAdvanceTimer();
  }, [jobRunKey, clearAdvanceTimer]);

  // Track if this job was actively running
  useEffect(() => {
    if (job?.status === "queued" || job?.status === "processing") {
      wasActiveRef.current = true;
      setShowFinal(false);
    }
  }, [job?.status]);

  // Advance current output photo -> next photo in <= 1.5s when next stage (or final) is ready
  useEffect(() => {
    clearAdvanceTimer();
    if (!job || totalStages === 0 || job.status === "failed" || showFinal) {
      return undefined;
    }

    // If loaded completed without active run, show final immediately
    if (isCompleted && !wasActiveRef.current) {
      setShowFinal(true);
      return undefined;
    }

    const currentStage = stages[displayIdx];
    const currentReady =
      currentStage &&
      (currentStage.status === "completed" || currentStage.status === "skipped");

    if (!currentReady) {
      return undefined;
    }

    // Advance to next photo (or final result) in 1.5s max
    advanceTimerRef.current = setTimeout(() => {
      if (displayIdx < totalStages - 1) {
        setDisplayIdx((idx) => idx + 1);
      } else if (isCompleted) {
        wasActiveRef.current = false;
        setShowFinal(true);
      }
    }, TRANSITION_MAX_MS);

    return () => clearAdvanceTimer();
  }, [job, stages, totalStages, displayIdx, isCompleted, showFinal, clearAdvanceTimer]);

  useEffect(() => () => clearAdvanceTimer(), [clearAdvanceTimer]);

  if (!job || totalStages === 0) return null;

  const safeIdx = Math.min(displayIdx, totalStages - 1);
  const currentStage = stages[safeIdx];
  const nextStage = safeIdx < totalStages - 1 ? stages[safeIdx + 1] : null;
  const stepPct = Math.round(((safeIdx + 1) / (totalStages + 1)) * 100);

  return (
    <section
      id="processing-journey-section"
      className="card journey-presentation-card"
      aria-label="Processing Results"
    >
      {/* Front & Center: Current Processing Output Photo OR Final Enhanced Result */}
      {showFinal && isCompleted ? (
        finalResultNode
      ) : (
        <>
          <div className="journey-pres-header">
            <div>
              <h2 className="card-title">
                <Workflow size={19} />
                <span>{currentStage ? currentStage.name : "Processing Document"}</span>
              </h2>
              <p className="card-subtitle" aria-live="polite">
                {job.status === "failed"
                  ? "Processing stopped before completion."
                  : `Step ${safeIdx + 1} of ${totalStages}`}
              </p>
            </div>
            <div className="journey-pres-badges">
              <span className="badge">{PRESET_NAMES[job.preset] || job.preset}</span>
              <span
                className={`badge ${
                  job.status === "failed" ? "badge-error" : "badge-primary"
                }`}
              >
                {job.status === "failed"
                  ? "failed"
                  : `Step ${safeIdx + 1} / ${totalStages}`}
              </span>
            </div>
          </div>

          {job.status === "failed" ? (
            <div className="pipeline-error-box" role="alert">
              <div className="alert-left">
                <AlertCircle size={18} />
                <span>{job.error || "Document processing encountered an error."}</span>
              </div>
              {onRetry && (
                <button type="button" className="btn btn-secondary btn-sm" onClick={onRetry}>
                  <RotateCcw size={14} />
                  <span>Retry</span>
                </button>
              )}
            </div>
          ) : currentStage &&
            (currentStage.status === "completed" || currentStage.status === "skipped") ? (
            <PresentationStageSlide
              key={`${job.job_id}_${job.run_version}_${currentStage.id}`}
              stage={currentStage}
              totalSteps={totalStages}
              job={job}
              originalUrl={originalUrl}
              onInspect={(stageObj, url) => setInspected({ stage: stageObj, url })}
            />
          ) : (
            <div className="pres-live-wait">
              <Loader2 size={24} className="spin" color="var(--color-primary)" />
              <span>Running background OpenCV processing…</span>
            </div>
          )}

          {/* Bottom indicator: only display processing the next step */}
          {job.status !== "failed" && (
            <div style={{ marginTop: 14, paddingTop: 10, borderTop: "1px solid var(--border-subtle, #e2e8f0)" }}>
              <div className="pipeline-progress-row" style={{ marginBottom: 6 }}>
                <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                  <Loader2 size={14} className="spin" color="var(--color-primary)" />
                  <span>
                    {nextStage
                      ? `Processing next step: Step ${nextStage.number} — ${nextStage.name}…`
                      : "Processing next step: Final Enhanced Output…"}
                  </span>
                </span>
                <span className="text-mono">{stepPct}%</span>
              </div>
              <div
                className="progress-track"
                role="progressbar"
                aria-valuenow={stepPct}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-label="Step processing progress"
              >
                <div className="progress-fill" style={{ width: `${stepPct}%` }} />
              </div>
            </div>
          )}
        </>
      )}

      <FullViewInspector
        open={Boolean(inspected)}
        initialTarget="enhanced"
        originalUrl={originalUrl || inspected?.url || ""}
        enhancedUrl={inspected?.url || ""}
        originalLabel="Original Document"
        enhancedLabel={
          inspected ? `Step ${inspected.stage.number}: ${inspected.stage.name}` : "Stage Output"
        }
        onClose={() => setInspected(null)}
      />
    </section>
  );
}

export default React.memo(ProcessingPipeline);
