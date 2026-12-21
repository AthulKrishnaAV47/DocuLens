"""
Standalone 1-Hour Cloud Run Job Worker for DocuLens (Phase 3).
- Executes independently of HTTP requests (zero Gunicorn timeout; Cloud Run Job
  `--task-timeout 3600s`, `--max-retries 0`, 4 GiB RAM, 2 vCPU, concurrency=1).
- Preserves untouched OpenCV modules: detection.py and dip_engine.py.
- Renews worker lease every 45s (180s TTL) via LeaseHeartbeatThread.
- Uploads derived stage PNGs into attempt-isolated `v{N}/a_{lease12}/` paths
  with `if_generation_match=0` and tracks resumable `session_uri`s before transfer.
- Publishes stage paths ONLY via fenced Firestore `update()` transactions.
"""
import argparse
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

import cv2

ROOT_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = Path(__file__).resolve().parent
for p in (str(ROOT_DIR), str(BACKEND_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from detection import _draw_detected_contour, detect_corners, warp_from_corners  # noqa: E402
from dip_engine import DocuLensEngine  # noqa: E402
from firestore_db import DEFAULT_LEASE_TTL_SECONDS, FirestoreJobStore  # noqa: E402
from pipeline_runner import compute_image_analysis  # noqa: E402
from storage_adapter import FirebaseStorageAdapter, build_original_object_path  # noqa: E402

logger = logging.getLogger(__name__)

HEARTBEAT_INTERVAL_SECONDS = 45.0
MIN_LEASE_BEFORE_UPLOAD_SECONDS = 30.0
APP_SOFT_DEADLINE_SECONDS = 3540.0  # 59 minutes (60s before 3600s Cloud Run Job kill)

_engine = DocuLensEngine()


class LeaseLostError(RuntimeError):
    """Raised when a worker loses its Firestore lease or the job enters 'deleting'."""


class LeaseHeartbeatThread(threading.Thread):
    """
    Daemon thread that periodically renews the worker lease in Firestore.
    Sets `lease_lost_event` immediately if the lease is stolen or the job enters 'deleting'.
    """

    def __init__(
        self,
        store: FirestoreJobStore,
        owner_id: str,
        job_id: str,
        run_version: int,
        lease_token: str,
        *,
        interval_seconds: float = HEARTBEAT_INTERVAL_SECONDS,
        lease_ttl_seconds: float = DEFAULT_LEASE_TTL_SECONDS,
    ):
        super().__init__(daemon=True, name=f"lease-hb-{job_id[:8]}")
        self.store = store
        self.owner_id = owner_id
        self.job_id = job_id
        self.run_version = run_version
        self.lease_token = lease_token
        self.interval_seconds = interval_seconds
        self.lease_ttl_seconds = lease_ttl_seconds
        self.stop_event = threading.Event()
        self.lease_lost_event = threading.Event()
        self.lease_expires_monotonic = time.monotonic() + lease_ttl_seconds
        self.renew_count = 0

    def remaining_lease_seconds(self) -> float:
        return self.lease_expires_monotonic - time.monotonic()

    def run(self) -> None:
        while not self.stop_event.wait(self.interval_seconds):
            try:
                ok = self.store.renew_worker_lease(
                    self.owner_id,
                    self.job_id,
                    run_version=self.run_version,
                    lease_token=self.lease_token,
                    lease_ttl_seconds=self.lease_ttl_seconds,
                )
            except Exception as exc:
                logger.warning("Lease heartbeat error for job %s: %s", self.job_id, exc)
                continue

            if ok:
                self.lease_expires_monotonic = time.monotonic() + self.lease_ttl_seconds
                self.renew_count += 1
            else:
                logger.warning("Worker lost lease for job %s v%s", self.job_id, self.run_version)
                self.lease_lost_event.set()
                return

    def stop(self) -> None:
        self.stop_event.set()


def run_worker_job(
    store: FirestoreJobStore,
    storage: FirebaseStorageAdapter,
    *,
    owner_id: str,
    job_id: str,
    run_version: int,
    heartbeat_interval: float = HEARTBEAT_INTERVAL_SECONDS,
    lease_ttl: float = DEFAULT_LEASE_TTL_SECONDS,
    soft_deadline_seconds: float = APP_SOFT_DEADLINE_SECONDS,
) -> dict:
    """
    Executes one leased OpenCV processing attempt for (owner_id, job_id, run_version).
    Returns a structured status dict suitable for CLI exit code & unit tests.
    """
    lease_token, job_doc, reason = store.claim_worker_lease(
        owner_id,
        job_id,
        run_version=run_version,
        lease_ttl_seconds=lease_ttl,
    )
    if reason != "claimed" or not lease_token or not job_doc:
        return {"status": "skipped", "reason": reason, "job_id": job_id}

    hb = LeaseHeartbeatThread(
        store,
        owner_id,
        job_id,
        run_version,
        lease_token,
        interval_seconds=heartbeat_interval,
        lease_ttl_seconds=lease_ttl,
    )
    hb.start()

    scratch_dir = Path(tempfile.mkdtemp(prefix=f"doculens_{job_id}_v{run_version}_"))
    t_total = time.perf_counter()
    start_mono = time.monotonic()

    def _assert_lease_and_deadline(for_upload: bool = False):
        if hb.lease_lost_event.is_set():
            raise LeaseLostError("Worker lease lost or job entered deleting.")
        if (time.monotonic() - start_mono) > soft_deadline_seconds:
            raise TimeoutError("Processing exceeded 59-minute soft deadline.")
        if for_upload and hb.remaining_lease_seconds() < min(MIN_LEASE_BEFORE_UPLOAD_SECONDS, lease_ttl * 0.25):
            raise LeaseLostError("Insufficient remaining lease duration to start Storage upload.")

    def _save_and_publish(stage_id: str, image_stage_id: str, filename: str, img, *, elapsed_ms: float, progress: int, next_stage: str | None):
        _assert_lease_and_deadline(for_upload=True)
        local_file = scratch_dir / filename
        if not cv2.imwrite(str(local_file), img):
            raise RuntimeError(f"Failed to encode stage image '{filename}'.")
        h, w = img.shape[:2]

        def _on_resumable(session_uri: str, obj_path: str) -> bool:
            if hb.lease_lost_event.is_set():
                return False
            return store.record_active_upload_session(
                owner_id,
                job_id,
                run_version=run_version,
                lease_token=lease_token,
                session_uri=session_uri,
                object_path=obj_path,
            )

        obj_path = storage.upload_stage_file(
            owner_id,
            job_id,
            run_version,
            lease_token,
            local_file,
            filename,
            on_resumable_session=_on_resumable,
        )
        ok = store.fenced_update_stage(
            owner_id,
            job_id,
            run_version=run_version,
            lease_token=lease_token,
            stage_id=stage_id,
            stage_updates={
                "status": "completed",
                "elapsed_ms": round(float(elapsed_ms), 1),
                "dimensions": {"width": int(w), "height": int(h)},
                "image_stage_id": image_stage_id,
            },
            storage_path=obj_path,
            progress=progress,
            current_stage=next_stage,
        )
        if not ok:
            raise LeaseLostError(f"Fenced stage publish rejected for stage '{stage_id}'.")

    try:
        orig_obj = (job_doc.get("storage_paths") or {}).get("original") or build_original_object_path(owner_id, job_id)
        local_orig = scratch_dir / "original.png"
        storage.download_to_path(orig_obj, local_orig)

        image = cv2.imread(str(local_orig), cv2.IMREAD_COLOR)
        if image is None:
            store.fenced_mark_failed(
                owner_id,
                job_id,
                run_version=run_version,
                lease_token=lease_token,
                error_message="Original image could not be decoded.",
                failure_code="PERMANENT_CORRUPT_IMAGE",
            )
            return {"status": "failed_permanent", "failure_code": "PERMANENT_CORRUPT_IMAGE"}

        preset = job_doc.get("preset", "color_scan")
        crop = bool(job_doc.get("crop", True))
        corners = job_doc.get("corners")
        h, w = image.shape[:2]

        # Stage 2: Analysis
        _assert_lease_and_deadline()
        t0 = time.perf_counter()
        analysis = compute_image_analysis(image)
        if not store.fenced_update_stage(
            owner_id,
            job_id,
            run_version=run_version,
            lease_token=lease_token,
            stage_id="analysis",
            stage_updates={
                "status": "completed",
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
                "dimensions": {"width": int(w), "height": int(h)},
                "analysis": analysis,
            },
            progress=24,
            current_stage="grayscale_blurred",
        ):
            raise LeaseLostError("Lease lost during analysis stage.")

        # Stages 3 & 4: Boundary detection (shared timing)
        _assert_lease_and_deadline()
        t0 = time.perf_counter()
        auto_corners, detected, det_steps = detect_corners(image, return_steps=True)
        det_ms = (time.perf_counter() - t0) * 1000
        active_corners = corners if (corners and len(corners) == 4) else auto_corners

        if det_steps.get("grayscale_blurred") is not None:
            _save_and_publish(
                "grayscale_blurred", "grayscale_blurred", "grayscale_blurred.png",
                det_steps["grayscale_blurred"], elapsed_ms=det_ms, progress=38, next_stage="edge_map",
            )
        if det_steps.get("edge_map") is not None:
            _save_and_publish(
                "edge_map", "edge_map", "edge_map.png",
                det_steps["edge_map"], elapsed_ms=det_ms, progress=50, next_stage="detected_contour",
            )

        # Stage 5: Contour overlay
        _assert_lease_and_deadline()
        t0 = time.perf_counter()
        contour_img = _draw_detected_contour(image, active_corners)
        _save_and_publish(
            "detected_contour", "detected_contour", "detected_contour.png",
            contour_img, elapsed_ms=(time.perf_counter() - t0) * 1000, progress=62, next_stage="warped",
        )

        # Stage 6: Perspective warp
        _assert_lease_and_deadline()
        did_crop = False
        working = image
        if crop and active_corners is not None and len(active_corners) == 4:
            t0 = time.perf_counter()
            working = warp_from_corners(image, active_corners)
            did_crop = True
            _save_and_publish(
                "warped", "warped", "warped.png",
                working, elapsed_ms=(time.perf_counter() - t0) * 1000, progress=74, next_stage="illumination_cleanup",
            )
        else:
            if not store.fenced_update_stage(
                owner_id, job_id, run_version=run_version, lease_token=lease_token,
                stage_id="warped", stage_updates={"status": "skipped"}, progress=74, current_stage="illumination_cleanup",
            ):
                raise LeaseLostError("Lease lost skipping warp.")

        # Stages 7 & 8: Enhancement (shared timing via untouched DocuLensEngine.enhance)
        _assert_lease_and_deadline()
        t0 = time.perf_counter()
        final_img, enh_steps = _engine.enhance(working, preset=preset, return_steps=True)
        enh_ms = (time.perf_counter() - t0) * 1000

        illum_key = None
        if "illumination_normalized" in enh_steps:
            illum_key = "illumination_normalized"
        elif "shadow_removed" in enh_steps:
            illum_key = "shadow_removed"

        if illum_key:
            _save_and_publish(
                "illumination_cleanup", illum_key, f"{illum_key}.png",
                enh_steps[illum_key], elapsed_ms=enh_ms, progress=88, next_stage="final",
            )
        else:
            store.fenced_update_stage(
                owner_id, job_id, run_version=run_version, lease_token=lease_token,
                stage_id="illumination_cleanup", stage_updates={"status": "skipped"}, progress=88, current_stage="final",
            )

        _save_and_publish(
            "final", "final", "final.png",
            final_img, elapsed_ms=enh_ms, progress=96, next_stage="final",
        )

        final_analysis = compute_image_analysis(final_img)
        fh, fw = final_img.shape[:2]
        total_ms = (time.perf_counter() - t_total) * 1000

        if not store.fenced_mark_completed(
            owner_id,
            job_id,
            run_version=run_version,
            lease_token=lease_token,
            cropped=did_crop,
            final_dimensions={"width": int(fw), "height": int(fh)},
            final_analysis=final_analysis,
            processing_elapsed_ms=total_ms,
        ):
            raise LeaseLostError("Lease lost before marking completed.")

        return {
            "status": "completed",
            "job_id": job_id,
            "run_version": run_version,
            "lease_token": lease_token,
            "heartbeats": hb.renew_count,
        }
    except LeaseLostError as exc:
        logger.warning("Aborting fenced worker for job %s: %s", job_id, exc)
        return {"status": "aborted_lease_lost", "reason": str(exc)}
    except TimeoutError as exc:
        store.fenced_mark_failed(
            owner_id, job_id, run_version=run_version, lease_token=lease_token,
            error_message=str(exc), failure_code="PROCESSING_TIMEOUT",
        )
        return {"status": "failed_timeout", "reason": str(exc)}
    except Exception as exc:
        attempts = int(job_doc.get("attempt_count") or 1)
        is_final = attempts >= 3
        store.fenced_mark_failed(
            owner_id,
            job_id,
            run_version=run_version,
            lease_token=lease_token,
            error_message=str(exc),
            failure_code="MAX_RETRIES_EXCEEDED" if is_final else "TRANSIENT_ERROR",
            release_only=not is_final,
        )
        return {
            "status": "failed_exhausted" if is_final else "failed_retryable",
            "error": str(exc),
        }
    finally:
        hb.stop()
        hb.join(timeout=2.0)
        shutil.rmtree(scratch_dir, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="DocuLens 1-hour Cloud Run Job Worker")
    parser.add_argument("--job-id", default=os.environ.get("DOCULENS_JOB_ID", ""))
    parser.add_argument("--owner-id", default=os.environ.get("DOCULENS_OWNER_ID", ""))
    parser.add_argument("--run-version", type=int, default=int(os.environ.get("DOCULENS_RUN_VERSION", "1")))
    args = parser.parse_args()

    if not args.job_id or not args.owner_id:
        logger.error("DOCULENS_JOB_ID and DOCULENS_OWNER_ID are required.")
        return 2

    store = FirestoreJobStore()
    storage = FirebaseStorageAdapter(bucket_name=os.environ.get("FIREBASE_STORAGE_BUCKET"))
    res = run_worker_job(
        store,
        storage,
        owner_id=args.owner_id,
        job_id=args.job_id,
        run_version=args.run_version,
    )
    logger.info("Worker completed with result: %s", res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
