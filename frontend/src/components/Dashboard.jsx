import React from "react";
import {
  ArrowRight,
  Contrast,
  FileImage,
  Image as ImageIcon,
  Palette,
  Upload,
} from "lucide-react";
import { AuthenticatedStageImage } from "../hooks/useAuthenticatedImage.js";
import ImageUploader from "./ImageUploader.jsx";

const ENHANCEMENT_MODES = [
  {
    id: "color_scan",
    name: "Color Scan",
    icon: Palette,
    desc: "Brightens the paper background while keeping colored ink, stamps, and logos vivid.",
  },
  {
    id: "bw_crisp",
    name: "Crisp B&W",
    icon: Contrast,
    desc: "Clean high-contrast black and white for sharp, effortless text readability.",
  },
  {
    id: "original",
    name: "Original",
    icon: ImageIcon,
    desc: "Straightens document edges and crops cleanly without changing original colors.",
  },
];

function statusBadgeClass(status) {
  if (status === "completed") return "badge badge-success";
  if (status === "processing" || status === "queued") return "badge badge-primary";
  if (status === "failed") return "badge badge-error";
  return "badge";
}

export default function Dashboard({
  preset,
  samples,
  jobs = [],
  uploading,
  uploadProgress,
  hasActiveJob,
  onSelectPreset,
  onFileSelected,
  onSampleSelected,
  onValidationError,
  onSelectJob,
  onOpenWorkspace,
  onOpenHistory,
}) {
  const recentJobs = jobs.slice(0, 4);

  return (
    <div className="dashboard-view">
      {/* Clean Welcome Hero */}
      <section className="dash-hero">
        <div className="dash-hero-copy">
          <h1>Scan and enhance documents in seconds</h1>
          <p>
            Upload a photo of any page, receipt, or form. DocuLens automatically
            straightens edges, removes uneven shadows, and prepares a clean,
            ready-to-share document.
          </p>
        </div>

        <div className="dash-hero-actions">
          {hasActiveJob && (
            <button
              type="button"
              className="btn btn-secondary"
              onClick={onOpenWorkspace}
            >
              <span>View Current Document</span>
              <ArrowRight size={15} />
            </button>
          )}
        </div>
      </section>

      {/* Primary Upload Workspace + Concise 3-Step Overview */}
      <div className="dash-upload-grid">
        <ImageUploader
          samples={samples}
          uploading={uploading}
          uploadProgress={uploadProgress}
          onFileSelected={onFileSelected}
          onSampleSelected={onSampleSelected}
          onValidationError={onValidationError}
        />

        <aside className="card workflow-card">
          <div>
            <h2 className="card-title">Simple 3-Step Workflow</h2>
            <p className="card-subtitle">
              Automatic cleanup by default, with optional manual crop anytime.
            </p>

            <ol className="workflow-steps">
              <li className="workflow-step">
                <span className="workflow-num">1</span>
                <div>
                  <strong>Upload a photo</strong>
                  <span>
                    Drop a document image or capture one with your camera.
                  </span>
                </div>
              </li>
              <li className="workflow-step">
                <span className="workflow-num">2</span>
                <div>
                  <strong>Automatic enhancement</strong>
                  <span>
                    DocuLens detects edges, flattens perspective, and cleans lighting
                    automatically.
                  </span>
                </div>
              </li>
              <li className="workflow-step">
                <span className="workflow-num">3</span>
                <div>
                  <strong>Review &amp; download</strong>
                  <span>
                    Compare before and after, fine-tune if needed, and export as
                    PNG, JPG, or PDF.
                  </span>
                </div>
              </li>
            </ol>
          </div>

          <div className="workflow-note">
            Selected style:{" "}
            <strong>
              {ENHANCEMENT_MODES.find((m) => m.id === preset)?.name || "Color Scan"}
            </strong>
            . You can switch styles anytime after scanning.
          </div>
        </aside>
      </div>

      {/* Clean Enhancement Styles */}
      <section className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">Enhancement Styles</h2>
            <p className="card-subtitle">
              Choose how your uploaded documents are automatically enhanced.
            </p>
          </div>
        </div>

        <div className="modes-grid">
          {ENHANCEMENT_MODES.map((mode) => {
            const Icon = mode.icon;
            const isSelected = preset === mode.id;
            return (
              <button
                key={mode.id}
                type="button"
                className={`mode-card ${isSelected ? "active" : ""}`}
                aria-pressed={isSelected}
                onClick={() => onSelectPreset(mode.id)}
              >
                <div className="mode-card-head">
                  <span className="mode-icon" aria-hidden="true">
                    <Icon size={17} />
                  </span>
                  {isSelected && <span className="badge badge-primary">Default</span>}
                </div>
                <h3>{mode.name}</h3>
                <p>{mode.desc}</p>
              </button>
            );
          })}
        </div>
      </section>

      {/* Recent Documents */}
      <section className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">Recent Documents</h2>
            <p className="card-subtitle">
              Pick up where you left off or download a previously enhanced scan.
            </p>
          </div>
          {jobs.length > 0 && (
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={onOpenHistory}
            >
              <span>View all ({jobs.length})</span>
              <ArrowRight size={14} />
            </button>
          )}
        </div>

        {recentJobs.length === 0 ? (
          <div className="empty-state">
            <div className="empty-state-icon" aria-hidden="true">
              <FileImage size={20} />
            </div>
            <div className="empty-state-title">No scanned documents yet</div>
            <p>
              Upload a document photo above or try a sample to see your enhanced
              result immediately.
            </p>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              style={{ marginTop: 8 }}
              onClick={onOpenWorkspace}
            >
              <Upload size={14} />
              <span>Start Scanning</span>
            </button>
          </div>
        ) : (
          <div className="recent-grid">
            {recentJobs.map((job) => {
              const stageId = job.status === "completed" ? "final" : "original";
              const modeName =
                ENHANCEMENT_MODES.find((m) => m.id === job.preset)?.name ||
                job.preset;

              return (
                <button
                  key={job.job_id}
                  type="button"
                  className="recent-card"
                  onClick={() => onSelectJob(job.job_id)}
                >
                  <div className="recent-thumb">
                    <AuthenticatedStageImage
                      job={job}
                      stageId={stageId}
                      cacheBust={`${job.run_version}`}
                      alt={job.filename}
                      loadingAttr="lazy"
                    />
                  </div>
                  <div className="recent-body">
                    <div className="recent-title-row">
                      <span className="recent-name" title={job.filename}>
                        {job.filename}
                      </span>
                      <span className={statusBadgeClass(job.status)}>
                        {job.status === "completed" ? "Ready" : job.status}
                      </span>
                    </div>
                    <div className="recent-meta">
                      {modeName} &bull; {job.width}&times;{job.height} px
                    </div>
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
