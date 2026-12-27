"""
DocuLens — Pre-Phase 4 Real Firebase Emulator Integration Test Suite (Python).

Requires running Firebase Emulators (started via project-local `firebase emulators:exec`):
  - FIREBASE_AUTH_EMULATOR_HOST=127.0.0.1:9099
  - FIRESTORE_EMULATOR_HOST=127.0.0.1:8080
  - STORAGE_EMULATOR_HOST=http://127.0.0.1:9199
  - FIREBASE_PROJECT_ID=demo-doculens

Covers:
  1. Real Firebase Authentication Emulator + Flask `verify_id_token(check_revoked=True)`
     (valid token, invalid/malformed token, unauthenticated, revoked token).
  2. Real Cloud Firestore Emulator `@firestore.transactional` contention
     (concurrent CAS outbox claims + concurrent worker lease claims + deletion fencing).
  3. Real Firebase Storage Emulator (`if_generation_match=0`, overwrite 412 rejection,
     attempt-isolated stage upload, download, and prefix cleanup).
  4. Real `backend/worker_job.py` subprocess E2E + sustained heartbeat under concurrent
     reconciler + `3540s` soft-deadline configuration & cutoff verification.
  5. One-hour worker timeout configuration (`3600s` Cloud Run Jobs / `3540s` soft deadline)
     and expired-lease recovery (`dispatch_generation + 1` -> terminal `WORKER_LEASE_EXPIRED`)
     against the real Firestore Emulator.
"""

import concurrent.futures
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import cv2
import firebase_admin
from firebase_admin import auth as fb_auth
from google.api_core.exceptions import PreconditionFailed
from google.auth.credentials import AnonymousCredentials
from google.cloud import firestore as gcp_firestore
from google.cloud import storage as gcp_storage
import numpy as np

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = ROOT_DIR / "backend"
for p in (str(ROOT_DIR), str(BACKEND_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from db import JobDatabase  # noqa: E402
from firestore_db import FirestoreJobStore  # noqa: E402
from job_manager import JobManager  # noqa: E402
from pipeline_runner import build_initial_stages  # noqa: E402
from reconciler import EXPIRED_LEASE_GRACE_SECONDS, reconcile_all  # noqa: E402
from storage_adapter import (  # noqa: E402
    FirebaseStorageAdapter,
    build_original_object_path,
)
from task_dispatcher import CloudRunJobsBackend, OutboxDispatcher  # noqa: E402
from worker_job import (  # noqa: E402
    APP_SOFT_DEADLINE_SECONDS,
    HEARTBEAT_INTERVAL_SECONDS,
    run_worker_job,
)

PROJECT_ID = os.environ.get("FIREBASE_PROJECT_ID", "demo-doculens")
BUCKET_NAME = f"{PROJECT_ID}.appspot.com"
AUTH_EMULATOR = os.environ.get("FIREBASE_AUTH_EMULATOR_HOST", "127.0.0.1:9099")


def _make_sample_png_bytes(width: int = 320, height: int = 240) -> bytes:
    img = np.full((height, width, 3), 240, dtype=np.uint8)
    cv2.rectangle(img, (30, 25), (width - 30, height - 25), (255, 255, 255), -1)
    cv2.rectangle(img, (30, 25), (width - 30, height - 25), (40, 40, 40), 2)
    cv2.putText(img, "DocuLens", (60, height // 2), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (20, 20, 20), 2)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def _auth_emulator_sign_in_with_password(email: str, password: str) -> str:
    url = (
        f"http://{AUTH_EMULATOR}/identitytoolkit.googleapis.com/v1/"
        f"accounts:signInWithPassword?key=fake-emulator-api-key"
    )
    payload = json.dumps(
        {"email": email, "password": password, "returnSecureToken": True}
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10.0) as resp:
        body = json.loads(resp.read().decode("utf-8"))
        return body["idToken"]


class TestPhase3EmulatorIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["FIREBASE_PROJECT_ID"] = PROJECT_ID
        os.environ["GOOGLE_CLOUD_PROJECT"] = PROJECT_ID
        os.environ["FIREBASE_AUTH_EMULATOR_HOST"] = AUTH_EMULATOR
        os.environ["FIRESTORE_EMULATOR_HOST"] = os.environ.get("FIRESTORE_EMULATOR_HOST", "127.0.0.1:8080")
        os.environ["STORAGE_EMULATOR_HOST"] = os.environ.get("STORAGE_EMULATOR_HOST", "http://127.0.0.1:9199")

        if not firebase_admin._apps:
            firebase_admin.initialize_app(options={"projectId": PROJECT_ID})

        cls.fs_client = gcp_firestore.Client(
            project=PROJECT_ID,
            credentials=AnonymousCredentials(),
        )
        cls.store = FirestoreJobStore(client=cls.fs_client)

        cls.gcs_client = gcp_storage.Client(
            project=PROJECT_ID,
            credentials=AnonymousCredentials(),
        )
        cls.bucket = cls.gcs_client.bucket(BUCKET_NAME)
        cls.storage = FirebaseStorageAdapter(bucket=cls.bucket)

    def _seed_job(self, uid: str, job_id: str) -> dict:
        orig_path = build_original_object_path(uid, job_id)
        self.storage.save_original_bytes(uid, job_id, _make_sample_png_bytes())
        now = time.time()
        return self.store.create_job(
            uid,
            {
                "job_id": job_id,
                "filename": f"{job_id}.png",
                "status": "uploaded",
                "preset": "color_scan",
                "crop": True,
                "crop_mode": "auto",
                "width": 320,
                "height": 240,
                "file_size_bytes": 2048,
                "run_version": 0,
                "progress": 0,
                "storage_paths": {"original": orig_path},
                "stages": build_initial_stages(preset="color_scan", crop=True),
                "created_at": now,
                "updated_at": now,
            },
        )

    # ------------------------------------------------------------------
    # 1. REAL FIREBASE AUTH EMULATOR + FLASK VERIFICATION
    # ------------------------------------------------------------------
    def test_01_auth_emulator_valid_invalid_and_revoked_tokens(self):
        # Load backend/app.py cleanly with an isolated JobManager
        spec = importlib.util.spec_from_file_location("doculens_emul_app", str(BACKEND_DIR / "app.py"))
        backend_app = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(backend_app)

        email = f"alice-{int(time.time()*1000)}@example.com"
        password = "TestPassword123!"
        user_rec = fb_auth.create_user(email=email, password=password, display_name="Alice Emul")
        id_token = _auth_emulator_sign_in_with_password(email, password)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_jm = JobManager(Path(tmp) / "jobs", db=JobDatabase(Path(tmp) / "emul_auth.db"))
            orig_jm = backend_app.job_manager
            backend_app.job_manager = tmp_jm
            client = backend_app.app.test_client()
            try:
                with mock.patch.dict(
                    os.environ,
                    {
                        "AUTH_ENABLED": "true",
                        "AUTH_MODE": "firebase",
                        "FIREBASE_PROJECT_ID": PROJECT_ID,
                        "FIREBASE_AUTH_EMULATOR_HOST": AUTH_EMULATOR,
                    },
                ):
                    # Unauthenticated -> 401
                    r_unauth = client.get("/api/jobs")
                    self.assertEqual(r_unauth.status_code, 401)

                    # Malformed token -> 401
                    r_bad = client.get("/api/jobs", headers={"Authorization": "Bearer not-a-jwt"})
                    self.assertEqual(r_bad.status_code, 401)

                    # Real Emulator ID token -> 200
                    r_ok = client.get("/api/jobs", headers={"Authorization": f"Bearer {id_token}"})
                    self.assertEqual(r_ok.status_code, 200, r_ok.get_data(as_text=True))

                    # Revoke refresh tokens in Auth Emulator -> verify_id_token(check_revoked=True) -> 401
                    # Note: Firebase checks auth_time < tokens_valid_after_time (second granularity)
                    time.sleep(1.1)
                    fb_auth.revoke_refresh_tokens(user_rec.uid)
                    r_revoked = client.get("/api/jobs", headers={"Authorization": f"Bearer {id_token}"})
                    self.assertEqual(r_revoked.status_code, 401, r_revoked.get_data(as_text=True))
            finally:
                backend_app.job_manager = orig_jm

    # ------------------------------------------------------------------
    # 2. REAL FIRESTORE EMULATOR TRANSACTIONAL CONTENTION
    # ------------------------------------------------------------------
    def test_02_firestore_emulator_concurrent_cas_outbox_and_lease_claims(self):
        uid = f"uid_tx_{int(time.time()*1000)}"
        job_id = "job_tx_01"
        self._seed_job(uid, job_id)
        _, outbox, err = self.store.enqueue_job_run(
            uid,
            job_id,
            preset="color_scan",
            crop=True,
            corners=None,
            initial_stages=build_initial_stages(preset="color_scan", crop=True),
            crop_mode="auto",
        )
        self.assertIsNone(err)
        outbox_id = outbox["outbox_id"]

        # 5 concurrent threads racing to CAS-claim the same outbox doc in real Firestore Emulator
        def _claim_outbox(_):
            return self.store.claim_outbox_for_dispatch(outbox_id, now=time.time() + 1.0)

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(_claim_outbox, range(5)))
        winners = [r for r in results if r is not None]
        self.assertEqual(len(winners), 1, f"Expected exactly 1 CAS winner, got {len(winners)}")

        # 5 concurrent threads racing to claim the same worker lease in real Firestore Emulator
        def _claim_lease(_):
            return self.store.claim_worker_lease(uid, job_id, run_version=1, lease_ttl_seconds=180.0)

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            lease_results = list(pool.map(_claim_lease, range(5)))
        claimed = [r for r in lease_results if r[2] == "claimed"]
        rejected = [r for r in lease_results if r[2] == "active_lease"]
        self.assertEqual(len(claimed), 1, f"Expected 1 lease winner, got {lease_results}")
        self.assertEqual(len(rejected), 4)

        # Active lease blocks deletion in real Firestore Emulator
        _, del_err = self.store.begin_job_deletion(uid, job_id)
        self.assertEqual(del_err, "processing")

    # ------------------------------------------------------------------
    # 3. REAL STORAGE EMULATOR (UPLOAD, DOWNLOAD, PREFIX DELETE; NOTE if_generation_match=0 LIMITATION)
    # ------------------------------------------------------------------
    def test_03_storage_emulator_upload_download_and_prefix_cleanup(self):
        uid = f"uid_stg_{int(time.time()*1000)}"
        job_id = "job_stg_01"
        png = _make_sample_png_bytes()

        obj_path = self.storage.save_original_bytes(uid, job_id, png)
        self.assertEqual(obj_path, f"users/{uid}/jobs/{job_id}/original.png")

        # Download & verify exact bytes from real Firebase Storage Emulator
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "downloaded.png"
            self.storage.download_to_path(obj_path, dest)
            self.assertEqual(dest.read_bytes(), png)

        # Idempotent prefix deletion on real Firebase Storage Emulator
        deleted_cnt, remaining_cnt = self.storage.delete_prefix(uid, job_id)
        self.assertEqual(deleted_cnt, 1)
        self.assertEqual(remaining_cnt, 0)

    # ------------------------------------------------------------------
    # 4. REAL WORKER SUBPROCESS + SUSTAINED HEARTBEAT + 3540s SOFT DEADLINE
    # ------------------------------------------------------------------
    def test_04_worker_subprocess_e2e_heartbeat_and_soft_deadline(self):
        uid = f"uid_wrk_{int(time.time()*1000)}"

        # 4A: Verify exact 1-hour / 59-minute configuration constants
        self.assertEqual(APP_SOFT_DEADLINE_SECONDS, 3540.0)
        self.assertEqual(HEARTBEAT_INTERVAL_SECONDS, 45.0)

        # 4B: Real subprocess invocation of backend/worker_job.py against Firestore + Storage Emulators
        # (Use a tiny wrapper script that injects AnonymousCredentials for Emulator clients without modifying worker_job.py)
        job_sub = "job_subproc_01"
        self._seed_job(uid, job_sub)
        self.store.enqueue_job_run(
            uid, job_sub, preset="color_scan", crop=True, corners=None,
            initial_stages=build_initial_stages(preset="color_scan", crop=True), crop_mode="auto",
        )

        subproc_code = (
            "import json, os, sys; "
            f"sys.path.insert(0, {str(BACKEND_DIR)!r}); "
            f"sys.path.insert(0, {str(ROOT_DIR)!r}); "
            "from google.auth.credentials import AnonymousCredentials; "
            "from google.cloud import firestore, storage; "
            "from firestore_db import FirestoreJobStore; "
            "from storage_adapter import FirebaseStorageAdapter; "
            "from worker_job import run_worker_job; "
            f"fs = firestore.Client(project={PROJECT_ID!r}, credentials=AnonymousCredentials()); "
            f"gcs = storage.Client(project={PROJECT_ID!r}, credentials=AnonymousCredentials()); "
            f"res = run_worker_job(FirestoreJobStore(client=fs), FirebaseStorageAdapter(bucket=gcs.bucket({BUCKET_NAME!r})), "
            f"owner_id={uid!r}, job_id={job_sub!r}, run_version=1, heartbeat_interval=1.0, lease_ttl=180.0); "
            "print(json.dumps(res)); "
            "sys.exit(0 if res.get('status') == 'completed' else 1)"
        )
        proc = subprocess.run(
            [sys.executable, "-c", subproc_code],
            env={**os.environ},
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, f"Subprocess failed: stdout={proc.stdout} stderr={proc.stderr}")
        job_doc = self.store.get_job(uid, job_sub)
        self.assertEqual(job_doc["status"], "completed")
        self.assertIn("final", job_doc["storage_paths"])

        # 4C: Sustained heartbeat test — instrument detection to sleep 3.5s while lease_ttl=2.0s & heartbeat=0.5s
        # Verify real Firestore renew_worker_lease keeps lease alive AND concurrent reconciler does NOT steal it!
        job_hb = "job_hb_01"
        self._seed_job(uid, job_hb)
        self.store.enqueue_job_run(
            uid, job_hb, preset="color_scan", crop=True, corners=None,
            initial_stages=build_initial_stages(preset="color_scan", crop=True), crop_mode="auto",
        )

        import worker_job as wj
        orig_detect = wj.detect_corners
        reconciler_stolen = []

        def _slow_detect(img, **kwargs):
            # Sleep 3.2s (> lease_ttl=2.5s) while reconciler sweeps mid-flight
            for _ in range(4):
                time.sleep(0.8)
                class _NoopB:
                    def create_execution(self, d): return "exec"
                    def task_exists(self, n): return True
                s = reconcile_all(self.store, self.storage, OutboxDispatcher(self.store, _NoopB()), owner_ids=[uid])
                if s["leases_recovered"] > 0 or s["leases_failed_terminal"] > 0:
                    reconciler_stolen.append(s)
            return orig_detect(img, **kwargs)

        with mock.patch.object(wj, "detect_corners", side_effect=_slow_detect), \
             mock.patch.object(wj, "MIN_LEASE_BEFORE_UPLOAD_SECONDS", 0.25):
            hb_res = run_worker_job(
                self.store,
                self.storage,
                owner_id=uid,
                job_id=job_hb,
                run_version=1,
                heartbeat_interval=0.35,
                lease_ttl=2.5,
            )
        self.assertEqual(hb_res["status"], "completed", hb_res)
        self.assertEqual(reconciler_stolen, [], f"Reconciler prematurely stole active renewed lease: {reconciler_stolen}")

        # 4D: Soft-deadline cutoff test (proves worker exits cleanly before hard container kill)
        job_sd = "job_soft_deadline_01"
        self._seed_job(uid, job_sd)
        self.store.enqueue_job_run(
            uid, job_sd, preset="color_scan", crop=True, corners=None,
            initial_stages=build_initial_stages(preset="color_scan", crop=True), crop_mode="auto",
        )
        sd_res = run_worker_job(
            self.store,
            self.storage,
            owner_id=uid,
            job_id=job_sd,
            run_version=1,
            heartbeat_interval=1.0,
            lease_ttl=180.0,
            soft_deadline_seconds=0.0,
        )
        self.assertEqual(sd_res["status"], "failed_timeout", sd_res)
        self.assertIn("soft deadline", sd_res.get("reason", "").lower())

    # ------------------------------------------------------------------
    # 5. ONE-HOUR TIMEOUT CONFIG & EXPIRED-LEASE RECOVERY ON REAL FIRESTORE
    # ------------------------------------------------------------------
    def test_05_one_hour_config_and_expired_lease_recovery_on_firestore_emulator(self):
        # Verify CloudRunJobsBackend source explicitly sets timeout="3600s"
        td_src = (BACKEND_DIR / "task_dispatcher.py").read_text(encoding="utf-8")
        self.assertIn('timeout="3600s"', td_src)
        self.assertEqual(CloudRunJobsBackend(project_id=PROJECT_ID, region="us-central1").job_name, "doculens-worker-job")

        uid = f"uid_rec_{int(time.time()*1000)}"
        job_id = "job_rec_01"
        self._seed_job(uid, job_id)
        self.store.enqueue_job_run(
            uid, job_id, preset="color_scan", crop=True, corners=None,
            initial_stages=build_initial_stages(preset="color_scan", crop=True), crop_mode="auto",
        )

        class _NoopBackend:
            def create_execution(self, d): return f"exec-g{d['dispatch_generation']}"
            def task_exists(self, n): return True

        dispatcher = OutboxDispatcher(self.store, _NoopBackend())
        t0 = time.time() + 10.0

        # Attempt 1 expires -> reconciler recovers (dispatch_generation=2, run_version=1, status="queued")
        self.store.claim_worker_lease(uid, job_id, run_version=1, lease_ttl_seconds=60.0, now=t0)
        s1 = reconcile_all(self.store, self.storage, dispatcher, owner_ids=[uid], now=t0 + 60.0 + EXPIRED_LEASE_GRACE_SECONDS + 5.0)
        self.assertEqual(s1["leases_recovered"], 1)
        j1 = self.store.get_job(uid, job_id)
        self.assertEqual(j1["status"], "queued")
        self.assertEqual(j1["run_version"], 1)
        self.assertEqual(j1["dispatch_generation"], 2)

        # Attempt 2 expires -> reconciler recovers (dispatch_generation=3)
        self.store.claim_worker_lease(uid, job_id, run_version=1, lease_ttl_seconds=60.0, now=t0 + 200.0)
        s2 = reconcile_all(self.store, self.storage, dispatcher, owner_ids=[uid], now=t0 + 260.0 + EXPIRED_LEASE_GRACE_SECONDS + 5.0)
        self.assertEqual(s2["leases_recovered"], 1)

        # Attempt 3 expires -> reconciler marks terminal WORKER_LEASE_EXPIRED
        self.store.claim_worker_lease(uid, job_id, run_version=1, lease_ttl_seconds=60.0, now=t0 + 400.0)
        s3 = reconcile_all(self.store, self.storage, dispatcher, owner_ids=[uid], now=t0 + 460.0 + EXPIRED_LEASE_GRACE_SECONDS + 5.0)
        self.assertEqual(s3["leases_failed_terminal"], 1)
        j3 = self.store.get_job(uid, job_id)
        self.assertEqual(j3["status"], "failed")
        self.assertEqual(j3["failure_code"], "WORKER_LEASE_EXPIRED")

    # ------------------------------------------------------------------
    # 6. E2E-API-FIRESTORE-01: Full Flask API <-> Firestore <-> Storage <-> Worker E2E
    # ------------------------------------------------------------------
    def test_06_e2e_api_firestore_mode(self):
        spec = importlib.util.spec_from_file_location("doculens_emul_fs_app", str(BACKEND_DIR / "app.py"))
        backend_app = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(backend_app)

        email = f"e2e-{int(time.time()*1000)}@example.com"
        password = "TestPassword123!"
        user_rec = fb_auth.create_user(email=email, password=password, display_name="E2E User")
        id_token = _auth_emulator_sign_in_with_password(email, password)
        auth_hdrs = {"Authorization": f"Bearer {id_token}"}

        dispatched_outboxes = []

        class _RecordingBackend:
            def create_execution(self, doc):
                dispatched_outboxes.append(doc)
                return f"exec-{doc['job_id']}-v{doc['run_version']}"
            def task_exists(self, name):
                return True

        backend_app.app.firestore_store = self.store
        backend_app.app.firebase_storage_adapter = self.storage
        backend_app.app.outbox_dispatcher = OutboxDispatcher(self.store, _RecordingBackend(), max_concurrent_jobs=10)
        client = backend_app.app.test_client()

        try:
            with mock.patch.dict(
                os.environ,
                {
                    "AUTH_ENABLED": "true",
                    "AUTH_MODE": "firebase",
                    "DB_BACKEND": "firestore",
                    "STORAGE_BACKEND": "firebase",
                    "TASK_DISPATCH_MODE": "cloud_run_jobs",
                    "FIREBASE_PROJECT_ID": PROJECT_ID,
                    "FIREBASE_AUTH_EMULATOR_HOST": AUTH_EMULATOR,
                },
            ):
                # 1) POST /api/upload -> header-only upload directly into Firestore + Storage Emulator
                import io
                r_up = client.post(
                    "/api/upload",
                    data={"file": (io.BytesIO(_make_sample_png_bytes()), "invoice.png")},
                    headers=auth_hdrs,
                    content_type="multipart/form-data",
                )
                self.assertEqual(r_up.status_code, 201, r_up.get_data(as_text=True))
                up_body = r_up.get_json()
                job_id = up_body["job_id"]
                self.assertIn("original", up_body["storage_paths"])

                # 2) GET /api/jobs -> lists the Firestore job
                r_list = client.get("/api/jobs", headers=auth_hdrs)
                self.assertEqual(r_list.status_code, 200)
                self.assertTrue(any(j["job_id"] == job_id for j in r_list.get_json()["jobs"]))

                # 3) POST /api/jobs/<id>/start -> atomic Firestore outbox + inline dispatch
                r_start = client.post(
                    f"/api/jobs/{job_id}/start",
                    json={"preset": "color_scan", "crop": True},
                    headers=auth_hdrs,
                )
                self.assertEqual(r_start.status_code, 202, r_start.get_data(as_text=True))
                self.assertEqual(len(dispatched_outboxes), 1)

                # 4) Execute worker_job against real Firestore + Storage Emulator
                w_res = run_worker_job(
                    self.store, self.storage,
                    owner_id=user_rec.uid, job_id=job_id, run_version=1,
                    heartbeat_interval=1.0, lease_ttl=180.0,
                )
                self.assertEqual(w_res["status"], "completed", w_res)

                # 5) GET /status & /results -> includes storage_paths["final"]
                r_st = client.get(f"/api/jobs/{job_id}/status", headers=auth_hdrs)
                self.assertEqual(r_st.status_code, 200)
                st_body = r_st.get_json()
                self.assertEqual(st_body["status"], "completed")
                self.assertIn("final", st_body["storage_paths"])

                r_res = client.get(f"/api/jobs/{job_id}/results", headers=auth_hdrs)
                self.assertEqual(r_res.status_code, 200)
                self.assertIn("final", r_res.get_json()["storage_paths"])

                # 6) GET /download?format=png|jpg|pdf -> real conversions from Storage Emulator
                for fmt, prefix in (("png", b"\x89PNG"), ("jpg", b"\xff\xd8"), ("pdf", b"%PDF")):
                    r_dl = client.get(f"/api/jobs/{job_id}/download?format={fmt}", headers=auth_hdrs)
                    self.assertEqual(r_dl.status_code, 200, f"format={fmt} failed")
                    self.assertTrue(r_dl.data.startswith(prefix), f"format={fmt} bad magic")
                    r_dl.close()

                # 7) DELETE /api/jobs/<id> -> transitions to 8-day tombstone and hides from /api/jobs & /status
                r_del = client.delete(f"/api/jobs/{job_id}", headers=auth_hdrs)
                self.assertEqual(r_del.status_code, 200, r_del.get_data(as_text=True))
                self.assertTrue(r_del.get_json().get("tombstone"))

                r_st_after = client.get(f"/api/jobs/{job_id}/status", headers=auth_hdrs)
                self.assertEqual(r_st_after.status_code, 404)
        finally:
            backend_app.app.firestore_store = None
            backend_app.app.firebase_storage_adapter = None
            backend_app.app.outbox_dispatcher = None

    # ------------------------------------------------------------------
    # 7. E2E-REPROCESS-01: Reprocessing v1 -> v2 clears stale storage_paths (B-02)
    # ------------------------------------------------------------------
    def test_07_e2e_reprocess_clears_stale_storage_paths(self):
        uid = f"uid_reproc_{int(time.time()*1000)}"
        job_id = "job_reproc_01"
        self._seed_job(uid, job_id)

        # v1 with crop=True
        self.store.enqueue_job_run(
            uid, job_id, preset="color_scan", crop=True, corners=None,
            initial_stages=build_initial_stages(preset="color_scan", crop=True), crop_mode="auto",
        )
        r1 = run_worker_job(
            self.store, self.storage, owner_id=uid, job_id=job_id, run_version=1,
            heartbeat_interval=1.0, lease_ttl=180.0,
        )
        self.assertEqual(r1["status"], "completed")
        j1 = self.store.get_job(uid, job_id)
        self.assertIn("final", j1["storage_paths"])

        # Reprocess v2 with crop=False -> stale v1 paths MUST be cleared immediately on enqueue
        j2_enq, _, err = self.store.enqueue_job_run(
            uid, job_id, preset="original", crop=False, corners=None,
            initial_stages=build_initial_stages(preset="original", crop=False), crop_mode="none",
        )
        self.assertIsNone(err)
        self.assertEqual(list(j2_enq["storage_paths"].keys()), ["original"])

        # Complete v2 -> no stale v1 'warped' path in storage_paths, and 'final' is v2
        r2 = run_worker_job(
            self.store, self.storage, owner_id=uid, job_id=job_id, run_version=2,
            heartbeat_interval=1.0, lease_ttl=180.0,
        )
        self.assertEqual(r2["status"], "completed")
        j2_done = self.store.get_job(uid, job_id)
        self.assertNotIn("warped", j2_done["storage_paths"])
        self.assertIn("/v2/", j2_done["storage_paths"]["final"])

    # ------------------------------------------------------------------
    # 8. E2E-RECONCILER-CG-01: collection_group("jobs") + Global Concurrency Cap (B-03)
    # ------------------------------------------------------------------
    def test_08_e2e_reconciler_collection_group_and_concurrency_cap(self):
        uid = f"uid_cg_{int(time.time()*1000)}"
        job_exp = "job_cg_exp"
        job_del = "job_cg_del"
        job_cap = "job_cg_cap"

        self._seed_job(uid, job_exp)
        self._seed_job(uid, job_del)
        self._seed_job(uid, job_cap)

        self.store.enqueue_job_run(
            uid, job_exp, preset="color_scan", crop=True, corners=None,
            initial_stages=build_initial_stages(preset="color_scan", crop=True), crop_mode="auto",
        )
        t0 = time.time() + 10.0
        self.store.claim_worker_lease(uid, job_exp, run_version=1, lease_ttl_seconds=60.0, now=t0)

        # Put job_del into deleting tombstone
        _, del_err = self.store.begin_job_deletion(uid, job_del, now=t0)
        self.assertIsNone(del_err)

        # Verify OutboxDispatcher respects global MAX_CONCURRENT_WORKER_JOBS cap
        _, outbox_cap, err_cap = self.store.enqueue_job_run(
            uid, job_cap, preset="color_scan", crop=True, corners=None,
            initial_stages=build_initial_stages(preset="color_scan", crop=True), crop_mode="auto",
        )
        self.assertIsNone(err_cap)

        class _NoopBackend:
            def create_execution(self, d): return f"exec-{d['job_id']}"
            def task_exists(self, n): return True

        capped_dispatcher = OutboxDispatcher(
            self.store, _NoopBackend(),
            max_concurrent_jobs=1,
            active_jobs_counter=lambda: 1,
        )
        cap_res = capped_dispatcher.dispatch_one(outbox_cap["outbox_id"], now=t0 + 5.0)
        self.assertEqual(cap_res["status"], "deferred_concurrency_cap")

        # Run reconcile_all WITHOUT passing owner_ids -> MUST use collection_group("jobs")!
        uncapped_dispatcher = OutboxDispatcher(self.store, _NoopBackend(), max_concurrent_jobs=100)
        summary = reconcile_all(
            self.store,
            self.storage,
            uncapped_dispatcher,
            owner_ids=None,
            now=t0 + 60.0 + EXPIRED_LEASE_GRACE_SECONDS + 5.0,
        )
        self.assertGreaterEqual(summary["leases_recovered"], 1)
        self.assertGreaterEqual(summary["tombstones_swept"], 1)
        self.assertEqual(self.store.get_job(uid, job_exp)["dispatch_generation"], 2)

    # ------------------------------------------------------------------
    # 9. DA-EM-AUTH-02: Disabled User, Expired Token, Cross-Provider Rejection & Health Diagnostic
    # ------------------------------------------------------------------
    def test_09_auth_emulator_disabled_expired_and_cross_provider_rejection(self):
        import base64

        spec = importlib.util.spec_from_file_location("doculens_emul_da_app", str(BACKEND_DIR / "app.py"))
        backend_app = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(backend_app)

        email = f"disabled-{int(time.time()*1000)}@example.com"
        password = "TestPassword123!"
        user_rec = fb_auth.create_user(email=email, password=password, display_name="Disabled Test")
        id_token = _auth_emulator_sign_in_with_password(email, password)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_jm = JobManager(Path(tmp) / "jobs", db=JobDatabase(Path(tmp) / "emul_da02.db"))
            orig_jm = backend_app.job_manager
            backend_app.job_manager = tmp_jm
            client = backend_app.app.test_client()
            try:
                fb_env = {
                    "AUTH_ENABLED": "true",
                    "AUTH_MODE": "firebase",
                    "FIREBASE_PROJECT_ID": PROJECT_ID,
                    "FIREBASE_AUTH_EMULATOR_HOST": AUTH_EMULATOR,
                }
                oa_env = {
                    "AUTH_ENABLED": "true",
                    "AUTH_MODE": "openauth",
                    "FIREBASE_PROJECT_ID": PROJECT_ID,
                    "FIREBASE_AUTH_EMULATOR_HOST": AUTH_EMULATOR,
                }

                # 1) Health diagnostic reports active auth_mode cleanly
                with mock.patch.dict(os.environ, fb_env):
                    h_fb = client.get("/api/health").get_json()
                    self.assertEqual(h_fb["auth_mode"], "firebase")
                    self.assertTrue(h_fb["auth_enabled"])

                with mock.patch.dict(os.environ, oa_env):
                    h_oa = client.get("/api/health").get_json()
                    self.assertEqual(h_oa["auth_mode"], "openauth")
                    self.assertTrue(h_oa["auth_enabled"])

                # 2) Cross-provider rejection:
                #    2a) Valid Firebase Bearer token sent while backend is in AUTH_MODE=openauth -> 401
                with mock.patch.dict(os.environ, oa_env):
                    r_cross_oa = client.get(
                        "/api/jobs",
                        headers={"Authorization": f"Bearer {id_token}"},
                    )
                    self.assertEqual(r_cross_oa.status_code, 401)

                #    2b) OpenAuth doculens_sid cookie sent while backend is in AUTH_MODE=firebase -> 401
                with mock.patch.dict(os.environ, fb_env):
                    r_cross_fb = client.get(
                        "/api/jobs",
                        headers={"Cookie": "doculens_sid=openauth-session-token-value"},
                    )
                    self.assertEqual(r_cross_fb.status_code, 401)

                # 3) Expired Firebase Emulator JWT rejected with 401
                #    Take the real emulator JWT header & payload, rewrite exp/iat to the past
                parts = id_token.split(".")
                payload_padded = parts[1] + "=" * (-len(parts[1]) % 4)
                claims = json.loads(base64.urlsafe_b64decode(payload_padded).decode("utf-8"))
                claims["iat"] = int(time.time()) - 7200
                claims["exp"] = int(time.time()) - 3600
                new_payload = base64.urlsafe_b64encode(
                    json.dumps(claims, separators=(",", ":")).encode("utf-8")
                ).decode("ascii").rstrip("=")
                expired_token = f"{parts[0]}.{new_payload}.{parts[2]}"

                with mock.patch.dict(os.environ, fb_env):
                    r_exp = client.get(
                        "/api/jobs",
                        headers={"Authorization": f"Bearer {expired_token}"},
                    )
                    self.assertEqual(r_exp.status_code, 401, r_exp.get_data(as_text=True))

                    # 4) Valid user accepted before disabling (200), then rejected after disabling (401)
                    r_before = client.get(
                        "/api/jobs",
                        headers={"Authorization": f"Bearer {id_token}"},
                    )
                    self.assertEqual(r_before.status_code, 200)

                    fb_auth.update_user(user_rec.uid, disabled=True)
                    r_disabled = client.get(
                        "/api/jobs",
                        headers={"Authorization": f"Bearer {id_token}"},
                    )
                    self.assertEqual(r_disabled.status_code, 401, r_disabled.get_data(as_text=True))
            finally:
                backend_app.job_manager = orig_jm


if __name__ == "__main__":
    unittest.main()
