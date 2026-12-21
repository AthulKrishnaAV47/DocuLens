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
 * Configurable automatic presentation settings (no scattered magic numbers).
 */
export const PRESENTATION_CONFIG = {
  autoPlayDefault: true,
  stepDurationMs: 5000, // 5 seconds per processing step (Steps 1-8)
  finalResultDurationMs: 10000, // 10 seconds for Final Result presentation
  transitionDurationMs: 400, // ~400 ms slide/fade transition
  tickIntervalMs: 100, // 100 ms countdown resolution
};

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
        animationDuration: `${PRESENTATION_CONFIG.transitionDurationMs}ms`,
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
 * PowerPoint-style Automatic Presentation Mode for DocuLens Processing Results.
 * - Starts automatically at Step 1 ONLY once backend processing is completed.
 * - Advances Steps 1 -> 8 (5s each) -> Final Result (10s), then stops on Final Result.
 * - Provides Previous, Pause/Resume, Next, Replay, and Skip to Final Result controls.
 * - Strict timer cleanup on unmount, job change, run_version change, or status change.
 */
function ProcessingPipeline({
  job,
  originalUrl = null,
  finalResultNode = null,
  onRetry,
}) {
  const stages = job?.stages || [];
  const totalStages = stages.length;
  const hasFinalSlide = Boolean(finalResultNode);
  const finalSlideIndex = totalStages; // index 8 when 8 stages exist
  const maxSlideIndex = hasFinalSlide ? finalSlideIndex : Math.max(0, totalStages - 1);

  const isCompleted = job?.status === "completed" && totalStages > 0;
  const jobRunKey = `${job?.job_id || ""}:${job?.run_version ?? 0}:${isCompleted ? "ready" : "pending"}`;

  const [slideIndex, setSlideIndex] = useState(0);
  const [isPlaying, setIsPlaying] = useState(PRESENTATION_CONFIG.autoPlayDefault);
  const [presentationDone, setPresentationDone] = useState(false);
  const [remainingMs, setRemainingMs] = useState(PRESENTATION_CONFIG.stepDurationMs);
  const [replaySeed, setReplaySeed] = useState(0);
  const [inspected, setInspected] = useState(null);

  const timerRef = useRef(null);
  const lastTickRef = useRef(0);
  const slideIndexRef = useRef(0);
  const remainingMsRef = useRef(PRESENTATION_CONFIG.stepDurationMs);

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const getSlideDuration = useCallback(
    (idx) =>
      hasFinalSlide && idx === finalSlideIndex
        ? PRESENTATION_CONFIG.finalResultDurationMs
        : PRESENTATION_CONFIG.stepDurationMs,
    [hasFinalSlide, finalSlideIndex]
  );

  // Keep refs in sync with React state
  useEffect(() => {
    slideIndexRef.current = slideIndex;
  }, [slideIndex]);

  useEffect(() => {
    remainingMsRef.current = remainingMs;
  }, [remainingMs]);

  // Reset & start presentation cleanly whenever a completed job/run becomes ready
  useEffect(() => {
    clearTimer();
    setInspected(null);

    if (!isCompleted) {
      slideIndexRef.current = 0;
      remainingMsRef.current = PRESENTATION_CONFIG.stepDurationMs;
      setSlideIndex(0);
      setIsPlaying(false);
      setPresentationDone(false);
      setRemainingMs(PRESENTATION_CONFIG.stepDurationMs);
      return undefined;
    }

    slideIndexRef.current = 0;
    remainingMsRef.current = PRESENTATION_CONFIG.stepDurationMs;
    setSlideIndex(0);
    setPresentationDone(false);
    setIsPlaying(PRESENTATION_CONFIG.autoPlayDefault);
    setRemainingMs(PRESENTATION_CONFIG.stepDurationMs);

    return () => {
      clearTimer();
    };
  }, [jobRunKey, isCompleted, clearTimer]);

  // Active countdown timer (StrictMode-safe: zero nested state updaters, never skips steps)
  useEffect(() => {
    clearTimer();
    if (!isCompleted || !isPlaying || presentationDone) {
      return undefined;
    }

    lastTickRef.current = Date.now();
    timerRef.current = setInterval(() => {
      const now = Date.now();
      const delta = Math.max(0, now - lastTickRef.current);
      lastTickRef.current = now;

      const nextRemaining = remainingMsRef.current - delta;
      if (nextRemaining > 0) {
        remainingMsRef.current = nextRemaining;
        setRemainingMs(nextRemaining);
        return;
      }

      const curIdx = slideIndexRef.current;
      if (curIdx < maxSlideIndex) {
        const nextIdx = curIdx + 1;
        const nextDur = getSlideDuration(nextIdx);
        slideIndexRef.current = nextIdx;
        remainingMsRef.current = nextDur;
        setSlideIndex(nextIdx);
        setRemainingMs(nextDur);
      } else {
        // Finished Final Result 10s display period -> stop timer and stay on Final Result
        remainingMsRef.current = 0;
        setRemainingMs(0);
        setIsPlaying(false);
        setPresentationDone(true);
        clearTimer();
      }
    }, PRESENTATION_CONFIG.tickIntervalMs);

    return () => {
      clearTimer();
    };
  }, [
    isCompleted,
    isPlaying,
    presentationDone,
    maxSlideIndex,
    getSlideDuration,
    clearTimer,
    replaySeed,
  ]);

  // Extra unmount cleanup guard
  useEffect(() => () => clearTimer(), [clearTimer]);

  if (!job || totalStages === 0) return null;

  // Live Processing / Failure state (BEFORE presentation starts)
  if (!isCompleted) {
    const runningStage = stages.find((s) => s.status === "running");
    const finishedCount = stages.filter(
      (s) => s.status === "completed" || s.status === "skipped"
    ).length;

    return (
      <section
        id="processing-journey-section"
        className="card journey-presentation-card"
        aria-label="Processing Results"
      >
        <div className="journey-pres-header">
          <div>
            <h2 className="card-title">
              <Workflow size={19} />
              <span>Processing Results</span>
            </h2>
            <p className="card-subtitle" aria-live="polite">
              {job.status === "failed"
                ? "Processing stopped before completion."
                : runningStage
                ? `Running Step ${runningStage.number} of ${totalStages}: ${runningStage.name}…`
                : "Preparing OpenCV processing stages…"}
            </p>
          </div>

          <div className="journey-pres-badges">
            <span className="badge">{PRESET_NAMES[job.preset] || job.preset}</span>
            <span
              className={`badge ${
                job.status === "failed" ? "badge-error" : "badge-primary"
              }`}
            >
              {job.progress}% &bull; {job.status}
            </span>
          </div>
        </div>

        <div className="pipeline-summary">
          <div className="pipeline-progress-row">
            <span>Actual Backend Processing Progress</span>
            <span>
              {finishedCount} / {totalStages} stages
            </span>
          </div>
          <div
            className="progress-track"
            role="progressbar"
            aria-valuenow={job.progress}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-label="Document processing progress"
          >
            <div className="progress-fill" style={{ width: `${job.progress}%` }} />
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
        ) : (
          <div className="pres-live-wait">
            <Loader2 size={24} className="spin" color="var(--color-primary)" />
            <span>
              Generating genuine OpenCV stage outputs… Automatic presentation will begin at Step 1 once processing finishes.
            </span>
          </div>
        )}
      </section>
    );
  }

  // Completed job: PowerPoint-style Automatic Presentation Mode
  const safeSlideIndex = Math.min(Math.max(0, slideIndex), maxSlideIndex);
  const isFinalSlide = hasFinalSlide && safeSlideIndex === finalSlideIndex;
  const activeStage = !isFinalSlide ? stages[safeSlideIndex] : null;
  const totalSlides = maxSlideIndex + 1;
  const presentationPct = Math.round(((safeSlideIndex + 1) / totalSlides) * 100);
  const currentDurationMs = getSlideDuration(safeSlideIndex);

  const handlePrevious = () => {
    if (safeSlideIndex <= 0) return;
    const nextIdx = safeSlideIndex - 1;
    setIsPlaying(false); // Manual navigation pauses auto-play
    setPresentationDone(false);
    setSlideIndex(nextIdx);
    setRemainingMs(getSlideDuration(nextIdx));
  };

  const handleNext = () => {
    if (safeSlideIndex >= maxSlideIndex) return;
    const nextIdx = safeSlideIndex + 1;
    setIsPlaying(false); // Manual navigation pauses auto-play
    setPresentationDone(false);
    setSlideIndex(nextIdx);
    setRemainingMs(getSlideDuration(nextIdx));
  };

  const handleTogglePlay = () => {
    if (presentationDone) {
      // Restart from Step 1 if already finished
      setSlideIndex(0);
      setPresentationDone(false);
      setRemainingMs(PRESENTATION_CONFIG.stepDurationMs);
      setIsPlaying(true);
      return;
    }
    setIsPlaying((prev) => {
      if (!prev && remainingMs <= 0) {
        setRemainingMs(currentDurationMs);
      }
      return !prev;
    });
  };

  const handleReplay = () => {
    clearTimer();
    slideIndexRef.current = 0;
    remainingMsRef.current = PRESENTATION_CONFIG.stepDurationMs;
    setSlideIndex(0);
    setPresentationDone(false);
    setRemainingMs(PRESENTATION_CONFIG.stepDurationMs);
    setIsPlaying(true);
    setReplaySeed((s) => s + 1);
  };

  const handleSkipToFinal = () => {
    clearTimer();
    setSlideIndex(maxSlideIndex);
    setPresentationDone(false);
    setIsPlaying(false);
    setRemainingMs(0);
    setPresentationDone(true);
  };

  const handleSelectDot = (idx) => {
    if (idx < 0 || idx > maxSlideIndex) return;
    setIsPlaying(false); // Manual navigation pauses auto-play
    setPresentationDone(false);
    setSlideIndex(idx);
    setRemainingMs(getSlideDuration(idx));
  };

  const headerStageTitle = isFinalSlide
    ? "Final Enhanced Result"
    : activeStage?.name || "";

  const headerStepLabel = isFinalSlide
    ? "Final Result"
    : `Step ${activeStage.number} of ${totalStages}`;

  return (
    <section
      id="processing-journey-section"
      className="card journey-presentation-card"
      aria-label="Processing Results Presentation"
    >
      {/* Presentation Header */}
      <div className="journey-pres-header">
        <div>
          <h2 className="card-title">
            <Workflow size={19} />
            <span>Processing Results</span>
          </h2>
          <p className="card-subtitle" aria-live="polite">
            <strong>{headerStepLabel}</strong> &mdash; {headerStageTitle}
            {job.processing_elapsed_ms != null && (
              <> &bull; Total backend time: {job.processing_elapsed_ms} ms</>
            )}
          </p>
        </div>

        <div className="journey-pres-badges">
          <span className="badge badge-primary">{headerStepLabel}</span>
          <span
            className={`badge text-mono ${
              presentationDone
                ? "badge-success"
                : isPlaying
                ? "badge-primary"
                : ""
            }`}
            aria-label="Presentation timer status"
          >
            <Clock size={12} style={{ marginRight: 4 }} aria-hidden="true" />
            {presentationDone
              ? "Complete"
              : isPlaying
              ? `Auto · ${formatSeconds(remainingMs)}`
              : `Paused · ${formatSeconds(remainingMs)}`}
          </span>
        </div>
      </div>

      {/* Overall Presentation Progress & Clickable Step Indicator */}
      <div className="pres-progress-block">
        <div className="pipeline-progress-row">
          <span>
            Presentation Progress ({safeSlideIndex + 1} / {totalSlides})
          </span>
          <span className="text-mono">{presentationPct}%</span>
        </div>
        <div
          className="progress-track"
          role="progressbar"
          aria-valuenow={presentationPct}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-label="Presentation progress"
        >
          <div className="progress-fill" style={{ width: `${presentationPct}%` }} />
        </div>

        <nav className="pres-dot-nav" aria-label="Presentation slides">
          {stages.map((st, idx) => (
            <button
              key={st.id}
              type="button"
              className={`pres-dot-btn ${safeSlideIndex === idx ? "active" : ""} ${
                idx < safeSlideIndex ? "visited" : ""
              }`}
              aria-current={safeSlideIndex === idx ? "step" : undefined}
              onClick={() => handleSelectDot(idx)}
              title={`Step ${st.number}: ${st.name}`}
            >
              {st.number}
            </button>
          ))}
          {hasFinalSlide && (
            <button
              type="button"
              className={`pres-dot-btn pres-dot-final ${isFinalSlide ? "active" : ""}`}
              aria-current={isFinalSlide ? "step" : undefined}
              onClick={() => handleSelectDot(finalSlideIndex)}
              title="Final Enhanced Result"
            >
              Final
            </button>
          )}
        </nav>
      </div>

      {/* Main Content — Displays ONLY the currently active slide (Step 1-8 OR Final Result) */}
      <div className="pres-slide-viewport">
        {isFinalSlide ? (
          <div
            key={`${job.job_id}_${job.run_version}_final_slide`}
            className="pres-slide-stage pres-final-slide-wrap"
            style={{
              animationDuration: `${PRESENTATION_CONFIG.transitionDurationMs}ms`,
            }}
          >
            <div className="pres-final-status-banner" role="status" aria-live="polite">
              <CheckCircle2 size={16} color="var(--color-success)" aria-hidden="true" />
              <span>
                {presentationDone
                  ? "Presentation complete — full manual control active on Final Result."
                  : isPlaying
                  ? `Showing Final Result (${formatSeconds(remainingMs)} remaining before automatic timer stops).`
                  : `Presentation paused on Final Result (${formatSeconds(remainingMs)} remaining).`}
              </span>
            </div>
            {finalResultNode}
          </div>
        ) : (
          <PresentationStageSlide
            key={`${job.job_id}_${job.run_version}_${activeStage.id}`}
            stage={activeStage}
            totalSteps={totalStages}
            job={job}
            originalUrl={originalUrl}
            onInspect={(st, url) => setInspected({ stage: st, url })}
          />
        )}
      </div>

      {/* Presentation Footer Controls */}
      <div className="pres-footer-controls" role="toolbar" aria-label="Presentation controls">
        <div className="pres-footer-group">
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={safeSlideIndex <= 0}
            onClick={handlePrevious}
          >
            <ChevronLeft size={15} aria-hidden="true" />
            <span>Previous</span>
          </button>

          <button
            type="button"
            className={`btn btn-sm ${isPlaying ? "btn-secondary" : "btn-primary"}`}
            onClick={handleTogglePlay}
          >
            {isPlaying ? (
              <>
                <Pause size={14} aria-hidden="true" />
                <span>Pause</span>
              </>
            ) : (
              <>
                <Play size={14} aria-hidden="true" />
                <span>{presentationDone ? "Play Again" : "Resume"}</span>
              </>
            )}
          </button>

          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={safeSlideIndex >= maxSlideIndex}
            onClick={handleNext}
          >
            <span>Next</span>
            <ChevronRight size={15} aria-hidden="true" />
          </button>
        </div>

        <div className="pres-footer-group">
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={handleReplay}
          >
            <RotateCcw size={14} aria-hidden="true" />
            <span>Replay</span>
          </button>

          {hasFinalSlide && !isFinalSlide && (
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={handleSkipToFinal}
            >
              <SkipForward size={14} aria-hidden="true" />
              <span>Skip to Final Result</span>
            </button>
          )}
        </div>
      </div>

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
