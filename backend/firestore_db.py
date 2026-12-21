import json
import logging
import os
import re
import time
import uuid
from typing import Any

logger = logging.getLogger(__name__)

MAX_FIRESTORE_DOC_BYTES = 100 * 1024  # 100 KB defensive ceiling (< 10% of Firestore 1 MiB limit)
MAX_STRING_FIELD_LEN = 1024  # Rejects base64 / data:image/ blobs > 1 KB
_BASE64_DATA_URI_RE = re.compile(r"^data:image/", re.IGNORECASE)

DEFAULT_LEASE_TTL_SECONDS = 180.0  # 3-minute crash-detection window (renewed every 45s)
DEFAULT_TOMBSTONE_RETAIN_SECONDS = 8 * 24 * 60 * 60  # 8 days (> GCS 7-day resumable session lifetime)
DEFAULT_CLAIM_TTL_SECONDS = 30.0
MAX_PROCESSING_ATTEMPTS = 3
MAX_DISPATCH_GENERATIONS = 3
MAX_DISPATCH_ATTEMPTS = 5
DEFAULT_MAX_ACTIVE_JOBS_PER_USER = 3


class FirestoreValidationError(ValueError):
    """Raised when a document violates DocuLens Firestore size or binary-data guards."""


def _serialize_corners(corners: Any) -> list[dict[str, float]] | None:
    """Converts [[x, y], ...] into Firestore-safe [{"x": x, "y": y}, ...] (Firestore forbids nested arrays)."""
    if corners is None:
        return None
    out = []
    for pt in corners:
        if isinstance(pt, dict) and "x" in pt and "y" in pt:
            out.append({"x": float(pt["x"]), "y": float(pt["y"])})
        elif isinstance(pt, (list, tuple)) and len(pt) == 2:
            out.append({"x": float(pt[0]), "y": float(pt[1])})
    return out


def _deserialize_corners(corners: Any) -> list[list[float]] | None:
    """Restores Firestore [{"x": x, "y": y}, ...] back to [[x, y], ...] for OpenCV & frontend."""
    if corners is None:
        return None
    out = []
    for pt in corners:
        if isinstance(pt, dict) and "x" in pt and "y" in pt:
            out.append([float(pt["x"]), float(pt["y"])])
        elif isinstance(pt, (list, tuple)) and len(pt) == 2:
            out.append([float(pt[0]), float(pt[1])])
    return out


def _hydrate_job_doc(doc: dict | None) -> dict | None:
    if doc is None:
        return None
    out = dict(doc)
    for key in ("auto_corners", "corners", "manual_corners"):
        if key in out and out[key] is not None:
            out[key] = _deserialize_corners(out[key])
    return out


def sanitize_and_validate_document(payload: dict[str, Any]) -> dict[str, Any]:
    """
    Recursively validates that no binary bytes, data:image/ URIs, or >1 KB
    base64-like strings are ever written into Firestore, and enforces the
    100 KB serialized document ceiling.
    """
    def _walk(obj: Any, path: str) -> None:
        if isinstance(obj, (bytes, bytearray, memoryview)):
            raise FirestoreValidationError(
                f"Binary data is prohibited in Firestore at '{path}'."
            )
        if isinstance(obj, str):
            if _BASE64_DATA_URI_RE.match(obj):
                raise FirestoreValidationError(
                    f"Image data URI is prohibited in Firestore at '{path}'."
                )
            if len(obj) > MAX_STRING_FIELD_LEN and " " not in obj[:200]:
                raise FirestoreValidationError(
                    f"Oversized non-prose/base64 string ({len(obj)} chars) prohibited at '{path}'."
                )
        elif isinstance(obj, dict):
            for k, v in obj.items():
                _walk(v, f"{path}.{k}")
        elif isinstance(obj, (list, tuple)):
            for idx, item in enumerate(obj):
                _walk(item, f"{path}[{idx}]")

    _walk(payload, "$")
    serialized = json.dumps(payload, separators=(",", ":"), default=str).encode("utf-8")
    if len(serialized) > MAX_FIRESTORE_DOC_BYTES:
        raise FirestoreValidationError(
            f"Firestore document size ({len(serialized)} bytes) exceeds "
            f"application safety limit ({MAX_FIRESTORE_DOC_BYTES} bytes)."
        )
    return payload


class FirestoreJobStore:
    """
    Phase 3 Firestore persistence + Transactional Outbox + Worker Lease Fencing
    + Durable Tombstone store.
    Works with a real google.cloud.firestore.Client (Cloud Firestore / Emulator)
    OR an in-memory transactional fake client for deterministic unit testing.
    """

    def __init__(self, client=None):
        self._client = client

    @property
    def client(self):
        if self._client is None:
            from firebase_admin import firestore as fb_firestore
            from firebase_client import get_firebase_app

            app = get_firebase_app()
            self._client = fb_firestore.client(app=app)
        return self._client

    def user_ref(self, uid: str):
        return self.client.collection("users").document(uid)

    def job_ref(self, uid: str, job_id: str):
        return self.user_ref(uid).collection("jobs").document(job_id)

    def outbox_ref(self, job_id: str, run_version: int, dispatch_generation: int):
        return self.client.collection("dispatch_outbox").document(
            f"{job_id}_v{run_version}_g{dispatch_generation}"
        )

    def ensure_user_profile(self, uid: str, *, email: str = "", name: str = "", picture: str = "") -> dict:
        """
        Idempotent transactional user profile bootstrap (safe under simultaneous first-login).
        Never overwrites server-managed role, account_status, or created_at on existing users.
        """
        now = time.time()
        ref = self.user_ref(uid)

        def _tx(tx):
            snap = ref.get(transaction=tx)
            if snap.exists:
                data = snap.to_dict() or {}
                tx.update(ref, {"last_login_at": now})
                data["last_login_at"] = now
                return data
            profile = {
                "uid": uid,
                "email": email,
                "display_name": name or email or "Google User",
                "photo_url": picture if (picture or "").startswith("https://") else "",
                "role": "user",
                "account_status": "active",
                "is_admin": False,
                "quota_tier": "standard",
                "created_at": now,
                "last_login_at": now,
            }
            sanitize_and_validate_document(profile)
            tx.set(ref, profile)
            return profile

        return self._run_transaction(_tx)

    def create_job(self, owner_id: str, job_record: dict) -> dict:
        rec = dict(job_record)
        rec["owner_id"] = owner_id
        for key in ("auto_corners", "corners", "manual_corners"):
            if key in rec and rec[key] is not None:
                rec[key] = _serialize_corners(rec[key])
        rec.setdefault("schema_version", 1)
        rec.setdefault("dispatch_state", "idle")
        rec.setdefault("dispatch_generation", 0)
        rec.setdefault("attempt_count", 0)
        rec.setdefault("worker_lease_token", None)
        rec.setdefault("worker_lease_expires_at", None)
        rec.setdefault("active_upload_sessions", [])
        rec.setdefault("storage_paths", {})
        rec.setdefault("consecutive_empty_sweeps", 0)
        rec.setdefault("tombstone_min_retain_until", None)
        sanitize_and_validate_document(rec)
        self.job_ref(owner_id, rec["job_id"]).set(rec)
        return _hydrate_job_doc(rec)

    def get_job(self, owner_id: str, job_id: str) -> dict | None:
        snap = self.job_ref(owner_id, job_id).get()
        if not snap.exists:
            return None
        return _hydrate_job_doc(snap.to_dict())

    def list_jobs(self, owner_id: str, include_deleting: bool = False) -> list[dict]:
        snaps = self.user_ref(owner_id).collection("jobs").stream()
        jobs = []
        for s in snaps:
            data = _hydrate_job_doc(s.to_dict() or {})
            if not include_deleting and data.get("status") == "deleting":
                continue
            jobs.append(data)
        jobs.sort(key=lambda r: float(r.get("created_at") or 0.0), reverse=True)
        return jobs

    def enqueue_job_run(
        self,
        owner_id: str,
        job_id: str,
        *,
        preset: str,
        crop: bool,
        corners: list | None,
        initial_stages: list[dict],
        crop_mode: str,
    ) -> tuple[dict | None, dict | None, str | None]:
        """
        Atomic Firestore transaction:
        - Rejects missing job (not_found), deleting job (deleting), or active job (already_running).
        - Increments run_version, resets attempt_count=0 & dispatch_generation=1.
        - Creates dispatch_outbox/{jobId}_v{N}_g1 with dispatch_state='pending'.
        """
        now = time.time()
        jref = self.job_ref(owner_id, job_id)

        def _tx(tx):
            snap = jref.get(transaction=tx)
            if not snap.exists:
                return None, None, "not_found"
            rec = snap.to_dict() or {}
            if rec.get("owner_id") != owner_id:
                return None, None, "forbidden"
            status = rec.get("status")
            if status == "deleting":
                return None, None, "deleting"
            if status in ("queued", "processing"):
                return None, None, "already_running"

            next_run = int(rec.get("run_version") or 0) + 1
            gen = 1

            # Per-user active job cap (prevents single-user burst queuing)
            max_per_user = int(os.environ.get("MAX_ACTIVE_JOBS_PER_USER", str(DEFAULT_MAX_ACTIVE_JOBS_PER_USER)))
            if max_per_user > 0:
                active_for_user = [
                    j for j in self.list_jobs(owner_id, include_deleting=False)
                    if j.get("job_id") != job_id and j.get("status") in ("queued", "processing")
                ]
                if len(active_for_user) >= max_per_user:
                    return None, None, "user_concurrency_limit"

            # Preserve only 'original' in storage_paths so stale v{N-1} derived
            # outputs are never exposed during v{N} reprocessing (B-02).
            prev_paths = rec.get("storage_paths") or {}
            clean_storage_paths = {}
            if prev_paths.get("original"):
                clean_storage_paths["original"] = prev_paths["original"]

            updates = {
                "preset": preset,
                "crop": bool(crop),
                "crop_mode": crop_mode,
                "status": "queued",
                "dispatch_state": "pending",
                "dispatch_generation": gen,
                "attempt_count": 0,
                "worker_lease_token": None,
                "worker_lease_expires_at": None,
                "progress": 0,
                "current_stage": initial_stages[0]["id"] if initial_stages else None,
                "error": None,
                "failure_code": None,
                "stages": initial_stages,
                "storage_paths": clean_storage_paths,
                "final_analysis": None,
                "final_dimensions": None,
                "processing_elapsed_ms": None,
                "run_version": next_run,
                "updated_at": now,
            }
            if corners is not None and len(corners) == 4:
                updates["corners"] = _serialize_corners(corners)

            merged = {**rec, **updates}
            sanitize_and_validate_document(merged)

            outbox = {
                "outbox_id": f"{job_id}_v{next_run}_g{gen}",
                "job_id": job_id,
                "owner_id": owner_id,
                "run_version": next_run,
                "dispatch_generation": gen,
                "task_name": f"job-{job_id}-v{next_run}-g{gen}",
                "preset": preset,
                "crop": bool(crop),
                "corners": _serialize_corners(corners) if (corners and len(corners) == 4) else None,
                "dispatch_state": "pending",
                "dispatch_attempts": 0,
                "dispatch_claim_token": None,
                "dispatch_claim_expires_at": None,
                "execution_name": None,
                "last_dispatch_error": None,
                "next_dispatch_at": now,
                "created_at": now,
                "dispatched_at": None,
            }
            sanitize_and_validate_document(outbox)

            tx.update(jref, updates)
            tx.set(self.outbox_ref(job_id, next_run, gen), outbox)
            return _hydrate_job_doc(merged), outbox, None

        return self._run_transaction(_tx)

    def claim_outbox_for_dispatch(self, outbox_id: str, now: float | None = None) -> dict | None:
        """
        Compare-and-Set (CAS) claim on a dispatch_outbox document.
        Prevents concurrent inline and reconciliation dispatchers from double-incrementing
        dispatch_attempts or corrupting next_dispatch_at.
        """
        now = time.time() if now is None else now
        oref = self.client.collection("dispatch_outbox").document(outbox_id)

        def _tx(tx):
            snap = oref.get(transaction=tx)
            if not snap.exists:
                return None
            doc = snap.to_dict() or {}
            state = doc.get("dispatch_state")
            claim_exp = doc.get("dispatch_claim_expires_at")
            next_at = float(doc.get("next_dispatch_at") or 0.0)
            attempts = int(doc.get("dispatch_attempts") or 0)

            claimable = state in ("pending", "dispatch_failed") or (
                state == "dispatching" and (claim_exp is None or float(claim_exp) <= now)
            )
            if not claimable or attempts >= MAX_DISPATCH_ATTEMPTS or next_at > now:
                return None

            claim_token = uuid.uuid4().hex
            updates = {
                "dispatch_state": "dispatching",
                "dispatch_claim_token": claim_token,
                "dispatch_claim_expires_at": now + DEFAULT_CLAIM_TTL_SECONDS,
                "dispatch_attempts": attempts + 1,
            }
            tx.update(oref, updates)
            return {**doc, **updates}

        return self._run_transaction(_tx)

    def finalize_outbox_dispatch(
        self,
        outbox_id: str,
        *,
        claim_token: str,
        success: bool,
        execution_name: str | None = None,
        error_message: str | None = None,
        now: float | None = None,
    ) -> bool:
        """Fenced finalization verifying dispatch_claim_token == mine."""
        now = time.time() if now is None else now
        oref = self.client.collection("dispatch_outbox").document(outbox_id)

        def _tx(tx):
            snap = oref.get(transaction=tx)
            if not snap.exists:
                return False
            doc = snap.to_dict() or {}
            if doc.get("dispatch_claim_token") != claim_token:
                return False

            jref = self.job_ref(doc["owner_id"], doc["job_id"])
            if success:
                tx.update(
                    oref,
                    {
                        "dispatch_state": "dispatched",
                        "dispatch_claim_token": None,
                        "dispatch_claim_expires_at": None,
                        "execution_name": execution_name,
                        "dispatched_at": now,
                        "last_dispatch_error": None,
                    },
                )
                jsnap = jref.get(transaction=tx)
                if jsnap.exists and (jsnap.to_dict() or {}).get("run_version") == doc["run_version"]:
                    tx.update(jref, {"dispatch_state": "dispatched", "updated_at": now})
                return True

            attempts = int(doc.get("dispatch_attempts") or 1)
            backoff = 10.0 * (2 ** min(attempts, 4))
            tx.update(
                oref,
                {
                    "dispatch_state": "dispatch_failed",
                    "dispatch_claim_token": None,
                    "dispatch_claim_expires_at": None,
                    "last_dispatch_error": error_message or "Dispatch failed",
                    "next_dispatch_at": now + backoff,
                },
            )
            if attempts >= MAX_DISPATCH_ATTEMPTS:
                jsnap = jref.get(transaction=tx)
                if jsnap.exists:
                    jdata = jsnap.to_dict() or {}
                    if jdata.get("run_version") == doc["run_version"] and jdata.get("status") == "queued":
                        tx.update(
                            jref,
                            {
                                "status": "failed",
                                "dispatch_state": "dispatch_failed",
                                "failure_code": "DISPATCH_FAILED",
                                "error": f"Failed to dispatch processing job after {attempts} attempts.",
                                "updated_at": now,
                            },
                        )
            return True

        return self._run_transaction(_tx)

    def handle_tombstoned_dispatch(
        self,
        outbox_id: str,
        *,
        claim_token: str,
        now: float | None = None,
    ) -> dict:
        """
        Fenced transaction for Cloud Tasks 409 + get_task() -> 404 (tombstoned task).
        Asserts BOTH outbox.dispatch_claim_token == claim_token AND
        job.dispatch_generation == outbox.dispatch_generation.
        Advances dispatch_generation (G -> G+1) without changing run_version,
        or marks DISPATCH_GENERATIONS_EXHAUSTED when G >= 3.
        """
        now = time.time() if now is None else now
        oref = self.client.collection("dispatch_outbox").document(outbox_id)

        def _tx(tx):
            osnap = oref.get(transaction=tx)
            if not osnap.exists:
                return {"action": "missing"}
            odoc = osnap.to_dict() or {}
            if odoc.get("dispatch_claim_token") != claim_token:
                return {"action": "stale_claim"}

            jref = self.job_ref(odoc["owner_id"], odoc["job_id"])
            jsnap = jref.get(transaction=tx)
            if not jsnap.exists:
                tx.update(oref, {"dispatch_state": "superseded", "dispatch_claim_token": None})
                return {"action": "superseded"}
            jdoc = jsnap.to_dict() or {}

            if jdoc.get("status") in ("completed", "failed", "deleting"):
                tx.update(oref, {"dispatch_state": "superseded", "dispatch_claim_token": None})
                return {"action": "superseded"}

            lease_exp = jdoc.get("worker_lease_expires_at")
            if jdoc.get("status") == "processing" and lease_exp is not None and float(lease_exp) > now:
                tx.update(oref, {"dispatch_state": "dispatched", "dispatch_claim_token": None, "dispatched_at": now})
                return {"action": "active_worker"}

            if int(jdoc.get("dispatch_generation") or 0) != int(odoc.get("dispatch_generation") or 0):
                tx.update(oref, {"dispatch_state": "superseded", "dispatch_claim_token": None})
                return {"action": "stale_generation"}

            attempt_count = int(jdoc.get("attempt_count") or 0)
            cur_gen = int(jdoc.get("dispatch_generation") or 1)

            if attempt_count >= MAX_PROCESSING_ATTEMPTS:
                tx.update(oref, {"dispatch_state": "tombstoned", "dispatch_claim_token": None})
                tx.update(
                    jref,
                    {
                        "status": "failed",
                        "failure_code": "MAX_RETRIES_EXCEEDED",
                        "error": "Processing failed after reaching maximum attempts.",
                        "worker_lease_token": None,
                        "updated_at": now,
                    },
                )
                return {"action": "max_attempts_exhausted"}

            if cur_gen >= MAX_DISPATCH_GENERATIONS:
                tx.update(oref, {"dispatch_state": "tombstoned", "dispatch_claim_token": None})
                tx.update(
                    jref,
                    {
                        "status": "failed",
                        "failure_code": "DISPATCH_GENERATIONS_EXHAUSTED",
                        "error": "Task recovery generations exhausted without completing job.",
                        "worker_lease_token": None,
                        "updated_at": now,
                    },
                )
                return {"action": "dispatch_generations_exhausted"}

            next_gen = cur_gen + 1
            run_v = int(odoc["run_version"])
            new_outbox = {
                "outbox_id": f"{odoc['job_id']}_v{run_v}_g{next_gen}",
                "job_id": odoc["job_id"],
                "owner_id": odoc["owner_id"],
                "run_version": run_v,
                "dispatch_generation": next_gen,
                "task_name": f"job-{odoc['job_id']}-v{run_v}-g{next_gen}",
                "preset": odoc["preset"],
                "crop": odoc["crop"],
                "corners": odoc.get("corners"),
                "dispatch_state": "pending",
                "dispatch_attempts": 0,
                "dispatch_claim_token": None,
                "dispatch_claim_expires_at": None,
                "execution_name": None,
                "last_dispatch_error": None,
                "next_dispatch_at": now,
                "created_at": now,
                "dispatched_at": None,
            }
            tx.update(oref, {"dispatch_state": "tombstoned", "dispatch_claim_token": None})
            tx.update(jref, {"dispatch_generation": next_gen, "dispatch_state": "pending", "updated_at": now})
            tx.set(self.outbox_ref(odoc["job_id"], run_v, next_gen), new_outbox)
            return {"action": "advanced_generation", "next_generation": next_gen, "outbox_id": new_outbox["outbox_id"]}

        return self._run_transaction(_tx)

    def claim_worker_lease(
        self,
        owner_id: str,
        job_id: str,
        *,
        run_version: int,
        lease_ttl_seconds: float = DEFAULT_LEASE_TTL_SECONDS,
        now: float | None = None,
    ) -> tuple[str | None, dict | None, str]:
        """
        Atomically claims a worker execution lease for (job_id, run_version).
        Returns (lease_token, job_doc, reason):
          - reason == 'claimed': worker owns lease; attempt_count incremented atomically.
          - reason in ('deleting', 'stale_run_version', 'already_completed', 'active_lease', 'max_attempts', 'not_found'):
            worker MUST exit cleanly without running OpenCV.
        """
        now = time.time() if now is None else now
        jref = self.job_ref(owner_id, job_id)

        def _tx(tx):
            snap = jref.get(transaction=tx)
            if not snap.exists:
                return None, None, "not_found"
            doc = snap.to_dict() or {}
            status = doc.get("status")
            if status == "deleting":
                return None, doc, "deleting"
            if int(doc.get("run_version") or 0) != int(run_version):
                return None, doc, "stale_run_version"
            if status == "completed":
                return None, doc, "already_completed"

            lease_exp = doc.get("worker_lease_expires_at")
            if status == "processing" and lease_exp is not None and float(lease_exp) > now:
                return None, doc, "active_lease"

            attempts = int(doc.get("attempt_count") or 0)
            if attempts >= MAX_PROCESSING_ATTEMPTS:
                tx.update(
                    jref,
                    {
                        "status": "failed",
                        "failure_code": "MAX_RETRIES_EXCEEDED",
                        "worker_lease_token": None,
                        "updated_at": now,
                    },
                )
                return None, doc, "max_attempts"

            token = uuid.uuid4().hex
            updates = {
                "status": "processing",
                "attempt_count": attempts + 1,
                "worker_lease_token": token,
                "worker_lease_expires_at": now + lease_ttl_seconds,
                "lease_acquired_at": now,
                "updated_at": now,
            }
            tx.update(jref, updates)
            return token, _hydrate_job_doc({**doc, **updates}), "claimed"

        return self._run_transaction(_tx)

    def renew_worker_lease(
        self,
        owner_id: str,
        job_id: str,
        *,
        run_version: int,
        lease_token: str,
        lease_ttl_seconds: float = DEFAULT_LEASE_TTL_SECONDS,
        now: float | None = None,
    ) -> bool:
        """Periodic 45s heartbeat renewal. Returns False if lease was lost or job entered deleting."""
        now = time.time() if now is None else now
        jref = self.job_ref(owner_id, job_id)

        def _tx(tx):
            snap = jref.get(transaction=tx)
            if not snap.exists:
                return False
            doc = snap.to_dict() or {}
            if (
                doc.get("status") != "processing"
                or int(doc.get("run_version") or 0) != int(run_version)
                or doc.get("worker_lease_token") != lease_token
            ):
                return False
            tx.update(jref, {"worker_lease_expires_at": now + lease_ttl_seconds, "updated_at": now})
            return True

        return self._run_transaction(_tx)

    def record_active_upload_session(
        self,
        owner_id: str,
        job_id: str,
        *,
        run_version: int,
        lease_token: str,
        session_uri: str,
        object_path: str,
        now: float | None = None,
    ) -> bool:
        """
        Persists a GCS resumable upload session_uri under the active lease fence
        BEFORE transmitting payload bytes. Returns False if lease lost / deleting.
        """
        now = time.time() if now is None else now
        jref = self.job_ref(owner_id, job_id)

        def _tx(tx):
            snap = jref.get(transaction=tx)
            if not snap.exists:
                return False
            doc = snap.to_dict() or {}
            if (
                doc.get("status") != "processing"
                or int(doc.get("run_version") or 0) != int(run_version)
                or doc.get("worker_lease_token") != lease_token
            ):
                return False
            sessions = list(doc.get("active_upload_sessions") or [])
            sessions.append(
                {
                    "session_uri": session_uri,
                    "object_path": object_path,
                    "created_at": now,
                }
            )
            tx.update(jref, {"active_upload_sessions": sessions, "updated_at": now})
            return True

        return self._run_transaction(_tx)

    def fenced_update_stage(
        self,
        owner_id: str,
        job_id: str,
        *,
        run_version: int,
        lease_token: str,
        stage_id: str,
        stage_updates: dict,
        storage_path: str | None = None,
        progress: int | None = None,
        current_stage: str | None = None,
        now: float | None = None,
    ) -> bool:
        """
        Fenced Firestore update() (NEVER set(..., merge=True)) publishing a stage
        and its attempt-isolated Storage path ONLY when the worker holds the valid lease.
        """
        now = time.time() if now is None else now
        jref = self.job_ref(owner_id, job_id)

        def _tx(tx):
            snap = jref.get(transaction=tx)
            if not snap.exists:
                return False
            doc = snap.to_dict() or {}
            if (
                doc.get("status") != "processing"
                or int(doc.get("run_version") or 0) != int(run_version)
                or doc.get("worker_lease_token") != lease_token
            ):
                return False

            stages = [dict(s) for s in (doc.get("stages") or [])]
            for st in stages:
                if st.get("id") == stage_id:
                    st.update(stage_updates)
                    break

            storage_paths = dict(doc.get("storage_paths") or {})
            if storage_path and stage_updates.get("image_stage_id"):
                storage_paths[stage_updates["image_stage_id"]] = storage_path

            updates = {
                "stages": stages,
                "storage_paths": storage_paths,
                "updated_at": now,
            }
            if progress is not None:
                updates["progress"] = max(0, min(100, int(progress)))
            if current_stage is not None:
                updates["current_stage"] = current_stage

            sanitize_and_validate_document({**doc, **updates})
            tx.update(jref, updates)
            return True

        return self._run_transaction(_tx)

    def fenced_mark_completed(
        self,
        owner_id: str,
        job_id: str,
        *,
        run_version: int,
        lease_token: str,
        cropped: bool,
        final_dimensions: dict,
        final_analysis: dict,
        processing_elapsed_ms: float,
        now: float | None = None,
    ) -> bool:
        now = time.time() if now is None else now
        jref = self.job_ref(owner_id, job_id)

        def _tx(tx):
            snap = jref.get(transaction=tx)
            if not snap.exists:
                return False
            doc = snap.to_dict() or {}
            if (
                doc.get("status") != "processing"
                or int(doc.get("run_version") or 0) != int(run_version)
                or doc.get("worker_lease_token") != lease_token
            ):
                return False

            updates = {
                "status": "completed",
                "progress": 100,
                "current_stage": "final",
                "cropped": bool(cropped),
                "final_dimensions": final_dimensions,
                "final_analysis": final_analysis,
                "processing_elapsed_ms": round(float(processing_elapsed_ms), 1),
                "worker_lease_token": None,
                "worker_lease_expires_at": None,
                "active_upload_sessions": [],
                "updated_at": now,
            }
            if not cropped:
                updates["crop_mode"] = "none"
            sanitize_and_validate_document({**doc, **updates})
            tx.update(jref, updates)
            return True

        return self._run_transaction(_tx)

    def fenced_mark_failed(
        self,
        owner_id: str,
        job_id: str,
        *,
        run_version: int,
        lease_token: str,
        error_message: str,
        failure_code: str,
        release_only: bool = False,
        now: float | None = None,
    ) -> bool:
        """
        If release_only=True (transient error with retries remaining), releases lease
        without marking terminal failure. Otherwise marks status='failed' terminally.
        """
        now = time.time() if now is None else now
        jref = self.job_ref(owner_id, job_id)

        def _tx(tx):
            snap = jref.get(transaction=tx)
            if not snap.exists:
                return False
            doc = snap.to_dict() or {}
            if (
                doc.get("status") != "processing"
                or int(doc.get("run_version") or 0) != int(run_version)
                or doc.get("worker_lease_token") != lease_token
            ):
                return False

            if release_only:
                tx.update(
                    jref,
                    {
                        "worker_lease_token": None,
                        "worker_lease_expires_at": now,
                        "last_error": error_message,
                        "updated_at": now,
                    },
                )
            else:
                tx.update(
                    jref,
                    {
                        "status": "failed",
                        "error": error_message,
                        "failure_code": failure_code,
                        "failed_at": now,
                        "worker_lease_token": None,
                        "worker_lease_expires_at": None,
                        "updated_at": now,
                    },
                )
            return True

        return self._run_transaction(_tx)

    def begin_job_deletion(
        self,
        owner_id: str,
        job_id: str,
        *,
        tombstone_retain_seconds: float = DEFAULT_TOMBSTONE_RETAIN_SECONDS,
        now: float | None = None,
    ) -> tuple[dict | None, str | None]:
        """
        Two-phase durable deletion tombstone transition.
        - Rejects active valid lease with 'processing' (409).
        - Sets status='deleting', clears worker_lease_token, sets tombstone_min_retain_until = now + 8 days
          (exceeding GCS 7-day resumable upload session lifetime).
        """
        now = time.time() if now is None else now
        jref = self.job_ref(owner_id, job_id)

        def _tx(tx):
            snap = jref.get(transaction=tx)
            if not snap.exists:
                return None, "not_found"
            doc = snap.to_dict() or {}
            if doc.get("owner_id") != owner_id:
                return None, "forbidden"
            status = doc.get("status")
            lease_exp = doc.get("worker_lease_expires_at")
            if status == "processing" and lease_exp is not None and float(lease_exp) > now:
                return None, "processing"
            if status == "deleting":
                return doc, None

            updates = {
                "status": "deleting",
                "delete_requested_at": now,
                "tombstone_min_retain_until": now + tombstone_retain_seconds,
                "consecutive_empty_sweeps": 0,
                "worker_lease_token": None,
                "worker_lease_expires_at": None,
                "updated_at": now,
            }
            tx.update(jref, updates)
            return {**doc, **updates}, None

        return self._run_transaction(_tx)

    def record_deletion_sweep(
        self,
        owner_id: str,
        job_id: str,
        *,
        deleted_object_count: int,
        remaining_object_count: int,
        sessions_cleared: bool = True,
        now: float | None = None,
    ) -> dict:
        """
        Records a reconciler deletion sweep.
        - If deleted_object_count > 0 or remaining_object_count > 0: resets consecutive_empty_sweeps = 0.
        - Deletes the Firestore tombstone ONLY when remaining_object_count == 0 AND
          consecutive_empty_sweeps >= 2 AND now >= tombstone_min_retain_until.
        """
        now = time.time() if now is None else now
        jref = self.job_ref(owner_id, job_id)

        def _tx(tx):
            snap = jref.get(transaction=tx)
            if not snap.exists:
                return {"action": "already_deleted"}
            doc = snap.to_dict() or {}
            if doc.get("status") != "deleting":
                return {"action": "not_deleting"}

            if deleted_object_count > 0 or remaining_object_count > 0:
                tx.update(
                    jref,
                    {
                        "consecutive_empty_sweeps": 0,
                        "last_sweep_at": now,
                        "active_upload_sessions": [] if sessions_cleared else doc.get("active_upload_sessions", []),
                        "updated_at": now,
                    },
                )
                return {"action": "retained_objects_found", "consecutive_empty_sweeps": 0}

            next_empty = int(doc.get("consecutive_empty_sweeps") or 0) + 1
            retain_until = float(doc.get("tombstone_min_retain_until") or 0.0)
            if next_empty >= 2 and now >= retain_until:
                tx.delete(jref)
                return {"action": "tombstone_deleted", "consecutive_empty_sweeps": next_empty}

            tx.update(
                jref,
                {
                    "consecutive_empty_sweeps": next_empty,
                    "last_sweep_at": now,
                    "active_upload_sessions": [] if sessions_cleared else doc.get("active_upload_sessions", []),
                    "updated_at": now,
                },
            )
            return {"action": "retained_waiting", "consecutive_empty_sweeps": next_empty}

        return self._run_transaction(_tx)

    def _run_transaction(self, fn):
        if hasattr(self.client, "run_in_transaction"):
            return self.client.run_in_transaction(fn)
        from google.cloud import firestore

        transaction = self.client.transaction()

        @firestore.transactional
        def _wrapped(tx):
            return fn(tx)

        return _wrapped(transaction)
