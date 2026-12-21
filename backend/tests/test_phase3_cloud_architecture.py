"""
DocuLens Phase 3 — Cloud Architecture & Safety Acceptance Test Suite.

Covers:
  - P3-STG-01..04: Storage attempt isolation, stale-worker fencing, if_generation_match=0,
                   and storage.rules path verification (original.png + v{N}/a_{lease12}/).
  - P3-GCS-01..03: Resumable upload >8 MiB session_uri persisted before transfer,
                   DELETE cancels active sessions & retains 8-day tombstone,
                   late-appearing object resets consecutive_empty_sweeps to 0.
  - P3-DEL-01..10: Active lease 409 conflict, deleting blocks reprocessing,
                   stale worker heartbeat/publish blocked after deleting,
                   8-day + >=2 empty sweeps tombstone termination.
  - P3-OUT-01..08: Outbox crash recovery, CAS concurrent inline vs reconciler,
                   409 + get_task() -> 200 vs 404 tombstone dispatch_generation+1,
                   stale CAS claim abort, DISPATCH_GENERATIONS_EXHAUSTED.
  - P3-JOB-01..03, P3-HB-01, P3-RTY-01..03: 1-hour standalone worker_job.py execution
                   using untouched detection.py & dip_engine.py, periodic lease heartbeat,
                   expired-lease recovery (<3 attempts), terminal WORKER_LEASE_EXPIRED (=3),
                   defensive X-CloudTasks-TaskRetryCount header parsing, duplicate delivery no-op.
  - P3-MEM-01:     STORAGE_BACKEND=firebase /api/upload 36 MP PNG with cv2.imdecode.call_count == 0
                   (uses isolated TemporaryDirectory JobManager — never touches live doculens.db).
  - P3-MIG-01:     migrate_sqlite_to_firebase.py dry-run default, fail-closed --owner-map,
                   orphaned folders excluded & untouched.
  - P3-NODE-01:    .nvmrc = 24.12.0 verification (D-07).

NOTE: These are deterministic unit/mock tests using an in-memory transactional fake
Firestore client and fake Storage bucket. Live Firebase Emulator Suite & real Google
cloud verification remain tracked separately (D-09 / Phase 4).
"""

import copy
import importlib.util
import io
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from PIL import Image

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = ROOT_DIR / "backend"
SCRIPTS_DIR = BACKEND_DIR / "scripts"
for p in (str(ROOT_DIR), str(SCRIPTS_DIR), str(BACKEND_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from auth_boundary import Principal  # noqa: E402
from db import JobDatabase  # noqa: E402
from firestore_db import (  # noqa: E402
    DEFAULT_TOMBSTONE_RETAIN_SECONDS,
    FirestoreJobStore,
    FirestoreValidationError,
    sanitize_and_validate_document,
)
from job_manager import JobManager  # noqa: E402
from pipeline_runner import build_initial_stages  # noqa: E402
from reconciler import reconcile_all  # noqa: E402
from storage_adapter import (  # noqa: E402
    FirebaseStorageAdapter,
    MULTIPART_THRESHOLD_BYTES,
    build_original_object_path,
    build_stage_object_path,
)
from task_dispatcher import (  # noqa: E402
    OutboxDispatcher,
    TaskAlreadyExistsError,
    parse_retry_count_header,
)
from worker_job import run_worker_job  # noqa: E402
import migrate_sqlite_to_firebase as migrator  # noqa: E402


# ---------------------------------------------------------------------------
# In-memory Transactional Fake Firestore Client
# ---------------------------------------------------------------------------

class FakeSnapshot:
    def __init__(self, doc_id: str, data):
        self.id = doc_id
        self._data = copy.deepcopy(data) if data is not None else None

    @property
    def exists(self) -> bool:
        return self._data is not None

    def to_dict(self):
        return copy.deepcopy(self._data) if self._data is not None else None


class FakeTransaction:
    def __init__(self, db):
        self._db = db
        self._ops = []

    def set(self, ref, data, merge=False):
        self._ops.append(("set", ref._path, copy.deepcopy(data), merge))

    def update(self, ref, updates):
        self._ops.append(("update", ref._path, copy.deepcopy(updates)))

    def delete(self, ref):
        self._ops.append(("delete", ref._path))

    def _commit(self):
        for op in self._ops:
            kind = op[0]
            path = op[1]
            if kind == "set":
                _, _, data, merge = op
                if merge and path in self._db._docs:
                    self._db._docs[path].update(data)
                else:
                    self._db._docs[path] = data
            elif kind == "update":
                _, _, updates = op
                if path not in self._db._docs:
                    raise KeyError(f"Cannot update missing Firestore doc: {path}")
                for k, v in updates.items():
                    if "." in k:
                        parts = k.split(".")
                        cur = self._db._docs[path]
                        for part in parts[:-1]:
                            cur = cur.setdefault(part, {})
                        cur[parts[-1]] = v
                    else:
                        self._db._docs[path][k] = v
            elif kind == "delete":
                self._db._docs.pop(path, None)


class FakeDocRef:
    def __init__(self, db, path: str, doc_id: str):
        self._db = db
        self._path = path
        self.id = doc_id

    def collection(self, name: str):
        return FakeCollectionRef(self._db, f"{self._path}/{name}")

    def get(self, transaction=None):
        return FakeSnapshot(self.id, self._db._docs.get(self._path))

    def set(self, data, merge=False):
        with self._db._lock:
            if merge and self._path in self._db._docs:
                self._db._docs[self._path].update(copy.deepcopy(data))
            else:
                self._db._docs[self._path] = copy.deepcopy(data)

    def update(self, updates):
        with self._db._lock:
            tx = FakeTransaction(self._db)
            tx.update(self, updates)
            tx._commit()

    def delete(self):
        with self._db._lock:
            self._db._docs.pop(self._path, None)


class FakeCollectionRef:
    def __init__(self, db, prefix: str):
        self._db = db
        self._prefix = prefix

    def document(self, doc_id: str):
        return FakeDocRef(self._db, f"{self._prefix}/{doc_id}", doc_id)

    def stream(self):
        prefix = self._prefix + "/"
        out = []
        with self._db._lock:
            for path, data in list(self._db._docs.items()):
                if path.startswith(prefix):
                    rest = path[len(prefix):]
                    if "/" not in rest:
                        out.append(FakeSnapshot(rest, data))
        return out


class FakeFirestoreClient:
    def __init__(self):
        self._docs = {}
        self._lock = threading.RLock()

    def collection(self, name: str):
        return FakeCollectionRef(self, name)

    def run_in_transaction(self, fn):
        with self._lock:
            tx = FakeTransaction(self)
            result = fn(tx)
            tx._commit()
            return result


# ---------------------------------------------------------------------------
# In-memory Fake GCS Bucket & Blob (supporting if_generation_match=0 + resumable)
# ---------------------------------------------------------------------------

class FakePreconditionFailed(RuntimeError):
    code = 412


class FakeBlob:
    def __init__(self, bucket, name: str):
        self._bucket = bucket
        self.name = name
        self.chunk_size = None

    def upload_from_string(self, data: bytes, content_type="image/png", if_generation_match=None, timeout=None, retry=None):
        if if_generation_match == 0 and self.name in self._bucket.objects:
            raise FakePreconditionFailed(f"412 Precondition Failed: {self.name} already exists")
        self._bucket.objects[self.name] = bytes(data)
        self._bucket.upload_calls.append(
            {
                "name": self.name,
                "size": len(data),
                "if_generation_match": if_generation_match,
                "chunk_size": self.chunk_size,
                "timeout": timeout,
                "resumable": False,
            }
        )

    def upload_from_filename(self, filename: str, content_type="image/png", if_generation_match=None, timeout=None, retry=None):
        data = Path(filename).read_bytes()
        self.upload_from_string(
            data,
            content_type=content_type,
            if_generation_match=if_generation_match,
            timeout=timeout,
            retry=retry,
        )

    def create_resumable_upload_session(self, content_type="image/png", size=None, if_generation_match=None, timeout=None):
        if if_generation_match == 0 and self.name in self._bucket.objects:
            raise FakePreconditionFailed(f"412 Precondition Failed: {self.name} already exists")
        session_uri = f"https://storage.googleapis.com/upload/storage/v1/b/test-bucket/o?upload_id={len(self._bucket.sessions)+1}&name={self.name}"
        self._bucket.sessions[session_uri] = {
            "name": self.name,
            "size": size,
            "cancelled": False,
        }
        return session_uri

    def download_to_filename(self, dest: str, timeout=None):
        if self.name not in self._bucket.objects:
            raise FileNotFoundError(self.name)
        Path(dest).write_bytes(self._bucket.objects[self.name])

    def delete(self, timeout=None):
        self._bucket.objects.pop(self.name, None)


class FakeStorageBucket:
    def __init__(self):
        self.objects = {}
        self.upload_calls = []
        self.sessions = {}
        self.cancelled_uris = []

    def blob(self, name: str):
        return FakeBlob(self, name)

    def list_blobs(self, prefix: str = ""):
        return [FakeBlob(self, k) for k in sorted(self.objects.keys()) if k.startswith(prefix)]


class FakeFirebaseStorageAdapter(FirebaseStorageAdapter):
    """Uses FakeStorageBucket and records resumable PUT + DELETE cancellation cleanly."""

    def __init__(self, bucket: FakeStorageBucket):
        super().__init__(bucket=bucket)
        self.fake_bucket = bucket
        self.events = []

    def _put_resumable_session_bytes(self, session_uri: str, data: bytes, file_size: int) -> None:
        self.events.append(("put_resumable", session_uri, file_size))
        sess = self.fake_bucket.sessions[session_uri]
        if sess["cancelled"]:
            raise RuntimeError("410 Gone: resumable upload session cancelled")
        self.fake_bucket.objects[sess["name"]] = bytes(data)
        self.fake_bucket.upload_calls.append(
            {
                "name": sess["name"],
                "size": file_size,
                "if_generation_match": 0,
                "resumable": True,
                "session_uri": session_uri,
            }
        )

    def cancel_resumable_session(self, session_uri: str) -> bool:
        self.fake_bucket.cancelled_uris.append(session_uri)
        if session_uri in self.fake_bucket.sessions:
            self.fake_bucket.sessions[session_uri]["cancelled"] = True
        return True


def _make_sample_png_bytes(width: int = 320, height: int = 240) -> bytes:
    img = np.full((height, width, 3), 240, dtype=np.uint8)
    cv2.rectangle(img, (30, 25), (width - 30, height - 25), (255, 255, 255), -1)
    cv2.rectangle(img, (30, 25), (width - 30, height - 25), (40, 40, 40), 2)
    cv2.putText(img, "DocuLens", (60, height // 2), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (20, 20, 20), 2)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


# ---------------------------------------------------------------------------
# Phase 3 Acceptance Tests
# ---------------------------------------------------------------------------

class TestPhase3CloudArchitecture(unittest.TestCase):
    def setUp(self):
        self.fake_db = FakeFirestoreClient()
        self.store = FirestoreJobStore(client=self.fake_db)
        self.bucket = FakeStorageBucket()
        self.storage = FakeFirebaseStorageAdapter(self.bucket)

    def _create_uploaded_job(self, uid="uid_alice", job_id="job_001"):
        orig_path = build_original_object_path(uid, job_id)
        self.storage.save_original_bytes(uid, job_id, _make_sample_png_bytes())
        now = time.time()
        return self.store.create_job(
            uid,
            {
                "job_id": job_id,
                "filename": "receipt.png",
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

    def _enqueue(self, uid, job_id, preset="color_scan", crop=True):
        return self.store.enqueue_job_run(
            uid,
            job_id,
            preset=preset,
            crop=crop,
            corners=None,
            initial_stages=build_initial_stages(preset=preset, crop=crop),
            crop_mode="auto" if crop else "none",
        )

    def _upload_stage_bytes_helper(self, uid, job_id, run_version, lease, filename, data, on_resumable_session=None):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / filename
            p.write_bytes(data)
            return self.storage.upload_stage_file(
                uid, job_id, run_version, lease, p, filename,
                on_resumable_session=on_resumable_session,
            )

    # ---- P3-STG-01..04: Storage attempt isolation, fencing, precondition, rules ----
    def test_p3_stg_01_to_04_isolation_fencing_and_storage_rules(self):
        self._create_uploaded_job("uid_alice", "job_stg")
        _, _, err = self._enqueue("uid_alice", "job_stg")
        self.assertIsNone(err)

        # Worker A claims attempt 1
        lease_a, _, r1 = self.store.claim_worker_lease("uid_alice", "job_stg", run_version=1, lease_ttl_seconds=60.0, now=1000.0)
        self.assertEqual(r1, "claimed")

        # Simulate lease expiry; Worker B claims attempt 2 on same run_version=1
        lease_b, _, r2 = self.store.claim_worker_lease("uid_alice", "job_stg", run_version=1, lease_ttl_seconds=60.0, now=1100.0)
        self.assertEqual(r2, "claimed")
        self.assertNotEqual(lease_a, lease_b)

        # Distinct attempt-isolated Storage paths (P3-STG-02)
        path_a = build_stage_object_path("uid_alice", "job_stg", 1, lease_a, "final.png")
        path_b = build_stage_object_path("uid_alice", "job_stg", 1, lease_b, "final.png")
        self.assertNotEqual(path_a, path_b)
        self.assertRegex(path_a, r"^users/uid_alice/jobs/job_stg/v1/a_[a-f0-9]{12}/final\.png$")

        # Upload both; if_generation_match=0 prevents overwrite on same path (P3-STG-03)
        self._upload_stage_bytes_helper("uid_alice", "job_stg", 1, lease_a, "final.png", b"png-a")
        with self.assertRaises(FakePreconditionFailed):
            self._upload_stage_bytes_helper("uid_alice", "job_stg", 1, lease_a, "final.png", b"png-a-dup")
        self._upload_stage_bytes_helper("uid_alice", "job_stg", 1, lease_b, "final.png", b"png-b")

        # Stale Worker A CANNOT publish stage reference in Firestore (P3-STG-01)
        ok_a = self.store.fenced_update_stage(
            "uid_alice", "job_stg", run_version=1, lease_token=lease_a,
            stage_id="final",
            stage_updates={"status": "completed", "image_stage_id": "final"},
            storage_path=path_a,
            progress=100,
        )
        self.assertFalse(ok_a)

        # Active Worker B CAN publish
        ok_b = self.store.fenced_update_stage(
            "uid_alice", "job_stg", run_version=1, lease_token=lease_b,
            stage_id="final",
            stage_updates={"status": "completed", "image_stage_id": "final"},
            storage_path=path_b,
            progress=100,
        )
        self.assertTrue(ok_b)
        job = self.store.get_job("uid_alice", "job_stg")
        self.assertEqual(job["storage_paths"]["final"], path_b)

        # Verify storage.rules explicitly protects original.png + v{N}/a_{lease12}/{fileName} (P3-STG-04)
        rules_text = (ROOT_DIR / "storage.rules").read_text(encoding="utf-8")
        self.assertIn("match /users/{uid}/jobs/{jobId}/original.png", rules_text)
        self.assertIn("match /users/{uid}/jobs/{jobId}/{versionDir}/{attemptDir}/{fileName}", rules_text)
        self.assertIn("a_[a-f0-9]{12}", rules_text)
        self.assertIn("allow write, delete: if false;", rules_text)

    # ---- P3-GCS-01..03: Resumable session URI persistence, cancellation, late object reset ----
    def test_p3_gcs_01_to_03_resumable_session_tracking_and_8day_tombstone(self):
        self._create_uploaded_job("uid_alice", "job_gcs")
        self._enqueue("uid_alice", "job_gcs")
        lease, _, r1 = self.store.claim_worker_lease("uid_alice", "job_gcs", run_version=1, lease_ttl_seconds=60.0, now=1000.0)
        self.assertEqual(r1, "claimed")

        # Payload > 8 MiB forces explicit resumable upload session with pre-transfer callback (P3-GCS-01)
        big_payload = b"X" * (MULTIPART_THRESHOLD_BYTES + 128)
        recorded_before_put = []

        def _on_session(session_uri, object_path):
            # Verify PUT has NOT occurred yet when callback fires
            self.assertEqual(len(self.storage.events), 0)
            recorded_before_put.append(session_uri)
            ok = self.store.record_active_upload_session(
                "uid_alice", "job_gcs", run_version=1, lease_token=lease,
                session_uri=session_uri, object_path=object_path, now=1001.0,
            )
            self.assertTrue(ok)
            return ok

        self._upload_stage_bytes_helper(
            "uid_alice", "job_gcs", 1, lease, "final.png", big_payload,
            on_resumable_session=_on_session,
        )
        self.assertEqual(len(recorded_before_put), 1)
        self.assertEqual(len(self.storage.events), 1)

        # Complete job via expired-lease deletion so active_upload_sessions contains the tracked URI.
        t0 = time.time() + 100.0
        _, del_err = self.store.begin_job_deletion("uid_alice", "job_gcs", now=t0)
        self.assertIsNone(del_err)

        class _NoopBackend:
            def create_execution(self, d): return "exec"
            def task_exists(self, n): return True

        dispatcher = OutboxDispatcher(self.store, _NoopBackend())

        # Sweep 1 at t0+10 -> cancels resumable session URI, deletes objects, tombstone retained (< 8 days) (P3-GCS-02)
        reconcile_all(self.store, self.storage, dispatcher, owner_ids=["uid_alice"], now=t0 + 10.0)
        self.assertIn(recorded_before_put[0], self.bucket.cancelled_uris)
        doc_after_s1 = self.store.get_job("uid_alice", "job_gcs")
        self.assertIsNotNone(doc_after_s1)
        self.assertEqual(doc_after_s1["status"], "deleting")

        # Sweep 2 at t0+20 -> empty prefix, consecutive_empty_sweeps=1, still retained (< 8 days)
        reconcile_all(self.store, self.storage, dispatcher, owner_ids=["uid_alice"], now=t0 + 20.0)
        doc_after_s2 = self.store.get_job("uid_alice", "job_gcs")
        self.assertEqual(doc_after_s2["consecutive_empty_sweeps"], 1)

        # Simulate a late-appearing object arriving at t0+30 -> resets consecutive_empty_sweeps to 0 (P3-GCS-03)
        self.bucket.objects["users/uid_alice/jobs/job_gcs/v1/a_deadbeef1234/late.png"] = b"late"
        reconcile_all(self.store, self.storage, dispatcher, owner_ids=["uid_alice"], now=t0 + 30.0)
        doc_after_late = self.store.get_job("uid_alice", "job_gcs")
        self.assertEqual(doc_after_late["consecutive_empty_sweeps"], 0)

        # Past 8 days (t = t0 + 8 days + 10): need 2 consecutive empty sweeps to delete tombstone
        t_after_8d = t0 + DEFAULT_TOMBSTONE_RETAIN_SECONDS + 10.0
        reconcile_all(self.store, self.storage, dispatcher, owner_ids=["uid_alice"], now=t_after_8d)
        self.assertIsNotNone(self.store.get_job("uid_alice", "job_gcs"))
        reconcile_all(self.store, self.storage, dispatcher, owner_ids=["uid_alice"], now=t_after_8d + 60.0)
        self.assertIsNone(self.store.get_job("uid_alice", "job_gcs"))

    # ---- P3-DEL-01..10: Active lease 409, deleting blocks reprocess & stale worker ----
    def test_p3_del_active_lease_conflict_and_fencing(self):
        t0 = time.time() + 10.0
        self._create_uploaded_job("uid_alice", "job_del")
        self._enqueue("uid_alice", "job_del")
        lease, _, r1 = self.store.claim_worker_lease("uid_alice", "job_del", run_version=1, lease_ttl_seconds=180.0, now=t0)
        self.assertEqual(r1, "claimed")

        # Active unexpired lease blocks deletion with 'processing' (409)
        _, conflict_err = self.store.begin_job_deletion("uid_alice", "job_del", now=t0 + 50.0)
        self.assertEqual(conflict_err, "processing")

        # Once lease expires (t0+200), deletion succeeds
        _, ok_del_err = self.store.begin_job_deletion("uid_alice", "job_del", now=t0 + 200.0)
        self.assertIsNone(ok_del_err)

        # Deleting job blocks reprocessing
        _, _, err = self._enqueue("uid_alice", "job_del", preset="bw_crisp", crop=False)
        self.assertEqual(err, "deleting")

        # Deleting job is hidden from default list_jobs
        self.assertEqual(len(self.store.list_jobs("uid_alice")), 0)

        # Stale worker heartbeat & stage publish are rejected after 'deleting'
        self.assertFalse(
            self.store.renew_worker_lease("uid_alice", "job_del", run_version=1, lease_token=lease, now=t0 + 205.0)
        )
        self.assertFalse(
            self.store.fenced_mark_completed(
                "uid_alice", "job_del", run_version=1, lease_token=lease,
                cropped=True, final_dimensions={"width": 100, "height": 100},
                final_analysis={}, processing_elapsed_ms=10.0, now=t0 + 206.0,
            )
        )

    # ---- P3-OUT-01..08: Outbox CAS, 409+200 vs 409+404 tombstone, exhaustion ----
    def test_p3_out_cas_and_409_tombstone_disambiguation(self):
        t0 = time.time() + 10.0
        self._create_uploaded_job("uid_alice", "job_out")
        _, outbox, err = self._enqueue("uid_alice", "job_out")
        self.assertIsNone(err)
        outbox_id = outbox["outbox_id"]

        # CAS contention: only one dispatcher can claim at a time
        claim1 = self.store.claim_outbox_for_dispatch(outbox_id, now=t0)
        claim2 = self.store.claim_outbox_for_dispatch(outbox_id, now=t0 + 1.0)
        self.assertIsNotNone(claim1)
        self.assertIsNone(claim2)

        # Release claim via failed finalize so we can test 409 + 404 tombstone -> dispatch_generation+1
        self.store.finalize_outbox_dispatch(
            outbox_id, claim_token=claim1["dispatch_claim_token"], success=False, error_message="transient", now=t0 + 2.0
        )

        class _TombstoneBackend:
            def __init__(self):
                self.calls = 0
            def create_execution(self, doc):
                self.calls += 1
                raise TaskAlreadyExistsError("409 AlreadyExists")
            def task_exists(self, task_name):
                # First call: 404 (tombstone -> advance dispatch_generation to 2)
                # Second call: 200 (active task -> mark dispatched)
                return self.calls >= 2

        backend = _TombstoneBackend()
        dispatcher = OutboxDispatcher(self.store, backend)
        # Advance past exponential backoff (t0 + 60)
        r1 = dispatcher.dispatch_one(outbox_id, now=t0 + 60.0)
        self.assertEqual(r1["status"], "tombstone_handled")
        self.assertEqual(r1["detail"]["action"], "advanced_generation")
        self.assertEqual(r1["detail"]["next_generation"], 2)

        # Job run_version stays 1 while dispatch_generation became 2!
        job = self.store.get_job("uid_alice", "job_out")
        self.assertEqual(job["run_version"], 1)
        self.assertEqual(job["dispatch_generation"], 2)

        # Next dispatch hits 409 + task_exists() == True (200) -> dispatched_existing
        r2 = dispatcher.dispatch_one(r1["detail"]["outbox_id"], now=t0 + 65.0)
        self.assertEqual(r2["status"], "dispatched_existing")

    def test_p3_out_dispatch_generations_exhausted(self):
        t0 = time.time() + 10.0
        self._create_uploaded_job("uid_alice", "job_exh")
        _, outbox, _ = self._enqueue("uid_alice", "job_exh")

        class _Always404TombstoneBackend:
            def create_execution(self, doc):
                raise TaskAlreadyExistsError("409")
            def task_exists(self, task_name):
                return False

        dispatcher = OutboxDispatcher(self.store, _Always404TombstoneBackend())
        oid = outbox["outbox_id"]
        r1 = dispatcher.dispatch_one(oid, now=t0)
        self.assertEqual(r1["detail"]["next_generation"], 2)
        r2 = dispatcher.dispatch_one(r1["detail"]["outbox_id"], now=t0 + 5.0)
        self.assertEqual(r2["detail"]["next_generation"], 3)
        r3 = dispatcher.dispatch_one(r2["detail"]["outbox_id"], now=t0 + 10.0)
        self.assertEqual(r3["detail"]["action"], "dispatch_generations_exhausted")

        job = self.store.get_job("uid_alice", "job_exh")
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["failure_code"], "DISPATCH_GENERATIONS_EXHAUSTED")

    # ---- P3-JOB-01..03, P3-HB-01, P3-RTY-01..03: Standalone 1-hour worker + retry/lease recovery ----
    def test_p3_job_standalone_worker_and_heartbeat_and_duplicate_delivery(self):
        self._create_uploaded_job("uid_alice", "job_work")
        self._enqueue("uid_alice", "job_work")

        res = run_worker_job(
            self.store,
            self.storage,
            owner_id="uid_alice",
            job_id="job_work",
            run_version=1,
            heartbeat_interval=0.05,
            lease_ttl=180.0,
        )
        self.assertEqual(res["status"], "completed", res)

        job = self.store.get_job("uid_alice", "job_work")
        self.assertEqual(job["status"], "completed")
        self.assertEqual(job["progress"], 100)
        self.assertIn("final", job["storage_paths"])
        self.assertIn(job["storage_paths"]["final"], self.bucket.objects)

        # Duplicate delivery after completion is an idempotent no-op (P3-RTY-03)
        dup = run_worker_job(
            self.store,
            self.storage,
            owner_id="uid_alice",
            job_id="job_work",
            run_version=1,
        )
        self.assertEqual(dup["status"], "skipped")
        self.assertEqual(dup["reason"], "already_completed")

    def test_p3_rec_expired_lease_recovery_and_terminal_after_3_attempts(self):
        t0 = time.time() + 10.0
        self._create_uploaded_job("uid_alice", "job_lease")
        self._enqueue("uid_alice", "job_lease")

        class _NoopBackend:
            def create_execution(self, d): return f"exec-{d['dispatch_generation']}"
            def task_exists(self, n): return True

        dispatcher = OutboxDispatcher(self.store, _NoopBackend())

        # Attempt 1 claims and expires -> reconciler recovers via dispatch_generation=2 (NOT terminal!)
        self.store.claim_worker_lease("uid_alice", "job_lease", run_version=1, lease_ttl_seconds=60.0, now=t0)
        s1 = reconcile_all(self.store, self.storage, dispatcher, owner_ids=["uid_alice"], now=t0 + 200.0)
        self.assertEqual(s1["leases_recovered"], 1)
        self.assertEqual(s1["leases_failed_terminal"], 0)
        job = self.store.get_job("uid_alice", "job_lease")
        self.assertEqual(job["status"], "queued")
        self.assertEqual(job["run_version"], 1)
        self.assertEqual(job["dispatch_generation"], 2)

        # Attempt 2 claims and expires -> reconciler recovers via dispatch_generation=3
        self.store.claim_worker_lease("uid_alice", "job_lease", run_version=1, lease_ttl_seconds=60.0, now=t0 + 250.0)
        s2 = reconcile_all(self.store, self.storage, dispatcher, owner_ids=["uid_alice"], now=t0 + 450.0)
        self.assertEqual(s2["leases_recovered"], 1)

        # Attempt 3 claims and expires -> reconciler marks terminal WORKER_LEASE_EXPIRED
        self.store.claim_worker_lease("uid_alice", "job_lease", run_version=1, lease_ttl_seconds=60.0, now=t0 + 500.0)
        s3 = reconcile_all(self.store, self.storage, dispatcher, owner_ids=["uid_alice"], now=t0 + 700.0)
        self.assertEqual(s3["leases_failed_terminal"], 1)
        job = self.store.get_job("uid_alice", "job_lease")
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["failure_code"], "WORKER_LEASE_EXPIRED")

    def test_p3_rty_defensive_retry_header_parsing_and_firestore_doc_guard(self):
        self.assertEqual(parse_retry_count_header("0"), (0, False))
        self.assertEqual(parse_retry_count_header("2"), (2, False))
        self.assertEqual(parse_retry_count_header(None), (None, True))
        self.assertEqual(parse_retry_count_header("abc"), (None, True))
        self.assertEqual(parse_retry_count_header("-1"), (None, True))

        # Firestore 100 KB / binary / data:image guard
        with self.assertRaises(FirestoreValidationError):
            sanitize_and_validate_document({"raw": b"binary-bytes"})
        with self.assertRaises(FirestoreValidationError):
            sanitize_and_validate_document({"img": "data:image/png;base64,iVBORw0KGgo="})
        with self.assertRaises(FirestoreValidationError):
            sanitize_and_validate_document({"huge": "x " * 60000})

    # ---- P3-MEM-01: Header-only raw API upload in STORAGE_BACKEND=firebase (cv2.imdecode == 0) ----
    def test_p3_mem_01_firebase_storage_upload_zero_imdecode_for_36mp(self):
        # Load backend/app.py explicitly (never root app.py)
        spec = importlib.util.spec_from_file_location("doculens_backend_app", str(BACKEND_DIR / "app.py"))
        backend_app = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(backend_app)

        # Build a valid 36 MP (6000x6000) uniform PNG in memory (compresses to ~70 KB)
        img = Image.new("RGB", (6000, 6000), color=(245, 245, 245))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        png_bytes = buf.getvalue()
        self.assertLess(len(png_bytes), 20 * 1024 * 1024)

        # Isolate JobManager in a TemporaryDirectory so live doculens.db is NEVER touched
        with tempfile.TemporaryDirectory() as tmp:
            tmp_jm = JobManager(Path(tmp) / "jobs", db=JobDatabase(Path(tmp) / "test_p3.db"))
            orig_jm = backend_app.job_manager
            backend_app.job_manager = tmp_jm
            backend_app.app.firebase_storage_adapter = self.storage
            client = backend_app.app.test_client()
            try:
                with mock.patch.dict(os.environ, {"AUTH_ENABLED": "true", "AUTH_MODE": "firebase", "STORAGE_BACKEND": "firebase"}), \
                     mock.patch.object(backend_app, "resolve_principal", return_value=(Principal(user_id="uid_mem", email="m@example.com", name="Mem", picture="", csrf_token="", is_authenticated=True, auth_mode="firebase_google"), None)), \
                     mock.patch("cv2.imdecode") as mock_imdecode:
                    resp = client.post(
                        "/api/upload",
                        data={"file": (io.BytesIO(png_bytes), "huge_36mp.png")},
                        headers={"Authorization": "Bearer fake-token"},
                        content_type="multipart/form-data",
                    )
                    self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))
                    body = resp.get_json()
                    self.assertEqual(body["width"], 6000)
                    self.assertEqual(body["height"], 6000)
                    # CRITICAL D-08 assertion: full-resolution cv2.imdecode was NEVER called on the 1 GiB API
                    self.assertEqual(mock_imdecode.call_count, 0)
                    self.assertIn(body["storage_paths"]["original"], self.bucket.objects)
            finally:
                backend_app.job_manager = orig_jm
                backend_app.app.firebase_storage_adapter = None

    # ---- P3-MIG-01: Read-only SQLite migration dry-run & fail-closed owner map ----
    def test_p3_mig_01_dry_run_fail_closed_and_orphan_exclusion(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "test.db"
            jobs_dir = tmp_path / "jobs"
            jobs_dir.mkdir()

            conn = sqlite3.connect(str(db_path))
            conn.execute(
                """
                CREATE TABLE jobs (
                    job_id TEXT PRIMARY KEY,
                    owner_user_id TEXT,
                    filename TEXT,
                    status TEXT,
                    preset TEXT,
                    crop INTEGER,
                    crop_mode TEXT,
                    cropped INTEGER,
                    auto_detected INTEGER,
                    width INTEGER,
                    height INTEGER,
                    file_size_bytes INTEGER,
                    run_version INTEGER,
                    progress INTEGER,
                    created_at REAL,
                    updated_at REAL
                )
                """
            )
            conn.execute(
                "INSERT INTO jobs VALUES ('j1','legacy_u1','doc.png','completed','color_scan',1,'auto',1,1,100,100,500,1,100,1000.0,1001.0)"
            )
            conn.commit()
            conn.close()

            # Valid job folder + 2 orphaned folders
            (jobs_dir / "j1").mkdir()
            (jobs_dir / "j1" / "original.png").write_bytes(b"fake-orig")
            (jobs_dir / "j1" / "final.png").write_bytes(b"fake-final")
            (jobs_dir / "orphan_01").mkdir()
            (jobs_dir / "orphan_01" / "original.png").write_bytes(b"orphan-bytes")
            (jobs_dir / "orphan_02").mkdir()

            # 1) Fail-closed when owner is missing from owner_map
            bad_map = tmp_path / "bad_map.json"
            bad_map.write_text(json.dumps({"other_user": "fb_uid_999"}), encoding="utf-8")
            with self.assertRaises(migrator.MigrationError):
                migrator.run_migration(db_path, jobs_dir, bad_map, execute=False)

            # 2) Valid owner_map in default dry-run mode skips orphans and computes SHA-256
            good_map = tmp_path / "good_map.json"
            good_map.write_text(json.dumps({"legacy_u1": "fb_uid_1"}), encoding="utf-8")
            res = migrator.run_migration(db_path, jobs_dir, good_map, execute=False)
            self.assertEqual(res["mode"], "dry_run")
            self.assertEqual(res["migrated_jobs"], 0)
            self.assertEqual(res["planned_job_count"], 1)
            self.assertEqual(res["orphaned_folder_count"], 2)
            self.assertEqual(sorted(res["orphaned_folders_skipped"]), ["orphan_01", "orphan_02"])
            self.assertTrue((jobs_dir / "orphan_01" / "original.png").exists())

    # ---- P3-NODE-01: .nvmrc target verification (D-07) ----
    def test_p3_node_01_nvmrc_version_target(self):
        nvmrc = (ROOT_DIR / ".nvmrc").read_text(encoding="utf-8").strip()
        self.assertEqual(nvmrc, "24.12.0")


if __name__ == "__main__":
    unittest.main()
