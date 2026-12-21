import contextlib
import json
import logging
import os
import sqlite3
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "storage" / "doculens.db"

MIGRATIONS: list[tuple[int, str, str]] = [
    (
        1,
        "v1_create_jobs_table",
        """
        CREATE TABLE IF NOT EXISTS jobs (
            job_id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL,
            filename TEXT NOT NULL,
            file_size INTEGER NOT NULL DEFAULT 0,
            width INTEGER NOT NULL DEFAULT 0,
            height INTEGER NOT NULL DEFAULT 0,
            channels INTEGER NOT NULL DEFAULT 3,
            auto_corners_json TEXT NOT NULL DEFAULT '[]',
            corners_json TEXT NOT NULL DEFAULT '[]',
            auto_detected INTEGER NOT NULL DEFAULT 0,
            detect_elapsed_ms REAL NOT NULL DEFAULT 0.0,
            initial_analysis_json TEXT,
            final_analysis_json TEXT,
            preset TEXT NOT NULL DEFAULT 'color_scan',
            crop INTEGER NOT NULL DEFAULT 1,
            cropped INTEGER NOT NULL DEFAULT 0,
            crop_mode TEXT NOT NULL DEFAULT 'auto',
            status TEXT NOT NULL DEFAULT 'uploaded',
            progress INTEGER NOT NULL DEFAULT 0,
            current_stage TEXT,
            error TEXT,
            stages_json TEXT NOT NULL DEFAULT '[]',
            stage_files_json TEXT NOT NULL DEFAULT '{}',
            final_dimensions_json TEXT,
            processing_elapsed_ms REAL,
            run_version INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_jobs_owner_created
            ON jobs (owner_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_jobs_status
            ON jobs (status);
        """,
    ),
]


class DatabaseError(RuntimeError):
    """Raised when a persistent SQLite operation fails."""


def _json_dumps(value) -> str:
    return json.dumps(value, separators=(",", ":"))


def _json_loads(raw: str | None, default):
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


class JobDatabase:
    """
    Thread-safe SQLite persistence layer for DocuLens processing jobs.
    - Uses WAL mode + busy_timeout for safe concurrent access with worker threads.
    - Applies versioned, idempotent schema migrations via `schema_migrations`.
    - Stores owner_id on every job to support Stage E multi-user ownership.
    """

    def __init__(self, db_path: Path | str | None = None):
        env_path = os.environ.get("DOCULENS_DB_PATH")
        resolved = Path(db_path) if db_path is not None else (
            Path(env_path) if env_path else DEFAULT_DB_PATH
        )
        self.db_path = resolved
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        return conn

    @contextlib.contextmanager
    def _connection(self):
        """
        Manages both transaction commit/rollback AND deterministic connection
        closing so SQLite connections never leak on normal exit or exceptions.
        """
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def init_db(self) -> None:
        """Initializes the database and runs any pending schema migrations safely."""
        with self._lock:
            try:
                with self._connection() as conn:
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS schema_migrations (
                            version INTEGER PRIMARY KEY,
                            name TEXT NOT NULL,
                            applied_at TEXT NOT NULL DEFAULT (datetime('now'))
                        );
                        """
                    )
                    applied = {
                        row["version"]
                        for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
                    }
                    for version, name, sql in MIGRATIONS:
                        if version not in applied:
                            conn.executescript(sql)
                            conn.execute(
                                "INSERT INTO schema_migrations (version, name) VALUES (?, ?)",
                                (version, name),
                            )
                    conn.commit()
            except sqlite3.Error as exc:
                logger.exception("Failed to initialize SQLite database at %s", self.db_path)
                raise DatabaseError(f"Database initialization failed: {exc}") from exc

    def get_schema_version(self) -> int:
        with self._lock:
            try:
                with self._connection() as conn:
                    row = conn.execute(
                        "SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations"
                    ).fetchone()
                    return int(row["v"]) if row else 0
            except sqlite3.Error as exc:
                raise DatabaseError(f"Failed to read schema version: {exc}") from exc

    def _row_to_record(self, row: sqlite3.Row) -> dict:
        return {
            "job_id": row["job_id"],
            "owner_id": row["owner_id"],
            "filename": row["filename"],
            "file_size": int(row["file_size"]),
            "width": int(row["width"]),
            "height": int(row["height"]),
            "channels": int(row["channels"]),
            "auto_corners": _json_loads(row["auto_corners_json"], []),
            "corners": _json_loads(row["corners_json"], []),
            "auto_detected": bool(row["auto_detected"]),
            "detect_elapsed_ms": float(row["detect_elapsed_ms"]),
            "initial_analysis": _json_loads(row["initial_analysis_json"], None),
            "final_analysis": _json_loads(row["final_analysis_json"], None),
            "preset": row["preset"],
            "crop": bool(row["crop"]),
            "cropped": bool(row["cropped"]),
            "crop_mode": row["crop_mode"],
            "status": row["status"],
            "progress": int(row["progress"]),
            "current_stage": row["current_stage"],
            "error": row["error"],
            "stages": _json_loads(row["stages_json"], []),
            "stage_files": _json_loads(row["stage_files_json"], {}),
            "final_dimensions": _json_loads(row["final_dimensions_json"], None),
            "processing_elapsed_ms": (
                float(row["processing_elapsed_ms"])
                if row["processing_elapsed_ms"] is not None
                else None
            ),
            "run_version": int(row["run_version"]),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    def upsert_job(self, rec: dict) -> None:
        with self._lock:
            try:
                with self._connection() as conn:
                    conn.execute(
                        """
                        INSERT INTO jobs (
                            job_id, owner_id, filename, file_size, width, height, channels,
                            auto_corners_json, corners_json, auto_detected, detect_elapsed_ms,
                            initial_analysis_json, final_analysis_json,
                            preset, crop, cropped, crop_mode,
                            status, progress, current_stage, error,
                            stages_json, stage_files_json, final_dimensions_json,
                            processing_elapsed_ms, run_version, created_at, updated_at
                        ) VALUES (
                            ?, ?, ?, ?, ?, ?, ?,
                            ?, ?, ?, ?,
                            ?, ?,
                            ?, ?, ?, ?,
                            ?, ?, ?, ?,
                            ?, ?, ?,
                            ?, ?, ?, ?
                        )
                        ON CONFLICT(job_id) DO UPDATE SET
                            owner_id = excluded.owner_id,
                            filename = excluded.filename,
                            file_size = excluded.file_size,
                            width = excluded.width,
                            height = excluded.height,
                            channels = excluded.channels,
                            auto_corners_json = excluded.auto_corners_json,
                            corners_json = excluded.corners_json,
                            auto_detected = excluded.auto_detected,
                            detect_elapsed_ms = excluded.detect_elapsed_ms,
                            initial_analysis_json = excluded.initial_analysis_json,
                            final_analysis_json = excluded.final_analysis_json,
                            preset = excluded.preset,
                            crop = excluded.crop,
                            cropped = excluded.cropped,
                            crop_mode = excluded.crop_mode,
                            status = excluded.status,
                            progress = excluded.progress,
                            current_stage = excluded.current_stage,
                            error = excluded.error,
                            stages_json = excluded.stages_json,
                            stage_files_json = excluded.stage_files_json,
                            final_dimensions_json = excluded.final_dimensions_json,
                            processing_elapsed_ms = excluded.processing_elapsed_ms,
                            run_version = excluded.run_version,
                            updated_at = excluded.updated_at
                        """,
                        (
                            rec["job_id"],
                            rec["owner_id"],
                            rec["filename"],
                            int(rec["file_size"]),
                            int(rec["width"]),
                            int(rec["height"]),
                            int(rec["channels"]),
                            _json_dumps(rec.get("auto_corners") or []),
                            _json_dumps(rec.get("corners") or []),
                            1 if rec.get("auto_detected") else 0,
                            float(rec.get("detect_elapsed_ms") or 0.0),
                            _json_dumps(rec["initial_analysis"])
                            if rec.get("initial_analysis") is not None
                            else None,
                            _json_dumps(rec["final_analysis"])
                            if rec.get("final_analysis") is not None
                            else None,
                            rec["preset"],
                            1 if rec.get("crop") else 0,
                            1 if rec.get("cropped") else 0,
                            rec.get("crop_mode") or "auto",
                            rec["status"],
                            int(rec.get("progress") or 0),
                            rec.get("current_stage"),
                            rec.get("error"),
                            _json_dumps(rec.get("stages") or []),
                            _json_dumps(rec.get("stage_files") or {}),
                            _json_dumps(rec["final_dimensions"])
                            if rec.get("final_dimensions") is not None
                            else None,
                            float(rec["processing_elapsed_ms"])
                            if rec.get("processing_elapsed_ms") is not None
                            else None,
                            int(rec.get("run_version") or 0),
                            float(rec["created_at"]),
                            float(rec["updated_at"]),
                        ),
                    )
                    conn.commit()
            except sqlite3.Error as exc:
                logger.exception("SQLite upsert_job failed for job_id=%s", rec.get("job_id"))
                raise DatabaseError(f"Failed to persist job metadata: {exc}") from exc

    def load_all_jobs(self) -> list[dict]:
        with self._lock:
            try:
                with self._connection() as conn:
                    rows = conn.execute(
                        "SELECT * FROM jobs ORDER BY created_at DESC"
                    ).fetchall()
                    return [self._row_to_record(r) for r in rows]
            except sqlite3.Error as exc:
                logger.exception("SQLite load_all_jobs failed")
                raise DatabaseError(f"Failed to load jobs from database: {exc}") from exc

    def get_job(self, job_id: str) -> dict | None:
        with self._lock:
            try:
                with self._connection() as conn:
                    row = conn.execute(
                        "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
                    ).fetchone()
                    return self._row_to_record(row) if row else None
            except sqlite3.Error as exc:
                logger.exception("SQLite get_job failed for job_id=%s", job_id)
                raise DatabaseError(f"Failed to fetch job: {exc}") from exc

    def delete_job(self, job_id: str) -> bool:
        with self._lock:
            try:
                with self._connection() as conn:
                    cur = conn.execute("DELETE FROM jobs WHERE job_id = ?", (job_id,))
                    conn.commit()
                    return cur.rowcount > 0
            except sqlite3.Error as exc:
                logger.exception("SQLite delete_job failed for job_id=%s", job_id)
                raise DatabaseError(f"Failed to delete job record: {exc}") from exc

    def mark_interrupted_jobs_failed(self) -> int:
        """
        On server startup, any job left in 'queued' or 'processing' from a prior
        process cannot continue executing; mark it failed cleanly.
        """
        with self._lock:
            try:
                with self._connection() as conn:
                    cur = conn.execute(
                        """
                        UPDATE jobs
                        SET status = 'failed',
                            error = 'Processing was interrupted by a server restart.'
                        WHERE status IN ('queued', 'processing')
                        """
                    )
                    conn.commit()
                    return cur.rowcount
            except sqlite3.Error as exc:
                logger.exception("SQLite mark_interrupted_jobs_failed failed")
                raise DatabaseError(f"Failed to recover interrupted jobs: {exc}") from exc
