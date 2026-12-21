import logging
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from werkzeug.utils import secure_filename

from db import DatabaseError, JobDatabase

logger = logging.getLogger(__name__)

STORAGE_ROOT = Path(__file__).resolve().parent / "storage" / "jobs"
STORAGE_ROOT.mkdir(parents=True, exist_ok=True)

JOB_ID_PATTERN = re.compile(r"^[a-f0-9]{12,36}$")
ALLOWED_STAGE_IDS = {
    "original",
    "grayscale_blurred",
    "edge_map",
    "detected_contour",
    "warped",
    "illumination_normalized",
    "shadow_removed",
    "final",
}


class JobManager:
    """
    Thread-safe, SQLite-backed manager for isolated image-processing jobs.
    - Persists all job metadata across Flask restarts via JobDatabase.
    - Never overwrites the original uploaded image.
    - Uses validated UUID job IDs and strict stage whitelists (no path traversal).
    - Tracks owner_id on every record for centralized multi-user authorization.
    """

    def __init__(
        self,
        storage_root: Path = STORAGE_ROOT,
        db: JobDatabase | None = None,
    ):
        self.storage_root = Path(storage_root)
        self.storage_root.mkdir(parents=True, exist_ok=True)
        self.db = db if db is not None else JobDatabase()
        self._lock = threading.Lock()
        self._jobs: dict[str, dict] = {}
        self._hydrate_from_db()

    def _hydrate_from_db(self) -> None:
        """Loads persisted jobs from SQLite on startup and recovers interrupted runs."""
        try:
            self.db.mark_interrupted_jobs_failed()
            rows = self.db.load_all_jobs()
            with self._lock:
                self._jobs = {rec["job_id"]: rec for rec in rows}
        except DatabaseError:
            logger.exception("Could not hydrate jobs from SQLite; starting with empty cache.")
            with self._lock:
                self._jobs = {}

    def validate_job_id(self, job_id: str) -> bool:
        return bool(job_id and JOB_ID_PATTERN.match(job_id))

    def _persist_locked(self, rec: dict) -> None:
        """Persists a job record to SQLite while holding self._lock."""
        self.db.upsert_job(rec)

    def _safe_job_dir(self, job_id: str) -> Path | None:
        """
        Resolves the job storage directory strictly inside self.storage_root.
        Returns None if job_id is invalid or would escape storage_root.
        """
        if not self.validate_job_id(job_id):
            return None
        root_resolved = self.storage_root.resolve()
        candidate = (root_resolved / job_id).resolve()
        if candidate.parent != root_resolved:
            return None
        return candidate

    def create_job(
        self,
        original_filename: str,
        file_size: int,
        width: int,
        height: int,
        channels: int,
        auto_corners: list,
        auto_detected: bool,
        detect_elapsed_ms: float,
        initial_analysis: dict,
        owner_id: str,
    ) -> tuple[dict, Path]:
        job_id = uuid.uuid4().hex[:16]
        safe_name = secure_filename(original_filename) or f"document_{job_id}.png"
        job_dir = self._safe_job_dir(job_id)
        if job_dir is None:
            raise RuntimeError("Generated invalid job directory.")
        job_dir.mkdir(parents=True, exist_ok=True)

        now = time.time()
        record = {
            "job_id": job_id,
            "owner_id": owner_id,
            "filename": safe_name,
            "file_size": int(file_size),
            "width": int(width),
            "height": int(height),
            "channels": int(channels),
            "auto_corners": auto_corners,
            "corners": [list(pt) for pt in auto_corners],
            "auto_detected": bool(auto_detected),
            "detect_elapsed_ms": round(float(detect_elapsed_ms), 1),
            "initial_analysis": initial_analysis,
            "final_analysis": None,
            "preset": "color_scan",
            "crop": True,
            "cropped": False,
            "crop_mode": "auto" if auto_detected else "manual",
            "status": "uploaded",  # uploaded | queued | processing | completed | failed
            "progress": 0,
            "current_stage": None,
            "error": None,
            "stages": [],
            "stage_files": {},  # stage_id -> filename inside job_dir (never exposed as fs path)
            "final_dimensions": None,
            "processing_elapsed_ms": None,
            "run_version": 0,
            "created_at": now,
            "updated_at": now,
        }

        with self._lock:
            self._persist_locked(record)
            self._jobs[job_id] = record
            return self._public_snapshot_locked(record), job_dir

    def get_job_dir(self, job_id: str) -> Path | None:
        job_dir = self._safe_job_dir(job_id)
        if job_dir is None:
            return None
        with self._lock:
            if job_id not in self._jobs:
                return None
        return job_dir

    def register_stage_file(self, job_id: str, stage_id: str, filename: str) -> None:
        if stage_id not in ALLOWED_STAGE_IDS:
            raise ValueError(f"Unsupported stage_id: {stage_id}")
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return
            rec["stage_files"][stage_id] = filename
            rec["updated_at"] = time.time()
            self._persist_locked(rec)

    def resolve_stage_file(self, job_id: str, stage_id: str) -> Path | None:
        if not self.validate_job_id(job_id) or stage_id not in ALLOWED_STAGE_IDS:
            return None
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return None
            fname = rec["stage_files"].get(stage_id)
        if not fname:
            return None
        job_dir = self._safe_job_dir(job_id)
        if job_dir is None:
            return None
        target = (job_dir / fname).resolve()
        if target.parent != job_dir or not target.is_file():
            return None
        return target

    def begin_processing(
        self,
        job_id: str,
        preset: str,
        crop: bool,
        corners: list | None,
        initial_stages: list[dict],
    ) -> tuple[dict | None, str | None]:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return None, "not_found"
            if rec["status"] in ("queued", "processing"):
                return None, "already_running"

            rec["preset"] = preset
            rec["crop"] = bool(crop)
            if not crop:
                rec["crop_mode"] = "none"
            elif corners is not None and len(corners) == 4:
                rec["corners"] = [list(pt) for pt in corners]
                auto = rec.get("auto_corners") or []
                is_diff = len(auto) != 4 or any(
                    abs(float(corners[i][0]) - float(auto[i][0])) > 0.5
                    or abs(float(corners[i][1]) - float(auto[i][1])) > 0.5
                    for i in range(4)
                )
                rec["crop_mode"] = "manual" if (is_diff or not rec.get("auto_detected")) else "auto"
            else:
                rec["crop_mode"] = "auto" if rec.get("auto_detected") else "none"
            rec["status"] = "queued"
            rec["progress"] = 0
            rec["current_stage"] = initial_stages[0]["id"] if initial_stages else None
            rec["error"] = None
            rec["stages"] = initial_stages
            rec["final_analysis"] = None
            rec["final_dimensions"] = None
            rec["processing_elapsed_ms"] = None
            rec["run_version"] += 1

            # Keep original untouched; clear previous derived stage file pointers
            original_file = rec["stage_files"].get("original")
            rec["stage_files"] = {"original": original_file} if original_file else {}
            rec["updated_at"] = time.time()
            self._persist_locked(rec)
            return self._public_snapshot_locked(rec), None

    def update_stage(
        self,
        job_id: str,
        stage_id: str,
        *,
        status: str,
        description: str | None = None,
        elapsed_ms: float | None = None,
        dimensions: dict | None = None,
        image_stage_id: str | None = None,
        image_filename: str | None = None,
        progress: int | None = None,
        current_stage: str | None = None,
        analysis: dict | None = None,
    ) -> None:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return

            if image_stage_id and image_filename:
                if image_stage_id in ALLOWED_STAGE_IDS:
                    rec["stage_files"][image_stage_id] = image_filename

            for st in rec["stages"]:
                if st["id"] == stage_id:
                    st["status"] = status
                    if description is not None:
                        st["description"] = description
                    if elapsed_ms is not None:
                        st["elapsed_ms"] = round(float(elapsed_ms), 1)
                    if dimensions is not None:
                        st["dimensions"] = dimensions
                    if image_stage_id is not None:
                        st["image_stage_id"] = image_stage_id
                    if analysis is not None:
                        st["analysis"] = analysis
                    break

            if progress is not None:
                rec["progress"] = max(0, min(100, int(progress)))
            if current_stage is not None:
                rec["current_stage"] = current_stage
            if rec["status"] == "queued":
                rec["status"] = "processing"
            rec["updated_at"] = time.time()
            try:
                self._persist_locked(rec)
            except DatabaseError:
                logger.exception("Non-fatal SQLite persist error during update_stage(%s)", job_id)

    def mark_completed(
        self,
        job_id: str,
        *,
        cropped: bool,
        final_dimensions: dict,
        final_analysis: dict,
        processing_elapsed_ms: float,
    ) -> None:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return
            rec["status"] = "completed"
            rec["progress"] = 100
            rec["current_stage"] = "final"
            rec["cropped"] = bool(cropped)
            if not cropped:
                rec["crop_mode"] = "none"
            rec["final_dimensions"] = final_dimensions
            rec["final_analysis"] = final_analysis
            rec["processing_elapsed_ms"] = round(float(processing_elapsed_ms), 1)
            rec["updated_at"] = time.time()
            try:
                self._persist_locked(rec)
            except DatabaseError:
                logger.exception("Non-fatal SQLite persist error during mark_completed(%s)", job_id)

    def mark_failed(self, job_id: str, error_message: str, failed_stage_id: str | None = None) -> None:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return
            rec["status"] = "failed"
            rec["error"] = error_message
            if failed_stage_id:
                for st in rec["stages"]:
                    if st["id"] == failed_stage_id:
                        st["status"] = "failed"
                        break
            rec["updated_at"] = time.time()
            try:
                self._persist_locked(rec)
            except DatabaseError:
                logger.exception("Non-fatal SQLite persist error during mark_failed(%s)", job_id)

    def get_job_with_owner(self, job_id: str) -> dict | None:
        """Returns public snapshot + internal owner_id for centralized authorization checks."""
        if not self.validate_job_id(job_id):
            return None
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return None
            snap = self._public_snapshot_locked(rec)
            snap["owner_id"] = rec["owner_id"]
            return snap

    def get_job(self, job_id: str) -> dict | None:
        if not self.validate_job_id(job_id):
            return None
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return None
            return self._public_snapshot_locked(rec)

    def list_jobs(self, owner_id: str | None = None) -> list[dict]:
        with self._lock:
            records = list(self._jobs.values())
            if owner_id is not None:
                records = [r for r in records if r.get("owner_id") == owner_id]
            ordered = sorted(records, key=lambda r: r["created_at"], reverse=True)
            items = []
            for r in ordered:
                stages = r.get("stages") or []
                completed_stages = sum(1 for s in stages if s.get("status") == "completed")
                items.append(
                    {
                        "job_id": r["job_id"],
                        "filename": r["filename"],
                        "width": r["width"],
                        "height": r["height"],
                        "final_dimensions": r["final_dimensions"],
                        "preset": r["preset"],
                        "crop": r["crop"],
                        "cropped": r["cropped"],
                        "crop_mode": r.get("crop_mode", "auto" if r["cropped"] else "none"),
                        "status": r["status"],
                        "progress": r["progress"],
                        "error": r["error"],
                        "processing_elapsed_ms": r["processing_elapsed_ms"],
                        "available_images": sorted((r.get("stage_files") or {}).keys()),
                        "stages_count": len(stages),
                        "completed_stages_count": completed_stages,
                        "created_at": r["created_at"],
                        "updated_at": r["updated_at"],
                        "run_version": r["run_version"],
                    }
                )
            return items

    def delete_job(self, job_id: str) -> tuple[bool, str | None, dict]:
        """
        Safely deletes a single job's database record and its isolated storage folder.
        - Validates job_id format and strict path containment inside storage_root.
        - Rejects deletion if the job is actively queued or processing.
        - Handles missing files on disk gracefully without failing.
        - Never deletes files outside backend/storage/jobs/<job_id>/.
        """
        job_dir = self._safe_job_dir(job_id)
        if job_dir is None:
            return False, "invalid_id", {}

        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return False, "not_found", {}
            if rec["status"] in ("queued", "processing"):
                return False, "processing", {}

            # Delete from SQLite first so persistence is always authoritative
            self.db.delete_job(job_id)
            self._jobs.pop(job_id, None)

        files_removed = False
        if job_dir.exists() and job_dir.is_dir():
            try:
                shutil.rmtree(job_dir)
                files_removed = True
            except FileNotFoundError:
                files_removed = False
            except OSError:
                logger.exception("Failed to remove job storage directory %s", job_dir)
                files_removed = False

        return True, None, {"files_removed": files_removed}

    def _public_snapshot_locked(self, rec: dict) -> dict:
        """Returns a safe JSON-serializable copy without internal filesystem paths or owner_id."""
        return {
            "job_id": rec["job_id"],
            "filename": rec["filename"],
            "file_size": rec["file_size"],
            "width": rec["width"],
            "height": rec["height"],
            "channels": rec["channels"],
            "auto_corners": [list(pt) for pt in rec["auto_corners"]],
            "corners": [list(pt) for pt in rec["corners"]],
            "auto_detected": rec["auto_detected"],
            "detect_elapsed_ms": rec["detect_elapsed_ms"],
            "initial_analysis": rec["initial_analysis"],
            "final_analysis": rec["final_analysis"],
            "preset": rec["preset"],
            "crop": rec["crop"],
            "cropped": rec["cropped"],
            "crop_mode": rec.get("crop_mode", "auto" if rec["cropped"] else "none"),
            "status": rec["status"],
            "progress": rec["progress"],
            "current_stage": rec["current_stage"],
            "error": rec["error"],
            "stages": [dict(s) for s in rec["stages"]],
            "available_images": sorted((rec.get("stage_files") or {}).keys()),
            "final_dimensions": rec["final_dimensions"],
            "processing_elapsed_ms": rec["processing_elapsed_ms"],
            "run_version": rec["run_version"],
            "created_at": rec["created_at"],
            "updated_at": rec["updated_at"],
        }
