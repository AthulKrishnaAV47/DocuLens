import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const OAUTH_STATE_TTL_MS = 10 * 60 * 1000; // 10 minutes

export function timingSafeEqualStr(a, b) {
  if (typeof a !== "string" || typeof b !== "string") return false;
  const bufA = Buffer.from(a, "utf8");
  const bufB = Buffer.from(b, "utf8");
  if (bufA.length !== bufB.length) return false;
  return crypto.timingSafeEqual(bufA, bufB);
}

export class SessionStore {
  /**
   * Server-managed session & OAuth PKCE state store.
   * - Sessions are keyed by cryptographically random 256-bit IDs.
   * - Session cookies carry HMAC-SHA256 signatures verified before lookup.
   * - Sessions expire strictly at `expiresAt` and are immediately purged on logout.
   * - Optional single-instance atomic JSON file persistence (`storePath`) allows
   *   sessions to survive local OpenAuth restarts without altering signed cookies.
   * - OAuth state + PKCE code_verifier entries are single-use, expire in 10 min,
   *   and remain strictly in-memory (never persisted to disk).
   */
  constructor({ sessionSecret, sessionTtlSeconds, storePath = "" }) {
    this.sessionSecret = sessionSecret;
    this.sessionTtlMs = sessionTtlSeconds * 1000;
    this.storePath = typeof storePath === "string" ? storePath.trim() : "";
    this.sessions = new Map();
    this.pendingOAuth = new Map();
    if (this.storePath) {
      this._loadFromDisk();
    }
  }

  _loadFromDisk() {
    if (!this.storePath || !fs.existsSync(this.storePath)) return;
    try {
      const raw = fs.readFileSync(this.storePath, "utf8");
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object" || !Array.isArray(parsed.sessions)) {
        console.warn("[OpenAuth] Ignoring invalid session store structure (fail-closed).");
        return;
      }
      const now = Date.now();
      let droppedExpired = false;
      for (const item of parsed.sessions) {
        if (
          !item ||
          typeof item.sid !== "string" ||
          !item.sid ||
          typeof item.csrfToken !== "string" ||
          !item.csrfToken ||
          typeof item.expiresAt !== "number" ||
          !item.user ||
          typeof item.user.id !== "string"
        ) {
          continue;
        }
        if (now >= item.expiresAt) {
          droppedExpired = true;
          continue;
        }
        this.sessions.set(item.sid, item);
      }
      if (droppedExpired) {
        this._persistToDisk();
      }
    } catch {
      // Fail-closed on corrupt/unreadable session file; never log file contents
      console.warn("[OpenAuth] Corrupt or unreadable session store file; starting with empty sessions.");
      this.sessions.clear();
    }
  }

  _persistToDisk() {
    if (!this.storePath) return;
    try {
      const dir = path.dirname(this.storePath);
      fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
      const payload = JSON.stringify({
        version: 1,
        sessions: Array.from(this.sessions.values()),
      });
      const tmpPath = `${this.storePath}.tmp.${process.pid}.${crypto.randomBytes(4).toString("hex")}`;
      fs.writeFileSync(tmpPath, payload, { encoding: "utf8", mode: 0o600 });
      fs.renameSync(tmpPath, this.storePath);
    } catch (err) {
      console.warn("[OpenAuth] Could not persist session store:", err.code || err.message);
    }
  }

  signValue(value) {
    const sig = crypto
      .createHmac("sha256", this.sessionSecret)
      .update(value)
      .digest("base64url");
    return `${value}.${sig}`;
  }

  verifySignedValue(signed) {
    if (typeof signed !== "string") return null;
    const dot = signed.lastIndexOf(".");
    if (dot <= 0) return null;
    const value = signed.slice(0, dot);
    const expected = this.signValue(value);
    if (!timingSafeEqualStr(signed, expected)) return null;
    return value;
  }

  createOAuthTransaction() {
    this.pruneExpired();
    const state = crypto.randomBytes(32).toString("hex");
    const codeVerifier = crypto.randomBytes(32).toString("base64url");
    const codeChallenge = crypto
      .createHash("sha256")
      .update(codeVerifier)
      .digest("base64url");
    const nonce = crypto.randomBytes(16).toString("hex");
    const expiresAt = Date.now() + OAUTH_STATE_TTL_MS;

    this.pendingOAuth.set(state, {
      state,
      codeVerifier,
      nonce,
      expiresAt,
    });

    return {
      state,
      signedState: this.signValue(state),
      codeChallenge,
      nonce,
      maxAgeSeconds: Math.floor(OAUTH_STATE_TTL_MS / 1000),
    };
  }

  consumeOAuthTransaction(stateFromQuery, signedStateCookie) {
    this.pruneExpired();
    if (!stateFromQuery || !signedStateCookie) return null;
    const verifiedCookieState = this.verifySignedValue(signedStateCookie);
    if (!verifiedCookieState) return null;
    if (!timingSafeEqualStr(stateFromQuery, verifiedCookieState)) return null;

    const tx = this.pendingOAuth.get(stateFromQuery);
    if (!tx) return null;
    // Single-use: delete immediately so state cannot be replayed
    this.pendingOAuth.delete(stateFromQuery);

    if (Date.now() > tx.expiresAt) return null;
    return tx;
  }

  createSession(user, ttlMsOverride = null) {
    this.pruneExpired();
    const sid = crypto.randomBytes(32).toString("hex");
    const csrfToken = crypto.randomBytes(32).toString("hex");
    const now = Date.now();
    const ttlMs = typeof ttlMsOverride === "number" ? ttlMsOverride : this.sessionTtlMs;
    const session = {
      sid,
      user: {
        id: user.id,
        sub: user.sub,
        email: user.email || "",
        name: user.name || user.email || "Google User",
        picture: user.picture || "",
      },
      csrfToken,
      createdAt: now,
      expiresAt: now + ttlMs,
    };
    this.sessions.set(sid, session);
    this._persistToDisk();
    return {
      session,
      signedCookieValue: this.signValue(sid),
      maxAgeSeconds: Math.max(1, Math.floor(ttlMs / 1000)),
    };
  }

  getSessionFromSignedCookie(signedCookieValue) {
    const sid = this.verifySignedValue(signedCookieValue);
    if (!sid) return null;
    const session = this.sessions.get(sid);
    if (!session) return null;
    if (Date.now() >= session.expiresAt) {
      this.sessions.delete(sid);
      this._persistToDisk();
      return null;
    }
    return session;
  }

  revokeSessionBySignedCookie(signedCookieValue) {
    const sid = this.verifySignedValue(signedCookieValue);
    if (!sid) return false;
    const deleted = this.sessions.delete(sid);
    if (deleted) {
      this._persistToDisk();
    }
    return deleted;
  }

  pruneExpired() {
    const now = Date.now();
    let changed = false;
    for (const [sid, s] of this.sessions.entries()) {
      if (now >= s.expiresAt) {
        this.sessions.delete(sid);
        changed = true;
      }
    }
    for (const [st, tx] of this.pendingOAuth.entries()) {
      if (now >= tx.expiresAt) this.pendingOAuth.delete(st);
    }
    if (changed) {
      this._persistToDisk();
    }
  }
}
