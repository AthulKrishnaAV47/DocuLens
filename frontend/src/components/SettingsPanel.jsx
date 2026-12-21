import React, { useState } from "react";
import {
  CheckCircle2,
  Database,
  Loader2,
  LogOut,
  Monitor,
  Moon,
  Palette,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  SlidersHorizontal,
  Sun,
  Terminal,
  Trash2,
  User,
} from "lucide-react";
import { isFirebaseAuthMode } from "../services/firebase.js";
import ProcessingPipeline from "./ProcessingPipeline.jsx";
import IntermediateResults from "./IntermediateResults.jsx";
import ImageAnalysis from "./ImageAnalysis.jsx";

const PRESETS = [
  {
    id: "color_scan",
    label: "Color Scan",
    desc: "Brightens paper background while preserving colored ink and logos",
  },
  {
    id: "bw_crisp",
    label: "Crisp B&W",
    desc: "High-contrast black and white for crisp, readable text",
  },
  {
    id: "original",
    label: "Original",
    desc: "Straightens and crops without altering original colors",
  },
];

export default function SettingsPanel({
  mode = "workspace", // "workspace" | "page"
  preset,
  cropEnabled,
  defaultCompareView = "side-by-side",
  reducedMotion = false,
  theme = "light",
  user = null,
  loggingOut = false,
  apiHealth = "online",
  historyCount = 0,
  activeJob = null,
  originalUrl = null,
  hasActiveJob,
  isProcessing,
  onPresetChange,
  onCropToggle,
  onCompareViewChange,
  onReducedMotionChange,
  onThemeChange,
  onLogout,
  onResetCorners,
  onStartProcessing,
  onTestConnection,
  onClearLocalPreferences,
}) {
  const [settingsTab, setSettingsTab] = useState("preferences"); // preferences | diagnostics
  const [testingApi, setTestingApi] = useState(false);
  const [confirmClear, setConfirmClear] = useState(false);
  const [savedNotice, setSavedNotice] = useState("");

  const flashNotice = (msg) => {
    setSavedNotice(msg);
    setTimeout(() => setSavedNotice(""), 2500);
  };

  // Compact Left Panel inside Optional Advanced Edit Mode
  if (mode !== "page") {
    return (
      <section className="workspace-panel" aria-label="Enhancement options">
        <div className="panel-heading">
          <h3>
            <SlidersHorizontal size={14} />
            <span>Enhancement Style</span>
          </h3>
        </div>

        <div className="preset-list" role="radiogroup" aria-label="Enhancement style">
          {PRESETS.map((item) => (
            <button
              key={item.id}
              type="button"
              role="radio"
              aria-checked={preset === item.id}
              className={`preset-option ${preset === item.id ? "active" : ""}`}
              disabled={isProcessing}
              onClick={() => onPresetChange(item.id)}
            >
              <strong>{item.label}</strong>
              <span>{item.desc}</span>
            </button>
          ))}
        </div>

        <label className="toggle-row">
          <span>Crop to document edges</span>
          <span className="switch">
            <input
              type="checkbox"
              checked={cropEnabled}
              disabled={isProcessing}
              onChange={(e) => onCropToggle(e.target.checked)}
            />
            <span className="switch-track" aria-hidden="true" />
          </span>
        </label>

        {hasActiveJob && (
          <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 16 }}>
            <button
              type="button"
              className="btn btn-primary btn-full"
              disabled={isProcessing}
              aria-busy={isProcessing}
              onClick={onStartProcessing}
            >
              {isProcessing ? (
                <Loader2 size={15} className="spin" />
              ) : (
                <Play size={15} />
              )}
              <span>{isProcessing ? "Enhancing…" : "Apply Changes"}</span>
            </button>

            {onResetCorners && (
              <button
                type="button"
                className="btn btn-ghost btn-sm btn-full"
                disabled={isProcessing || !cropEnabled}
                onClick={onResetCorners}
              >
                <RotateCcw size={13} />
                <span>Reset Corners</span>
              </button>
            )}
          </div>
        )}
      </section>
    );
  }

  // Full Settings View: User Preferences (default) + Separated Developer Diagnostics
  const apiBaseLabel =
    import.meta.env.VITE_API_BASE_URL || window.location.origin;

  const handleTestApi = async () => {
    if (!onTestConnection || testingApi) return;
    setTestingApi(true);
    try {
      await onTestConnection();
      flashNotice("Service connection verified.");
    } finally {
      setTestingApi(false);
    }
  };

  const handleConfirmClear = () => {
    onClearLocalPreferences?.();
    setConfirmClear(false);
    flashNotice("Preferences reset to defaults.");
  };

  return (
    <div className="settings-section-stack">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 12 }}>
        <div className="settings-tabs" role="tablist" aria-label="Settings sections">
          <button
            type="button"
            role="tab"
            aria-selected={settingsTab === "preferences"}
            className={`seg-btn ${settingsTab === "preferences" ? "active" : ""}`}
            onClick={() => setSettingsTab("preferences")}
          >
            Preferences
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={settingsTab === "diagnostics"}
            className={`seg-btn ${settingsTab === "diagnostics" ? "active" : ""}`}
            onClick={() => setSettingsTab("diagnostics")}
          >
            <Terminal
              size={13}
              style={{ display: "inline", marginRight: 5, verticalAlign: "-2px" }}
            />
            Developer Diagnostics
          </button>
        </div>
      </div>

      {savedNotice && (
        <div className="alert alert-success" role="status">
          <div className="alert-left">
            <CheckCircle2 size={16} />
            <span>{savedNotice}</span>
          </div>
        </div>
      )}

      {settingsTab === "preferences" ? (
        <div className="settings-grid-two">
          {/* User Preferences */}
          <section className="card" aria-label="Scanning preferences">
            <div className="card-header" style={{ marginBottom: 14 }}>
              <div>
                <h2 className="card-title">
                  <SlidersHorizontal size={18} />
                  <span>Scanning Preferences</span>
                </h2>
                <p className="card-subtitle">
                  Choose your default enhancement style and document view.
                </p>
              </div>
            </div>

            <div className="field-label">Default Enhancement Style</div>
            <div className="preset-list" role="radiogroup" aria-label="Default enhancement style">
              {PRESETS.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  role="radio"
                  aria-checked={preset === item.id}
                  className={`preset-option ${preset === item.id ? "active" : ""}`}
                  onClick={() => {
                    onPresetChange(item.id);
                    flashNotice(`Default style set to ${item.label}.`);
                  }}
                >
                  <strong>{item.label}</strong>
                  <span>{item.desc}</span>
                </button>
              ))}
            </div>

            <label className="toggle-row">
              <span>Automatically crop to document edges</span>
              <span className="switch">
                <input
                  type="checkbox"
                  checked={cropEnabled}
                  onChange={(e) => {
                    onCropToggle(e.target.checked);
                    flashNotice(
                      e.target.checked
                        ? "Automatic cropping enabled."
                        : "Full-image enhancement enabled."
                    );
                  }}
                />
                <span className="switch-track" aria-hidden="true" />
              </span>
            </label>

            {onCompareViewChange && (
              <div className="settings-row" style={{ marginTop: 12 }}>
                <div className="settings-row-copy">
                  <strong>Default Result View</strong>
                  <span>How enhanced documents open after scanning</span>
                </div>
                <div className="segmented" role="group" aria-label="Default result view">
                  <button
                    type="button"
                    className={`seg-btn ${defaultCompareView === "side-by-side" ? "active" : ""}`}
                    onClick={() => {
                      onCompareViewChange("side-by-side");
                      flashNotice("Default result view set to Side by Side.");
                    }}
                  >
                    Side by Side
                  </button>
                  <button
                    type="button"
                    className={`seg-btn ${defaultCompareView === "enhanced" ? "active" : ""}`}
                    onClick={() => {
                      onCompareViewChange("enhanced");
                      flashNotice("Default result view set to Enhanced.");
                    }}
                  >
                    Enhanced
                  </button>
                  <button
                    type="button"
                    className={`seg-btn ${defaultCompareView === "original" ? "active" : ""}`}
                    onClick={() => {
                      onCompareViewChange("original");
                      flashNotice("Default result view set to Original.");
                    }}
                  >
                    Original
                  </button>
                  <button
                    type="button"
                    className={`seg-btn ${defaultCompareView === "slider" ? "active" : ""}`}
                    onClick={() => {
                      onCompareViewChange("slider");
                      flashNotice("Default result view set to Slider (when aligned).");
                    }}
                  >
                    Slider
                  </button>
                </div>
              </div>
            )}
          </section>

          <div className="settings-section-stack">
            {/* Account Information */}
            {user && (
              <section className="card" aria-label="Account information">
                <div className="card-header" style={{ marginBottom: 12 }}>
                  <div>
                    <h2 className="card-title">
                      <User size={18} />
                      <span>Account</span>
                    </h2>
                    <p className="card-subtitle">
                      Signed-in identity and workspace isolation details.
                    </p>
                  </div>
                  <span className="badge badge-success">
                    <ShieldCheck size={12} style={{ marginRight: 4 }} aria-hidden="true" />
                    Authenticated
                  </span>
                </div>

                <div className="inspector-list" style={{ marginBottom: 12 }}>
                  <div className="inspector-row">
                    <span className="inspector-key">Display Name</span>
                    <span className="inspector-val">{user.name || "Google Account"}</span>
                  </div>
                  <div className="inspector-row">
                    <span className="inspector-key">Auth Provider</span>
                    <span className="inspector-val text-mono">
                      {isFirebaseAuthMode()
                        ? "Firebase Auth (Google)"
                        : "OpenAuth (Google OAuth 2.0 PKCE)"}
                    </span>
                  </div>
                  <div className="inspector-row">
                    <span className="inspector-key">Saved Documents</span>
                    <span className="inspector-val text-mono">{historyCount}</span>
                  </div>
                </div>

                {onLogout && (
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    disabled={loggingOut}
                    onClick={onLogout}
                  >
                    <LogOut size={14} aria-hidden="true" />
                    <span>{loggingOut ? "Signing out…" : "Sign out"}</span>
                  </button>
                )}
              </section>
            )}

            {/* Appearance */}
            <section className="card" aria-label="Appearance settings">
              <div className="card-header" style={{ marginBottom: 10 }}>
                <div>
                  <h2 className="card-title">
                    <Palette size={18} />
                    <span>Appearance</span>
                  </h2>
                  <p className="card-subtitle">
                    Choose Light, Dark, or follow your operating system theme. Document scans always render in true colors.
                  </p>
                </div>
                <span className="badge badge-primary">
                  {theme === "dark" ? "Dark" : theme === "system" ? "System" : "Light"}
                </span>
              </div>

              {onThemeChange && (
                <div className="settings-row" style={{ marginBottom: 12 }}>
                  <div className="settings-row-copy">
                    <strong>Theme</strong>
                    <span>Applies immediately across all pages and persists locally</span>
                  </div>
                  <div className="segmented" role="group" aria-label="Color theme">
                    <button
                      type="button"
                      className={`seg-btn ${theme === "light" ? "active" : ""}`}
                      aria-pressed={theme === "light"}
                      onClick={() => {
                        onThemeChange("light");
                        flashNotice("Light theme enabled.");
                      }}
                    >
                      <Sun size={13} style={{ display: "inline", marginRight: 4, verticalAlign: "-2px" }} aria-hidden="true" />
                      Light
                    </button>
                    <button
                      type="button"
                      className={`seg-btn ${theme === "dark" ? "active" : ""}`}
                      aria-pressed={theme === "dark"}
                      onClick={() => {
                        onThemeChange("dark");
                        flashNotice("Dark theme enabled.");
                      }}
                    >
                      <Moon size={13} style={{ display: "inline", marginRight: 4, verticalAlign: "-2px" }} aria-hidden="true" />
                      Dark
                    </button>
                    <button
                      type="button"
                      className={`seg-btn ${theme === "system" ? "active" : ""}`}
                      aria-pressed={theme === "system"}
                      onClick={() => {
                        onThemeChange("system");
                        flashNotice("Theme synced to system preference.");
                      }}
                    >
                      <Monitor size={13} style={{ display: "inline", marginRight: 4, verticalAlign: "-2px" }} aria-hidden="true" />
                      System
                    </button>
                  </div>
                </div>
              )}

              {onReducedMotionChange && (
                <label className="settings-row" style={{ cursor: "pointer" }}>
                  <div className="settings-row-copy">
                    <strong>Reduce Motion</strong>
                    <span>Minimize interface transitions and animations</span>
                  </div>
                  <span className="switch">
                    <input
                      type="checkbox"
                      checked={reducedMotion}
                      onChange={(e) => {
                        onReducedMotionChange(e.target.checked);
                        flashNotice(
                          e.target.checked
                            ? "Reduced motion enabled."
                            : "Standard transitions restored."
                        );
                      }}
                    />
                    <span className="switch-track" aria-hidden="true" />
                  </span>
                </label>
              )}
            </section>

            {/* Saved Preferences & Session */}
            <section className="card" aria-label="Saved preferences">
              <div className="card-header" style={{ marginBottom: 12 }}>
                <div>
                  <h2 className="card-title">
                    <Database size={18} />
                    <span>Preferences &amp; Privacy</span>
                  </h2>
                  <p className="card-subtitle">
                    Original photos remain unchanged. Scanned files are cleared automatically after your session.
                  </p>
                </div>
              </div>

              {!confirmClear ? (
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={() => setConfirmClear(true)}
                >
                  <Trash2 size={14} />
                  <span>Reset Saved Preferences</span>
                </button>
              ) : (
                <div className="settings-confirm-bar" role="alert">
                  <span>
                    Reset your saved scanning preferences to defaults? Your scanned documents will not be affected.
                  </span>
                  <div style={{ display: "inline-flex", gap: 6 }}>
                    <button
                      type="button"
                      className="btn btn-danger btn-sm"
                      onClick={handleConfirmClear}
                    >
                      Confirm Reset
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => setConfirmClear(false)}
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              )}
            </section>
          </div>
        </div>
      ) : (
        /* Separated Developer Diagnostics Tab (OpenCV Pipeline, API, Intermediates) */
        <div className="diagnostics-stack">
          <div className="settings-grid-two">
            <section className="card" aria-label="Backend diagnostics">
              <div className="card-header" style={{ marginBottom: 12 }}>
                <div>
                  <h2 className="card-title">
                    <Terminal size={18} />
                    <span>Backend &amp; Engine Diagnostics</span>
                  </h2>
                  <p className="card-subtitle">
                    Technical connection and traditional computer-vision engine telemetry.
                  </p>
                </div>
                {onTestConnection && (
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    disabled={testingApi}
                    onClick={handleTestApi}
                  >
                    <RefreshCw size={13} className={testingApi ? "spin" : ""} />
                    <span>Test Connection</span>
                  </button>
                )}
              </div>

              <div className="inspector-list">
                <div className="inspector-row">
                  <span className="inspector-key">Flask API Status</span>
                  <span
                    className={`badge ${
                      apiHealth === "online"
                        ? "badge-success"
                        : apiHealth === "offline"
                        ? "badge-error"
                        : ""
                    }`}
                  >
                    {apiHealth === "online"
                      ? "Connected"
                      : apiHealth === "offline"
                      ? "Offline"
                      : "Checking…"}
                  </span>
                </div>
                <div className="inspector-row">
                  <span className="inspector-key">API Endpoint</span>
                  <span className="inspector-val text-mono">{apiBaseLabel}</span>
                </div>
                <div className="inspector-row">
                  <span className="inspector-key">CV Engine</span>
                  <span className="inspector-val text-mono">
                    OpenCV (Lab edges, GrabCut, Hough, Sauvola)
                  </span>
                </div>
                <div className="inspector-row">
                  <span className="inspector-key">Session Jobs</span>
                  <span className="inspector-val text-mono">{historyCount} / 30 max (2h TTL)</span>
                </div>
                <div className="inspector-row">
                  <span className="inspector-key">Frontend Build</span>
                  <span className="inspector-val text-mono">DocuLens v2.0.0 (React + Vite)</span>
                </div>
              </div>
            </section>

            {activeJob?.initial_analysis ? (
              <ImageAnalysis
                analysis={activeJob.final_analysis || activeJob.initial_analysis}
                title={`Active Job Quality Metrics (#${activeJob.job_id.slice(0, 8)})`}
              />
            ) : (
              <section className="card">
                <div className="empty-state">
                  <div className="empty-state-title">No active document selected</div>
                  <p>
                    Scan or open a document to inspect its OpenCV pipeline stages,
                    intermediate masks, and Laplacian/contrast diagnostics here.
                  </p>
                </div>
              </section>
            )}
          </div>

          {activeJob && (
            <>
              <ProcessingPipeline job={activeJob} />
              <IntermediateResults job={activeJob} originalUrl={originalUrl} />
            </>
          )}
        </div>
      )}
    </div>
  );
}
