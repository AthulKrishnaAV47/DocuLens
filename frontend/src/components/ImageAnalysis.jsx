import React from "react";
import { Activity } from "lucide-react";

function badgeClass(flag) {
  const lower = (flag || "").toLowerCase();
  if (lower === "green") return "badge badge-success";
  if (lower === "yellow") return "badge badge-warning";
  if (lower === "red") return "badge badge-error";
  return "badge";
}

function ImageAnalysis({ analysis, title = "Image Analysis" }) {
  if (!analysis) return null;

  const flags = analysis.flags || {};
  const raw = analysis.raw || {};

  return (
    <section className="workspace-panel" aria-label={title}>
      <div className="panel-heading">
        <h3>
          <Activity size={14} />
          <span>{title}</span>
        </h3>
      </div>

      <div className="inspector-list" style={{ marginBottom: 12 }}>
        <div className="inspector-row">
          <span className="inspector-key">Sharpness (Laplacian)</span>
          <span className={badgeClass(flags.sharpness)}>
            {flags.sharpness || "—"} &bull; {raw.laplacian_var ?? "—"}
          </span>
        </div>
        <div className="inspector-row">
          <span className="inspector-key">Contrast (Std Dev)</span>
          <span className={badgeClass(flags.contrast)}>
            {flags.contrast || "—"} &bull; {raw.std_dev ?? "—"}
          </span>
        </div>
        <div className="inspector-row">
          <span className="inspector-key">Glare Ratio</span>
          <span className={badgeClass(flags.glare)}>
            {flags.glare || "—"} &bull;{" "}
            {raw.glare_ratio != null
              ? `${(raw.glare_ratio * 100).toFixed(1)}%`
              : "—"}
          </span>
        </div>
        <div className="inspector-row">
          <span className="inspector-key">Mean Brightness</span>
          <span className="inspector-val text-mono">
            {analysis.mean_brightness ?? "—"} / 255
          </span>
        </div>
      </div>

      {analysis.advice && <div className="analysis-advice">{analysis.advice}</div>}
    </section>
  );
}

export default React.memo(ImageAnalysis);
