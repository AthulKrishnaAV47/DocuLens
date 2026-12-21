"""
DocuLens Phase 3 — Read-Only SQLite to Firebase Migration Tool.

SAFETY INVARIANTS (D-04 & V4):
  1. Dry-run is the DEFAULT (`--dry-run` / `execute=False`). No Firestore writes
     or Firebase Storage uploads occur unless `--execute` is explicitly passed.
  2. Fail-closed identity mapping: `--owner-map <path.json>` is REQUIRED. If ANY
     SQLite job row has an `owner_user_id` not explicitly mapped to a Firebase
     UID in `--owner-map`, the migration aborts immediately with a non-zero exit.
  3. Read-only on local data: SQLite (`doculens.db`) is opened in immutable/
     read-only URI mode (`?mode=ro`). Local files are NEVER modified or deleted.
  4. Orphan exclusion: Directories under `backend/storage/jobs/` whose names are
     not present in `doculens.db` (such as the 23 preserved orphaned folders) are
     explicitly skipped and never touched.
  5. Integrity: Computes SHA-256 digests for all migrated image artifacts and
     stores them in migration metadata, using Storage paths compliant with
     `storage.rules` (`original.png` and `v{N}/a_000000000000/{stage}.png`).
"""

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

# Allow running as `python backend/scripts/migrate_sqlite_to_firebase.py`
_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from firestore_db import sanitize_and_validate_document  # noqa: E402
from storage_adapter import STAGE_FILENAME_MAP  # noqa: E402

MIGRATION_ATTEMPT_DIR = "a_000000000000"  # Matches ^a_[a-f0-9]{12}$ in storage.rules


class MigrationError(RuntimeError):
    """Raised when migration validation or fail-closed checks fail."""


def compute_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def load_owner_map(owner_map_path: Path) -> Dict[str, str]:
    if not owner_map_path.exists():
        raise MigrationError(f"Owner map file does not exist: {owner_map_path}")
    try:
        raw = json.loads(owner_map_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise MigrationError(f"Could not parse owner map JSON: {exc}") from exc

    if not isinstance(raw, dict) or not raw:
        raise MigrationError(
            "Owner map must be a non-empty JSON object mapping legacy owner_user_id -> firebase_uid."
        )

    cleaned: Dict[str, str] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k.strip():
            raise MigrationError("Owner map contains an empty legacy owner_user_id key.")
        if not isinstance(v, str) or not v.strip():
            raise MigrationError(f"Owner map entry for '{k}' has an empty Firebase UID.")
        cleaned[k.strip()] = v.strip()
    return cleaned


def read_sqlite_jobs_readonly(db_path: Path) -> List[Dict[str, Any]]:
    if not db_path.exists():
        raise MigrationError(f"SQLite database not found: {db_path}")

    # Open strictly read-only via SQLite URI so the file is never modified.
    uri = f"file:{db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT * FROM jobs ORDER BY created_at ASC").fetchall()
        jobs: List[Dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            for json_col in (
                "auto_corners_json",
                "manual_corners_json",
                "final_dimensions_json",
                "analysis_json",
                "stages_json",
                "available_images_json",
            ):
                raw_val = item.get(json_col)
                if raw_val:
                    try:
                        item[json_col[:-5]] = json.loads(raw_val)
                    except Exception:
                        item[json_col[:-5]] = None
                else:
                    item[json_col[:-5]] = None
            jobs.append(item)
        return jobs
    finally:
        conn.close()


def discover_orphaned_folders(jobs_dir: Path, known_job_ids: set) -> List[str]:
    if not jobs_dir.exists():
        return []
    orphans: List[str] = []
    for entry in sorted(jobs_dir.iterdir()):
        if entry.is_dir() and entry.name not in known_job_ids:
            orphans.append(entry.name)
    return orphans


def build_migration_plan(
    db_path: Path,
    jobs_dir: Path,
    owner_map: Dict[str, str],
) -> Dict[str, Any]:
    """
    Build a deterministic, read-only migration plan.
    Fails closed if ANY SQLite job has an unmapped or missing `owner_user_id`.
    """
    sqlite_jobs = read_sqlite_jobs_readonly(db_path)
    known_ids = {j["job_id"] for j in sqlite_jobs if j.get("job_id")}
    orphaned_folders = discover_orphaned_folders(jobs_dir, known_ids)

    planned_jobs: List[Dict[str, Any]] = []
    unmapped_owners: List[Dict[str, Any]] = []

    for job in sqlite_jobs:
        job_id = job["job_id"]
        legacy_owner = (job.get("owner_user_id") or "").strip()
        if not legacy_owner or legacy_owner not in owner_map:
            unmapped_owners.append(
                {
                    "job_id": job_id,
                    "owner_user_id": legacy_owner or "<missing>",
                    "filename": job.get("filename"),
                }
            )
            continue

        firebase_uid = owner_map[legacy_owner]
        run_version = max(1, int(job.get("run_version") or 1))
        job_folder = jobs_dir / job_id

        files_to_migrate: List[Dict[str, Any]] = []
        storage_paths: Dict[str, str] = {}

        if job_folder.exists() and job_folder.is_dir():
            for stage_id, local_filename in STAGE_FILENAME_MAP.items():
                candidate = job_folder / local_filename
                if not candidate.exists() or not candidate.is_file():
                    continue
                sha256 = compute_sha256(candidate)
                if stage_id == "original":
                    object_path = f"users/{firebase_uid}/jobs/{job_id}/original.png"
                else:
                    object_path = (
                        f"users/{firebase_uid}/jobs/{job_id}/"
                        f"v{run_version}/{MIGRATION_ATTEMPT_DIR}/{local_filename}"
                    )
                storage_paths[stage_id] = object_path
                files_to_migrate.append(
                    {
                        "stage_id": stage_id,
                        "local_path": str(candidate),
                        "object_path": object_path,
                        "size_bytes": candidate.stat().st_size,
                        "sha256": sha256,
                    }
                )

        firestore_doc = {
            "job_id": job_id,
            "owner_uid": firebase_uid,
            "legacy_owner_user_id": legacy_owner,
            "filename": job.get("filename") or "document.png",
            "status": job.get("status") or "uploaded",
            "preset": job.get("preset") or "color_scan",
            "crop": bool(job.get("crop", 1)),
            "crop_mode": job.get("crop_mode") or "auto",
            "cropped": bool(job.get("cropped", 0)),
            "auto_detected": bool(job.get("auto_detected", 0)),
            "width": int(job.get("width") or 0),
            "height": int(job.get("height") or 0),
            "file_size_bytes": int(job.get("file_size_bytes") or 0),
            "auto_corners": job.get("auto_corners") or [],
            "manual_corners": job.get("manual_corners"),
            "final_dimensions": job.get("final_dimensions"),
            "analysis": job.get("analysis"),
            "stages": job.get("stages") or [],
            "available_images": sorted(storage_paths.keys()),
            "storage_paths": storage_paths,
            "progress": int(job.get("progress") or 0),
            "run_version": run_version,
            "created_at": float(job.get("created_at") or time.time()),
            "updated_at": float(job.get("updated_at") or time.time()),
            "migrated_from_sqlite": True,
            "artifact_sha256": {
                f["stage_id"]: f["sha256"] for f in files_to_migrate
            },
        }
        # Enforce 100 KB / no-binary Firestore guard
        sanitize_and_validate_document(firestore_doc)

        planned_jobs.append(
            {
                "job_id": job_id,
                "firebase_uid": firebase_uid,
                "firestore_doc": firestore_doc,
                "files": files_to_migrate,
            }
        )

    if unmapped_owners:
        raise MigrationError(
            "Fail-closed abort: unmapped legacy owner_user_id values found in SQLite: "
            + json.dumps(unmapped_owners)
        )

    return {
        "sqlite_job_count": len(sqlite_jobs),
        "planned_job_count": len(planned_jobs),
        "orphaned_folders_skipped": orphaned_folders,
        "orphaned_folder_count": len(orphaned_folders),
        "planned_jobs": planned_jobs,
    }


def run_migration(
    db_path: Path,
    jobs_dir: Path,
    owner_map_path: Path,
    execute: bool = False,
    upload_fn: Optional[Callable[[str, bytes, str], None]] = None,
    write_doc_fn: Optional[Callable[[str, str, Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """
    Validate and (only when `execute=True`) apply the migration plan.
    Never modifies or deletes SQLite or local job directories.
    """
    owner_map = load_owner_map(owner_map_path)
    plan = build_migration_plan(db_path, jobs_dir, owner_map)

    if not execute:
        return {
            "mode": "dry_run",
            "migrated_jobs": 0,
            "migrated_files": 0,
            "sqlite_job_count": plan["sqlite_job_count"],
            "planned_job_count": plan["planned_job_count"],
            "orphaned_folder_count": plan["orphaned_folder_count"],
            "orphaned_folders_skipped": plan["orphaned_folders_skipped"],
            "planned_jobs": [
                {
                    "job_id": p["job_id"],
                    "firebase_uid": p["firebase_uid"],
                    "file_count": len(p["files"]),
                    "files": p["files"],
                }
                for p in plan["planned_jobs"]
            ],
        }

    if upload_fn is None or write_doc_fn is None:
        raise MigrationError(
            "Live execution requires explicit Firebase Storage upload_fn and Firestore write_doc_fn."
        )

    migrated_jobs = 0
    migrated_files = 0
    for item in plan["planned_jobs"]:
        for file_entry in item["files"]:
            payload = Path(file_entry["local_path"]).read_bytes()
            actual_sha = hashlib.sha256(payload).hexdigest()
            if actual_sha != file_entry["sha256"]:
                raise MigrationError(
                    f"SHA-256 mismatch while reading {file_entry['local_path']}"
                )
            upload_fn(file_entry["object_path"], payload, "image/png")
            migrated_files += 1

        write_doc_fn(item["firebase_uid"], item["job_id"], item["firestore_doc"])
        migrated_jobs += 1

    return {
        "mode": "executed",
        "migrated_jobs": migrated_jobs,
        "migrated_files": migrated_files,
        "sqlite_job_count": plan["sqlite_job_count"],
        "orphaned_folder_count": plan["orphaned_folder_count"],
        "orphaned_folders_skipped": plan["orphaned_folders_skipped"],
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="DocuLens read-only SQLite -> Firebase migration utility (dry-run by default)."
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=_BACKEND_DIR / "storage" / "doculens.db",
        help="Path to SQLite doculens.db (opened read-only).",
    )
    parser.add_argument(
        "--jobs-dir",
        type=Path,
        default=_BACKEND_DIR / "storage" / "jobs",
        help="Path to local jobs directory (read-only; orphaned folders are skipped).",
    )
    parser.add_argument(
        "--owner-map",
        type=Path,
        required=True,
        help="Required JSON file mapping legacy owner_user_id -> Firebase UID (fail-closed).",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        default=False,
        help="Actually upload to Firebase Storage and write to Firestore. Default is --dry-run.",
    )
    args = parser.parse_args(argv)

    try:
        if args.execute:
            from firebase_admin import firestore as fb_firestore
            from firebase_admin import storage as fb_storage
            from firebase_auth import ensure_firebase_admin_initialized

            ensure_firebase_admin_initialized()
            db_client = fb_firestore.client()
            bucket_name = os.environ.get("FIREBASE_STORAGE_BUCKET", "").strip()
            bucket = fb_storage.bucket(bucket_name or None)

            def _upload(object_path: str, payload: bytes, content_type: str) -> None:
                blob = bucket.blob(object_path)
                blob.upload_from_string(
                    payload,
                    content_type=content_type,
                    if_generation_match=0,
                )

            def _write_doc(uid: str, job_id: str, doc_data: Dict[str, Any]) -> None:
                (
                    db_client.collection("users")
                    .document(uid)
                    .collection("jobs")
                    .document(job_id)
                    .set(doc_data, merge=False)
                )

            result = run_migration(
                args.db,
                args.jobs_dir,
                args.owner_map,
                execute=True,
                upload_fn=_upload,
                write_doc_fn=_write_doc,
            )
        else:
            result = run_migration(
                args.db,
                args.jobs_dir,
                args.owner_map,
                execute=False,
            )
    except MigrationError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2), file=sys.stderr)
        return 1

    print(json.dumps({"ok": True, **result}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
