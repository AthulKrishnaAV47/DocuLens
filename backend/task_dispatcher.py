import logging
import os
import time
from typing import Protocol

from firestore_db import FirestoreJobStore

logger = logging.getLogger(__name__)


def parse_retry_count_header(raw_value: str | None) -> tuple[int | None, bool]:
    """
    Defensively parses X-CloudTasks-TaskRetryCount.
    Returns (parsed_int_or_None, is_invalid).
    Never raises ValueError on missing, malformed, or negative headers;
    callers fall back to authoritative Firestore `attempt_count`.
    """
    if raw_value is None or str(raw_value).strip() == "":
        return None, True
    try:
        val = int(str(raw_value).strip())
        if val < 0:
            return None, True
        return val, False
    except (ValueError, TypeError):
        return None, True


class TaskBackendError(RuntimeError):
    """Transient dispatch backend failure."""


class TaskAlreadyExistsError(RuntimeError):
    """Raised when Cloud Tasks returns HTTP 409 AlreadyExists."""


class TaskBackend(Protocol):
    def create_execution(self, outbox_doc: dict) -> str: ...
    def task_exists(self, task_name: str) -> bool: ...


class CloudRunJobsBackend:
    """
    Triggers Google Cloud Run Jobs (`doculens-worker-job:run`) via per-execution
    container env overrides, supporting up to 1-hour (3600s) processing completely
    decoupled from HTTP request timeouts.
    """

    def __init__(self, project_id: str | None = None, region: str | None = None, job_name: str | None = None):
        self.project_id = project_id or os.environ.get("FIREBASE_PROJECT_ID", "")
        self.region = region or os.environ.get("CLOUD_RUN_REGION", "")
        self.job_name = job_name or os.environ.get("CLOUD_RUN_WORKER_JOB", "doculens-worker-job")

    def create_execution(self, outbox_doc: dict) -> str:
        from google.cloud import run_v2

        client = run_v2.JobsClient()
        parent = f"projects/{self.project_id}/locations/{self.region}/jobs/{self.job_name}"
        overrides = run_v2.RunJobRequest.Overrides(
            task_count=1,
            timeout="3600s",
            container_overrides=[
                run_v2.RunJobRequest.Overrides.ContainerOverride(
                    env=[
                        run_v2.EnvVar(name="DOCULENS_JOB_ID", value=str(outbox_doc["job_id"])),
                        run_v2.EnvVar(name="DOCULENS_OWNER_ID", value=str(outbox_doc["owner_id"])),
                        run_v2.EnvVar(name="DOCULENS_RUN_VERSION", value=str(outbox_doc["run_version"])),
                        run_v2.EnvVar(
                            name="DOCULENS_DISPATCH_GEN",
                            value=str(outbox_doc["dispatch_generation"]),
                        ),
                    ]
                )
            ],
        )
        operation = client.run_job(request=run_v2.RunJobRequest(name=parent, overrides=overrides))
        return getattr(operation.metadata, "name", None) or f"{parent}/executions/{outbox_doc['task_name']}"

    def task_exists(self, task_name: str) -> bool:
        return False


class OutboxDispatcher:
    """
    Concurrency-safe CAS outbox dispatcher with optional global active-execution cap.
    - Enforces `max_concurrent_jobs` (when > 0) before dispatching new worker jobs;
      excess items are deferred cleanly (`next_dispatch_at = now + 15s`).
    - Claims outbox via Firestore CAS transaction (`dispatch_claim_token`).
    - Calls backend (`CloudRunJobsBackend` or `CloudTasks` backend).
    - On `TaskAlreadyExistsError` (HTTP 409), probes `task_exists(task_name)`:
        * True (200 OK)  -> marks outbox `dispatched`.
        * False (404)    -> calls `store.handle_tombstoned_dispatch(...)` to advance
                            `dispatch_generation` (G -> G+1) without changing `run_version`.
    """

    def __init__(
        self,
        store: FirestoreJobStore,
        backend: TaskBackend,
        *,
        max_concurrent_jobs: int | None = None,
        active_jobs_counter=None,
    ):
        self.store = store
        self.backend = backend
        if max_concurrent_jobs is None:
            self.max_concurrent_jobs = int(os.environ.get("MAX_CONCURRENT_WORKER_JOBS", "10"))
        else:
            self.max_concurrent_jobs = int(max_concurrent_jobs)
        self._active_jobs_counter = active_jobs_counter

    def _count_active_processing_jobs(self, now: float) -> int:
        if callable(self._active_jobs_counter):
            return int(self._active_jobs_counter())
        client = self.store.client
        if hasattr(client, "collection_group"):
            try:
                try:
                    from google.cloud.firestore_v1.base_query import FieldFilter
                except ImportError:
                    FieldFilter = None
                query = client.collection_group("jobs")
                if FieldFilter is not None:
                    snaps = query.where(filter=FieldFilter("status", "==", "processing")).stream()
                else:
                    snaps = query.where("status", "==", "processing").stream()
                active = 0
                for s in snaps:
                    doc = s.to_dict() or {}
                    exp = doc.get("worker_lease_expires_at")
                    if exp is None or float(exp) > now:
                        active += 1
                return active
            except Exception as exc:
                logger.warning("Could not count active processing jobs via collection_group: %s", exc)
        return 0

    def dispatch_one(self, outbox_id: str, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        if self.max_concurrent_jobs > 0:
            active_now = self._count_active_processing_jobs(now)
            if active_now >= self.max_concurrent_jobs:
                return {
                    "status": "deferred_concurrency_cap",
                    "outbox_id": outbox_id,
                    "active_jobs": active_now,
                    "max_concurrent_jobs": self.max_concurrent_jobs,
                }

        claimed = self.store.claim_outbox_for_dispatch(outbox_id, now=now)
        if claimed is None:
            return {"status": "not_claimable", "outbox_id": outbox_id}

        claim_token = claimed["dispatch_claim_token"]
        task_name = claimed["task_name"]

        try:
            exec_name = self.backend.create_execution(claimed)
            ok = self.store.finalize_outbox_dispatch(
                outbox_id,
                claim_token=claim_token,
                success=True,
                execution_name=exec_name,
                now=now,
            )
            return {"status": "dispatched" if ok else "stale_claim", "execution_name": exec_name}
        except TaskAlreadyExistsError:
            # Disambiguate active task (200) vs dead deduplication tombstone (404)
            try:
                active = self.backend.task_exists(task_name)
            except Exception as probe_exc:
                self.store.finalize_outbox_dispatch(
                    outbox_id,
                    claim_token=claim_token,
                    success=False,
                    error_message=f"Task probe failed after 409: {probe_exc}",
                    now=now,
                )
                return {"status": "probe_failed", "outbox_id": outbox_id}

            if active:
                ok = self.store.finalize_outbox_dispatch(
                    outbox_id,
                    claim_token=claim_token,
                    success=True,
                    execution_name=task_name,
                    now=now,
                )
                return {"status": "dispatched_existing" if ok else "stale_claim", "outbox_id": outbox_id}

            tomb = self.store.handle_tombstoned_dispatch(
                outbox_id,
                claim_token=claim_token,
                now=now,
            )
            return {"status": "tombstone_handled", "detail": tomb, "outbox_id": outbox_id}
        except Exception as exc:
            self.store.finalize_outbox_dispatch(
                outbox_id,
                claim_token=claim_token,
                success=False,
                error_message=str(exc),
                now=now,
            )
            return {"status": "dispatch_failed", "error": str(exc), "outbox_id": outbox_id}
