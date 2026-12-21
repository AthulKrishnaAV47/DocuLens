# DocuLens — Project Summary

## Overview
**DocuLens** is an intelligent document analysis, corner detection, perspective correction, and enhancement platform. It combines a protected Python computer-vision engine with a Flask REST API, a React + Vite web application, an optional Node.js OpenAuth Google OAuth service, and Firebase (Auth, Firestore, Storage) cloud architecture support.

## Technologies Used
- **Image Processing Engine (Root):** Python (`>=3.12`), OpenCV (`opencv-python`), NumPy, SciPy, scikit-image, pytesseract
- **Legacy Standalone UI (Root, protected):** Streamlit (`app.py`)
- **Backend API (`backend/`):** Flask (`>=3.0.0`), Pillow (`>=10.0.0`), `firebase-admin>=6.5.0`, SQLite (`backend/db.py`), Firestore (`backend/firestore_db.py`)
- **Frontend (`frontend/`):** React `18.3.1`, Vite `6.0.7`, Firebase Web SDK `13.5.0`, `lucide-react`, `@fontsource/geist`, `@fontsource/jetbrains-mono`, `@fontsource/manrope`
- **Authentication Service (`auth/`):** Pure Node.js (`>=20.0.0`, zero external npm dependencies) implementing Google OAuth 2.0 + OIDC + PKCE with HMAC-signed cookies and CSRF protection
- **Deployment / CI:** Docker (`deploy/Dockerfile.api`, `deploy/Dockerfile.worker`), PowerShell/Bash Phase 4 deploy scripts (`deploy/`), GitHub Actions (`.github/workflows/ci.yml`), Firebase Hosting/Rules (`firebase.json`, `firestore.rules`, `storage.rules`, `firestore.indexes.json`, `storage-cors.json`)

## Architecture
1. **Frontend (`frontend/`)** renders the dashboard, login view, document upload/camera capture, 4-corner manual editor, processing pipeline, intermediate step gallery, side-by-side comparison, history, and settings.
2. **Backend (`backend/app.py`)** serves REST API endpoints (and optionally proxies `/auth/*` to the OpenAuth service). It validates uploads prior to decoding (including bomb protection), enforces authentication boundaries (`backend/auth_boundary.py`), dispatches processing jobs (`backend/job_manager.py`, `backend/task_dispatcher.py`, `backend/worker_job.py`), and persists job metadata in SQLite (`backend/db.py`) or Firestore (`backend/firestore_db.py`).
3. **Image-Processing Pipeline (Protected root files):**
   - `detection.py` — Multi-cue corner detection (GrabCut, masks, Hough line fitting), contour overlay, and perspective warping (`detect_corners`, `warp_from_corners`, `_draw_detected_contour`).
   - `dip_engine.py` — Illumination-normalized enhancement engine (`DocuLensEngine`, `process_scan`, including `return_steps` intermediate outputs).
   - `backend/pipeline_runner.py` — Orchestrates multi-stage execution and image analysis metrics.
4. **Authentication Flow:** Supports two modes configured via environment variables:
   - **Firebase Auth mode (`firebase`):** Frontend signs in with Google via Firebase Auth and attaches `Authorization: Bearer <ID token>`, verified server-side by `firebase-admin`.
   - **OpenAuth mode (`openauth`):** Separate Node.js service (`auth/src/server.js`) handles Google OAuth 2.0 + OIDC + PKCE, issues HMAC-signed HttpOnly cookies + CSRF tokens, and persists sessions in `auth/storage/sessions.json`.
5. **Storage Implementation:**
   - Local mode: job files under `backend/storage/` and metadata in SQLite (`backend/db.py`).
   - Cloud mode: private user-scoped objects in Firebase Storage (`backend/storage_adapter.py`, `storage.rules`) with rule-enforced client downloads via `getBlob()` and metadata/leases/outbox in Firestore (`backend/firestore_db.py`, `firestore.rules`).

## Actual Flask API Endpoints (`backend/app.py`)
- `GET /` — Root HTML entry point
- `GET, POST, OPTIONS /auth/<path:subpath>` — Proxy to OpenAuth service
- `GET /api/health` — Health check
- `GET /api/samples` — List available sample documents
- `GET /api/samples/<path:filename>` — Retrieve a sample document
- `POST, OPTIONS /api/upload` — Upload a document image for processing
- `GET /api/jobs` — List user jobs
- `DELETE, OPTIONS /api/jobs/<job_id>` — Delete a job
- `POST, OPTIONS /api/jobs/<job_id>/start` — Start job processing
- `GET /api/jobs/<job_id>/status` — Retrieve job status
- `GET /api/jobs/<job_id>/results` — Retrieve job stage results metadata
- `GET /api/jobs/<job_id>/results/<stage_id>` — Retrieve a stage image result
- `GET /api/jobs/<job_id>/download` — Download final processed output
- `POST, OPTIONS /api/detect` — Run corner detection
- `POST, OPTIONS /api/process` — Run synchronous processing pipeline
- `POST, OPTIONS /api/export` — Export processed output

## Security Features
- Fail-closed authentication verification across protected routes.
- Per-user data isolation for both SQLite/local and Firestore/Firebase Storage modes.
- Pre-decode image upload validation and decompression-bomb guards.
- JSON-only error handlers for `/api/*` routes that hide stack traces on `500` errors.
- HMAC-signed cookies, CSRF Origin/token checks, and ephemeral PKCE state in `auth/`.
- Lease fencing and outbox CAS safeguards for cloud worker reliability (`backend/reconciler.py`, `backend/task_dispatcher.py`).

## Known Limitations & Notes
- `frontend/package.json` currently has no `lint` script (only `dev`, `build`, and `preview`).
- `backend/tests/test_phase3_emulator_integration.py` and `tests/emulator/` require running Firebase emulators.
- Root `README.md` records evaluation accuracy progression (`74.00%` on 18/11/2026 → `90.67%` on 24/11/2026).
- `src/doculens/__init__.py`, `image_extraction.py`, `pyproject.toml` (`datasets`, `tesseract`), and `uv.lock` were intentionally preserved pending manual review.
