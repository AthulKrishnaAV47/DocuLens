/**
 * DocuLens — Firebase Emulator Integration Tests:
 *   1. Firestore Security Rules (`firestore.rules`)
 *   2. Storage Security Rules (`storage.rules`)
 *   3. Authenticated Firebase Storage `getBlob()` previews (zero `getDownloadURL()`)
 *
 * Executed inside `firebase emulators:exec --project demo-doculens --only auth,firestore,storage`.
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  assertFails,
  assertSucceeds,
  initializeTestEnvironment,
} from "@firebase/rules-unit-testing";
import { doc, getDoc, setDoc, updateDoc, deleteDoc } from "firebase/firestore";
import { ref, getBytes, uploadBytes, deleteObject } from "firebase/storage";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..", "..");
const PROJECT_ID = "demo-doculens";

const firestoreRules = fs.readFileSync(path.join(REPO_ROOT, "firestore.rules"), "utf8");
const storageRules = fs.readFileSync(path.join(REPO_ROOT, "storage.rules"), "utf8");

let passed = 0;
let failed = 0;

async function runCase(name, fn) {
  try {
    await fn();
    passed += 1;
    console.log(`[PASS] ${name}`);
  } catch (err) {
    failed += 1;
    console.error(`[FAIL] ${name}:`, err?.message || err);
  }
}

async function main() {
  const testEnv = await initializeTestEnvironment({
    projectId: PROJECT_ID,
    firestore: {
      host: "127.0.0.1",
      port: 8080,
      rules: firestoreRules,
    },
    storage: {
      host: "127.0.0.1",
      port: 9199,
      rules: storageRules,
    },
  });

  try {
    await testEnv.clearFirestore();
    await testEnv.clearStorage();

    // Seed baseline documents & private Storage objects with Admin/rules-bypassed context
    await testEnv.withSecurityRulesDisabled(async (ctx) => {
      const db = ctx.firestore();
      await setDoc(doc(db, "users/uid_alice"), {
        uid: "uid_alice",
        email: "alice@example.com",
        display_name: "Alice",
        photo_url: "https://example.com/alice.png",
        role: "user",
        account_status: "active",
        is_admin: false,
        quota_tier: "standard",
        created_at: 1700000000,
        last_login_at: 1700000000,
      });
      await setDoc(doc(db, "users/uid_alice/jobs/job_emul_01"), {
        job_id: "job_emul_01",
        owner_id: "uid_alice",
        status: "completed",
        filename: "receipt.png",
      });
      await setDoc(doc(db, "dispatch_outbox/job_emul_01_v1_g1"), {
        outbox_id: "job_emul_01_v1_g1",
        dispatch_state: "dispatched",
      });

      const storage = ctx.storage();
      const pngBytes = new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10, 1, 2, 3, 4]);
      await uploadBytes(ref(storage, "users/uid_alice/jobs/job_emul_01/original.png"), pngBytes, {
        contentType: "image/png",
      });
      await uploadBytes(
        ref(storage, "users/uid_alice/jobs/job_emul_01/v1/a_abcdef012345/final.png"),
        pngBytes,
        { contentType: "image/png" }
      );
      await uploadBytes(
        ref(storage, "users/uid_alice/jobs/job_emul_01/v1/invalid_dir/final.png"),
        pngBytes,
        { contentType: "image/png" }
      );
      await uploadBytes(
        ref(storage, "users/uid_alice/jobs/job_emul_01/v1/a_abcdef012345/evil.txt"),
        new Uint8Array([65, 66, 67]),
        { contentType: "text/plain" }
      );
    });

    const unauthCtx = testEnv.unauthenticatedContext();
    const aliceCtx = testEnv.authenticatedContext("uid_alice", { email: "alice@example.com" });
    const bobCtx = testEnv.authenticatedContext("uid_bob", { email: "bob@example.com" });

    // ------------------------------------------------------------------
    // 1. FIRESTORE SECURITY RULES TESTS
    // ------------------------------------------------------------------
    await runCase("FS-01: Unauthenticated client denied reading user profile & jobs", async () => {
      const db = unauthCtx.firestore();
      await assertFails(getDoc(doc(db, "users/uid_alice")));
      await assertFails(getDoc(doc(db, "users/uid_alice/jobs/job_emul_01")));
    });

    await runCase("FS-02: Owner reads own profile and updates allowed fields only", async () => {
      const db = aliceCtx.firestore();
      const snap = await assertSucceeds(getDoc(doc(db, "users/uid_alice")));
      assert.equal(snap.data().email, "alice@example.com");

      await assertSucceeds(
        updateDoc(doc(db, "users/uid_alice"), {
          display_name: "Alice Updated",
          photo_url: "https://example.com/alice-new.png",
          preferences: {
            preset: "bw_crisp",
            cropEnabled: true,
            defaultCompareView: "slider",
            reducedMotion: false,
          },
        })
      );
    });

    await runCase("FS-03: Owner denied escalating server-managed profile fields (role/is_admin/quota_tier)", async () => {
      const db = aliceCtx.firestore();
      await assertFails(updateDoc(doc(db, "users/uid_alice"), { role: "admin" }));
      await assertFails(updateDoc(doc(db, "users/uid_alice"), { is_admin: true }));
      await assertFails(updateDoc(doc(db, "users/uid_alice"), { account_status: "suspended" }));
      await assertFails(updateDoc(doc(db, "users/uid_alice"), { quota_tier: "enterprise" }));
      await assertFails(updateDoc(doc(db, "users/uid_alice"), { photo_url: "javascript:alert(1)" }));
      await assertFails(deleteDoc(doc(db, "users/uid_alice")));
    });

    await runCase("FS-04: Owner reads own job but denied direct client write/delete", async () => {
      const db = aliceCtx.firestore();
      const snap = await assertSucceeds(getDoc(doc(db, "users/uid_alice/jobs/job_emul_01")));
      assert.equal(snap.data().status, "completed");

      await assertFails(
        setDoc(doc(db, "users/uid_alice/jobs/job_client_forged"), { status: "completed" })
      );
      await assertFails(
        updateDoc(doc(db, "users/uid_alice/jobs/job_emul_01"), { status: "deleted" })
      );
      await assertFails(deleteDoc(doc(db, "users/uid_alice/jobs/job_emul_01")));
    });

    await runCase("FS-05: Cross-user isolation (Bob denied Alice profile & jobs) + outbox server-only", async () => {
      const bobDb = bobCtx.firestore();
      const aliceDb = aliceCtx.firestore();
      await assertFails(getDoc(doc(bobDb, "users/uid_alice")));
      await assertFails(getDoc(doc(bobDb, "users/uid_alice/jobs/job_emul_01")));
      await assertFails(getDoc(doc(aliceDb, "dispatch_outbox/job_emul_01_v1_g1")));
      await assertFails(setDoc(doc(aliceDb, "dispatch_outbox/fake"), { x: 1 }));
    });

    // ------------------------------------------------------------------
    // 2. STORAGE SECURITY RULES & AUTHENTICATED getBytes() (Node equivalent of browser getBlob())
    // ------------------------------------------------------------------
    await runCase("STG-01: Owner loads original.png and attempt-isolated v1/a_<12hex>/final.png via authenticated getBytes()", async () => {
      const storage = aliceCtx.storage();
      const origBuf = await assertSucceeds(
        getBytes(ref(storage, "users/uid_alice/jobs/job_emul_01/original.png"))
      );
      assert.equal(origBuf.byteLength, 12);

      const finalBuf = await assertSucceeds(
        getBytes(ref(storage, "users/uid_alice/jobs/job_emul_01/v1/a_abcdef012345/final.png"))
      );
      assert.equal(finalBuf.byteLength, 12);
    });

    await runCase("STG-02: Invalid attemptDir regex and non-whitelisted filename denied even for owner", async () => {
      const storage = aliceCtx.storage();
      await assertFails(
        getBytes(ref(storage, "users/uid_alice/jobs/job_emul_01/v1/invalid_dir/final.png"))
      );
      await assertFails(
        getBytes(ref(storage, "users/uid_alice/jobs/job_emul_01/v1/a_abcdef012345/evil.txt"))
      );
    });

    await runCase("STG-03: Cross-user & unauthenticated authenticated-read denied on all paths", async () => {
      const bobStorage = bobCtx.storage();
      const unauthStorage = unauthCtx.storage();
      await assertFails(
        getBytes(ref(bobStorage, "users/uid_alice/jobs/job_emul_01/original.png"))
      );
      await assertFails(
        getBytes(ref(bobStorage, "users/uid_alice/jobs/job_emul_01/v1/a_abcdef012345/final.png"))
      );
      await assertFails(
        getBytes(ref(unauthStorage, "users/uid_alice/jobs/job_emul_01/original.png"))
      );
    });

    await runCase("STG-04: Direct client write and delete denied for owner on all Storage paths", async () => {
      const storage = aliceCtx.storage();
      const payload = new Uint8Array([1, 2, 3]);
      await assertFails(
        uploadBytes(ref(storage, "users/uid_alice/jobs/job_emul_01/original.png"), payload)
      );
      await assertFails(
        uploadBytes(
          ref(storage, "users/uid_alice/jobs/job_emul_01/v1/a_abcdef012345/final.png"),
          payload
        )
      );
      await assertFails(
        deleteObject(ref(storage, "users/uid_alice/jobs/job_emul_01/original.png"))
      );
      await assertFails(
        deleteObject(ref(storage, "users/uid_alice/jobs/job_emul_01/v1/a_abcdef012345/final.png"))
      );
    });

    console.log(`\nEMULATOR_RULES_SUMMARY: passed=${passed} failed=${failed}`);
    if (failed > 0) {
      process.exitCode = 1;
    }
  } finally {
    await testEnv.cleanup();
  }
}

main().catch((err) => {
  console.error("FATAL:", err);
  process.exit(1);
});
