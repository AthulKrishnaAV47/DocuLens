import React, { useEffect, useState } from "react";
import {
  CheckCircle2,
  Circle,
  Loader2,
  SkipForward,
  XCircle,
} from "lucide-react";
import { useAuthenticatedImage } from "../hooks/useAuthenticatedImage.js";

const FRIENDLY_DESCRIPTIONS = {
  upload: "Original document image validated and stored untouched.",
  analysis: "Measured sharpness, contrast, glare, and brightness levels.",
  grayscale_blurred: "Converted luminance and smoothed fine texture to highlight page edges.",
  edge_map: "Isolated document edges and foreground silhouette from the background.",
  detected_contour: "Verified the four corner points outlining the document.",
  warped: "Flattened perspective distortion into a straight rectangular page.",
  illumination_cleanup: "Balanced uneven lighting and removed background paper shadows.",
  final: "Completed final tone enhancement and validated output quality.",
};

export function StageStatusIcon({ status, size = 16 }) {
  if (status === "completed") {
    return <CheckCircle2 size={size} color="var(--color-success)" />;
  }
  if (status === "running") {
    return <Loader2 size={size} color="var(--color-primary)" className="spin" />;
  }
  if (status === "failed") {
    return <XCircle size={size} color="var(--color-error)" />;
  }
  if (status === "skipped") {
    return <SkipForward size={size} color="var(--color-text-3)" />;
  }
  return <Circle size={size} color="var(--color-text-3)" />;
}

function statusBadge(status) {
  if (status === "completed") return <span className="badge badge-success">Completed</span>;
  if (status === "running") return <span className="badge badge-primary">Active</span>;
  if (status === "failed") return <span className="badge badge-error">Failed</span>;
  if (status === "skipped") return <span className="badge">Skipped</span>;
  return <span className="badge">Pending</span>;
}

/**
 * Renders a single genuine processing stage row with plain-English explanation,
 * live status, optional inline thumbnail as soon as Flask generates it,
 * actual dimensions, and genuine individual timing (omitted when inside a shared group).
 */
export default function ProcessingStage({
  stage,
  job = null,
  jobId = null,
  runVersion = 0,
  inGroup = false,
}) {
  const [thumbFailed, setThumbFailed] = useState(false);
  const { id, number, name, description, status, elapsed_ms, dimensions, image_stage_id } = stage;

  useEffect(() => {
    setThumbFailed(false);
  }, [jobId, runVersion, image_stage_id]);

  const showIndividualTime =
    !inGroup && status === "completed" && elapsed_ms != null;

  const friendlyDesc =
    status === "skipped"
      ? description
      : FRIENDLY_DESCRIPTIONS[id] || description;

  const effectiveJob = job || (jobId ? { job_id: jobId } : null);
  const shouldLoadThumb = Boolean(
    effectiveJob?.job_id && image_stage_id && status === "completed" && !thumbFailed
  );

  const { url: thumbUrl, error: thumbError } = useAuthenticatedImage(
    shouldLoadThumb ? effectiveJob : null,
    shouldLoadThumb ? image_stage_id : null,
    `${runVersion}`
  );

  const showThumb = Boolean(shouldLoadThumb && thumbUrl && !thumbError);

  return (
    <div className={`stage-row ${status}`}>
      {showThumb && (
        <img
          src={thumbUrl}
          alt={`Stage ${number}: ${name}`}
          className="stage-inline-thumb"
          loading="lazy"
          decoding="async"
          onError={() => setThumbFailed(true)}
        />
      )}

      <div className="stage-row-main">
        <div className="stage-row-title">
          {inGroup && (
            <span aria-hidden="true" style={{ display: "inline-flex" }}>
              <StageStatusIcon status={status} size={14} />
            </span>
          )}
          <span className="stage-num-tag">Stage {number}</span>
          <span>{name}</span>
        </div>
        <div className="stage-row-desc">{friendlyDesc}</div>
      </div>

      <div className="stage-row-meta">
        {dimensions && status === "completed" && (
          <span className="stage-timing" title="Stage output dimensions">
            {dimensions.width}&times;{dimensions.height}
          </span>
        )}
        {showIndividualTime && (
          <span className="stage-timing">{elapsed_ms} ms</span>
        )}
        {statusBadge(status)}
      </div>
    </div>
  );
}
