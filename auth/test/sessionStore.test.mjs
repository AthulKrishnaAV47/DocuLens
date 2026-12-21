import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { SessionStore } from "../src/sessionStore.js";

function withTempStorePath(fn) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "doculens-auth-store-"));
  const storePath = path.join(dir, "sessions.json");
  try {
    return fn(storePath, dir);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

test("Session survives OpenAuth restart with preserved HMAC cookie and CSRF token", () => {
  withTempStorePath((storePath) => {
    const secret = "test-persistent-session-secret-64chars-0123456789abcdef";
    const store1 = new SessionStore({
      sessionSecret: secret,
      sessionTtlSeconds: 3600,
      storePath,
    });

    const { session, signedCookieValue } = store1.createSession({
      id: "google:1001",
      sub: "1001",
      email: "alice@example.com",
      name: "Alice",
      picture: "",
    });
    assert.ok(fs.existsSync(storePath));

    // Simulate OpenAuth process restart by creating a new SessionStore on same file
    const store2 = new SessionStore({
      sessionSecret: secret,
      sessionTtlSeconds: 3600,
      storePath,
    });
    const restored = store2.getSessionFromSignedCookie(signedCookieValue);
    assert.ok(restored);
    assert.equal(restored.user.id, "google:1001");
    assert.equal(restored.csrfToken, session.csrfToken);
    assert.equal(restored.expiresAt, session.expiresAt);
  });
});

test("Logout revocation persists across restart", () => {
  withTempStorePath((storePath) => {
    const secret = "test-persistent-session-secret-64chars-0123456789abcdef";
    const store1 = new SessionStore({ sessionSecret: secret, sessionTtlSeconds: 3600, storePath });
    const { signedCookieValue } = store1.createSession({
      id: "google:2002",
      sub: "2002",
      email: "bob@example.com",
      name: "Bob",
    });

    assert.equal(store1.revokeSessionBySignedCookie(signedCookieValue), true);

    const store2 = new SessionStore({ sessionSecret: secret, sessionTtlSeconds: 3600, storePath });
    assert.equal(store2.getSessionFromSignedCookie(signedCookieValue), null);
  });
});

test("Expired sessions are pruned on reload and fail closed", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "doculens-auth-exp-"));
  const storePath = path.join(dir, "sessions.json");
  try {
    const secret = "test-persistent-session-secret-64chars-0123456789abcdef";
    const store1 = new SessionStore({ sessionSecret: secret, sessionTtlSeconds: 3600, storePath });
    const { signedCookieValue } = store1.createSession(
      { id: "google:3003", sub: "3003", email: "exp@example.com", name: "Exp" },
      30
    );
    await new Promise((r) => setTimeout(r, 60));

    const store2 = new SessionStore({ sessionSecret: secret, sessionTtlSeconds: 3600, storePath });
    assert.equal(store2.getSessionFromSignedCookie(signedCookieValue), null);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("Wrong AUTH_SESSION_SECRET rejects persisted cookie via HMAC check", () => {
  withTempStorePath((storePath) => {
    const store1 = new SessionStore({
      sessionSecret: "secret-a-0123456789",
      sessionTtlSeconds: 3600,
      storePath,
    });
    const { signedCookieValue } = store1.createSession({
      id: "google:4004",
      sub: "4004",
      email: "a@example.com",
      name: "A",
    });

    const store2 = new SessionStore({
      sessionSecret: "secret-b-9876543210",
      sessionTtlSeconds: 3600,
      storePath,
    });
    assert.equal(store2.getSessionFromSignedCookie(signedCookieValue), null);
  });
});

test("Corrupted session store file fails closed cleanly without crashing", () => {
  withTempStorePath((storePath) => {
    fs.writeFileSync(storePath, "{corrupt-json!!!", "utf8");
    const store = new SessionStore({
      sessionSecret: "secret-corrupt-test",
      sessionTtlSeconds: 3600,
      storePath,
    });
    assert.equal(store.sessions.size, 0);
  });
});

test("Pending OAuth PKCE transactions remain ephemeral and are NOT persisted across restart", () => {
  withTempStorePath((storePath) => {
    const secret = "secret-pkce-ephemeral";
    const store1 = new SessionStore({ sessionSecret: secret, sessionTtlSeconds: 3600, storePath });
    const tx = store1.createOAuthTransaction();

    const store2 = new SessionStore({ sessionSecret: secret, sessionTtlSeconds: 3600, storePath });
    assert.equal(store2.consumeOAuthTransaction(tx.state, tx.signedState), null);
  });
});
