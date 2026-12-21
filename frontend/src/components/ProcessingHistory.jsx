import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  ArrowRight,
  ArrowUpRight,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Download,
  FileImage,
  History,
  Loader2,
  RefreshCw,
  Search,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import {
  getAuthRequestHeaders,
  getDownloadUrl,
} from "../services/api.js";
import { AuthenticatedStageImage } from "../hooks/useAuthenticatedImage.js";

const PRESET_LABELS = {
  color_scan: "Color Scan",
  bw_crisp: "Crisp B&W",
  original: "Original",
};

function getCropModeLabel(job) {
  if (job?.crop_mode === "manual") return "Manual";
  if (job?.crop_mode === "none" || job?.crop === false) return "Full image";
  return "Automatic";
}

function getCropModeBadgeClass(job) {
  if (job?.crop_mode === "manual") return "badge badge-warning";
  if (job?.crop_mode === "none" || job?.crop === false) return "badge";
  return "badge badge-primary";
}

function statusBadgeClass(status) {
  if (status === "completed") return "badge badge-success";
  if (status === "processing" || status === "queued") return "badge badge-primary";
  if (status === "failed") return "badge badge-error";
  return "badge";
}

function formatTimestamp(epochSeconds) {
  if (!epochSeconds) return "—";
  try {
    return new Date(epochSeconds * 1000).toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return "—";
  }
}

function formatDims(job) {
  if (job?.final_dimensions?.width && job?.final_dimensions?.height) {
    return `${job.final_dimensions.width}×${job.final_dimensions.height} px`;
  }
  if (job?.width && job?.height) {
    return `${job.width}×${job.height} px`;
  }
  return "—";
}

export default function ProcessingHistory({
  jobs = [],
  activeJobId,
  loading = false,
  error = null,
  onSelectJob,
  onDeleteJob,
  onRefresh,
  onNewImage,
}) {
  const [searchQuery, setSearchQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [presetFilter, setPresetFilter] = useState("all");
  const [sortOrder, setSortOrder] = useState("newest"); // newest | oldest
  const [expandedJobId, setExpandedJobId] = useState(null);
  const [thumbErrors, setThumbErrors] = useState({});
  const [downloadingKey, setDownloadingKey] = useState(null);
  const [actionError, setActionError] = useState("");
  const [actionSuccess, setActionSuccess] = useState("");

  // Individual delete confirmation modal state
  const [pendingDeleteJob, setPendingDeleteJob] = useState(null);
  const [deleting, setDeleting] = useState(false);
  const cancelBtnRef = useRef(null);

  useEffect(() => {
    if (!pendingDeleteJob) return undefined;
    cancelBtnRef.current?.focus();
    const onKeyDown = (e) => {
      if (e.key === "Escape" && !deleting) {
        setPendingDeleteJob(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [pendingDeleteJob, deleting]);

  const hasActiveFilters =
    searchQuery.trim() !== "" ||
    statusFilter !== "all" ||
    presetFilter !== "all";

  const filteredJobs = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    const list = jobs.filter((job) => {
      if (q && !(job.filename || "").toLowerCase().includes(q)) return false;
      if (statusFilter !== "all" && job.status !== statusFilter) return false;
      if (presetFilter !== "all" && job.preset !== presetFilter) return false;
      return true;
    });

    return [...list].sort((a, b) => {
      const ta = a.created_at || 0;
      const tb = b.created_at || 0;
      return sortOrder === "oldest" ? ta - tb : tb - ta;
    });
  }, [jobs, searchQuery, statusFilter, presetFilter, sortOrder]);

  const clearFilters = () => {
    setSearchQuery("");
    setStatusFilter("all");
    setPresetFilter("all");
  };

  const handleQuickDownload = async (job, format = "png") => {
    if (!job || job.status !== "completed" || downloadingKey) return;
    const key = `${job.job_id}:${format}`;
    setDownloadingKey(key);
    setActionError("");
    try {
      const headers = await getAuthRequestHeaders("GET");
      const res = await fetch(getDownloadUrl(job.job_id, format), {
        credentials: "include",
        headers,
      });
      if (!res.ok) {
        let msg = `Download failed (HTTP ${res.status}).`;
        try {
          const data = await res.json();
          if (data?.error) msg = data.error;
        } catch {
          // ignore non-json error body
        }
        throw new Error(msg);
      }
      const blob = await res.blob();
      const objUrl = URL.createObjectURL(blob);
      const stem = (job.filename || "doculens").replace(/\.[^.]+$/, "");
      const a = document.createElement("a");
      a.href = objUrl;
      a.download = `${stem}_${job.preset}.${format}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(objUrl);
      setActionSuccess(`Downloaded ${stem}_${job.preset}.${format}.`);
    } catch (err) {
      setActionError(err.message || `Could not download ${format.toUpperCase()}.`);
    } finally {
      setDownloadingKey(null);
    }
  };

  const handleConfirmDelete = async () => {
    if (!pendingDeleteJob || !onDeleteJob || deleting) return;
    const target = pendingDeleteJob;
    setDeleting(true);
    setActionError("");
    setActionSuccess("");
    try {
      await onDeleteJob(target.job_id);
      if (expandedJobId === target.job_id) {
        setExpandedJobId(null);
      }
      setPendingDeleteJob(null);
      setActionSuccess(
        `Deleted "${target.filename}" and its associated stored files.`
      );
    } catch (err) {
      setPendingDeleteJob(null);
      setActionError(err.message || "Could not delete processing record.");
    } finally {
      setDeleting(false);
    }
  };

  const markThumbError = (key) => {
    setThumbErrors((prev) => (prev[key] ? prev : { ...prev, [key]: true }));
  };

  return (
    <section className="card" aria-label="Processing history">
      {/* Toolbar: Search, Status Filter, Preset Filter, Sort, Refresh */}
      <div className="history-toolbar">
        <div className="history-filters">
          <div className="history-search-wrap">
            <Search size={15} aria-hidden="true" />
            <input
              type="search"
              className="input"
              placeholder="Search by filename…"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              aria-label="Search history by filename"
            />
          </div>

          <select
            className="select history-select"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            aria-label="Filter by processing status"
          >
            <option value="all">All statuses</option>
            <option value="completed">Completed</option>
            <option value="processing">Processing</option>
            <option value="uploaded">Uploaded</option>
            <option value="failed">Failed</option>
          </select>

          <select
            className="select history-select"
            value={presetFilter}
            onChange={(e) => setPresetFilter(e.target.value)}
            aria-label="Filter by enhancement preset"
          >
            <option value="all">All presets</option>
            <option value="color_scan">Color Scan</option>
            <option value="bw_crisp">Crisp B&amp;W</option>
            <option value="original">Original</option>
          </select>

          <select
            className="select history-select"
            value={sortOrder}
            onChange={(e) => setSortOrder(e.target.value)}
            aria-label="Sort processing history"
          >
            <option value="newest">Newest first</option>
            <option value="oldest">Oldest first</option>
          </select>

          {hasActiveFilters && (
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={clearFilters}
            >
              <X size={14} />
              <span>Clear filters</span>
            </button>
          )}
        </div>

        <div style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
          <span className="badge">
            {filteredJobs.length} of {jobs.length}
          </span>
          {onRefresh && (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              disabled={loading}
              onClick={onRefresh}
            >
              <RefreshCw size={14} className={loading ? "spin" : ""} />
              <span>Refresh</span>
            </button>
          )}
        </div>
      </div>

      {/* Success Banner */}
      {actionSuccess && (
        <div
          className="alert alert-success"
          role="status"
          aria-live="polite"
          style={{ marginBottom: 16 }}
        >
          <div className="alert-left">
            <CheckCircle2 size={16} />
            <span>{actionSuccess}</span>
          </div>
          <button
            type="button"
            className="btn btn-ghost btn-icon btn-sm"
            onClick={() => setActionSuccess("")}
            aria-label="Dismiss notification"
          >
            <X size={14} />
          </button>
        </div>
      )}

      {/* Error Banner */}
      {(error || actionError) && (
        <div className="alert alert-error" role="alert" style={{ marginBottom: 16 }}>
          <div className="alert-left">
            <AlertCircle size={16} />
            <span>{error || actionError}</span>
          </div>
          <div style={{ display: "inline-flex", gap: 6 }}>
            {onRefresh && error && (
              <button type="button" className="btn btn-secondary btn-sm" onClick={onRefresh}>
                Retry
              </button>
            )}
            {actionError && (
              <button
                type="button"
                className="btn btn-ghost btn-icon btn-sm"
                onClick={() => setActionError("")}
                aria-label="Dismiss error"
              >
                <X size={14} />
              </button>
            )}
          </div>
        </div>
      )}

      {/* Loading Skeleton State */}
      {loading && jobs.length === 0 ? (
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <div className="skeleton" style={{ height: 52 }} />
          <div className="skeleton" style={{ height: 52 }} />
          <div className="skeleton" style={{ height: 52 }} />
        </div>
      ) : jobs.length === 0 ? (
        /* True Empty State */
        <div className="empty-state">
          <div className="empty-state-icon" aria-hidden="true">
            <History size={20} />
          </div>
          <div className="empty-state-title">No scanned documents yet</div>
          <p>
            Upload a document photo to automatically straighten and enhance it.
            Your processing history is saved persistently across restarts.
          </p>
          {onNewImage && (
            <button
              type="button"
              className="btn btn-primary btn-sm"
              style={{ marginTop: 8 }}
              onClick={onNewImage}
            >
              <Upload size={14} />
              <span>Upload First Image</span>
            </button>
          )}
        </div>
      ) : filteredJobs.length === 0 ? (
        /* Filtered Empty State */
        <div className="empty-state">
          <div className="empty-state-icon" aria-hidden="true">
            <Search size={18} />
          </div>
          <div className="empty-state-title">No matching documents</div>
          <p>No saved processing records match your current search or filter criteria.</p>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            style={{ marginTop: 8 }}
            onClick={clearFilters}
          >
            Clear Filters
          </button>
        </div>
      ) : (
        <>
          {/* Desktop Table View */}
          <div className="history-table-wrap">
            <table className="history-table">
              <thead>
                <tr>
                  <th>Document &amp; Preview</th>
                  <th>Date &amp; Time</th>
                  <th>Crop Mode</th>
                  <th>Preset</th>
                  <th>Output Size</th>
                  <th>Status</th>
                  <th style={{ textAlign: "right" }}>Actions</th>
                </tr>
              </thead>
              <tbody>
                {filteredJobs.map((job) => {
                  const hasFinal =
                    job.status === "completed" &&
                    (!job.available_images || job.available_images.includes("final"));
                  const isActive = job.job_id === activeJobId;
                  const isExpanded = expandedJobId === job.job_id;
                  const isRunning =
                    job.status === "processing" || job.status === "queued";
                  const presetLabel = PRESET_LABELS[job.preset] || job.preset;
                  const cropModeLabel = getCropModeLabel(job);

                  return (
                    <React.Fragment key={job.job_id}>
                      <tr className={isActive ? "active-row" : ""}>
                        <td>
                          <div className="history-file-cell">
                            <div className="history-thumb-pair">
                              <div className="history-thumb-box" title="Original document">
                                {thumbErrors[`${job.job_id}:orig`] ? (
                                  <FileImage size={16} color="var(--color-text-3)" />
                                ) : (
                                  <AuthenticatedStageImage
                                    job={job}
                                    stageId="original"
                                    alt={`Original ${job.filename}`}
                                    loadingAttr="lazy"
                                    onError={() => markThumbError(`${job.job_id}:orig`)}
                                    fallback={<FileImage size={16} color="var(--color-text-3)" />}
                                  />
                                )}
                              </div>
                              {hasFinal && (
                                <>
                                  <ArrowRight
                                    size={12}
                                    className="history-thumb-arrow"
                                    aria-hidden="true"
                                  />
                                  <div
                                    className="history-thumb-box history-thumb-final"
                                    title="Final enhanced output"
                                  >
                                    {thumbErrors[`${job.job_id}:final`] ? (
                                      <FileImage size={16} color="var(--color-text-3)" />
                                    ) : (
                                      <AuthenticatedStageImage
                                        job={job}
                                        stageId="final"
                                        cacheBust={`${job.run_version || 1}`}
                                        alt={`Enhanced ${job.filename}`}
                                        loadingAttr="lazy"
                                        onError={() => markThumbError(`${job.job_id}:final`)}
                                        fallback={<FileImage size={16} color="var(--color-text-3)" />}
                                      />
                                    )}
                                  </div>
                                </>
                              )}
                            </div>

                            <div className="history-file-meta">
                              <div className="history-file-name" title={job.filename}>
                                {job.filename}
                              </div>
                              <div className="history-file-sub">
                                #{job.job_id.slice(0, 8)}
                                {job.processing_elapsed_ms != null
                                  ? ` · ${job.processing_elapsed_ms} ms`
                                  : ""}
                              </div>
                            </div>
                          </div>
                        </td>

                        <td className="text-small text-secondary">
                          {formatTimestamp(job.created_at)}
                        </td>

                        <td>
                          <span className={getCropModeBadgeClass(job)}>
                            {cropModeLabel}
                          </span>
                        </td>

                        <td>
                          <span className="badge">{presetLabel}</span>
                        </td>

                        <td className="text-mono">{formatDims(job)}</td>

                        <td>
                          <span className={statusBadgeClass(job.status)}>
                            {job.status}
                          </span>
                        </td>

                        <td style={{ textAlign: "right" }}>
                          <div className="history-actions-cell">
                            <button
                              type="button"
                              className="btn btn-primary btn-sm"
                              onClick={() => onSelectJob(job.job_id)}
                            >
                              <span>Open</span>
                              <ArrowUpRight size={13} />
                            </button>

                            {job.status === "completed" && (
                              <button
                                type="button"
                                className="btn btn-secondary btn-icon btn-sm"
                                disabled={downloadingKey === `${job.job_id}:png`}
                                onClick={() => handleQuickDownload(job, "png")}
                                title="Download final PNG"
                                aria-label={`Download ${job.filename} as PNG`}
                              >
                                <Download size={14} />
                              </button>
                            )}

                            {onDeleteJob && (
                              <button
                                type="button"
                                className="btn btn-ghost btn-icon btn-sm btn-danger-ghost"
                                disabled={isRunning}
                                onClick={() => {
                                  setActionError("");
                                  setPendingDeleteJob(job);
                                }}
                                title={
                                  isRunning
                                    ? "Cannot delete while processing"
                                    : `Delete ${job.filename}`
                                }
                                aria-label={`Delete ${job.filename}`}
                              >
                                <Trash2 size={14} />
                              </button>
                            )}

                            <button
                              type="button"
                              className="btn btn-ghost btn-icon btn-sm"
                              onClick={() =>
                                setExpandedJobId(isExpanded ? null : job.job_id)
                              }
                              aria-expanded={isExpanded}
                              aria-label={`Toggle details for ${job.filename}`}
                              title="Document details"
                            >
                              {isExpanded ? (
                                <ChevronUp size={15} />
                              ) : (
                                <ChevronDown size={15} />
                              )}
                            </button>
                          </div>
                        </td>
                      </tr>

                      {isExpanded && (
                        <tr className="history-detail-row">
                          <td colSpan={7}>
                            <div className="history-detail-layout">
                              <div className="history-detail-previews">
                                <div className="history-preview-card">
                                  <span className="history-preview-label">Original</span>
                                  <div className="history-preview-frame">
                                    {thumbErrors[`${job.job_id}:orig`] ? (
                                      <FileImage size={20} color="var(--color-text-3)" />
                                    ) : (
                                      <AuthenticatedStageImage
                                        job={job}
                                        stageId="original"
                                        alt={`Original ${job.filename}`}
                                        loadingAttr="lazy"
                                        fallback={<FileImage size={20} color="var(--color-text-3)" />}
                                      />
                                    )}
                                  </div>
                                </div>

                                {hasFinal && (
                                  <div className="history-preview-card">
                                    <span className="history-preview-label">
                                      Final Enhanced
                                    </span>
                                    <div className="history-preview-frame">
                                      {thumbErrors[`${job.job_id}:final`] ? (
                                        <FileImage size={20} color="var(--color-text-3)" />
                                      ) : (
                                        <AuthenticatedStageImage
                                          job={job}
                                          stageId="final"
                                          cacheBust={`${job.run_version || 1}`}
                                          alt={`Final enhanced ${job.filename}`}
                                          loadingAttr="lazy"
                                          fallback={<FileImage size={20} color="var(--color-text-3)" />}
                                        />
                                      )}
                                    </div>
                                  </div>
                                )}
                              </div>

                              <div className="history-detail-info">
                                <div className="history-detail-grid">
                                  <div className="meta-item">
                                    <div className="meta-label">Job ID</div>
                                    <div className="meta-value text-mono">{job.job_id}</div>
                                  </div>
                                  <div className="meta-item">
                                    <div className="meta-label">Original Size</div>
                                    <div className="meta-value text-mono">
                                      {job.width}&times;{job.height} px
                                    </div>
                                  </div>
                                  <div className="meta-item">
                                    <div className="meta-label">Final Output Size</div>
                                    <div className="meta-value text-mono">
                                      {formatDims(job)}
                                    </div>
                                  </div>
                                  <div className="meta-item">
                                    <div className="meta-label">Crop Mode</div>
                                    <div className="meta-value">{cropModeLabel}</div>
                                  </div>
                                  <div className="meta-item">
                                    <div className="meta-label">Processing Stages</div>
                                    <div className="meta-value text-mono">
                                      {job.completed_stages_count ?? 0} /{" "}
                                      {job.stages_count ?? 0} completed
                                    </div>
                                  </div>
                                  <div className="meta-item">
                                    <div className="meta-label">Processing Duration</div>
                                    <div className="meta-value text-mono">
                                      {job.processing_elapsed_ms != null
                                        ? `${job.processing_elapsed_ms} ms`
                                        : "—"}
                                    </div>
                                  </div>
                                </div>

                                {job.status === "completed" && (
                                  <div className="history-detail-downloads">
                                    <span className="meta-label">Download Output:</span>
                                    {["png", "jpg", "pdf"].map((fmt) => (
                                      <button
                                        key={fmt}
                                        type="button"
                                        className="btn btn-secondary btn-sm"
                                        disabled={downloadingKey === `${job.job_id}:${fmt}`}
                                        onClick={() => handleQuickDownload(job, fmt)}
                                      >
                                        <Download size={13} />
                                        <span>{fmt.toUpperCase()}</span>
                                      </button>
                                    ))}
                                  </div>
                                )}
                              </div>
                            </div>
                          </td>
                        </tr>
                      )}
                    </React.Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>

          {/* Mobile Card List View */}
          <div className="history-mobile-cards">
            {filteredJobs.map((job) => {
              const hasFinal =
                job.status === "completed" &&
                (!job.available_images || job.available_images.includes("final"));
              const isActive = job.job_id === activeJobId;
              const isRunning =
                job.status === "processing" || job.status === "queued";
              const presetLabel = PRESET_LABELS[job.preset] || job.preset;
              const cropModeLabel = getCropModeLabel(job);

              return (
                <article
                  key={job.job_id}
                  className={`history-mobile-card ${isActive ? "active-row" : ""}`}
                >
                  <div className="history-item-top">
                    <div className="history-file-cell">
                      <div className="history-thumb-pair">
                        <div className="history-thumb-box">
                          {thumbErrors[`${job.job_id}:orig`] ? (
                            <FileImage size={16} color="var(--color-text-3)" />
                          ) : (
                            <AuthenticatedStageImage
                              job={job}
                              stageId="original"
                              alt={`Original ${job.filename}`}
                              loadingAttr="lazy"
                              onError={() => markThumbError(`${job.job_id}:orig`)}
                              fallback={<FileImage size={16} color="var(--color-text-3)" />}
                            />
                          )}
                        </div>
                        {hasFinal && (
                          <div className="history-thumb-box history-thumb-final">
                            {thumbErrors[`${job.job_id}:final`] ? (
                              <FileImage size={16} color="var(--color-text-3)" />
                            ) : (
                              <AuthenticatedStageImage
                                job={job}
                                stageId="final"
                                cacheBust={`${job.run_version || 1}`}
                                alt={`Enhanced ${job.filename}`}
                                loadingAttr="lazy"
                                onError={() => markThumbError(`${job.job_id}:final`)}
                                fallback={<FileImage size={16} color="var(--color-text-3)" />}
                              />
                            )}
                          </div>
                        )}
                      </div>
                      <div className="history-file-meta">
                        <div className="history-file-name">{job.filename}</div>
                        <div className="history-file-sub">
                          {formatTimestamp(job.created_at)}
                        </div>
                      </div>
                    </div>
                    <span className={statusBadgeClass(job.status)}>{job.status}</span>
                  </div>

                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                    <span className={getCropModeBadgeClass(job)}>{cropModeLabel}</span>
                    <span className="badge">{presetLabel}</span>
                    <span className="badge text-mono">{formatDims(job)}</span>
                    {job.processing_elapsed_ms != null && (
                      <span className="badge text-mono">
                        <Clock size={11} /> {job.processing_elapsed_ms} ms
                      </span>
                    )}
                  </div>

                  <div style={{ display: "flex", gap: 8 }}>
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      style={{ flex: 1 }}
                      onClick={() => onSelectJob(job.job_id)}
                    >
                      <span>Open in Workspace</span>
                      <ArrowUpRight size={13} />
                    </button>
                    {job.status === "completed" && (
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        disabled={downloadingKey === `${job.job_id}:png`}
                        onClick={() => handleQuickDownload(job, "png")}
                      >
                        <Download size={13} />
                        <span>PNG</span>
                      </button>
                    )}
                    {onDeleteJob && (
                      <button
                        type="button"
                        className="btn btn-ghost btn-icon btn-sm btn-danger-ghost"
                        disabled={isRunning}
                        onClick={() => {
                          setActionError("");
                          setPendingDeleteJob(job);
                        }}
                        aria-label={`Delete ${job.filename}`}
                      >
                        <Trash2 size={14} />
                      </button>
                    )}
                  </div>
                </article>
              );
            })}
          </div>
        </>
      )}

      <p className="history-footnote">
        Processing history is stored persistently in local SQLite storage and survives server
        restarts. Deleting a record permanently removes its database entry and associated files.
      </p>

      {/* Individual Delete Confirmation Modal */}
      {pendingDeleteJob && (
        <div
          className="modal-backdrop"
          role="presentation"
          onClick={() => {
            if (!deleting) setPendingDeleteJob(null);
          }}
        >
          <div
            className="modal-card history-delete-modal"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="delete-dialog-title"
            aria-describedby="delete-dialog-desc"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="history-delete-modal-head">
              <div className="history-delete-icon" aria-hidden="true">
                <Trash2 size={18} />
              </div>
              <div>
                <h2 id="delete-dialog-title" className="history-delete-title">
                  Delete processing record?
                </h2>
                <p id="delete-dialog-desc" className="history-delete-desc">
                  Are you sure you want to delete this processing record and its associated
                  stored files?
                </p>
              </div>
            </div>

            <div className="history-delete-target">
              <div className="history-file-name" title={pendingDeleteJob.filename}>
                {pendingDeleteJob.filename}
              </div>
              <div className="history-file-sub">
                Job #{pendingDeleteJob.job_id.slice(0, 8)} &bull;{" "}
                {getCropModeLabel(pendingDeleteJob)} &bull;{" "}
                {formatTimestamp(pendingDeleteJob.created_at)}
              </div>
            </div>

            <div className="history-delete-actions">
              <button
                ref={cancelBtnRef}
                type="button"
                className="btn btn-secondary btn-sm"
                disabled={deleting}
                onClick={() => setPendingDeleteJob(null)}
              >
                Cancel
              </button>
              <button
                type="button"
                className="btn btn-danger btn-sm"
                disabled={deleting}
                onClick={handleConfirmDelete}
              >
                {deleting ? (
                  <>
                    <Loader2 size={14} className="spin" />
                    <span>Deleting…</span>
                  </>
                ) : (
                  <>
                    <Trash2 size={14} />
                    <span>Delete Record</span>
                  </>
                )}
              </button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
