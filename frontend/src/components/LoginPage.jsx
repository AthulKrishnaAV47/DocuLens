import React, { useState } from "react";
import { AlertCircle, Loader2, Lock, Monitor, Moon, ScanLine, ShieldCheck, Sun } from "lucide-react";
import { getGoogleLoginUrl } from "../services/api.js";
import {
  isFirebaseAuthMode,
  signInWithGoogleFirebase,
} from "../services/firebase.js";

const THEME_CYCLE = { light: "dark", dark: "system", system: "light" };
const THEME_META = {
  light: { label: "Light theme (switch to Dark)", short: "Light", Icon: Sun },
  dark: { label: "Dark theme (switch to System)", short: "Dark", Icon: Moon },
  system: { label: "System theme (switch to Light)", short: "System", Icon: Monitor },
};

const ERROR_MESSAGES = {
  access_denied:
    "Google sign-in was cancelled. Click below whenever you are ready to try again.",
  invalid_state:
    "Your sign-in verification state expired or was invalid. Please sign in again.",
  oauth_not_configured:
    "Google OAuth credentials are not configured on the OpenAuth server yet. Configure GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in auth/.env.",
  firebase_not_configured:
    "Firebase Authentication is not configured yet. Add VITE_FIREBASE_* settings to frontend/.env.local.",
  oauth_failed: "We could not complete Google sign-in. Please try again.",
  session_expired: "Your session has expired. Please sign in again to continue.",
  "auth/popup-closed-by-user":
    "Google sign-in window was closed before completion. Please try again.",
  "auth/cancelled-popup-request":
    "Another sign-in request was already in progress. Please try again.",
  "auth/unauthorized-domain":
    "This domain is not authorized for Firebase Google Sign-In. Add it in Firebase Console -> Authentication -> Authorized domains.",
  "auth/user-disabled": "This Google account has been disabled.",
  "auth/network-request-failed":
    "Network error while contacting Google Sign-In. Check your connection and try again.",
};

function GoogleMark() {
  return (
    <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">
      <path
        fill="#4285F4"
        d="M17.64 9.205c0-.639-.057-1.252-.164-1.841H9v3.481h4.844a4.14 4.14 0 0 1-1.796 2.716v2.259h2.908c1.702-1.567 2.684-3.875 2.684-6.615z"
      />
      <path
        fill="#34A853"
        d="M9 18c2.43 0 4.467-.806 5.956-2.18l-2.908-2.259c-.806.54-1.837.86-3.048.86-2.344 0-4.328-1.584-5.036-3.711H.957v2.332A8.997 8.997 0 0 0 9 18z"
      />
      <path
        fill="#FBBC05"
        d="M3.964 10.71A5.41 5.41 0 0 1 3.682 9c0-.593.102-1.17.282-1.71V4.958H.957A8.996 8.996 0 0 0 0 9c0 1.452.348 2.827.957 4.042l3.007-2.332z"
      />
      <path
        fill="#EA4335"
        d="M9 3.58c1.321 0 2.508.454 3.44 1.345l2.582-2.58C13.463.891 11.426 0 9 0A8.997 8.997 0 0 0 .957 4.958L3.964 7.29C4.672 5.163 6.656 3.58 9 3.58z"
      />
    </svg>
  );
}

export default function LoginPage({
  authError = null,
  googleConfigured = true,
  serviceUnavailable = false,
  theme = "light",
  onThemeChange,
  onClearError,
  onFirebaseAuthError,
}) {
  const [signingIn, setSigningIn] = useState(false);
  const firebaseMode = isFirebaseAuthMode();
  const themeMeta = THEME_META[theme] || THEME_META.light;
  const ThemeIcon = themeMeta.Icon;

  const resolvedError =
    (authError && ERROR_MESSAGES[authError]) ||
    authError ||
    (serviceUnavailable
      ? "Authentication service is temporarily unavailable. Ensure the backend service is running."
      : null);

  const handleGoogleSignIn = async () => {
    if (signingIn) return;
    if (onClearError) onClearError();
    setSigningIn(true);

    if (firebaseMode) {
      try {
        await signInWithGoogleFirebase();
      } catch (err) {
        const code = err?.code || "oauth_failed";
        if (onFirebaseAuthError) {
          onFirebaseAuthError(ERROR_MESSAGES[code] || err?.message || ERROR_MESSAGES.oauth_failed);
        }
        setSigningIn(false);
      }
      return;
    }

    window.location.assign(getGoogleLoginUrl());
  };

  return (
    <div className="login-shell">
      {onThemeChange && (
        <button
          type="button"
          className="btn btn-secondary btn-sm login-theme-toggle"
          onClick={() => onThemeChange(THEME_CYCLE[theme] || "dark")}
          aria-label={themeMeta.label}
          title={themeMeta.label}
        >
          <ThemeIcon size={15} aria-hidden="true" />
          <span>{themeMeta.short}</span>
        </button>
      )}
      <main className="login-card" aria-label="Sign in to DocuLens">
        <div className="login-brand">
          <span className="brand-mark login-brand-mark" aria-hidden="true">
            <ScanLine size={20} />
          </span>
          <div>
            <h1 className="login-title">DocuLens</h1>
            <p className="login-subtitle">Document Scanner &amp; Enhancer</p>
          </div>
        </div>

        <div className="login-copy">
          <h2>Sign in to your workspace</h2>
          <p>
            Access your private document scans, manual perspective tools, and persistent
            processing history with your Google account.
          </p>
        </div>

        {resolvedError && (
          <div className="alert alert-error" role="alert">
            <div className="alert-left">
              <AlertCircle size={16} aria-hidden="true" />
              <span>{resolvedError}</span>
            </div>
          </div>
        )}

        {!googleConfigured && !resolvedError && (
          <div className="alert alert-warning" role="status">
            <div className="alert-left">
              <AlertCircle size={16} aria-hidden="true" />
              <span>
                {firebaseMode ? (
                  <>
                    Firebase Auth is not configured yet. Copy{" "}
                    <code>frontend/.env.example</code> to <code>frontend/.env.local</code>{" "}
                    and fill in your <code>VITE_FIREBASE_*</code> values.
                  </>
                ) : (
                  <>
                    Google OAuth credentials are not configured yet. Add{" "}
                    <code>GOOGLE_CLIENT_ID</code> and <code>GOOGLE_CLIENT_SECRET</code> to{" "}
                    <code>auth/.env</code> to enable sign-in.
                  </>
                )}
              </span>
            </div>
          </div>
        )}

        <button
          type="button"
          className="btn login-google-btn"
          disabled={signingIn || serviceUnavailable}
          onClick={handleGoogleSignIn}
        >
          {signingIn ? (
            <>
              <Loader2 size={17} className="spin" aria-hidden="true" />
              <span>Signing in with Google…</span>
            </>
          ) : (
            <>
              <GoogleMark />
              <span>Continue with Google</span>
            </>
          )}
        </button>

        <div className="login-security-notes">
          <div className="login-security-item">
            <ShieldCheck size={14} aria-hidden="true" />
            <span>
              {firebaseMode
                ? "Protected by Firebase Authentication & server-verified ID tokens"
                : "Protected by server-managed HttpOnly sessions & OAuth 2.0 PKCE"}
            </span>
          </div>
          <div className="login-security-item">
            <Lock size={14} aria-hidden="true" />
            <span>Your uploaded documents and history are strictly isolated to your account</span>
          </div>
        </div>
      </main>
    </div>
  );
}
