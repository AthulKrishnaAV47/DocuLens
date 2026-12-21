import crypto from "node:crypto";

/**
 * Real Google OAuth 2.0 + OIDC + PKCE (S256) protocol helpers.
 * - Uses environment-provided GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET.
 * - Cryptographically verifies Google's OIDC `id_token` RS256 signature against
 *   Google's JWKS (`https://www.googleapis.com/oauth2/v3/certs`), plus `iss`, `aud`,
 *   `exp`, and single-use `nonce`.
 * - Maps Google's immutable `sub` claim to a stable `google:<sub>` owner_id.
 */

const VALID_GOOGLE_ISSUERS = new Set([
  "https://accounts.google.com",
  "accounts.google.com",
]);

const CLOCK_SKEW_SECONDS = 60;
const JWKS_CACHE_TTL_MS = 60 * 60 * 1000; // 1 hour

let _jwksCache = { url: "", keys: [], fetchedAt: 0 };

function decodeBase64UrlJson(segment) {
  const json = Buffer.from(segment, "base64url").toString("utf8");
  return JSON.parse(json);
}

async function fetchJwksKeys(jwksUrl, forceRefresh = false) {
  const now = Date.now();
  if (
    !forceRefresh &&
    _jwksCache.url === jwksUrl &&
    _jwksCache.keys.length > 0 &&
    now - _jwksCache.fetchedAt < JWKS_CACHE_TTL_MS
  ) {
    return _jwksCache.keys;
  }

  const res = await fetch(jwksUrl, {
    method: "GET",
    headers: { Accept: "application/json" },
  });
  if (!res.ok) {
    throw new Error(`Failed to fetch Google JWKS (HTTP ${res.status}).`);
  }
  const data = await res.json();
  if (!data || !Array.isArray(data.keys) || data.keys.length === 0) {
    throw new Error("Google JWKS response did not contain any signing keys.");
  }
  _jwksCache = { url: jwksUrl, keys: data.keys, fetchedAt: now };
  return data.keys;
}

export async function verifyGoogleIdToken(config, idToken, expectedNonce) {
  if (typeof idToken !== "string") {
    throw new Error("Missing Google id_token in token response.");
  }
  const parts = idToken.split(".");
  if (parts.length !== 3) {
    throw new Error("Malformed Google id_token JWT structure.");
  }

  const [headerB64, payloadB64, sigB64] = parts;
  let header;
  let payload;
  try {
    header = decodeBase64UrlJson(headerB64);
    payload = decodeBase64UrlJson(payloadB64);
  } catch {
    throw new Error("Failed to decode Google id_token header or payload.");
  }

  if (header.alg !== "RS256" || !header.kid) {
    throw new Error(`Unsupported Google id_token algorithm '${header.alg}'.`);
  }

  let keys = await fetchJwksKeys(config.googleJwksUrl, false);
  let jwk = keys.find((k) => k.kid === header.kid && k.kty === "RSA");
  if (!jwk) {
    // Key rotation: force-refresh JWKS once
    keys = await fetchJwksKeys(config.googleJwksUrl, true);
    jwk = keys.find((k) => k.kid === header.kid && k.kty === "RSA");
  }
  if (!jwk) {
    throw new Error("No matching RSA signing key found in Google JWKS for id_token.");
  }

  const publicKey = crypto.createPublicKey({ key: jwk, format: "jwk" });
  const signingInput = Buffer.from(`${headerB64}.${payloadB64}`, "ascii");
  const signature = Buffer.from(sigB64, "base64url");
  const sigValid = crypto.verify("RSA-SHA256", signingInput, publicKey, signature);
  if (!sigValid) {
    throw new Error("Google id_token RS256 signature verification failed.");
  }

  // Issuer validation
  if (!VALID_GOOGLE_ISSUERS.has(String(payload.iss || ""))) {
    throw new Error(`Invalid Google id_token issuer '${payload.iss}'.`);
  }

  // Audience validation against configured GOOGLE_CLIENT_ID
  const aud = payload.aud;
  const audMatch = Array.isArray(aud)
    ? aud.includes(config.googleClientId)
    : aud === config.googleClientId;
  if (!audMatch) {
    throw new Error("Google id_token audience does not match GOOGLE_CLIENT_ID.");
  }

  // Expiration & issued-at checks
  const nowSec = Math.floor(Date.now() / 1000);
  if (typeof payload.exp !== "number" || payload.exp + CLOCK_SKEW_SECONDS < nowSec) {
    throw new Error("Google id_token has expired.");
  }
  if (typeof payload.iat === "number" && payload.iat - CLOCK_SKEW_SECONDS > nowSec) {
    throw new Error("Google id_token issued-at timestamp is in the future.");
  }

  // Single-use nonce validation
  if (expectedNonce && payload.nonce !== expectedNonce) {
    throw new Error("Google id_token nonce mismatch.");
  }

  if (!payload.sub) {
    throw new Error("Google id_token missing immutable 'sub' subject.");
  }

  return payload;
}

export function buildGoogleAuthUrl(config, { state, codeChallenge, nonce }) {
  const url = new URL(config.googleAuthUrl);
  url.searchParams.set("client_id", config.googleClientId);
  url.searchParams.set("redirect_uri", config.googleRedirectUri);
  url.searchParams.set("response_type", "code");
  url.searchParams.set("scope", "openid email profile");
  url.searchParams.set("state", state);
  url.searchParams.set("nonce", nonce);
  url.searchParams.set("code_challenge", codeChallenge);
  url.searchParams.set("code_challenge_method", "S256");
  url.searchParams.set("prompt", "select_account");
  return url.toString();
}

export async function exchangeGoogleCode(config, { code, codeVerifier, expectedNonce }) {
  const body = new URLSearchParams({
    client_id: config.googleClientId,
    client_secret: config.googleClientSecret,
    code,
    code_verifier: codeVerifier,
    grant_type: "authorization_code",
    redirect_uri: config.googleRedirectUri,
  });

  const tokenRes = await fetch(config.googleTokenUrl, {
    method: "POST",
    headers: {
      "Content-Type": "application/x-www-form-urlencoded",
      Accept: "application/json",
    },
    body: body.toString(),
  });

  if (!tokenRes.ok) {
    const errText = await tokenRes.text().catch(() => "");
    throw new Error(
      `Google token exchange failed (HTTP ${tokenRes.status}): ${errText.slice(0, 200)}`
    );
  }

  const tokenData = await tokenRes.json();
  if (!tokenData || !tokenData.access_token) {
    throw new Error("Google token response did not include an access_token.");
  }

  // Always verify Google OIDC ID token signature, iss, aud, exp, and nonce in non-test
  // mode (and in test mode whenever id_token is present).
  let idClaims = null;
  if (!config.isTest || tokenData.id_token) {
    idClaims = await verifyGoogleIdToken(config, tokenData.id_token, expectedNonce);
  }

  let profile = null;
  const profileRes = await fetch(config.googleUserinfoUrl, {
    method: "GET",
    headers: {
      Authorization: `Bearer ${tokenData.access_token}`,
      Accept: "application/json",
    },
  });

  if (profileRes.ok) {
    profile = await profileRes.json();
  } else if (!idClaims) {
    throw new Error(`Google userinfo request failed (HTTP ${profileRes.status}).`);
  }

  const sub = String(idClaims?.sub || profile?.sub || "");
  if (!sub) {
    throw new Error("Google identity response missing immutable 'sub' identifier.");
  }
  if (idClaims && profile?.sub && String(profile.sub) !== String(idClaims.sub)) {
    throw new Error("Google userinfo 'sub' does not match verified id_token 'sub'.");
  }

  const email = String(profile?.email || idClaims?.email || "");
  const name = String(profile?.name || idClaims?.name || email || "Google User");
  const picture = String(profile?.picture || idClaims?.picture || "");

  return {
    id: `google:${sub}`,
    sub,
    email,
    email_verified: Boolean(idClaims?.email_verified ?? profile?.email_verified),
    name,
    picture,
  };
}
