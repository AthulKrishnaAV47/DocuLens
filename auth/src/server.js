import http from "node:http";
import { loadConfig } from "./config.js";
import { buildGoogleAuthUrl, exchangeGoogleCode } from "./googleOAuth.js";
import { SessionStore, timingSafeEqualStr } from "./sessionStore.js";

function parseCookies(cookieHeader) {
  const out = {};
  if (!cookieHeader || typeof cookieHeader !== "string") return out;
  for (const part of cookieHeader.split(";")) {
    const idx = part.indexOf("=");
    if (idx === -1) continue;
    const k = part.slice(0, idx).trim();
    const v = part.slice(idx + 1).trim();
    if (k) out[k] = decodeURIComponent(v);
  }
  return out;
}

function serializeCookie(name, value, { maxAge, httpOnly = true, secure = false, sameSite = "Lax", path = "/" } = {}) {
  const parts = [`${name}=${encodeURIComponent(value)}`, `Path=${path}`, `SameSite=${sameSite}`];
  if (httpOnly) parts.push("HttpOnly");
  if (secure) parts.push("Secure");
  if (typeof maxAge === "number") parts.push(`Max-Age=${Math.max(0, Math.floor(maxAge))}`);
  return parts.join("; ");
}

function isOriginAllowed(req, allowedOrigins) {
  const origin = req.headers.origin;
  if (origin) {
    return allowedOrigins.has(origin.replace(/\/+$/, ""));
  }
  const referer = req.headers.referer;
  if (referer) {
    try {
      const refOrigin = new URL(referer).origin;
      return allowedOrigins.has(refOrigin);
    } catch {
      return false;
    }
  }
  return false;
}

function sendJson(res, status, payload, extraHeaders = {}) {
  const body = JSON.stringify(payload);
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
    ...extraHeaders,
  });
  res.end(body);
}

function sendRedirect(res, location, extraHeaders = {}) {
  res.writeHead(302, {
    Location: location,
    "Cache-Control": "no-store",
    ...extraHeaders,
  });
  res.end();
}

export function createOpenAuthServer(customConfig = null) {
  const config = customConfig || loadConfig();
  if (config.sessionStorePath && !config.hasExplicitSessionSecret && !config.isTest) {
    console.warn(
      "[OpenAuth] AUTH_SESSION_SECRET is not set; sessions will not verify across restarts."
    );
  }
  if (config.isProd) {
    try {
      const appOrigin = new URL(config.appBaseUrl).origin;
      const cbOrigin = new URL(config.googleRedirectUri).origin;
      if (appOrigin !== cbOrigin) {
        console.warn(
          "[OpenAuth] Production warning: GOOGLE_REDIRECT_URI origin differs from APP_BASE_URL origin."
        );
      }
    } catch {
      // ignore malformed URL in warning check
    }
  }
  const store = new SessionStore({
    sessionSecret: config.sessionSecret,
    sessionTtlSeconds: config.sessionTtlSeconds,
    storePath: config.sessionStorePath || "",
  });

  const server = http.createServer(async (req, res) => {
    try {
      const url = new URL(req.url || "/", `http://${req.headers.host || "127.0.0.1"}`);
      const pathname = url.pathname;
      const method = (req.method || "GET").toUpperCase();

      // Restricted CORS headers (never wildcard with credentials)
      const origin = req.headers.origin;
      const corsHeaders = {};
      if (origin && config.allowedOrigins.has(origin.replace(/\/+$/, ""))) {
        corsHeaders["Access-Control-Allow-Origin"] = origin;
        corsHeaders["Access-Control-Allow-Credentials"] = "true";
        corsHeaders["Access-Control-Allow-Headers"] = "Content-Type, X-CSRF-Token";
        corsHeaders["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS";
        corsHeaders["Vary"] = "Origin";
      }

      if (method === "OPTIONS") {
        res.writeHead(204, corsHeaders);
        res.end();
        return;
      }

      // 1. Service Health
      if (method === "GET" && pathname === "/auth/health") {
        sendJson(
          res,
          200,
          {
            status: "ok",
            service: "doculens-openauth-service",
            provider: "google-oidc-pkce",
            google_configured: config.googleConfigured,
            cookie_secure: config.cookieSecure,
            cookie_samesite: config.cookieSameSite,
            session_ttl_seconds: config.sessionTtlSeconds,
          },
          corsHeaders
        );
        return;
      }

      // 2. Initiate Google OAuth 2.0 + PKCE Sign-In
      if (method === "GET" && pathname === "/auth/google/login") {
        if (!config.googleConfigured) {
          sendRedirect(
            res,
            `${config.appBaseUrl}/#/login?auth_error=oauth_not_configured`
          );
          return;
        }

        const tx = store.createOAuthTransaction();
        const stateCookie = serializeCookie(config.stateCookieName, tx.signedState, {
          maxAge: tx.maxAgeSeconds,
          httpOnly: true,
          secure: config.cookieSecure,
          sameSite: config.cookieSameSite,
          path: "/",
        });
        const redirectUrl = buildGoogleAuthUrl(config, tx);
        sendRedirect(res, redirectUrl, { "Set-Cookie": stateCookie });
        return;
      }

      // 3. Google OAuth 2.0 Callback
      if (method === "GET" && pathname === "/auth/google/callback") {
        const clearStateCookie = serializeCookie(config.stateCookieName, "", {
          maxAge: 0,
          httpOnly: true,
          secure: config.cookieSecure,
          sameSite: config.cookieSameSite,
          path: "/",
        });

        const oauthError = url.searchParams.get("error");
        if (oauthError) {
          const code =
            oauthError === "access_denied" ? "access_denied" : "oauth_failed";
          sendRedirect(res, `${config.appBaseUrl}/#/login?auth_error=${code}`, {
            "Set-Cookie": clearStateCookie,
          });
          return;
        }

        const code = url.searchParams.get("code");
        const state = url.searchParams.get("state");
        const cookies = parseCookies(req.headers.cookie);
        const tx = store.consumeOAuthTransaction(state, cookies[config.stateCookieName]);

        if (!tx || !code) {
          sendRedirect(res, `${config.appBaseUrl}/#/login?auth_error=invalid_state`, {
            "Set-Cookie": clearStateCookie,
          });
          return;
        }

        try {
          const user = await exchangeGoogleCode(config, {
            code,
            codeVerifier: tx.codeVerifier,
            expectedNonce: tx.nonce,
          });
          const { signedCookieValue, maxAgeSeconds } = store.createSession(user);
          const sessionCookie = serializeCookie(
            config.sessionCookieName,
            signedCookieValue,
            {
              maxAge: maxAgeSeconds,
              httpOnly: true,
              secure: config.cookieSecure,
              sameSite: config.cookieSameSite,
              path: "/",
            }
          );
          sendRedirect(res, `${config.appBaseUrl}/#/dashboard`, {
            "Set-Cookie": [clearStateCookie, sessionCookie],
          });
        } catch (err) {
          console.error("[OpenAuth] Google OAuth callback exchange error:", err.message);
          sendRedirect(res, `${config.appBaseUrl}/#/login?auth_error=oauth_failed`, {
            "Set-Cookie": clearStateCookie,
          });
        }
        return;
      }

      // 4. Current Authenticated Session (for React frontend restoration)
      if (method === "GET" && pathname === "/auth/session") {
        const cookies = parseCookies(req.headers.cookie);
        const session = store.getSessionFromSignedCookie(
          cookies[config.sessionCookieName]
        );
        if (!session) {
          sendJson(
            res,
            401,
            {
              authenticated: false,
              google_configured: config.googleConfigured,
              error: "Not authenticated.",
            },
            corsHeaders
          );
          return;
        }

        sendJson(
          res,
          200,
          {
            authenticated: true,
            google_configured: config.googleConfigured,
            user: session.user,
            csrf_token: session.csrfToken,
            expires_at: session.expiresAt,
          },
          corsHeaders
        );
        return;
      }

      // 5. Logout & Server-Side Session Invalidation (CSRF + Origin protected)
      if (method === "POST" && pathname === "/auth/logout") {
        if (!isOriginAllowed(req, config.allowedOrigins)) {
          sendJson(
            res,
            403,
            { error: "Forbidden: invalid request origin." },
            corsHeaders
          );
          return;
        }

        const cookies = parseCookies(req.headers.cookie);
        const rawCookie = cookies[config.sessionCookieName];
        const session = store.getSessionFromSignedCookie(rawCookie);

        if (session) {
          const csrfHeader = String(req.headers["x-csrf-token"] || "");
          if (!timingSafeEqualStr(csrfHeader, session.csrfToken)) {
            sendJson(
              res,
              403,
              { error: "Forbidden: invalid or missing CSRF token." },
              corsHeaders
            );
            return;
          }
          store.revokeSessionBySignedCookie(rawCookie);
        }

        const clearSessionCookie = serializeCookie(config.sessionCookieName, "", {
          maxAge: 0,
          httpOnly: true,
          secure: config.cookieSecure,
          sameSite: config.cookieSameSite,
          path: "/",
        });
        sendJson(
          res,
          200,
          { logged_out: true },
          { ...corsHeaders, "Set-Cookie": clearSessionCookie }
        );
        return;
      }

      // 6. Internal Server-to-Server Session Verification (called ONLY by Flask)
      if (method === "GET" && pathname === "/internal/verify-session") {
        const providedSecret = String(req.headers["x-internal-auth"] || "");
        if (
          !config.internalSecret ||
          !timingSafeEqualStr(providedSecret, config.internalSecret)
        ) {
          sendJson(res, 403, { valid: false, error: "Forbidden internal endpoint." });
          return;
        }

        const cookieHeader = String(req.headers["x-session-cookie"] || "");
        const cookies = parseCookies(cookieHeader);
        const rawCookie =
          cookies[config.sessionCookieName] ||
          String(req.headers["x-session-value"] || "");
        const session = store.getSessionFromSignedCookie(rawCookie);

        if (!session) {
          sendJson(res, 401, { valid: false, error: "Session invalid or expired." });
          return;
        }

        sendJson(res, 200, {
          valid: true,
          user: session.user,
          csrf_token: session.csrfToken,
          expires_at: session.expiresAt,
        });
        return;
      }

      sendJson(res, 404, { error: "Auth endpoint not found." }, corsHeaders);
    } catch (err) {
      console.error("[OpenAuth] Unhandled server error:", err);
      sendJson(res, 500, { error: "Internal authentication service error." });
    }
  });

  return { server, store, config };
}

// Start standalone when executed directly (`node src/server.js`)
const isMain =
  process.argv[1] &&
  import.meta.url.endsWith(process.argv[1].replace(/\\/g, "/").split("/").pop());

if (isMain) {
  const { server, config } = createOpenAuthServer();
  server.listen(config.authPort, config.authHost, () => {
    console.log(
      `[DocuLens OpenAuth] Listening on http://${config.authHost}:${config.authPort} (google_configured=${config.googleConfigured})`
    );
  });
}
