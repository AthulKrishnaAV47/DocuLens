import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const AUTH_ROOT = path.resolve(__dirname, "..");
const REPO_ROOT = path.resolve(AUTH_ROOT, "..");

function parseEnvFile(filePath) {
  if (!fs.existsSync(filePath)) return {};
  const result = {};
  const content = fs.readFileSync(filePath, "utf8");
  for (const rawLine of content.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith("#")) continue;
    const eqIdx = line.indexOf("=");
    if (eqIdx === -1) continue;
    const key = line.slice(0, eqIdx).trim();
    let val = line.slice(eqIdx + 1).trim();
    if (
      (val.startsWith('"') && val.endsWith('"')) ||
      (val.startsWith("'") && val.endsWith("'"))
    ) {
      val = val.slice(1, -1);
    }
    if (key) result[key] = val;
  }
  return result;
}

export function loadConfig() {
  // Load .env from repo root and auth/.env without overriding explicit process.env
  const fileEnv = {
    ...parseEnvFile(path.join(REPO_ROOT, ".env")),
    ...parseEnvFile(path.join(AUTH_ROOT, ".env")),
  };
  const get = (key, fallback = "") => {
    const v = process.env[key];
    if (v !== undefined && v !== "") return v;
    if (fileEnv[key] !== undefined && fileEnv[key] !== "") return fileEnv[key];
    return fallback;
  };

  const nodeEnv = get("NODE_ENV", "development");
  const isProd = nodeEnv === "production";
  const isTest = nodeEnv === "test";

  const appBaseUrl = get("APP_BASE_URL", "http://127.0.0.1:5000").replace(/\/+$/, "");
  const authHost = get("AUTH_HOST", "127.0.0.1");
  const authPort = Number(get("AUTH_PORT", "4000"));
  const googleRedirectUri = get(
    "GOOGLE_REDIRECT_URI",
    `${appBaseUrl}/auth/google/callback`
  );

  const googleClientId = get("GOOGLE_CLIENT_ID", "");
  const googleClientSecret = get("GOOGLE_CLIENT_SECRET", "");

  // Ephemeral random fallback in dev/test only if not supplied; never hardcoded
  const explicitSessionSecret = get("AUTH_SESSION_SECRET");
  const sessionSecret =
    explicitSessionSecret || crypto.randomBytes(32).toString("hex");
  const internalSecret = get("AUTH_INTERNAL_SECRET", "");

  // Local single-instance persistent session file (disabled in NODE_ENV=test unless overridden)
  const defaultStorePath = isTest
    ? ""
    : path.join(AUTH_ROOT, "storage", "sessions.json");
  const sessionStorePath = get("AUTH_SESSION_STORE_PATH", defaultStorePath);

  if (isProd && (!get("AUTH_SESSION_SECRET") || !internalSecret)) {
    throw new Error(
      "AUTH_SESSION_SECRET and AUTH_INTERNAL_SECRET are required in production."
    );
  }

  const allowedOriginsRaw = get(
    "ALLOWED_ORIGINS",
    "http://127.0.0.1:5000,http://localhost:5000,http://127.0.0.1:5173,http://localhost:5173"
  );
  const allowedOrigins = new Set(
    allowedOriginsRaw
      .split(",")
      .map((s) => s.trim().replace(/\/+$/, ""))
      .filter(Boolean)
  );
  allowedOrigins.add(appBaseUrl);

  const sessionTtlSeconds = Math.max(
    5,
    Number(get("SESSION_TTL_SECONDS", String(8 * 60 * 60))) || 8 * 60 * 60
  );

  const cookieSecureRaw = get("COOKIE_SECURE", isProd ? "true" : "false").toLowerCase();
  const cookieSecure = cookieSecureRaw === "true" || cookieSecureRaw === "1";

  const cookieSameSite = get("COOKIE_SAMESITE", "Lax");

  // Allow local mock OIDC endpoints ONLY when NODE_ENV === "test"
  const googleAuthUrl =
    (isTest && get("TEST_GOOGLE_AUTH_URL")) ||
    "https://accounts.google.com/o/oauth2/v2/auth";
  const googleTokenUrl =
    (isTest && get("TEST_GOOGLE_TOKEN_URL")) ||
    "https://oauth2.googleapis.com/token";
  const googleUserinfoUrl =
    (isTest && get("TEST_GOOGLE_USERINFO_URL")) ||
    "https://openidconnect.googleapis.com/v1/userinfo";
  const googleJwksUrl =
    (isTest && get("TEST_GOOGLE_JWKS_URL")) ||
    "https://www.googleapis.com/oauth2/v3/certs";

  return {
    nodeEnv,
    isProd,
    isTest,
    authHost,
    authPort,
    appBaseUrl,
    googleRedirectUri,
    googleClientId,
    googleClientSecret,
    googleConfigured: Boolean(googleClientId && googleClientSecret),
    sessionSecret,
    hasExplicitSessionSecret: Boolean(explicitSessionSecret),
    sessionStorePath,
    internalSecret,
    allowedOrigins,
    sessionTtlSeconds,
    cookieSecure,
    cookieSameSite,
    googleAuthUrl,
    googleTokenUrl,
    googleUserinfoUrl,
    googleJwksUrl,
    sessionCookieName: "doculens_sid",
    stateCookieName: "doculens_oauth_state",
  };
}
