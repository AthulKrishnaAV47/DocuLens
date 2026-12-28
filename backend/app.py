import base64
import io
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError
from flask import Flask, Response, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

# Make root directory importable so we can use detection.py and dip_engine.py untouched
ROOT_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = Path(__file__).resolve().parent
FRONTEND_DIST_DIR = ROOT_DIR / "frontend" / "dist"
SAMPLES_DIR = ROOT_DIR / "doculens_dataset" / "images"

for path_entry in (str(ROOT_DIR), str(BACKEND_DIR)):
    if path_entry not in sys.path:
        sys.path.insert(0, path_entry)

from auth_boundary import (  # noqa: E402
    authorize_job_access,
    authorize_job_delete,
    enforce_csrf_and_origin,
    get_allowed_origins,
    get_auth_mode,
    get_openauth_url,
    is_auth_enabled,
    resolve_principal,
)
from db import DatabaseError  # noqa: E402
from detection import detect_corners  # noqa: E402
from dip_engine import OcrUnavailableError, _engine, process_scan  # noqa: E402
from job_manager import JobManager  # noqa: E402
from pipeline_runner import (  # noqa: E402
    build_initial_stages,
    compute_image_analysis,
    submit_processing_job,
)

VALID_PRESETS = {"color_scan", "bw_crisp", "original"}
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
ALLOWED_PIL_FORMATS = {"JPEG", "PNG", "WEBP", "BMP"}
MAX_UPLOAD_DIM = 6000
MAX_UPLOAD_PIXELS = 36_000_000  # 36 MP decompression-bomb guard
MAX_LEGACY_SYNC_PIXELS = 12_000_000  # D-06: 12 MP safety guard for legacy synchronous routes

STEP_LABELS = [
    ("grayscale_blurred", "1. Grayscale & Blur"),
    ("edge_map", "2. Edge / Mask Map"),
    ("detected_contour", "3. Detected Boundary"),
    ("warped", "4. Perspective Warp"),
    ("illumination_normalized", "5. Lighting Normalization"),
    ("shadow_removed", "5. Shadow Removal"),
    ("final", "6. Final Enhanced Output"),
]

app = Flask(__name__, static_folder=str(FRONTEND_DIST_DIR), static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024  # 20 MB upload limit

job_manager = JobManager()


@app.after_request
def add_cors_headers(response):
    """Apply strict origin-allowlist CORS headers with credentials support."""
    origin = (request.headers.get("Origin") or "").strip().rstrip("/")
    if origin and origin in get_allowed_origins():
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["Access-Control-Allow-Headers"] = (
            "Content-Type, Authorization, X-CSRF-Token, X-Requested-With"
        )
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
        response.headers["Vary"] = "Origin"
    return response


@app.errorhandler(RequestEntityTooLarge)
def handle_file_too_large(_err):
    return jsonify({"error": "File is too large. Maximum allowed upload size is 20 MB."}), 413


@app.errorhandler(DatabaseError)
def handle_database_error(err):
    app.logger.error("Database error on %s: %s", request.path, err)
    return jsonify({"error": f"Database error: {err}", "status": 500}), 500


@app.errorhandler(HTTPException)
def handle_http_exception(err: HTTPException):
    """Ensure all /api/* HTTP errors (400, 404, 405, etc.) return consistent JSON."""
    if not request.path.startswith("/api/"):
        return err
    code = err.code or 500
    if code == 404:
        message = "API endpoint not found."
    elif code == 405:
        message = f"Method '{request.method}' is not allowed for this API endpoint."
    elif code == 400:
        message = err.description or "Bad request."
    else:
        message = err.description or err.name or "Request error."
    return jsonify({"error": message, "status": code}), code


@app.errorhandler(Exception)
def handle_unhandled_exception(err: Exception):
    """Ensure unhandled /api/* exceptions return safe 500 JSON without leaking tracebacks."""
    if isinstance(err, HTTPException):
        return handle_http_exception(err)
    app.logger.exception("Unhandled server error on %s", request.path)
    if request.path.startswith("/api/"):
        return jsonify({"error": "Internal server error.", "status": 500}), 500
    return "Internal Server Error", 500


def _inspect_image_header(raw_bytes: bytes, *, max_dim: int, max_pixels: int, limit_label: str):
    """
    Inspects encoded image headers lazily via Pillow WITHOUT decoding the full pixel
    buffer. Rejects unsupported formats, invalid dimensions, decompression bombs, and
    oversized pixel counts BEFORE cv2.imdecode() allocates image memory.
    Uses Python arbitrary-precision int multiplication (zero integer overflow).
    """
    prev_limit = Image.MAX_IMAGE_PIXELS
    try:
        # Allow Pillow to read header dimensions safely so we can return a deterministic
        # 400 error message with exact dimensions before any pixel allocation occurs.
        Image.MAX_IMAGE_PIXELS = None
        with Image.open(io.BytesIO(raw_bytes)) as pil_img:
            fmt = (pil_img.format or "").upper()
            if fmt not in ALLOWED_PIL_FORMATS:
                return None, (
                    f"Unsupported image format '{fmt or 'unknown'}'. Allowed: JPG, PNG, WEBP, BMP.",
                    400,
                )
            width, height = pil_img.size
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
        return None, (
            "Could not decode image. Please upload a valid JPG, PNG, WEBP, or BMP file.",
            400,
        )
    finally:
        Image.MAX_IMAGE_PIXELS = prev_limit

    if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
        return None, ("Invalid image dimensions.", 400)

    pixel_count = int(width) * int(height)
    if width > max_dim or height > max_dim or pixel_count > max_pixels:
        return None, (
            f"Image dimensions ({width}x{height}, {pixel_count / 1_000_000:.1f} MP) "
            f"exceed the maximum supported {limit_label} limit.",
            400,
        )

    return (width, height), None


def _get_storage_backend_mode() -> str:
    return (os.environ.get("STORAGE_BACKEND") or "local").strip().lower()


def _get_db_backend_mode() -> str:
    return os.environ.get("DB_BACKEND", "sqlite").strip().lower()


def _get_task_dispatch_mode() -> str:
    return os.environ.get("TASK_DISPATCH_MODE", "local").strip().lower()


def _get_firestore_store():
    injected = getattr(app, "firestore_store", None)
    if injected is not None:
        return injected
    from firestore_db import FirestoreJobStore

    return FirestoreJobStore()


def _get_firebase_storage_adapter():
    injected = getattr(app, "firebase_storage_adapter", None)
    if injected is not None:
        return injected
    from storage_adapter import FirebaseStorageAdapter

    return FirebaseStorageAdapter(bucket_name=os.environ.get("FIREBASE_STORAGE_BUCKET"))


def _get_outbox_dispatcher(store=None):
    injected = getattr(app, "outbox_dispatcher", None)
    if injected is not None:
        return injected
    from task_dispatcher import CloudRunJobsBackend, OutboxDispatcher

    return OutboxDispatcher(store or _get_firestore_store(), CloudRunJobsBackend())


def _read_and_header_validate_upload(
    *,
    max_dim: int = MAX_UPLOAD_DIM,
    max_pixels: int = MAX_UPLOAD_PIXELS,
    limit_label: str = "6000x6000 (36 MP)",
):
    """
    Header-only upload reader (D-08): validates extension, non-empty bytes, and
    lazy Pillow image headers WITHOUT calling cv2.imdecode().
    """
    if "file" not in request.files:
        return None, None, None, None, ("Missing 'file' field in form data.", 400)

    uploaded = request.files["file"]
    if not uploaded or not uploaded.filename:
        return None, None, None, None, ("No file selected.", 400)

    ext = Path(uploaded.filename).suffix.lower()
    if ext and ext not in ALLOWED_EXTENSIONS:
        return (
            None, None, None, None,
            (f"Unsupported file format '{ext}'. Allowed: JPG, PNG, WEBP, BMP.", 400),
        )

    raw_bytes = uploaded.read()
    if not raw_bytes:
        return None, None, None, None, ("Uploaded file is empty.", 400)

    dims, hdr_err = _inspect_image_header(
        raw_bytes,
        max_dim=max_dim,
        max_pixels=max_pixels,
        limit_label=limit_label,
    )
    if hdr_err:
        return None, None, None, None, hdr_err

    return raw_bytes, uploaded.filename, len(raw_bytes), dims, None


def _decode_uploaded_image(
    *,
    max_dim: int = MAX_UPLOAD_DIM,
    max_pixels: int = MAX_UPLOAD_PIXELS,
    limit_label: str = "6000x6000 (36 MP)",
):
    """Reads, header-validates (pre-decode), and decodes the uploaded image into OpenCV BGR."""
    raw_bytes, filename, file_size, _dims, err = _read_and_header_validate_upload(
        max_dim=max_dim,
        max_pixels=max_pixels,
        limit_label=limit_label,
    )
    if err:
        return None, None, None, err

    arr = np.frombuffer(raw_bytes, np.uint8)
    image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if image is None:
        return (
            None,
            None,
            None,
            ("Could not decode image. Please upload a valid JPG, PNG, or WEBP file.", 400),
        )

    return image, filename, file_size, None


def _encode_data_url(image: np.ndarray, ext: str = ".png", max_dim: int | None = None) -> str:
    """Encodes an OpenCV image to a base64 data URL (used by legacy /api/process)."""
    img = image
    if max_dim is not None:
        h, w = img.shape[:2]
        scale = max(h, w) / float(max_dim)
        if scale > 1.0:
            img = cv2.resize(
                img,
                (max(1, int(round(w / scale))), max(1, int(round(h / scale)))),
                interpolation=cv2.INTER_AREA,
            )

    params = [cv2.IMWRITE_JPEG_QUALITY, 85] if ext in (".jpg", ".jpeg") else []
    ok, buf = cv2.imencode(ext, img, params)
    if not ok:
        raise RuntimeError("Failed to encode image.")
    mime = "image/jpeg" if ext in (".jpg", ".jpeg") else "image/png"
    b64 = base64.b64encode(buf.tobytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _validate_corners_list(corners):
    """Validates a 4-point corners list [[x, y], ...]."""
    if corners is None:
        return None, None
    if not isinstance(corners, list) or len(corners) != 4:
        return None, ("'corners' must be an array of 4 [x, y] points.", 400)
    cleaned = []
    for pt in corners:
        if not isinstance(pt, (list, tuple)) or len(pt) != 2:
            return None, ("Each corner must be a [x, y] pair.", 400)
        try:
            cleaned.append([float(pt[0]), float(pt[1])])
        except (ValueError, TypeError):
            return None, ("Corner coordinates must be numeric.", 400)
    return cleaned, None


def _parse_corners_str(raw_corners: str | None):
    if not raw_corners:
        return None, None
    try:
        parsed = json.loads(raw_corners)
    except (ValueError, TypeError) as exc:
        return None, (f"Invalid 'corners' JSON: {exc}", 400)
    return _validate_corners_list(parsed)


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


# ---------------------------------------------------------------------------
# Frontend Static Serving (Production React Build)
# ---------------------------------------------------------------------------

@app.route("/")
def serve_index():
    if (FRONTEND_DIST_DIR / "index.html").is_file():
        return send_from_directory(str(FRONTEND_DIST_DIR), "index.html", max_age=0)
    html = (
        "<!doctype html>"
        '<html lang="en"><head><meta charset="utf-8" />'
        "<title>DocuLens API</title></head>"
        "<body><h1>DocuLens Flask API</h1>"
        "<p>Flask API is running. Start the React dev server "
        "(<code>npm run dev</code> in <code>frontend/</code>) or build production assets "
        "(<code>npm run build</code>).</p></body></html>"
    )
    return Response(html, status=200, mimetype="text/html")


# ---------------------------------------------------------------------------
# OpenAuth Reverse Proxy (/auth/* -> Separate Node.js OpenAuth Service)
# Keeps doculens_sid as a first-party same-origin HttpOnly cookie while Node.js
# OpenAuth owns 100% of Google OAuth 2.0 + PKCE and session management.
# ---------------------------------------------------------------------------

class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_openauth_opener = urllib.request.build_opener(_NoRedirectHandler())


@app.route("/auth/<path:subpath>", methods=["GET", "POST", "OPTIONS"])
def proxy_openauth(subpath: str):
    if request.method == "OPTIONS":
        return ("", 204)

    qs = request.query_string.decode("utf-8", errors="ignore")
    target = f"{get_openauth_url()}/auth/{subpath}"
    if qs:
        target = f"{target}?{qs}"

    fwd_headers = {}
    for hdr in ("Cookie", "Origin", "Referer", "X-CSRF-Token", "Content-Type", "Accept"):
        val = request.headers.get(hdr)
        if val:
            fwd_headers[hdr] = val

    body = request.get_data() if request.method == "POST" else None
    upstream_req = urllib.request.Request(
        target,
        data=body,
        headers=fwd_headers,
        method=request.method,
    )

    try:
        upstream_resp = _openauth_opener.open(upstream_req, timeout=10.0)
        status = upstream_resp.status
        resp_body = upstream_resp.read()
        resp_headers = upstream_resp.headers
    except urllib.error.HTTPError as exc:
        status = exc.code
        resp_body = exc.read()
        resp_headers = exc.headers
    except (urllib.error.URLError, TimeoutError):
        return jsonify({
            "error": "Authentication service is unavailable. Ensure the Node.js OpenAuth service is running."
        }), 503

    content_type = resp_headers.get("Content-Type", "application/json; charset=utf-8")
    out = Response(resp_body, status=status, content_type=content_type)
    if resp_headers.get("Location"):
        out.headers["Location"] = resp_headers.get("Location")
    if resp_headers.get("Cache-Control"):
        out.headers["Cache-Control"] = resp_headers.get("Cache-Control")
    for cookie_val in resp_headers.get_all("Set-Cookie") or []:
        out.headers.add("Set-Cookie", cookie_val)
    return out


# ---------------------------------------------------------------------------
# Health & Sample Dataset Endpoints
# ---------------------------------------------------------------------------

@app.route("/api/health", methods=["GET"])
def api_health():
    return jsonify({
        "status": "ok",
        "service": "doculens-flask-api",
        "engine": "traditional-opencv",
        "auth_enabled": is_auth_enabled(),
        "auth_mode": get_auth_mode(),
        "presets": sorted(VALID_PRESETS),
    })


@app.route("/api/samples", methods=["GET"])
def api_samples():
    _principal, auth_err = resolve_principal(request)
    if auth_err:
        return jsonify({"error": auth_err[0]}), auth_err[1]
    if not SAMPLES_DIR.exists():
        return jsonify({"samples": []})
    preferred = ["doc_2.jpg", "doc_4.jpg", "doc_5.jpg", "doc_10.jpg", "doc_12.jpg"]
    available = [name for name in preferred if (SAMPLES_DIR / name).is_file()]
    if not available:
        available = sorted(p.name for p in SAMPLES_DIR.glob("*.jpg"))[:6]
    return jsonify({
        "samples": [
            {"name": name, "url": f"/api/samples/{name}"}
            for name in available
        ]
    })


@app.route("/api/samples/<path:filename>", methods=["GET"])
def api_sample_file(filename: str):
    _principal, auth_err = resolve_principal(request)
    if auth_err:
        return jsonify({"error": auth_err[0]}), auth_err[1]
    return send_from_directory(str(SAMPLES_DIR), filename)


# ---------------------------------------------------------------------------
# Job-Based Multi-Stage Processing API (React Platform)
# ---------------------------------------------------------------------------

@app.route("/api/upload", methods=["POST", "OPTIONS"])
def api_upload():
    """
    Receives & validates an image, stores the original untouched in an isolated job
    directory, runs initial OpenCV image analysis & boundary detection, and returns
    the job record + detected 4-point corners.
    """
    if request.method == "OPTIONS":
        return ("", 204)

    principal, auth_err = resolve_principal(request)
    if auth_err:
        return jsonify({"error": auth_err[0]}), auth_err[1]

    csrf_err = enforce_csrf_and_origin(principal, request)
    if csrf_err:
        return jsonify({"error": csrf_err[0]}), csrf_err[1]

    # D-08 Cloud Run Memory Safety: in STORAGE_BACKEND=firebase or DB_BACKEND=firestore mode,
    # validate headers and upload raw bytes directly to Firebase Storage WITHOUT decoding
    # 36 MP pixels on the 1 GiB API service (full-resolution OpenCV runs in the 4 GiB worker).
    if _get_storage_backend_mode() == "firebase" or _get_db_backend_mode() == "firestore":
        raw_bytes, filename, file_size, dims, err = _read_and_header_validate_upload()
        if err:
            return jsonify({"error": err[0]}), err[1]
        w, h = dims
        default_corners = [[0.0, 0.0], [float(w), 0.0], [float(w), float(h)], [0.0, float(h)]]
        storage_adapter = _get_firebase_storage_adapter()

        if _get_db_backend_mode() == "firestore":
            store = _get_firestore_store()
            job_id = uuid.uuid4().hex[:16]
            obj_path = storage_adapter.save_original_bytes(
                principal.user_id,
                job_id,
                raw_bytes,
            )
            now = time.time()
            rec = store.create_job(
                principal.user_id,
                {
                    "job_id": job_id,
                    "filename": filename,
                    "status": "uploaded",
                    "preset": "color_scan",
                    "crop": True,
                    "crop_mode": "auto",
                    "cropped": False,
                    "auto_detected": False,
                    "auto_corners": default_corners,
                    "corners": default_corners,
                    "width": int(w),
                    "height": int(h),
                    "channels": 3,
                    "file_size_bytes": int(file_size),
                    "run_version": 0,
                    "progress": 0,
                    "current_stage": "upload",
                    "error": None,
                    "storage_paths": {"original": obj_path},
                    "available_images": ["original"],
                    "stages": build_initial_stages(preset="color_scan", crop=True),
                    "created_at": now,
                    "updated_at": now,
                },
            )
            out = dict(rec)
            out.pop("owner_id", None)
            return jsonify(out), 201

        job_snapshot, _job_dir = job_manager.create_job(
            original_filename=filename,
            file_size=file_size,
            width=w,
            height=h,
            channels=3,
            auto_corners=default_corners,
            auto_detected=False,
            detect_elapsed_ms=0.0,
            initial_analysis=None,
            owner_id=principal.user_id,
        )
        obj_path = storage_adapter.save_original_bytes(
            principal.user_id,
            job_snapshot["job_id"],
            raw_bytes,
        )
        job_manager.register_stage_file(job_snapshot["job_id"], "original", "original.png")
        updated = job_manager.get_job(job_snapshot["job_id"])
        updated["storage_paths"] = {"original": obj_path}
        return jsonify(updated), 201

    image, filename, file_size, err = _decode_uploaded_image()
    if err:
        return jsonify({"error": err[0]}), err[1]

    h, w = image.shape[:2]
    if w > MAX_UPLOAD_DIM or h > MAX_UPLOAD_DIM or (w * h) > MAX_UPLOAD_PIXELS:
        return jsonify({
            "error": (
                f"Image dimensions ({w}x{h}) exceed the maximum supported limit "
                f"of {MAX_UPLOAD_DIM}x{MAX_UPLOAD_DIM} (36 MP)."
            )
        }), 400
    channels = 1 if len(image.shape) == 2 else int(image.shape[2])

    t0 = time.perf_counter()
    auto_corners, auto_detected = detect_corners(image)
    detect_ms = (time.perf_counter() - t0) * 1000
    initial_analysis = compute_image_analysis(image)

    job_snapshot, job_dir = job_manager.create_job(
        original_filename=filename,
        file_size=file_size,
        width=w,
        height=h,
        channels=channels,
        auto_corners=auto_corners,
        auto_detected=auto_detected,
        detect_elapsed_ms=detect_ms,
        initial_analysis=initial_analysis,
        owner_id=principal.user_id,
    )

    # Save untouched original image as lossless PNG
    original_path = job_dir / "original.png"
    if not cv2.imwrite(str(original_path), image):
        return jsonify({"error": "Failed to store uploaded image."}), 500
    job_manager.register_stage_file(job_snapshot["job_id"], "original", "original.png")

    updated = job_manager.get_job(job_snapshot["job_id"])
    return jsonify(updated), 201


@app.route("/api/jobs", methods=["GET"])
def api_list_jobs():
    principal, auth_err = resolve_principal(request)
    if auth_err:
        return jsonify({"error": auth_err[0]}), auth_err[1]
    if _get_db_backend_mode() == "firestore":
        jobs = _get_firestore_store().list_jobs(principal.user_id, include_deleting=False)
        for j in jobs:
            j.pop("owner_id", None)
        return jsonify({"jobs": jobs})
    return jsonify({"jobs": job_manager.list_jobs(owner_id=principal.user_id)})


@app.route("/api/jobs/<job_id>", methods=["DELETE", "OPTIONS"])
def api_delete_job(job_id: str):
    """
    Deletes a single processing job's database record and its isolated storage folder.
    Enforces centralized authorization, ownership checks, path-traversal protection,
    and safe handling of missing files or repeated deletion requests.
    """
    if request.method == "OPTIONS":
        return ("", 204)

    principal, auth_err = resolve_principal(request)
    if auth_err:
        return jsonify({"error": auth_err[0]}), auth_err[1]

    if not job_manager.validate_job_id(job_id):
        return jsonify({"error": "Invalid job identifier."}), 400

    if _get_db_backend_mode() == "firestore":
        csrf_err = enforce_csrf_and_origin(principal, request)
        if csrf_err:
            return jsonify({"error": csrf_err[0]}), csrf_err[1]
        doc, del_err = _get_firestore_store().begin_job_deletion(principal.user_id, job_id)
        if del_err == "not_found":
            return jsonify({"error": "Processing job not found."}), 404
        if del_err == "forbidden":
            return jsonify({"error": "Access denied."}), 403
        if del_err == "processing":
            return jsonify({"error": "Cannot delete a job while it is currently processing."}), 409
        return jsonify({
            "deleted": True,
            "tombstone": True,
            "job_id": job_id,
            "status": (doc or {}).get("status", "deleting"),
        }), 200

    job_with_owner = job_manager.get_job_with_owner(job_id)
    deny = authorize_job_delete(principal, job_with_owner, request)
    if deny:
        return jsonify({"error": deny[0]}), deny[1]

    ok, del_err, meta = job_manager.delete_job(job_id)
    if not ok:
        if del_err == "processing":
            return jsonify({"error": "Cannot delete a job while it is currently processing."}), 409
        if del_err == "invalid_id":
            return jsonify({"error": "Invalid job identifier."}), 400
        return jsonify({"error": "Processing job not found."}), 404

    return jsonify({
        "deleted": True,
        "job_id": job_id,
        "files_removed": bool(meta.get("files_removed")),
    }), 200


@app.route("/api/jobs/<job_id>/start", methods=["POST", "OPTIONS"])
def api_start_job(job_id: str):
    """Starts background multi-stage OpenCV processing for an uploaded job."""
    if request.method == "OPTIONS":
        return ("", 204)

    principal, auth_err = resolve_principal(request)
    if auth_err:
        return jsonify({"error": auth_err[0]}), auth_err[1]

    csrf_err = enforce_csrf_and_origin(principal, request)
    if csrf_err:
        return jsonify({"error": csrf_err[0]}), csrf_err[1]

    payload = request.get_json(silent=True) or {}
    preset = str(payload.get("preset", "color_scan")).strip()
    if preset not in VALID_PRESETS:
        return jsonify({"error": f"Invalid preset '{preset}'. Choose from {sorted(VALID_PRESETS)}."}), 400

    use_crop = bool(payload.get("crop", True))
    corners, corner_err = _validate_corners_list(payload.get("corners"))
    if corner_err:
        return jsonify({"error": corner_err[0]}), corner_err[1]

    stages = build_initial_stages(preset=preset, crop=use_crop)

    if _get_db_backend_mode() == "firestore":
        store = _get_firestore_store()
        crop_mode = "none" if not use_crop else ("manual" if corners is not None else "auto")
        job_doc, outbox_doc, start_err = store.enqueue_job_run(
            principal.user_id,
            job_id,
            preset=preset,
            crop=use_crop,
            corners=corners if use_crop else None,
            initial_stages=stages,
            crop_mode=crop_mode,
        )
        if start_err == "not_found":
            return jsonify({"error": "Processing job not found."}), 404
        if start_err == "forbidden":
            return jsonify({"error": "Access denied."}), 403
        if start_err == "deleting":
            return jsonify({"error": "Cannot process a job that is being deleted."}), 409
        if start_err == "already_running":
            return jsonify({"error": "This job is already processing."}), 409
        if start_err == "user_concurrency_limit":
            return jsonify({"error": "Maximum concurrent processing jobs reached. Please wait for an active job to finish."}), 429

        # Best-effort inline dispatch; durable outbox guarantees reconciler recovery on failure
        if outbox_doc and (_get_task_dispatch_mode() == "cloud_run_jobs" or getattr(app, "outbox_dispatcher", None) is not None):
            try:
                _get_outbox_dispatcher(store).dispatch_one(outbox_doc["outbox_id"])
            except Exception:
                pass

        out = dict(job_doc)
        out.pop("owner_id", None)
        return jsonify(out), 202

    job_with_owner = job_manager.get_job_with_owner(job_id)
    deny = authorize_job_access(principal, job_with_owner)
    if deny:
        return jsonify({"error": deny[0]}), deny[1]

    snapshot, start_err = job_manager.begin_processing(
        job_id=job_id,
        preset=preset,
        crop=use_crop,
        corners=corners if use_crop else None,
        initial_stages=stages,
    )
    if start_err == "not_found":
        return jsonify({"error": "Processing job not found."}), 404
    if start_err == "already_running":
        return jsonify({"error": "This job is already processing."}), 409

    submit_processing_job(
        job_manager=job_manager,
        job_id=job_id,
        preset=preset,
        crop=use_crop,
        corners=corners if use_crop else None,
    )
    return jsonify(snapshot), 202


@app.route("/api/jobs/<job_id>/status", methods=["GET"])
def api_job_status(job_id: str):
    principal, auth_err = resolve_principal(request)
    if auth_err:
        return jsonify({"error": auth_err[0]}), auth_err[1]

    if _get_db_backend_mode() == "firestore":
        job = _get_firestore_store().get_job(principal.user_id, job_id)
        if not job or job.get("status") == "deleting":
            return jsonify({"error": "Processing job not found."}), 404
        return jsonify({
            "job_id": job["job_id"],
            "status": job["status"],
            "progress": job.get("progress", 0),
            "current_stage": job.get("current_stage"),
            "stages": job.get("stages", []),
            "storage_paths": job.get("storage_paths", {}),
            "error": job.get("error"),
            "preset": job.get("preset"),
            "crop": job.get("crop"),
            "cropped": job.get("cropped"),
            "crop_mode": job.get("crop_mode"),
            "processing_elapsed_ms": job.get("processing_elapsed_ms"),
            "run_version": job.get("run_version", 0),
        })

    job = job_manager.get_job_with_owner(job_id)
    deny = authorize_job_access(principal, job)
    if deny:
        return jsonify({"error": deny[0]}), deny[1]

    return jsonify({
        "job_id": job["job_id"],
        "status": job["status"],
        "progress": job["progress"],
        "current_stage": job["current_stage"],
        "stages": job["stages"],
        "error": job["error"],
        "preset": job["preset"],
        "crop": job["crop"],
        "cropped": job["cropped"],
        "crop_mode": job.get("crop_mode"),
        "processing_elapsed_ms": job["processing_elapsed_ms"],
        "run_version": job["run_version"],
    })


@app.route("/api/jobs/<job_id>/results", methods=["GET"])
def api_job_results(job_id: str):
    principal, auth_err = resolve_principal(request)
    if auth_err:
        return jsonify({"error": auth_err[0]}), auth_err[1]

    if _get_db_backend_mode() == "firestore":
        job = _get_firestore_store().get_job(principal.user_id, job_id)
        if not job or job.get("status") == "deleting":
            return jsonify({"error": "Processing job not found."}), 404
        job.pop("owner_id", None)
        return jsonify(job)

    job = job_manager.get_job_with_owner(job_id)
    deny = authorize_job_access(principal, job)
    if deny:
        return jsonify({"error": deny[0]}), deny[1]

    job.pop("owner_id", None)
    return jsonify(job)


@app.route("/api/jobs/<job_id>/results/<stage_id>", methods=["GET"])
def api_job_stage_image(job_id: str, stage_id: str):
    principal, auth_err = resolve_principal(request)
    if auth_err:
        return jsonify({"error": auth_err[0]}), auth_err[1]

    job = job_manager.get_job_with_owner(job_id)
    deny = authorize_job_access(principal, job)
    if deny:
        return jsonify({"error": deny[0]}), deny[1]

    path = job_manager.resolve_stage_file(job_id, stage_id)
    if path is None:
        return jsonify({"error": "Stage image not found."}), 404
    return send_file(str(path), mimetype="image/png")


@app.route("/api/jobs/<job_id>/ocr", methods=["GET"])
def api_job_ocr(job_id: str):
    """Extracts OCR text from the completed enhanced document image."""
    principal, auth_err = resolve_principal(request)
    if auth_err:
        return jsonify({"error": auth_err[0]}), auth_err[1]

    if not job_manager.validate_job_id(job_id):
        return jsonify({"error": "Invalid job identifier."}), 400

    if _get_db_backend_mode() == "firestore":
        job = _get_firestore_store().get_job(principal.user_id, job_id)
        if not job or job.get("status") == "deleting":
            return jsonify({"error": "Processing job not found."}), 404
        if job.get("status") != "completed":
            return jsonify({"error": "Job has not completed processing yet."}), 409
        final_obj = (job.get("storage_paths") or {}).get("final")
        if not final_obj:
            return jsonify({"error": "Final enhanced image is unavailable."}), 404
        with tempfile.TemporaryDirectory() as tmp:
            local_final = Path(tmp) / "final.png"
            try:
                _get_firebase_storage_adapter().download_to_path(final_obj, local_final)
            except Exception:
                return jsonify({"error": "Final enhanced image is unavailable."}), 404
            enhanced = cv2.imread(str(local_final), cv2.IMREAD_UNCHANGED)
            if enhanced is None:
                return jsonify({"error": "Could not load final enhanced image."}), 500
            try:
                text = _engine.extract_ocr_text(enhanced)
            except OcrUnavailableError as exc:
                return jsonify({"error": str(exc), "code": "ocr_unavailable"}), 503
            except RuntimeError as exc:
                return jsonify({"error": str(exc), "code": "ocr_failed"}), 500
    else:
        job = job_manager.get_job_with_owner(job_id)
        deny = authorize_job_access(principal, job)
        if deny:
            return jsonify({"error": deny[0]}), deny[1]

        if job["status"] != "completed":
            return jsonify({"error": "Job has not completed processing yet."}), 409

        final_path = job_manager.resolve_stage_file(job_id, "final")
        if final_path is None:
            return jsonify({"error": "Final enhanced image is unavailable."}), 404

        enhanced = cv2.imread(str(final_path), cv2.IMREAD_UNCHANGED)
        if enhanced is None:
            return jsonify({"error": "Could not load final enhanced image."}), 500
        try:
            text = _engine.extract_ocr_text(enhanced)
        except OcrUnavailableError as exc:
            return jsonify({"error": str(exc), "code": "ocr_unavailable"}), 503
        except RuntimeError as exc:
            return jsonify({"error": str(exc), "code": "ocr_failed"}), 500

    words = text.split() if text else []
    return jsonify({
        "job_id": job_id,
        "text": text,
        "word_count": len(words),
        "char_count": len(text),
    })


@app.route("/api/jobs/<job_id>/download", methods=["GET"])
def api_job_download(job_id: str):
    """Downloads the actual final processed output as PNG, JPG, or PDF."""
    principal, auth_err = resolve_principal(request)
    if auth_err:
        return jsonify({"error": auth_err[0]}), auth_err[1]

    fmt = request.args.get("format", "png").strip().lower()
    if fmt not in ("png", "jpg", "jpeg", "pdf"):
        return jsonify({"error": "Invalid format. Choose 'png', 'jpg', or 'pdf'."}), 400

    if _get_db_backend_mode() == "firestore":
        job = _get_firestore_store().get_job(principal.user_id, job_id)
        if not job or job.get("status") == "deleting":
            return jsonify({"error": "Processing job not found."}), 404
        if job.get("status") != "completed":
            return jsonify({"error": "Job has not completed processing yet."}), 409
        final_obj = (job.get("storage_paths") or {}).get("final")
        if not final_obj:
            return jsonify({"error": "Final enhanced image is unavailable."}), 404

        base_stem = Path(job.get("filename") or "doculens").stem or "doculens"
        preset = job.get("preset") or "color_scan"
        with tempfile.TemporaryDirectory() as tmp:
            local_final = Path(tmp) / "final.png"
            try:
                _get_firebase_storage_adapter().download_to_path(final_obj, local_final)
            except Exception:
                return jsonify({"error": "Final enhanced image is unavailable."}), 404

            if fmt == "png":
                return send_file(
                    io.BytesIO(local_final.read_bytes()),
                    mimetype="image/png",
                    as_attachment=True,
                    download_name=f"{base_stem}_{preset}.png",
                )

            enhanced = cv2.imread(str(local_final), cv2.IMREAD_UNCHANGED)
            if enhanced is None:
                return jsonify({"error": "Could not load final enhanced image."}), 500

            if fmt == "pdf":
                pdf_bytes = _engine.export_searchable_pdf(enhanced)
                return send_file(
                    io.BytesIO(pdf_bytes),
                    mimetype="application/pdf",
                    as_attachment=True,
                    download_name=f"{base_stem}_{preset}.pdf",
                )

            ok, buf = cv2.imencode(".jpg", enhanced, [cv2.IMWRITE_JPEG_QUALITY, 95])
            if not ok:
                return jsonify({"error": "Failed to encode JPG output."}), 500
            return send_file(
                io.BytesIO(buf.tobytes()),
                mimetype="image/jpeg",
                as_attachment=True,
                download_name=f"{base_stem}_{preset}.jpg",
            )

    job = job_manager.get_job_with_owner(job_id)
    deny = authorize_job_access(principal, job)
    if deny:
        return jsonify({"error": deny[0]}), deny[1]

    if job["status"] != "completed":
        return jsonify({"error": "Job has not completed processing yet."}), 409

    final_path = job_manager.resolve_stage_file(job_id, "final")
    if final_path is None:
        return jsonify({"error": "Final enhanced image is unavailable."}), 404

    base_stem = Path(job["filename"]).stem or "doculens"
    preset = job["preset"]

    if fmt == "png":
        return send_file(
            str(final_path),
            mimetype="image/png",
            as_attachment=True,
            download_name=f"{base_stem}_{preset}.png",
        )

    enhanced = cv2.imread(str(final_path), cv2.IMREAD_UNCHANGED)
    if enhanced is None:
        return jsonify({"error": "Could not load final enhanced image."}), 500

    if fmt == "pdf":
        pdf_bytes = _engine.export_searchable_pdf(enhanced)
        return send_file(
            io.BytesIO(pdf_bytes),
            mimetype="application/pdf",
            as_attachment=True,
            download_name=f"{base_stem}_{preset}.pdf",
        )

    ok, buf = cv2.imencode(".jpg", enhanced, [cv2.IMWRITE_JPEG_QUALITY, 95])
    if not ok:
        return jsonify({"error": "Failed to encode JPG output."}), 500
    return send_file(
        io.BytesIO(buf.tobytes()),
        mimetype="image/jpeg",
        as_attachment=True,
        download_name=f"{base_stem}_{preset}.jpg",
    )


# ---------------------------------------------------------------------------
# Preserved Legacy Stateless Endpoints (/api/detect, /api/process, /api/export)
# ---------------------------------------------------------------------------

@app.route("/api/detect", methods=["POST", "OPTIONS"])
def api_detect():
    if request.method == "OPTIONS":
        return ("", 204)

    principal, auth_err = resolve_principal(request)
    if auth_err:
        return jsonify({"error": auth_err[0]}), auth_err[1]
    csrf_err = enforce_csrf_and_origin(principal, request)
    if csrf_err:
        return jsonify({"error": csrf_err[0]}), csrf_err[1]

    image, _filename, _size, err = _decode_uploaded_image(
        max_dim=MAX_UPLOAD_DIM,
        max_pixels=MAX_LEGACY_SYNC_PIXELS,
        limit_label="12 MP legacy /api/detect",
    )
    if err:
        return jsonify({"error": err[0]}), err[1]

    t0 = time.perf_counter()
    corners, auto_detected = detect_corners(image)
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)

    h, w = image.shape[:2]
    return jsonify({
        "width": int(w),
        "height": int(h),
        "auto_detected": bool(auto_detected),
        "corners": corners,
        "elapsed_ms": elapsed_ms,
    })


@app.route("/api/process", methods=["POST", "OPTIONS"])
def api_process():
    if request.method == "OPTIONS":
        return ("", 204)

    principal, auth_err = resolve_principal(request)
    if auth_err:
        return jsonify({"error": auth_err[0]}), auth_err[1]
    csrf_err = enforce_csrf_and_origin(principal, request)
    if csrf_err:
        return jsonify({"error": csrf_err[0]}), csrf_err[1]

    image, _filename, _size, err = _decode_uploaded_image(
        max_dim=MAX_UPLOAD_DIM,
        max_pixels=MAX_LEGACY_SYNC_PIXELS,
        limit_label="12 MP legacy /api/process",
    )
    if err:
        return jsonify({"error": err[0]}), err[1]

    preset = request.form.get("preset", "color_scan").strip()
    if preset not in VALID_PRESETS:
        return jsonify({"error": f"Invalid preset '{preset}'. Choose from {sorted(VALID_PRESETS)}."}), 400

    use_crop = _parse_bool(request.form.get("crop"), default=True)
    return_steps = _parse_bool(request.form.get("return_steps"), default=False)
    corners, corner_err = _parse_corners_str(request.form.get("corners"))
    if corner_err:
        return jsonify({"error": corner_err[0]}), corner_err[1]

    t0 = time.perf_counter()
    out = process_scan(
        image,
        corners=corners if use_crop else None,
        preset=preset,
        crop=use_crop,
        return_steps=return_steps,
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)

    enhanced = out["enhanced_image"]
    eh, ew = enhanced.shape[:2]
    enhanced_url = _encode_data_url(enhanced, ext=".png")

    payload = {
        "enhanced_image": enhanced_url,
        "width": int(ew),
        "height": int(eh),
        "cropped": bool(out["cropped"]),
        "preset": out["preset"],
        "diagnostics": out["diagnostics"],
        "elapsed_ms": elapsed_ms,
    }

    if return_steps:
        raw_steps = out.get("intermediate_steps", {})
        encoded_steps = []
        for key, label in STEP_LABELS:
            if key in raw_steps:
                encoded_steps.append({
                    "key": key,
                    "label": label,
                    "image": _encode_data_url(raw_steps[key], ext=".jpg", max_dim=900),
                })
        payload["steps"] = encoded_steps

    return jsonify(payload)


@app.route("/api/export", methods=["POST", "OPTIONS"])
def api_export():
    if request.method == "OPTIONS":
        return ("", 204)

    principal, auth_err = resolve_principal(request)
    if auth_err:
        return jsonify({"error": auth_err[0]}), auth_err[1]
    csrf_err = enforce_csrf_and_origin(principal, request)
    if csrf_err:
        return jsonify({"error": csrf_err[0]}), csrf_err[1]

    image, _filename, _size, err = _decode_uploaded_image(
        max_dim=MAX_UPLOAD_DIM,
        max_pixels=MAX_LEGACY_SYNC_PIXELS,
        limit_label="12 MP legacy /api/export",
    )
    if err:
        return jsonify({"error": err[0]}), err[1]

    preset = request.form.get("preset", "color_scan").strip()
    if preset not in VALID_PRESETS:
        return jsonify({"error": f"Invalid preset '{preset}'."}), 400

    fmt = request.form.get("format", "png").strip().lower()
    if fmt not in ("png", "jpg", "jpeg", "pdf"):
        return jsonify({"error": "Invalid format. Choose 'png', 'jpg', or 'pdf'."}), 400

    use_crop = _parse_bool(request.form.get("crop"), default=True)
    corners, corner_err = _parse_corners_str(request.form.get("corners"))
    if corner_err:
        return jsonify({"error": corner_err[0]}), corner_err[1]

    out = process_scan(
        image,
        corners=corners if use_crop else None,
        preset=preset,
        crop=use_crop,
        return_steps=False,
    )
    enhanced = out["enhanced_image"]

    if fmt == "pdf":
        rgb = cv2.cvtColor(enhanced, cv2.COLOR_BGR2RGB) if len(enhanced.shape) == 3 else enhanced
        pil_img = Image.fromarray(rgb)
        if pil_img.mode != "RGB":
            pil_img = pil_img.convert("RGB")
        pdf_buf = io.BytesIO()
        pil_img.save(pdf_buf, format="PDF", resolution=150.0)
        pdf_buf.seek(0)
        return send_file(
            pdf_buf,
            mimetype="application/pdf",
            as_attachment=True,
            download_name=f"doculens_{preset}.pdf",
        )

    ext = ".jpg" if fmt in ("jpg", "jpeg") else ".png"
    mime = "image/jpeg" if ext == ".jpg" else "image/png"
    params = [cv2.IMWRITE_JPEG_QUALITY, 95] if ext == ".jpg" else []
    ok, buf = cv2.imencode(ext, enhanced, params)
    if not ok:
        return jsonify({"error": "Failed to encode output image."}), 500

    return send_file(
        io.BytesIO(buf.tobytes()),
        mimetype=mime,
        as_attachment=True,
        download_name=f"doculens_{preset}{ext}",
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "1") == "1"
    print(f"DocuLens Flask API running at http://127.0.0.1:{port}")
    app.run(host="127.0.0.1", port=port, debug=debug, threaded=True)
