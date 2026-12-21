# DocuLens — Local Setup Guide (Windows 11 PowerShell)

Steps to clone, configure, install dependencies, and run DocuLens on another Windows 11 computer.

## Prerequisites
- **Python:** **`3.12`** (primary version per `.python-version`, `deploy/Dockerfile.api`, and `deploy/Dockerfile.worker`; `pyproject.toml` requires `>=3.12`).
- **Node.js:** **`24.12.0`** (recommended version per `.nvmrc` and `.github/workflows/ci.yml`; avoids `EBADENGINE` warnings from `@firebase/*` packages). The OpenAuth service (`auth/`) itself supports Node `>=20.0.0`.
- **Java:** **`21`** (Temurin / OpenJDK 21) — required **only** for running the local Firebase Firestore & Storage Emulator Suite tests.
- **Git**

## 1. Clone the Repository
```powershell
git clone <your-repo-url> doculens
Set-Location .\doculens
```

## 2. Configure Environment Files
Copy the template environment files and populate your local values (**never commit `.env` or `.env.local` files**):

```powershell
Copy-Item backend\.env.example backend\.env
Copy-Item auth\.env.example auth\.env
Copy-Item frontend\.env.example frontend\.env.local
```

> **Note on `.env` loading:** `backend/auth_boundary.py` automatically reads `backend/.env` (and root `.env`), and `auth/src/config.js` automatically reads `auth/.env` (and root `.env`). However, `backend/app.py` reads `PORT` and `FLASK_DEBUG` directly from process environment variables — set `$env:PORT` in PowerShell if overriding the default port `5000`.

## 3. Google OAuth Configuration
DocuLens supports two authentication modes:

### Option A — Firebase Auth Mode (`AUTH_MODE=firebase`)
1. In Firebase Console, enable **Google** as a sign-in provider under **Authentication → Sign-in method**.
2. Register a Web App and copy the public `VITE_FIREBASE_*` values into `frontend/.env.local`.
3. Set `VITE_AUTH_PROVIDER=firebase` in `frontend/.env.local` and `AUTH_MODE=firebase` + `FIREBASE_PROJECT_ID=<your-project-id>` in `backend/.env`.
4. For local non-emulator testing, point `GOOGLE_APPLICATION_CREDENTIALS` in `backend/.env` to a gitignored service-account JSON file (never place Admin SDK keys in `frontend/`).

### Option B — Local OpenAuth Mode (`AUTH_MODE=openauth`, default transition)
1. In Google Cloud Console, create an **OAuth 2.0 Web Application** credential.
2. Add the authorized redirect URI: `http://127.0.0.1:5000/auth/google/callback` (matching `<APP_BASE_URL>/auth/google/callback`).
3. Fill `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in `auth/.env`.
4. Generate strong random hex secrets for `AUTH_SESSION_SECRET` and `AUTH_INTERNAL_SECRET`:
   ```powershell
   node -e "console.log(require('crypto').randomBytes(32).toString('hex'))"
   ```
5. Ensure **`AUTH_INTERNAL_SECRET`** matches identically in both `auth/.env` and `backend/.env`.

## 4. Database & Storage Configuration
- **Local mode (default):** Set `DB_BACKEND=sqlite`, `STORAGE_BACKEND=local`, and `TASK_DISPATCH_MODE=local` in `backend/.env`. Job metadata persists in SQLite (`backend/db.py`) and files are written under `backend/storage/`.
- **Firebase / Cloud mode:** Set `DB_BACKEND=firestore`, `STORAGE_BACKEND=firebase`, `FIREBASE_STORAGE_BUCKET=<project-id>.firebasestorage.app`, and `TASK_DISPATCH_MODE=cloud_run_jobs` (plus `CLOUD_RUN_REGION` and `CLOUD_RUN_WORKER_JOB`). If using `.firebaserc`, copy `.firebaserc.example` to `.firebaserc` first.

## 5. Install Dependencies

**Python backend & root engine:**
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\pip.exe install -r backend\requirements.txt
```

**Frontend (React + Vite):**
```powershell
Set-Location frontend
npm ci
Set-Location ..
```

*(The OpenAuth service under `auth/` has zero external npm dependencies.)*

## 6. Start Services (Separate PowerShell Terminals)

**Terminal 1 — Flask Backend (`http://127.0.0.1:5000`):**
```powershell
Set-Location 'C:\path\to\doculens'
.\.venv\Scripts\python.exe backend\app.py
```

**Terminal 2 — OpenAuth Service (`http://127.0.0.1:4000`, when `AUTH_MODE=openauth`):**
```powershell
Set-Location 'C:\path\to\doculens\auth'
npm start
```

**Terminal 3 — React + Vite Frontend (`http://127.0.0.1:5173`):**
```powershell
Set-Location 'C:\path\to\doculens\frontend'
npm run dev
```

*(Optional Vite proxy overrides in `frontend/.env.local`: `VITE_BACKEND_PROXY_TARGET` defaults to `http://127.0.0.1:5000`; `VITE_AUTH_PROXY_TARGET` defaults to `http://127.0.0.1:4000`.)*

*(Optional)* Legacy standalone Streamlit app:
```powershell
.\.venv\Scripts\streamlit.exe run app.py
```

## 7. Run Tests & Production Build

**Backend unit tests:**
```powershell
.\.venv\Scripts\python.exe -m unittest backend/tests/test_api_error_handlers.py backend/tests/test_phase2_firebase_auth.py backend/tests/test_phase3_cloud_architecture.py -v
```

**OpenAuth service tests:**
```powershell
Set-Location auth
node --test test/sessionStore.test.mjs
Set-Location ..
```

**Frontend production build:**
```powershell
Set-Location frontend
npm run build
Set-Location ..
```

**Firebase Emulator integration tests (requires Java 21):**
```powershell
.\tests\emulator\run_all.ps1
```
