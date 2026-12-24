import React, { Suspense, lazy, useCallback, useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  ArrowLeft,
  ArrowRight,
  Loader2,
  SlidersHorizontal,
} from "lucide-react";
import {
  checkHealth,
  deleteJob,
  fetchSampleAsFile,
  getAuthSession,
  getJobResults,
  getJobStatus,
  listJobs,
  listSamples,
  logoutSession,
  setUnauthorizedHandler,
  startProcessing,
  uploadImage,
} from "./services/api.js";
import { useAuthenticatedImage } from "./hooks/useAuthenticatedImage.js";
import {
  handleFirebaseRedirectResult,
  isFirebaseAuthMode,
  isFirebaseConfigured,
  signOutFirebase,
  subscribeFirebaseAuth,
} from "./services/firebase.js";
import LoginPage from "./components/LoginPage.jsx";
import Navbar from "./components/Navbar.jsx";
import Sidebar from "./components/Sidebar.jsx";
import Dashboard from "./components/Dashboard.jsx";
import ImageUploader from "./components/ImageUploader.jsx";
import CornerEditor from "./components/CornerEditor.jsx";
import ProcessingPipeline from "./components/ProcessingPipeline.jsx";
import IntermediateResults from "./components/IntermediateResults.jsx";
import FinalResult from "./components/FinalResult.jsx";
import SettingsPanel from "./components/SettingsPanel.jsx";
import ErrorMessage from "./components/ErrorMessage.jsx";
import LoadingIndicator from "./components/LoadingIndicator.jsx";

// Lazy-load History view so initial load stays fast
const ProcessingHistory = lazy(() => import("./components/ProcessingHistory.jsx"));

const VALID_VIEWS = new Set(["dashboard", "workspace", "history", "settings"]);
const SIDEBAR_STORAGE_KEY = "doculens_sidebar_collapsed";
const PREFS_STORAGE_KEY = "doculens_preferences";
const THEME_STORAGE_KEY = "doculens_theme";
const VALID_THEMES = new Set(["light", "dark", "system"]);

function loadTheme() {
  try {
    const stored = localStorage.getItem(THEME_STORAGE_KEY);
    return VALID_THEMES.has(stored) ? stored : "light";
  } catch {
    return "light";
  }
}

function resolveEffectiveTheme(pref) {
  if (pref === "system") {
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
      ? "dark"
      : "light";
  }
  return pref === "dark" ? "dark" : "light";
}

const DEFAULT_PREFS = {
  preset: "color_scan",
  cropEnabled: true,
  defaultCompareView: "side-by-side",
  reducedMotion: false,
};

function loadPreferences() {
  try {
    const raw = localStorage.getItem(PREFS_STORAGE_KEY);
    if (!raw) return DEFAULT_PREFS;
    const parsed = JSON.parse(raw);
    return {
      preset: ["color_scan", "bw_crisp", "original"].includes(parsed.preset)
        ? parsed.preset
        : DEFAULT_PREFS.preset,
      cropEnabled:
        typeof parsed.cropEnabled === "boolean"
          ? parsed.cropEnabled
          : DEFAULT_PREFS.cropEnabled,
      defaultCompareView: ["original", "enhanced", "side-by-side"].includes(
        parsed.defaultCompareView
      )
        ? parsed.defaultCompareView
        : DEFAULT_PREFS.defaultCompareView,
      reducedMotion: Boolean(parsed.reducedMotion),
    };
  } catch {
    return DEFAULT_PREFS;
  }
}

function getViewFromHash() {
  const rawHash = (window.location.hash || "").split("?")[0];
  const raw = rawHash.replace(/^#\/?/, "").toLowerCase();
  return VALID_VIEWS.has(raw) ? raw : "dashboard";
}

function getAuthErrorFromUrl() {
  try {
    const hashQuery = (window.location.hash || "").split("?")[1] || "";
    const params = new URLSearchParams(hashQuery || window.location.search);
    return params.get("auth_error");
  } catch {
    return null;
  }
}

function buildPollSignature(data) {
  if (!data) return "";
  const stagesSig = (data.stages || [])
    .map((s) => `${s.id}:${s.status}:${s.image_stage_id || ""}`)
    .join(",");
  return `${data.status}|${data.progress}|${data.current_stage || ""}|${data.run_version}|${stagesSig}`;
}

export default function App() {
  const [activeView, setActiveView] = useState(getViewFromHash);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => {
    try {
      return localStorage.getItem(SIDEBAR_STORAGE_KEY) === "true";
    } catch {
      return false;
    }
  });
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  const [authState, setAuthState] = useState("checking"); // checking | unauthenticated | authenticated
  const [authUser, setAuthUser] = useState(null);
  const [authError, setAuthError] = useState(getAuthErrorFromUrl);
  const [googleConfigured, setGoogleConfigured] = useState(true);
  const [authServiceUnavailable, setAuthServiceUnavailable] = useState(false);
  const [loggingOut, setLoggingOut] = useState(false);

  const [initialPrefs] = useState(loadPreferences);
  const [theme, setTheme] = useState(loadTheme);
  const [apiHealth, setApiHealth] = useState("checking");
  const [authMismatch, setAuthMismatch] = useState(null);
  const [samples, setSamples] = useState([]);
  const [jobs, setJobs] = useState([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState(null);
  const [activeJob, setActiveJob] = useState(null);
  const [advancedEditOpen, setAdvancedEditOpen] = useState(false);
  const [corners, setCorners] = useState([]);
  const [preset, setPreset] = useState(initialPrefs.preset);
  const [cropEnabled, setCropEnabled] = useState(initialPrefs.cropEnabled);
  const [defaultCompareView, setDefaultCompareView] = useState(
    initialPrefs.defaultCompareView
  );
  const [resultViewMode, setResultViewMode] = useState(
    initialPrefs.defaultCompareView
  );
  const [reducedMotion, setReducedMotion] = useState(initialPrefs.reducedMotion);

  const [uploading, setUploading] = useState(false);
  const [uploadProgress, setUploadProgress] = useState(0);
  const [error, setError] = useState(null);
  const [successMsg, setSuccessMsg] = useState(null);

  const pollTimerRef = useRef(null);
  const pollAbortRef = useRef(null);
  const lastPollSigRef = useRef("");
  const startInFlightRef = useRef(false);
  const uploadInFlightRef = useRef(false);
  const cropSnapshotRef = useRef(null);

  const navigate = useCallback((view) => {
    const next = VALID_VIEWS.has(view) ? view : "dashboard";
    setActiveView(next);
    const targetHash = `#/${next}`;
    if (window.location.hash !== targetHash) {
      window.location.hash = targetHash;
    }
  }, []);

  useEffect(() => {
    const onHashChange = () => setActiveView(getViewFromHash());
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  const toggleSidebarCollapse = useCallback(() => {
    setSidebarCollapsed((prev) => {
      const next = !prev;
      try {
        localStorage.setItem(SIDEBAR_STORAGE_KEY, String(next));
      } catch {
        // Ignore storage errors
      }
      return next;
    });
  }, []);

  useEffect(() => {
    try {
      localStorage.setItem(
        PREFS_STORAGE_KEY,
        JSON.stringify({ preset, cropEnabled, defaultCompareView, reducedMotion })
      );
    } catch {
      // Ignore storage errors
    }
  }, [preset, cropEnabled, defaultCompareView, reducedMotion]);

  useEffect(() => {
    setResultViewMode(defaultCompareView);
  }, [defaultCompareView]);

  useEffect(() => {
    document.documentElement.dataset.reducedMotion = reducedMotion ? "true" : "false";
  }, [reducedMotion]);

  useEffect(() => {
    const applyTheme = () => {
      const resolved = resolveEffectiveTheme(theme);
      document.documentElement.dataset.theme = resolved;
      document.documentElement.dataset.themePreference = theme;
      document.documentElement.style.colorScheme = resolved;
    };

    applyTheme();
    try {
      localStorage.setItem(THEME_STORAGE_KEY, theme);
    } catch {
      // Ignore storage errors
    }

    if (theme !== "system" || !window.matchMedia) return undefined;
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = () => applyTheme();
    if (mq.addEventListener) {
      mq.addEventListener("change", onChange);
      return () => mq.removeEventListener("change", onChange);
    }
    mq.addListener(onChange);
    return () => mq.removeListener(onChange);
  }, [theme]);

  const stopPolling = useCallback(() => {
    if (pollTimerRef.current) {
      clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    if (pollAbortRef.current) {
      pollAbortRef.current.abort();
      pollAbortRef.current = null;
    }
    lastPollSigRef.current = "";
  }, []);

  const refreshHistory = useCallback(async () => {
    setHistoryLoading(true);
    setHistoryError(null);
    try {
      const list = await listJobs();
      setJobs(list);
    } catch (err) {
      setHistoryError(err.message || "Could not load recent documents.");
    } finally {
      setHistoryLoading(false);
    }
  }, []);

  const inspectHealthProvider = useCallback((health) => {
    const backendMode = health?.auth_mode;
    const frontendMode = isFirebaseAuthMode() ? "firebase" : "openauth";
    if (
      health?.auth_enabled !== false &&
      (backendMode === "openauth" || backendMode === "firebase") &&
      backendMode !== frontendMode
    ) {
      setAuthMismatch({ frontend: frontendMode, backend: backendMode });
    } else {
      setAuthMismatch(null);
    }
  }, []);

  const testBackendConnection = useCallback(async () => {
    setApiHealth("checking");
    try {
      const health = await checkHealth();
      setApiHealth("online");
      inspectHealthProvider(health);
      await refreshHistory();
    } catch {
      setApiHealth("offline");
    }
  }, [inspectHealthProvider, refreshHistory]);

  const handleClearLocalPreferences = useCallback(() => {
    try {
      localStorage.removeItem(PREFS_STORAGE_KEY);
      localStorage.removeItem(THEME_STORAGE_KEY);
    } catch {
      // Ignore storage errors
    }
    setPreset(DEFAULT_PREFS.preset);
    setCropEnabled(DEFAULT_PREFS.cropEnabled);
    setDefaultCompareView(DEFAULT_PREFS.defaultCompareView);
    setReducedMotion(DEFAULT_PREFS.reducedMotion);
    setTheme("light");
  }, []);

  const clearUserWorkspaceState = useCallback(() => {
    stopPolling();
    setJobs([]);
    setSamples([]);
    setActiveJob(null);
    setAdvancedEditOpen(false);
    setCorners([]);
    setError(null);
    setSuccessMsg(null);
    setHistoryError(null);
  }, [stopPolling]);

  const handleLogout = useCallback(async () => {
    if (loggingOut) return;
    setLoggingOut(true);
    try {
      if (isFirebaseAuthMode()) {
        await signOutFirebase();
      } else {
        await logoutSession();
      }
    } catch {
      // Clear client state even if server session already expired
    } finally {
      clearUserWorkspaceState();
      setAuthUser(null);
      setAuthError(null);
      setAuthState("unauthenticated");
      setLoggingOut(false);
      if (window.location.hash !== "#/login") {
        window.location.hash = "#/login";
      }
    }
  }, [clearUserWorkspaceState, loggingOut]);

  useEffect(() => {
    setUnauthorizedHandler((msg) => {
      if (isFirebaseAuthMode()) {
        signOutFirebase().catch(() => {});
      }
      clearUserWorkspaceState();
      setAuthUser(null);
      setAuthError(msg || "session_expired");
      setAuthState("unauthenticated");
      if (window.location.hash !== "#/login") {
        window.location.hash = "#/login";
      }
    });
    return () => setUnauthorizedHandler(null);
  }, [clearUserWorkspaceState]);

  useEffect(() => {
    let mounted = true;

    const loadAuthenticatedData = async () => {
      try {
        const health = await checkHealth();
        if (mounted) {
          setApiHealth("online");
          inspectHealthProvider(health);
        }
        const [sampleList, jobList] = await Promise.all([
          listSamples().catch(() => []),
          listJobs().catch(() => []),
        ]);
        if (mounted) {
          setSamples(sampleList);
          setJobs(jobList);
        }
      } catch {
        if (mounted) setApiHealth("offline");
      }
    };

    if (isFirebaseAuthMode()) {
      setGoogleConfigured(isFirebaseConfigured());
      setAuthServiceUnavailable(false);
      handleFirebaseRedirectResult().catch((err) => {
        if (mounted && err?.code) {
          setAuthError(err.code);
        }
      });

      const unsubscribe = subscribeFirebaseAuth((fbUser) => {
        if (!mounted) return;
        if (!fbUser) {
          clearUserWorkspaceState();
          setAuthUser(null);
          setAuthState("unauthenticated");
          return;
        }
        clearUserWorkspaceState();
        setAuthUser(fbUser);
        setAuthError(null);
        setAuthState("authenticated");
        if (window.location.hash.startsWith("#/login") || !window.location.hash) {
          window.location.hash = "#/dashboard";
        }
        loadAuthenticatedData();
      });

      return () => {
        mounted = false;
        unsubscribe();
        stopPolling();
      };
    }

    (async () => {
      const session = await getAuthSession();
      if (!mounted) return;

      setGoogleConfigured(session.googleConfigured !== false);
      setAuthServiceUnavailable(Boolean(session.serviceUnavailable));

      if (!session.authenticated || !session.user) {
        try {
          const health = await checkHealth();
          if (mounted && health?.auth_enabled === false) {
            setAuthUser({
              sub: "local-dev",
              email: "local@doculens.dev",
              name: "Local Developer",
            });
            setAuthError(null);
            setAuthState("authenticated");
            if (
              window.location.hash.startsWith("#/login") ||
              !window.location.hash
            ) {
              window.location.hash = "#/dashboard";
            }
            await loadAuthenticatedData();
            return;
          }
        } catch {
          // Backend unreachable; fall through to unauthenticated state
        }
        if (!mounted) return;
        clearUserWorkspaceState();
        setAuthUser(null);
        setAuthState("unauthenticated");
        return;
      }

      setAuthUser(session.user);
      setAuthError(null);
      setAuthState("authenticated");
      if (
        window.location.hash.startsWith("#/login") ||
        !window.location.hash
      ) {
        window.location.hash = "#/dashboard";
      }

      await loadAuthenticatedData();
    })();

    return () => {
      mounted = false;
      stopPolling();
    };
  }, [clearUserWorkspaceState, inspectHealthProvider, stopPolling]);

  const beginPolling = useCallback(
    (jobId) => {
      stopPolling();
      const controller = new AbortController();
      pollAbortRef.current = controller;

      const pollOnce = async () => {
        if (controller.signal.aborted) return;
        try {
          const statusData = await getJobStatus(jobId, { signal: controller.signal });
          if (controller.signal.aborted) return;

          const sig = buildPollSignature(statusData);
          if (sig !== lastPollSigRef.current) {
            lastPollSigRef.current = sig;
            setActiveJob((prev) => {
              if (!prev || prev.job_id !== jobId) return prev;
              return {
                ...prev,
                status: statusData.status,
                progress: statusData.progress,
                current_stage: statusData.current_stage,
                stages: statusData.stages,
                error: statusData.error,
                cropped: statusData.cropped,
                crop_mode: statusData.crop_mode,
                processing_elapsed_ms: statusData.processing_elapsed_ms,
                run_version: statusData.run_version,
              };
            });
          }

          if (statusData.status === "completed") {
            const fullJob = await getJobResults(jobId, { signal: controller.signal });
            if (controller.signal.aborted) return;
            stopPolling();
            setActiveJob(fullJob);
            setAdvancedEditOpen(false);
            refreshHistory();
          } else if (statusData.status === "failed") {
            stopPolling();
            setError(statusData.error || "Document enhancement could not be completed.");
            refreshHistory();
          } else {
            pollTimerRef.current = setTimeout(pollOnce, 400);
          }
        } catch (err) {
          if (err && err.name === "AbortError") return;
          stopPolling();
          setError(err.message);
        }
      };

      pollOnce();
    },
    [refreshHistory, stopPolling]
  );

  /**
   * Result-First Flow: Uploading a document automatically starts enhancement
   * using the selected preset and crop preference, then displays the Final Result.
   */
  const handleFileSelected = useCallback(
    async (file) => {
      if (!file || uploadInFlightRef.current) return;
      uploadInFlightRef.current = true;
      stopPolling();
      setError(null);
      setSuccessMsg(null);
      setAdvancedEditOpen(false);
      setUploading(true);
      setUploadProgress(0);

      try {
        const createdJob = await uploadImage(file, setUploadProgress);
        const detectedCorners = (createdJob.auto_corners || []).map((pt) => [...pt]);
        setActiveJob(createdJob);
        setCorners(detectedCorners);
        navigate("workspace");
        setUploading(false);

        // Step 2: Automatically enhance immediately after upload
        const started = await startProcessing(createdJob.job_id, {
          preset,
          crop: cropEnabled,
          corners: cropEnabled ? detectedCorners : null,
        });
        setActiveJob(started);
        refreshHistory();
        beginPolling(createdJob.job_id);
      } catch (err) {
        setError(err.message);
        setUploading(false);
      } finally {
        uploadInFlightRef.current = false;
      }
    },
    [beginPolling, cropEnabled, navigate, preset, refreshHistory, stopPolling]
  );

  const handleSampleSelected = useCallback(
    async (sample) => {
      if (uploadInFlightRef.current) return;
      setError(null);
      setUploading(true);
      setUploadProgress(15);
      try {
        const file = await fetchSampleAsFile(sample);
        await handleFileSelected(file);
      } catch (err) {
        setUploading(false);
        setError(err.message);
      }
    },
    [handleFileSelected]
  );

  const triggerProcessing = useCallback(
    async ({ useCrop, nextPreset = preset }) => {
      if (!activeJob || startInFlightRef.current) return;
      startInFlightRef.current = true;
      stopPolling();
      setError(null);
      setSuccessMsg(null);
      setCropEnabled(useCrop);
      setPreset(nextPreset);

      try {
        const started = await startProcessing(activeJob.job_id, {
          preset: nextPreset,
          crop: useCrop,
          corners: useCrop ? corners : null,
        });
        // Update activeJob to the new run_version BEFORE leaving Advanced Edit
        // so mounted stage/result views never request cleared previous-run image URLs.
        setActiveJob(started);
        setAdvancedEditOpen(false);
        refreshHistory();
        beginPolling(activeJob.job_id);
      } catch (err) {
        setError(err.message);
      } finally {
        startInFlightRef.current = false;
      }
    },
    [activeJob, beginPolling, corners, preset, refreshHistory, stopPolling]
  );

  const handleSelectHistoryJob = useCallback(
    async (jobId) => {
      stopPolling();
      setError(null);
      setSuccessMsg(null);
      setAdvancedEditOpen(false);
      try {
        const fullJob = await getJobResults(jobId);
        setActiveJob(fullJob);
        setCorners((fullJob.corners || fullJob.auto_corners || []).map((pt) => [...pt]));
        setPreset(fullJob.preset || "color_scan");
        setCropEnabled(Boolean(fullJob.crop));
        navigate("workspace");
        if (fullJob.status === "queued" || fullJob.status === "processing") {
          beginPolling(jobId);
        }
      } catch (err) {
        setError(err.message);
      }
    },
    [beginPolling, navigate, stopPolling]
  );

  const handleDeleteHistoryJob = useCallback(
    async (jobId) => {
      const result = await deleteJob(jobId);
      setJobs((prev) => prev.filter((item) => item.job_id !== jobId));
      setActiveJob((prev) => {
        if (prev && prev.job_id === jobId) {
          stopPolling();
          setAdvancedEditOpen(false);
          setCorners([]);
          return null;
        }
        return prev;
      });
      return result;
    },
    [stopPolling]
  );

  const handleResetCorners = useCallback(() => {
    setActiveJob((current) => {
      if (current?.auto_corners) {
        setCorners(current.auto_corners.map((pt) => [...pt]));
      }
      return current;
    });
  }, []);

  const handleNewImage = useCallback(() => {
    stopPolling();
    setActiveJob(null);
    setAdvancedEditOpen(false);
    setCorners([]);
    setError(null);
    setSuccessMsg(null);
    navigate("workspace");
  }, [navigate, stopPolling]);

  const handleToggleMobileMenu = useCallback(() => {
    setMobileMenuOpen((o) => !o);
  }, []);

  const handleCloseMobileMenu = useCallback(() => {
    setMobileMenuOpen(false);
  }, []);

  const handlePresetQuickSwitch = useCallback(
    (nextPreset) => {
      triggerProcessing({ useCrop: cropEnabled, nextPreset });
    },
    [cropEnabled, triggerProcessing]
  );

  const handleOpenAdvancedEdit = useCallback(() => {
    cropSnapshotRef.current = {
      corners: corners.map((pt) => [...pt]),
      cropEnabled,
      preset,
    };
    setAdvancedEditOpen(true);
  }, [corners, cropEnabled, preset]);

  const handleCancelAdvancedEdit = useCallback(() => {
    if (cropSnapshotRef.current) {
      setCorners(cropSnapshotRef.current.corners.map((pt) => [...pt]));
      setCropEnabled(cropSnapshotRef.current.cropEnabled);
      setPreset(cropSnapshotRef.current.preset);
    }
    setAdvancedEditOpen(false);
  }, []);

  const isProcessing =
    activeJob?.status === "queued" || activeJob?.status === "processing";

  const { url: originalUrl } = useAuthenticatedImage(activeJob, "original");

  const latestIntermediateStage = activeJob?.stages
    ? [...activeJob.stages]
        .reverse()
        .find(
          (s) =>
            s.status === "completed" &&
            s.image_stage_id &&
            s.image_stage_id !== "original" &&
            s.image_stage_id !== "final"
        )
    : null;

  const { url: latestIntermediateUrl } = useAuthenticatedImage(
    activeJob,
    latestIntermediateStage?.image_stage_id || null,
    activeJob ? `${activeJob.run_version}` : ""
  );

  if (authState === "checking") {
    return (
      <div className="login-shell">
        <div className="login-card" style={{ alignItems: "center", textAlign: "center" }}>
          <LoadingIndicator message="Verifying your DocuLens session…" />
        </div>
      </div>
    );
  }

  if (authState !== "authenticated" || !authUser) {
    return (
      <LoginPage
        authError={authError}
        googleConfigured={googleConfigured}
        serviceUnavailable={authServiceUnavailable}
        theme={theme}
        onThemeChange={setTheme}
        onClearError={() => setAuthError(null)}
        onFirebaseAuthError={(msg) => setAuthError(msg)}
      />
    );
  }

  return (
    <div className="app-shell">
      <a href="#main-content" className="skip-link">
        Skip to main content
      </a>

      <Navbar
        activeView={activeView}
        mobileMenuOpen={mobileMenuOpen}
        user={authUser}
        loggingOut={loggingOut}
        theme={theme}
        onThemeChange={setTheme}
        onNavigate={navigate}
        onNewImage={handleNewImage}
        onToggleMobileMenu={handleToggleMobileMenu}
        onLogout={handleLogout}
      />

      <div className={`app-body ${sidebarCollapsed ? "sidebar-collapsed" : ""}`}>
        <Sidebar
          activeView={activeView}
          collapsed={sidebarCollapsed}
          mobileOpen={mobileMenuOpen}
          isProcessing={isProcessing}
          hasActiveJob={Boolean(activeJob)}
          historyCount={jobs.length}
          onNavigate={navigate}
          onToggleCollapse={toggleSidebarCollapse}
          onCloseMobile={handleCloseMobileMenu}
        />

        <main id="main-content" className="main-stage" tabIndex={-1}>
          {/* Provider mismatch diagnostic (safe, non-secret, never bypasses 401) */}
          {authMismatch && (
            <div className="alert alert-warning" role="alert">
              <div className="alert-left">
                <AlertCircle size={17} />
                <span>
                  Authentication provider mismatch detected: frontend is configured for{" "}
                  <strong>{authMismatch.frontend}</strong> while the backend reports{" "}
                  <strong>{authMismatch.backend}</strong>. Align{" "}
                  <code>VITE_AUTH_PROVIDER</code> and <code>AUTH_MODE</code> to avoid
                  rejected requests.
                </span>
              </div>
            </div>
          )}

          {/* Silent backend monitoring: only alert the user if service actually disconnects */}
          {apiHealth === "offline" && (
            <div className="alert alert-error" role="alert">
              <div className="alert-left">
                <AlertCircle size={17} />
                <span>
                  Unable to reach the DocuLens processing service. Please make sure the
                  application is running.
                </span>
              </div>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={testBackendConnection}
              >
                Retry
              </button>
            </div>
          )}

          <ErrorMessage
            message={error}
            variant="error"
            onDismiss={() => setError(null)}
          />
          <ErrorMessage
            message={successMsg}
            variant="success"
            onDismiss={() => setSuccessMsg(null)}
          />

          {/* DASHBOARD */}
          {activeView === "dashboard" && (
            <Dashboard
              preset={preset}
              samples={samples}
              jobs={jobs}
              uploading={uploading}
              uploadProgress={uploadProgress}
              hasActiveJob={Boolean(activeJob)}
              onSelectPreset={setPreset}
              onFileSelected={handleFileSelected}
              onSampleSelected={handleSampleSelected}
              onValidationError={setError}
              onSelectJob={handleSelectHistoryJob}
              onOpenWorkspace={() => navigate("workspace")}
              onOpenHistory={() => navigate("history")}
            />
          )}

          {/* IMAGE WORKSPACE — Original -> Step-by-Step Processing Journey -> Final Result */}
          {activeView === "workspace" && (
            <>
              {!activeJob ? (
                <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
                  <div className="page-header">
                    <div>
                      <h1 className="page-title">Scan a Document</h1>
                      <p className="page-description">
                        Upload a photo to follow the step-by-step enhancement journey and
                        receive your enhanced document.
                      </p>
                    </div>
                  </div>
                  <ImageUploader
                    samples={samples}
                    uploading={uploading}
                    uploadProgress={uploadProgress}
                    onFileSelected={handleFileSelected}
                    onSampleSelected={handleSampleSelected}
                    onValidationError={setError}
                  />
                </div>
              ) : advancedEditOpen ? (
                /* Optional Manual 4-Corner Crop & Style Editor (Stage C will expand this) */
                <div className="workspace-shell">
                  <div className="advanced-edit-bar">
                    <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        onClick={handleCancelAdvancedEdit}
                      >
                        <ArrowLeft size={15} />
                        <span>Cancel &amp; Back</span>
                      </button>
                      <span className="workspace-doc-title" title={activeJob.filename}>
                        Manual Crop — {activeJob.filename}
                      </span>
                    </div>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={handleNewImage}
                    >
                      New Scan
                    </button>
                  </div>

                  <div className="advanced-edit-grid">
                    <SettingsPanel
                      mode="workspace"
                      preset={preset}
                      cropEnabled={cropEnabled}
                      hasActiveJob={Boolean(activeJob)}
                      isProcessing={isProcessing}
                      onPresetChange={setPreset}
                      onCropToggle={setCropEnabled}
                      onResetCorners={handleResetCorners}
                      onStartProcessing={() =>
                        triggerProcessing({ useCrop: cropEnabled })
                      }
                    />

                    <CornerEditor
                      imageUrl={originalUrl}
                      imgWidth={activeJob.width}
                      imgHeight={activeJob.height}
                      corners={corners}
                      autoCorners={activeJob.auto_corners || []}
                      autoDetected={activeJob.auto_detected}
                      cropEnabled={cropEnabled}
                      isProcessing={isProcessing}
                      onCornersChange={setCorners}
                      onResetCorners={handleResetCorners}
                      onToggleCrop={setCropEnabled}
                      onConfirm={() => triggerProcessing({ useCrop: cropEnabled })}
                      onCancel={handleCancelAdvancedEdit}
                    />
                  </div>
                </div>
              ) : (
                /* Full-Width Guided Document Workspace: Compact Overview -> Final Result & Comparison -> Presentation-Style Processing Journey */
                <div className="journey-workspace">
                  {/* Compact Document Overview Header */}
                  <div className="journey-flow-strip">
                    <div className="journey-orig-summary">
                      {originalUrl && (
                        <img
                          src={originalUrl}
                          alt={`Original ${activeJob.filename}`}
                          className="journey-orig-thumb"
                          decoding="async"
                        />
                      )}
                      <div style={{ minWidth: 0 }}>
                        <div className="result-doc-name" title={activeJob.filename}>
                          {activeJob.filename}
                        </div>
                        <div className="journey-overview-meta">
                          <span>
                            {activeJob.width}&times;{activeJob.height} px
                          </span>
                          <span aria-hidden="true">&bull;</span>
                          <span className="badge">
                            {activeJob.preset === "bw_crisp"
                              ? "Crisp B&W"
                              : activeJob.preset === "original"
                              ? "Original"
                              : "Color Scan"}
                          </span>
                          <span
                            className={`badge ${
                              activeJob.status === "completed"
                                ? "badge-success"
                                : activeJob.status === "failed"
                                ? "badge-error"
                                : "badge-primary"
                            }`}
                          >
                            {activeJob.status === "completed"
                              ? "Ready"
                              : `${activeJob.progress}% · ${activeJob.status}`}
                          </span>
                        </div>
                      </div>
                    </div>

                    <div className="journey-overview-actions">
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        disabled={isProcessing}
                        onClick={handleOpenAdvancedEdit}
                      >
                        <SlidersHorizontal size={14} />
                        <span>Manual Crop</span>
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        onClick={handleNewImage}
                      >
                        New Scan
                      </button>
                    </div>
                  </div>

                  {/* Automatic PowerPoint-Style Presentation: Steps 1-8 (5s each) -> Final Result (10s) */}
                  <ProcessingPipeline
                    job={activeJob}
                    originalUrl={originalUrl}
                    finalResultNode={
                      activeJob.status === "completed" ? (
                        <FinalResult
                          job={activeJob}
                          originalUrl={originalUrl}
                          defaultCompareView={defaultCompareView}
                          viewMode={resultViewMode}
                          onViewModeChange={setResultViewMode}
                          isProcessing={isProcessing}
                          onPresetQuickSwitch={handlePresetQuickSwitch}
                          onOpenAdvancedEdit={handleOpenAdvancedEdit}
                          onProcessAnother={handleNewImage}
                        />
                      ) : null
                    }
                    onRetry={() => triggerProcessing({ useCrop: cropEnabled })}
                  />
                </div>
              )}
            </>
          )}

          {/* PROCESSING HISTORY */}
          {activeView === "history" && (
            <section style={{ display: "flex", flexDirection: "column", gap: 20 }}>
              <div className="page-header">
                <div>
                  <h1 className="page-title">Document History</h1>
                  <p className="page-description">
                    Search, filter, reopen, or download your recently scanned documents.
                  </p>
                </div>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={handleNewImage}
                >
                  New Scan
                </button>
              </div>
              <Suspense
                fallback={
                  <div className="card">
                    <LoadingIndicator message="Loading document history…" />
                  </div>
                }
              >
                <ProcessingHistory
                  jobs={jobs}
                  activeJobId={activeJob?.job_id}
                  loading={historyLoading}
                  error={historyError}
                  onSelectJob={handleSelectHistoryJob}
                  onDeleteJob={handleDeleteHistoryJob}
                  onRefresh={refreshHistory}
                  onNewImage={handleNewImage}
                />
              </Suspense>
            </section>
          )}

          {/* SETTINGS (Preferences + Separated Developer Diagnostics) */}
          {activeView === "settings" && (
            <section style={{ display: "flex", flexDirection: "column", gap: 20 }}>
              <div className="page-header">
                <div>
                  <h1 className="page-title">Settings</h1>
                  <p className="page-description">
                    Customize your default document scanning preferences.
                  </p>
                </div>
              </div>
              <SettingsPanel
                mode="page"
                preset={preset}
                cropEnabled={cropEnabled}
                defaultCompareView={defaultCompareView}
                reducedMotion={reducedMotion}
                theme={theme}
                user={authUser}
                loggingOut={loggingOut}
                apiHealth={apiHealth}
                historyCount={jobs.length}
                activeJob={activeJob}
                originalUrl={originalUrl}
                hasActiveJob={Boolean(activeJob)}
                isProcessing={isProcessing}
                onPresetChange={setPreset}
                onCropToggle={setCropEnabled}
                onCompareViewChange={setDefaultCompareView}
                onReducedMotionChange={setReducedMotion}
                onThemeChange={setTheme}
                onLogout={handleLogout}
                onTestConnection={testBackendConnection}
                onClearLocalPreferences={handleClearLocalPreferences}
              />
            </section>
          )}
        </main>
      </div>
    </div>
  );
}
