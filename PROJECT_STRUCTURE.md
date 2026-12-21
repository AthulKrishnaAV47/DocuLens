# DocuLens — Project Structure

Overview of directories and key files in `C:\web development\doculens`.

```text
doculens/
├── app.py                        # [PROTECTED] Legacy standalone Streamlit application
├── detection.py                  # [PROTECTED] Document corner detection & perspective warp engine
├── dip_engine.py                 # [PROTECTED] Document enhancement engine (color_scan, bw_crisp, steps)
├── test_pipeline.py              # [PROTECTED] Root image-processing evaluation pipeline
├── image_extraction.py           # [PRESERVED] Standalone dataset download script (DocCornerDataset)
├── pyproject.toml                # [PRESERVED] Root Python project metadata & uv dependencies
├── requirements.txt              # Root engine Python requirements
├── uv.lock                       # [PRESERVED] uv lockfile for root environment
├── README.md                     # Brief project title and evaluation accuracy notes
├── firebase.json                 # Firebase configuration (hosting/emulators/rules)
├── firestore.indexes.json        # Firestore composite indexes
├── firestore.rules               # Firestore security rules
├── storage.rules                 # Firebase Storage security rules
├── storage-cors.json             # Cloud Storage CORS configuration
├── .dockerignore                 # Docker build ignore rules
├── .firebaserc.example           # Example Firebase project alias file
├── .gitignore                    # Git ignore rules
├── .nvmrc                        # Target Node.js version
├── .python-version               # Target Python version
├── .github/workflows/ci.yml      # GitHub Actions CI workflow
├── doculens_dataset/             # [DATA] 150 evaluation images + ground_truth.json
├── src/doculens/__init__.py      # [PRESERVED] Placeholder script target referenced by pyproject.toml
│
├── backend/                      # Flask REST API & cloud/local orchestration
│   ├── app.py                    # Main Flask server and route definitions
│   ├── auth_boundary.py          # Auth provider boundary (Firebase / OpenAuth)
│   ├── db.py                     # [PROTECTED] SQLite persistence layer
│   ├── firebase_client.py        # Firebase Admin SDK initialization
│   ├── firestore_db.py           # [PROTECTED] Firestore job/lease/outbox store
│   ├── job_manager.py            # Async/local job lifecycle manager
│   ├── pipeline_runner.py        # Stage execution runner wrapping detection.py & dip_engine.py
│   ├── reconciler.py             # Expired lease recovery & reconciliation
│   ├── storage_adapter.py        # Firebase Storage / local object adapter
│   ├── task_dispatcher.py        # Outbox dispatcher interface & implementations
│   ├── worker_job.py             # Standalone background worker entry point
│   ├── requirements.txt          # Backend Flask/Firebase dependencies
│   ├── .env / .env.example       # Backend environment variables (.env is gitignored)
│   ├── storage/                  # Local temporary job storage (gitignored)
│   ├── scripts/
│   │   └── migrate_sqlite_to_firebase.py
│   └── tests/
│       ├── test_api_error_handlers.py
│       ├── test_phase2_firebase_auth.py
│       ├── test_phase3_cloud_architecture.py
│       └── test_phase3_emulator_integration.py
│
├── frontend/                     # React 18 + Vite 6 web application
│   ├── index.html
│   ├── package.json              # Dependencies & npm scripts (dev, build, preview)
│   ├── package-lock.json
│   ├── vite.config.js
│   ├── .env.example
│   └── src/
│       ├── main.jsx              # App bootstrap & @fontsource font imports
│       ├── App.jsx               # Main application shell & auth/view orchestration
│       ├── components/           # 18 active UI components (OriginalImagePreview.jsx removed)
│       ├── hooks/
│       │   └── useAuthenticatedImage.js
│       ├── services/
│       │   ├── api.js            # Flask API client with auth header/CSRF handling
│       │   └── firebase.js       # Firebase Auth & Storage client integration
│       └── styles/               # base.css, components.css, layout.css, tokens.css, views.css
│
├── auth/                         # Separate Node.js OpenAuth Google OAuth service
│   ├── package.json              # Zero-dependency Node.js >=20 service
│   ├── .env / .env.example       # OpenAuth environment variables (.env is gitignored)
│   ├── src/
│   │   ├── config.js
│   │   ├── googleOAuth.js
│   │   ├── server.js
│   │   └── sessionStore.js
│   ├── storage/sessions.json     # Persisted OpenAuth session store (gitignored)
│   └── test/sessionStore.test.mjs
│
├── deploy/                       # Cloud Run / Phase 4 deployment artifacts
│   ├── Dockerfile.api
│   ├── Dockerfile.worker
│   ├── deploy_phase4.ps1
│   ├── deploy_phase4.sh
│   └── PHASE4_RUNBOOK.md
│
└── tests/emulator/               # Project-local Firebase Emulator test harness
    ├── package.json
    ├── package-lock.json
    ├── run_all.ps1
    └── test_rules_and_getblob.mjs
```
