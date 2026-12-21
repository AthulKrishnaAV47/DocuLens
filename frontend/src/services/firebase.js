/**
 * Modular Firebase Web SDK integration for DocuLens (Phase 2).
 * - Public web config loaded exclusively from VITE_FIREBASE_* environment variables.
 * - Never embeds service-account credentials or private keys.
 * - Supports Firebase Auth Emulator (`VITE_FIREBASE_USE_EMULATOR=true`).
 * - Feature-flagged via `VITE_AUTH_PROVIDER=firebase|openauth` so OpenAuth
 *   remains intact during transition.
 */
import { getApps, initializeApp } from "firebase/app";
import {
  GoogleAuthProvider,
  connectAuthEmulator,
  getAuth,
  getRedirectResult,
  onAuthStateChanged,
  signInWithPopup,
  signInWithRedirect,
  signOut,
} from "firebase/auth";
import {
  connectStorageEmulator,
  getBlob,
  getStorage,
  ref as storageRef,
} from "firebase/storage";

const AUTH_PROVIDER = (import.meta.env.VITE_AUTH_PROVIDER || "openauth")
  .trim()
  .toLowerCase();

const USE_EMULATOR =
  String(import.meta.env.VITE_FIREBASE_USE_EMULATOR || "false").toLowerCase() === "true";

const AUTH_EMULATOR_URL =
  import.meta.env.VITE_FIREBASE_AUTH_EMULATOR_URL || "http://127.0.0.1:9099";
const STORAGE_EMULATOR_HOST =
  import.meta.env.VITE_FIREBASE_STORAGE_EMULATOR_HOST || "127.0.0.1";
const STORAGE_EMULATOR_PORT = Number(
  import.meta.env.VITE_FIREBASE_STORAGE_EMULATOR_PORT || "9199"
);

const firebaseConfig = {
  apiKey: (import.meta.env.VITE_FIREBASE_API_KEY || "").trim(),
  authDomain: (import.meta.env.VITE_FIREBASE_AUTH_DOMAIN || "").trim(),
  projectId: (import.meta.env.VITE_FIREBASE_PROJECT_ID || "").trim(),
  storageBucket: (import.meta.env.VITE_FIREBASE_STORAGE_BUCKET || "").trim(),
  messagingSenderId: (import.meta.env.VITE_FIREBASE_MESSAGING_SENDER_ID || "").trim(),
  appId: (import.meta.env.VITE_FIREBASE_APP_ID || "").trim(),
};

let _authInstance = null;
let _storageInstance = null;
let _emulatorConnected = false;
let _storageEmulatorConnected = false;

export function isFirebaseAuthMode() {
  return AUTH_PROVIDER === "firebase";
}

export function isFirebaseConfigured() {
  if (USE_EMULATOR) {
    return Boolean(firebaseConfig.projectId);
  }
  return Boolean(
    firebaseConfig.apiKey &&
      !firebaseConfig.apiKey.startsWith("REPLACE_WITH_") &&
      firebaseConfig.authDomain &&
      firebaseConfig.projectId &&
      !firebaseConfig.projectId.startsWith("REPLACE_WITH_") &&
      firebaseConfig.appId
  );
}

function getFirebaseAuthInstance() {
  if (_authInstance) return _authInstance;
  if (!isFirebaseConfigured()) {
    return null;
  }

  const effectiveConfig = USE_EMULATOR
    ? {
        apiKey: firebaseConfig.apiKey || "demo-emulator-api-key",
        authDomain: firebaseConfig.authDomain || "localhost",
        projectId: firebaseConfig.projectId,
        storageBucket: firebaseConfig.storageBucket || `${firebaseConfig.projectId}.appspot.com`,
        appId: firebaseConfig.appId || "1:000000000000:web:emulator",
      }
    : firebaseConfig;

  const app = getApps().length > 0 ? getApps()[0] : initializeApp(effectiveConfig);
  const auth = getAuth(app);

  if (USE_EMULATOR && !_emulatorConnected) {
    connectAuthEmulator(auth, AUTH_EMULATOR_URL, { disableWarnings: true });
    _emulatorConnected = true;
  }

  _authInstance = auth;
  return auth;
}

export function mapFirebaseUser(fbUser) {
  if (!fbUser) return null;
  return {
    id: fbUser.uid,
    sub: fbUser.uid,
    email: fbUser.email || "",
    name: fbUser.displayName || fbUser.email || "Google User",
    picture: fbUser.photoURL || "",
  };
}

export async function signInWithGoogleFirebase() {
  const auth = getFirebaseAuthInstance();
  if (!auth) {
    const err = new Error(
      "Firebase Google Sign-In is not configured. Set VITE_FIREBASE_* variables in frontend/.env.local."
    );
    err.code = "firebase_not_configured";
    throw err;
  }

  const provider = new GoogleAuthProvider();
  provider.setCustomParameters({ prompt: "select_account" });

  try {
    const result = await signInWithPopup(auth, provider);
    return mapFirebaseUser(result.user);
  } catch (err) {
    // Fallback to redirect flow on popup-blocked mobile/desktop browsers
    if (
      err?.code === "auth/popup-blocked" ||
      err?.code === "auth/operation-not-supported-in-this-environment"
    ) {
      await signInWithRedirect(auth, provider);
      return null;
    }
    throw err;
  }
}

export async function handleFirebaseRedirectResult() {
  const auth = getFirebaseAuthInstance();
  if (!auth) return null;
  const result = await getRedirectResult(auth);
  return result?.user ? mapFirebaseUser(result.user) : null;
}

export function subscribeFirebaseAuth(onUserChanged) {
  const auth = getFirebaseAuthInstance();
  if (!auth) {
    onUserChanged(null);
    return () => {};
  }
  return onAuthStateChanged(auth, (fbUser) => {
    onUserChanged(mapFirebaseUser(fbUser));
  });
}

/**
 * Retrieves a fresh Firebase ID token for Flask Authorization: Bearer header.
 * Never persists the token to localStorage or sessionStorage.
 */
export async function getFirebaseIdToken(forceRefresh = false) {
  const auth = getFirebaseAuthInstance();
  if (!auth || !auth.currentUser) return "";
  return auth.currentUser.getIdToken(forceRefresh);
}

export async function signOutFirebase() {
  const auth = getFirebaseAuthInstance();
  if (!auth) return;
  await signOut(auth);
}

function getFirebaseStorageInstance() {
  if (_storageInstance) return _storageInstance;
  const auth = getFirebaseAuthInstance();
  if (!auth) return null;
  const storage = getStorage(auth.app);
  if (USE_EMULATOR && !_storageEmulatorConnected) {
    connectStorageEmulator(storage, STORAGE_EMULATOR_HOST, STORAGE_EMULATOR_PORT);
    _storageEmulatorConnected = true;
  }
  _storageInstance = storage;
  return storage;
}

/**
 * Fetches a private image from Firebase Storage via rule-enforced `getBlob()`.
 * NEVER calls `getDownloadURL()` (which mints public bearer tokens bypassing rules).
 */
export async function fetchStorageObjectBlob(objectPath) {
  const storage = getFirebaseStorageInstance();
  if (!storage || !objectPath) {
    throw new Error("Authenticated storage preview unavailable.");
  }
  const objRef = storageRef(storage, objectPath);
  return getBlob(objRef);
}
