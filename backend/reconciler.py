import logging
import time

from firestore_db import (
    FirestoreJobStore,
    MAX_DISPATCH_GENERATIONS,
    MAX_PROCESSING_ATTEMPTS,
)
from storage_adapter import FirebaseStorageAdapter
from task_dispatcher import OutboxDispatcher

logger = logging.getLogger(__name__)

EXPIRED_LEASE_GRACE_SECONDS = 60.0


def _iter_reconcilable_jobs(store: FirestoreJobStore, owner_ids: list[str] | None):
    """
    Yields `(uid, job_dict)` for jobs needing reconciliation.
    - In production (`owner_ids=None`): uses Firestore `collection_group("jobs")`
      queries scoped ONLY to `status in ["processing", "deleting"]` (never scans
      completed history or requires a static user list).
    - In unit/targeted tests (`owner_ids=[...]`): scans only the listed owners.
    """
    if owner_ids is not None:
        for uid in owner_ids:
            for job in store.list_jobs(uid, include_deleting=True):
                yield uid, job
        return

    client = store.client
    if not hasattr(client, "collection_group"):
        return

    try:
        from google.cloud.firestore_v1.base_query import FieldFilter
    except ImportError:
        FieldFilter = None

    for target_status in ("processing", "deleting"):
        query = client.collection_group("jobs")
        if FieldFilter is not None:
            snaps = query.where(filter=FieldFilter("status", "==", target_status)).stream()
        else:
            snaps = query.where("status", "==", target_status).stream()
        for snap in snaps:
            doc = snap.to_dict() or {}
            uid = doc.get("owner_id")
            if not uid and hasattr(snap, "reference") and snap.reference.parent and snap.reference.parent.parent:
                uid = snap.reference.parent.parent.id
            if uid and doc.get("job_id"):
                yield uid, doc


def reconcile_all(
    store: FirestoreJobStore,
    storage: FirebaseStorageAdapter,
    dispatcher: OutboxDispatcher,
    *,
    owner_ids: list[str] | None = None,
    outbox_ids: list[str] | None = None,
    now: float | None = None,
) -> dict:
    """
    Runs one idempotent reconciliation sweep across:
      1. Undispatched outbox rows (`pending` / `dispatch_failed`) via CAS claim.
      2. Expired processing leases (`attempt_count < 3` -> advance `dispatch_generation`
         without changing `run_version`; `attempt_count >= 3` -> terminal `WORKER_LEASE_EXPIRED`).
      3. Durable `deleting` tombstones: cancels recorded GCS resumable `session_uri`s,
         sweeps `users/{uid}/jobs/{jobId}/`, resets empty counter on any late object,
         and deletes Firestore doc ONLY after `>= 8 days` AND `>= 2` consecutive empty sweeps.
    Never fails validly queued dispatched jobs on age alone.
    """
    now = time.time() if now is None else now
    summary = {
        "outbox_dispatched": 0,
        "outbox_deferred": 0,
        "leases_recovered": 0,
        "leases_failed_terminal": 0,
        "tombstones_swept": 0,
        "tombstones_deleted": 0,
    }

    # 1. Sweep pending / failed outbox entries via CAS claiming
    if outbox_ids is None:
        snaps = store.client.collection("dispatch_outbox").stream()
        outbox_ids = [
            s.id
            for s in snaps
            if (s.to_dict() or {}).get("dispatch_state") in ("pending", "dispatch_failed", "dispatching")
        ]

    for oid in outbox_ids:
        res = dispatcher.dispatch_one(oid, now=now)
        if res.get("status") in ("dispatched", "dispatched_existing"):
            summary["outbox_dispatched"] += 1
        elif res.get("status") == "deferred_concurrency_cap":
            summary["outbox_deferred"] += 1

    # 2 & 3. Sweep active processing / deleting jobs (collection_group in production)
    for uid, job in _iter_reconcilable_jobs(store, owner_ids):
        job_id = job["job_id"]
        status = job.get("status")

        # 2. Expired processing lease recovery
        if status == "processing":
            lease_exp = job.get("worker_lease_expires_at")
            if lease_exp is not None and float(lease_exp) <= now:
                outcome = _reconcile_expired_lease(store, uid, job_id, now=now)
                if outcome == "recovered":
                    summary["leases_recovered"] += 1
                elif outcome == "failed_terminal":
                    summary["leases_failed_terminal"] += 1

        # 3. Durable deletion tombstone sweep
        elif status == "deleting":
            sessions = list(job.get("active_upload_sessions") or [])
            all_cancelled = True
            for s in sessions:
                uri = s.get("session_uri")
                if uri and not storage.cancel_resumable_session(uri):
                    all_cancelled = False

            try:
                deleted_cnt, remaining_cnt = storage.delete_prefix(uid, job_id)
            except Exception as exc:
                logger.warning("Transient Storage cleanup error for deleting job %s: %s", job_id, exc)
                continue

            sweep = store.record_deletion_sweep(
                uid,
                job_id,
                deleted_object_count=deleted_cnt,
                remaining_object_count=remaining_cnt,
                sessions_cleared=all_cancelled,
                now=now,
            )
            summary["tombstones_swept"] += 1
            if sweep.get("action") == "tombstone_deleted":
                summary["tombstones_deleted"] += 1

    return summary


def _reconcile_expired_lease(store: FirestoreJobStore, uid: str, job_id: str, *, now: float) -> str:
    jref = store.job_ref(uid, job_id)

    def _tx(tx):
        snap = jref.get(transaction=tx)
        if not snap.exists:
            return "missing"
        doc = snap.to_dict() or {}
        if doc.get("status") != "processing":
            return "not_processing"
        lease_exp = doc.get("worker_lease_expires_at")
        if lease_exp is None or float(lease_exp) > now:
            return "active"

        attempts = int(doc.get("attempt_count") or 0)
        cur_gen = int(doc.get("dispatch_generation") or 1)

        if attempts >= MAX_PROCESSING_ATTEMPTS:
            tx.update(
                jref,
                {
                    "status": "failed",
                    "failure_code": "WORKER_LEASE_EXPIRED",
                    "error": "Processing exceeded worker lease across all retry attempts.",
                    "worker_lease_token": None,
                    "worker_lease_expires_at": None,
                    "updated_at": now,
                },
            )
            return "failed_terminal"

        # Wait grace period after lease expiry before spawning a replacement generation
        if now < float(lease_exp) + EXPIRED_LEASE_GRACE_SECONDS:
            return "waiting_grace"

        if cur_gen >= MAX_DISPATCH_GENERATIONS:
            tx.update(
                jref,
                {
                    "status": "failed",
                    "failure_code": "DISPATCH_GENERATIONS_EXHAUSTED",
                    "error": "All recovery dispatch generations were exhausted.",
                    "worker_lease_token": None,
                    "worker_lease_expires_at": None,
                    "updated_at": now,
                },
            )
            return "failed_terminal"

        next_gen = cur_gen + 1
        run_v = int(doc.get("run_version") or 1)
        new_outbox = {
            "outbox_id": f"{job_id}_v{run_v}_g{next_gen}",
            "job_id": job_id,
            "owner_id": uid,
            "run_version": run_v,
            "dispatch_generation": next_gen,
            "task_name": f"job-{job_id}-v{run_v}-g{next_gen}",
            "preset": doc.get("preset", "color_scan"),
            "crop": bool(doc.get("crop", True)),
            "corners": doc.get("corners"),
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
        tx.update(
            jref,
            {
                "status": "queued",
                "dispatch_generation": next_gen,
                "dispatch_state": "pending",
                "worker_lease_token": None,
                "worker_lease_expires_at": None,
                "updated_at": now,
            },
        )
        tx.set(store.outbox_ref(job_id, run_v, next_gen), new_outbox)
        return "recovered"

    return store._run_transaction(_tx)


def main() -> int:
    """Standalone CLI entrypoint for Cloud Scheduler / Cloud Run Job periodic reconciliation."""
    import json
    import os

    from task_dispatcher import CloudRunJobsBackend

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    store = FirestoreJobStore()
    storage = FirebaseStorageAdapter(bucket_name=os.environ.get("FIREBASE_STORAGE_BUCKET"))
    dispatcher = OutboxDispatcher(store, CloudRunJobsBackend())
    summary = reconcile_all(store, storage, dispatcher, owner_ids=None)
    print(json.dumps({"ok": True, **summary}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
