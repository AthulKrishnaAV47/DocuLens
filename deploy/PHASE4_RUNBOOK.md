# DocuLens — Phase 4 Cloud Deployment & Staging Verification Runbook

This runbook governs live Google Cloud + Firebase deployment once **D-01** is confirmed.
**Do not execute any deployment command until D-01 is explicitly approved.**

---

## 1. Required D-01 Inputs (Before Running Any Cloud Command)

1. **Firebase / GCP Project ID:** `<PROJECT_ID>` (e.g., `doculens-prod-xxxx`)
2. **Blaze Billing Plan:** Confirmed enabled on `<PROJECT_ID>` (required for Cloud Run & Cloud Scheduler)
3. **GCP Region:** `<REGION>` (e.g., `asia-south1`, `us-central1`, or `europe-west1`)
4. **Firebase Web App Config:** Public `VITE_FIREBASE_*` keys for `frontend/.env.production` (zero secrets)

---

## 2. Pre-Flight Configuration Updates (Before Executing Deploy)

1. Update [firebase.json](../firebase.json) line 14:
   - Replace `"REPLACE_WITH_CLOUD_RUN_REGION"` with `<REGION>`.
2. Update [storage-cors.json](../storage-cors.json):
   - Set exact production Hosting origins (`https://<PROJECT_ID>.web.app`, `https://<PROJECT_ID>.firebaseapp.com`, plus any custom domain).
3. Create `frontend/.env.production` (gitignored) from [frontend/.env.example](../frontend/.env.example):
   - Set `VITE_AUTH_PROVIDER=firebase`, `VITE_FIREBASE_USE_EMULATOR=false`, and the public Firebase Web App values.
4. Build the production frontend bundle (`Set-Location frontend; npm run build`).

---

## 3. Dry-Run & Live Execution Commands

Always preview in dry-run mode first (default):
```powershell
.\deploy\deploy_phase4.ps1 -ProjectId "<PROJECT_ID>" -Region "<REGION>"
```

When ready to execute live deployment:
```powershell
.\deploy\deploy_phase4.ps1 -ProjectId "<PROJECT_ID>" -Region "<REGION>" -Execute
```

---

## 4. Mandatory Phase 4 Staging Acceptance Gates (Before Production Cutover)

1. **Browser Authenticated `getBlob()` + CORS Verification:**
   - Sign in with real Google Account A in Chromium → upload document → confirm all stage previews and `final.png` load via `firebase/storage` `getBlob()` (`blob:` URLs, zero `getDownloadURL()`, zero CORS errors in DevTools).
2. **Two-Account Live Isolation Verification (D-09):**
   - Sign in with Google Account A and Google Account B in separate browser profiles → confirm Account B receives `403`/`404` on Account A's API job routes, Firestore documents, and Storage paths.
3. **Real GCS `if_generation_match=0` (`412 PreconditionFailed`) Verification:**
   - Verify duplicate create on the same object path against real GCS returns HTTP `412 PreconditionFailed`.
4. **36 MP + 1-Hour Cloud Run Jobs Soak Test:**
   - Upload a real `6000×6000` (36 MP) image → confirm `doculens-api` (`1 GiB`) returns `201` with zero OOM and `doculens-worker-job` (`4 GiB`, `2 vCPU`, `--task-timeout=3600s`) completes with peak RAM `< 4 GiB`.
   - Execute an instrumented > 35-minute soak test verifying uninterrupted `45s` Firestore lease heartbeats and clean completion past Cloud Tasks' 30-minute HTTP ceiling.

---

## 5. Safe Rollback Procedure

- **Immediate Frontend Rollback:** `firebase hosting:rollback --project <PROJECT_ID>`
- **Immediate API Rollback:** Route 100% traffic to the previous Cloud Run revision (`gcloud run services update-traffic doculens-api --to-revisions=<PREV_REVISION>=100 --region=<REGION>`).
- **Local OpenAuth Fallback:** Local development (`AUTH_MODE=openauth`, `DB_BACKEND=sqlite`, `STORAGE_BACKEND=local`) remains 100% intact with `backend/storage/doculens.db` (`3` rows) and all **23 orphaned folders** untouched.
