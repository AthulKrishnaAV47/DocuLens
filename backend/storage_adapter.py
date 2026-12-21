import logging
import shutil
import urllib.error
import urllib.request
from pathlib import Path

logger = logging.getLogger(__name__)

MULTIPART_THRESHOLD_BYTES = 8 * 1024 * 1024  # 8 MiB (verified google-cloud-storage._MAX_MULTIPART_SIZE)
DEFAULT_UPLOAD_TIMEOUT = (5.0, 15.0)
DEFAULT_RETRY_DEADLINE = 20.0

STAGE_FILENAME_MAP = {
    "original": "original.png",
    "grayscale_blurred": "grayscale_blurred.png",
    "edge_map": "edge_map.png",
    "detected_contour": "detected_contour.png",
    "warped": "warped.png",
    "illumination_cleanup": "illumination_cleanup.png",
    "final": "final.png",
}


def build_original_object_path(uid: str, job_id: str) -> str:
    return f"users/{uid}/jobs/{job_id}/original.png"


def build_stage_object_path(uid: str, job_id: str, run_version: int, lease_token: str, filename: str) -> str:
    lease_prefix = lease_token[:12].lower()
    return f"users/{uid}/jobs/{job_id}/v{int(run_version)}/a_{lease_prefix}/{filename}"


def build_job_prefix(uid: str, job_id: str) -> str:
    return f"users/{uid}/jobs/{job_id}/"


class LocalStorageAdapter:
    """
    Preserved default local filesystem storage adapter (STORAGE_BACKEND=local).
    Keeps backend/storage/jobs/<job_id>/ behavior 100% compatible with OpenAuth/SQLite.
    """

    def __init__(self, storage_root: Path):
        self.storage_root = Path(storage_root)
        self.storage_root.mkdir(parents=True, exist_ok=True)

    def save_original_bytes(self, uid: str, job_id: str, raw_bytes: bytes) -> str:
        job_dir = self.storage_root / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        out = job_dir / "original.png"
        out.write_bytes(raw_bytes)
        return str(out)

    def upload_stage_file(
        self,
        uid: str,
        job_id: str,
        run_version: int,
        lease_token: str,
        local_path: Path,
        filename: str,
        on_resumable_session=None,
    ) -> str:
        job_dir = self.storage_root / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        dest = job_dir / filename
        if Path(local_path).resolve() != dest.resolve():
            shutil.copy2(local_path, dest)
        return filename

    def download_to_path(self, object_path: str, dest_path: Path) -> Path:
        src = Path(object_path)
        shutil.copy2(src, dest_path)
        return dest_path

    def cancel_resumable_session(self, session_uri: str) -> bool:
        return True

    def delete_prefix(self, uid: str, job_id: str) -> tuple[int, int]:
        job_dir = self.storage_root / job_id
        if not job_dir.exists():
            return 0, 0
        count = sum(1 for f in job_dir.rglob("*") if f.is_file())
        shutil.rmtree(job_dir, ignore_errors=True)
        return count, 0


class FirebaseStorageAdapter:
    """
    Phase 3 Firebase Storage adapter (STORAGE_BACKEND=firebase):
    - Enforces create-only `if_generation_match=0` on all uploads.
    - Uses attempt-isolated paths `users/{uid}/jobs/{jobId}/v{N}/a_{lease12}/{filename}`.
    - For payloads > 8 MiB, explicitly calls `create_resumable_upload_session()` and invokes
      `on_resumable_session(session_uri, object_path)` BEFORE transmitting bytes so the
      session URI can be cancelled on `DELETE /api/jobs/<id>`.
    - Uses best-effort `chunk_size=None`, `timeout=(5.0, 15.0)`, `Retry(deadline=20.0)`.
    """

    def __init__(self, bucket=None, bucket_name: str | None = None):
        self._bucket = bucket
        self._bucket_name = bucket_name

    @property
    def bucket(self):
        if self._bucket is None:
            from firebase_admin import storage as fb_storage
            from firebase_client import get_firebase_app

            app = get_firebase_app()
            self._bucket = fb_storage.bucket(name=self._bucket_name, app=app)
        return self._bucket

    def _build_retry(self):
        from google.api_core.retry import Retry

        return Retry(initial=1.0, maximum=4.0, multiplier=2.0, deadline=DEFAULT_RETRY_DEADLINE)

    def save_original_bytes(
        self,
        uid: str,
        job_id: str,
        raw_bytes: bytes,
        content_type: str = "image/png",
    ) -> str:
        """
        Header-only raw upload from doculens-api (D-08): uploads original bytes directly
        to Firebase Storage with `if_generation_match=0` without decoding full pixels.
        """
        object_path = build_original_object_path(uid, job_id)
        blob = self.bucket.blob(object_path)
        blob.chunk_size = None
        blob.upload_from_string(
            raw_bytes,
            content_type=content_type,
            if_generation_match=0,
            timeout=DEFAULT_UPLOAD_TIMEOUT,
            retry=self._build_retry(),
        )
        return object_path

    def upload_stage_file(
        self,
        uid: str,
        job_id: str,
        run_version: int,
        lease_token: str,
        local_path: Path,
        filename: str,
        on_resumable_session=None,
    ) -> str:
        """
        Uploads a derived stage PNG into its attempt-isolated path with `if_generation_match=0`.
        For files > 8 MiB, explicitly creates and reports the resumable `session_uri` before
        transmitting bytes; if `on_resumable_session` returns False (lease lost / deleting),
        cancels the session immediately and aborts without sending any payload bytes.
        """
        local_path = Path(local_path)
        file_size = local_path.stat().st_size
        object_path = build_stage_object_path(uid, job_id, run_version, lease_token, filename)
        blob = self.bucket.blob(object_path)
        blob.chunk_size = None

        if file_size > MULTIPART_THRESHOLD_BYTES and hasattr(blob, "create_resumable_upload_session"):
            session_uri = blob.create_resumable_upload_session(
                content_type="image/png",
                size=file_size,
                if_generation_match=0,
                timeout=DEFAULT_UPLOAD_TIMEOUT,
            )
            if callable(on_resumable_session):
                allowed = on_resumable_session(session_uri, object_path)
                if not allowed:
                    self.cancel_resumable_session(session_uri)
                    raise PermissionError("Lease lost or job deleting before resumable upload transfer.")

            # Transmit bytes directly to the tracked resumable session URI
            data = local_path.read_bytes()
            self._put_resumable_session_bytes(session_uri, data, file_size)
            return object_path

        blob.upload_from_filename(
            str(local_path),
            content_type="image/png",
            if_generation_match=0,
            timeout=DEFAULT_UPLOAD_TIMEOUT,
            retry=self._build_retry(),
        )
        return object_path

    def _put_resumable_session_bytes(self, session_uri: str, data: bytes, file_size: int) -> None:
        req = urllib.request.Request(
            session_uri,
            data=data,
            method="PUT",
            headers={
                "Content-Type": "image/png",
                "Content-Length": str(file_size),
                "Content-Range": f"bytes 0-{file_size - 1}/{file_size}",
            },
        )
        with urllib.request.urlopen(req, timeout=DEFAULT_UPLOAD_TIMEOUT[1]) as resp:
            resp.read()

    def download_to_path(self, object_path: str, dest_path: Path) -> Path:
        dest_path = Path(dest_path)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        blob = self.bucket.blob(object_path)
        blob.download_to_filename(str(dest_path), timeout=DEFAULT_UPLOAD_TIMEOUT)
        return dest_path

    def cancel_resumable_session(self, session_uri: str) -> bool:
        """Sends HTTP DELETE <session_uri> to cancel an active GCS resumable upload session."""
        if not session_uri:
            return True
        req = urllib.request.Request(session_uri, method="DELETE", headers={"Content-Length": "0"})
        try:
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                resp.read()
            return True
        except urllib.error.HTTPError as exc:
            # GCS returns 499 Client Closed Request on successful cancellation, or 404/410 if closed
            if exc.code in (200, 204, 404, 410, 499):
                return True
            logger.warning("Unexpected HTTP %s cancelling resumable session", exc.code)
            return False
        except (urllib.error.URLError, TimeoutError) as exc:
            logger.warning("Failed to cancel resumable session: %s", exc)
            return False

    def delete_prefix(self, uid: str, job_id: str) -> tuple[int, int]:
        """
        Idempotently lists and deletes all objects under `users/{uid}/jobs/{jobId}/`.
        Returns (deleted_count, remaining_count).
        """
        prefix = build_job_prefix(uid, job_id)
        blobs = list(self.bucket.list_blobs(prefix=prefix))
        deleted = 0
        for blob in blobs:
            try:
                blob.delete(timeout=DEFAULT_UPLOAD_TIMEOUT)
                deleted += 1
            except Exception as exc:
                if "404" in str(exc) or "NotFound" in type(exc).__name__:
                    continue
                raise
        remaining = len(list(self.bucket.list_blobs(prefix=prefix)))
        return deleted, remaining
