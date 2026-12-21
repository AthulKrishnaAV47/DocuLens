#!/usr/bin/env bash
# DocuLens — Parameterized Phase 4 Google Cloud & Firebase Deployment Script (Linux / CI)
# Dry-run is the DEFAULT. Set EXECUTE=true to run against GCP/Firebase.
set -euo pipefail

PROJECT_ID="${1:-${FIREBASE_PROJECT_ID:-}}"
REGION="${2:-${CLOUD_RUN_REGION:-}}"
STORAGE_BUCKET="${FIREBASE_STORAGE_BUCKET:-${PROJECT_ID}.firebasestorage.app}"
MAX_CONCURRENT_JOBS="${MAX_CONCURRENT_WORKER_JOBS:-10}"
MAX_ACTIVE_PER_USER="${MAX_ACTIVE_JOBS_PER_USER:-3}"
EXECUTE="${EXECUTE:-false}"

if [[ -z "$PROJECT_ID" || -z "$REGION" ]]; then
  echo "Usage: $0 <PROJECT_ID> <REGION>  (set EXECUTE=true to apply; dry-run by default)" >&2
  exit 2
fi

API_IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/doculens/doculens-api:latest"
WORKER_IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/doculens/doculens-worker:latest"
API_SA="doculens-api-sa@${PROJECT_ID}.iam.gserviceaccount.com"
WORKER_SA="doculens-worker-sa@${PROJECT_ID}.iam.gserviceaccount.com"
RECONCILER_SA="doculens-reconciler-sa@${PROJECT_ID}.iam.gserviceaccount.com"

run_step() {
  local label="$1"
  shift
  echo ""
  echo "==> ${label}"
  if [[ "$EXECUTE" != "true" ]]; then
    echo "[DRY-RUN] $*"
  else
    echo "[EXEC] $*"
    "$@"
  fi
}

run_step "1. Set active gcloud project" \
  gcloud config set project "$PROJECT_ID"

run_step "2. Enable required Google Cloud APIs" \
  gcloud services enable \
    run.googleapis.com firestore.googleapis.com storage.googleapis.com \
    cloudscheduler.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com

run_step "3. Apply Firebase Storage CORS configuration" \
  gcloud storage buckets update "gs://${STORAGE_BUCKET}" --cors-file=storage-cors.json

run_step "4. Build & push API image" \
  gcloud builds submit --tag "$API_IMAGE" --file deploy/Dockerfile.api .

run_step "5. Build & push 1-Hour Worker & Reconciler image" \
  gcloud builds submit --tag "$WORKER_IMAGE" --file deploy/Dockerfile.worker .

run_step "6. Deploy 1-Hour Cloud Run Job worker (4 GiB, 2 vCPU, 3600s, max-retries=0)" \
  gcloud run jobs deploy doculens-worker-job \
    --image "$WORKER_IMAGE" --region "$REGION" --service-account "$WORKER_SA" \
    --memory 4Gi --cpu 2 --task-timeout 3600s --max-retries 0 \
    --set-env-vars "FIREBASE_PROJECT_ID=${PROJECT_ID},FIREBASE_STORAGE_BUCKET=${STORAGE_BUCKET},DB_BACKEND=firestore,STORAGE_BACKEND=firebase"

run_step "7. Deploy Reconciler Cloud Run Job (1 GiB, 1 vCPU, 300s)" \
  gcloud run jobs deploy doculens-reconciler-job \
    --image "$WORKER_IMAGE" --region "$REGION" --service-account "$RECONCILER_SA" \
    --memory 1Gi --cpu 1 --task-timeout 300s --max-retries 0 \
    --command python --args /app/backend/reconciler.py \
    --set-env-vars "FIREBASE_PROJECT_ID=${PROJECT_ID},FIREBASE_STORAGE_BUCKET=${STORAGE_BUCKET},CLOUD_RUN_REGION=${REGION},CLOUD_RUN_WORKER_JOB=doculens-worker-job,MAX_CONCURRENT_WORKER_JOBS=${MAX_CONCURRENT_JOBS}"

run_step "8. Deploy Cloud Run API Service (1 GiB, 1 vCPU, min-instances=0, 60s timeout)" \
  gcloud run deploy doculens-api \
    --image "$API_IMAGE" --region "$REGION" --service-account "$API_SA" \
    --memory 1Gi --cpu 1 --min-instances 0 --max-instances 10 --timeout 60s --allow-unauthenticated \
    --set-env-vars "AUTH_ENABLED=true,AUTH_MODE=firebase,DB_BACKEND=firestore,STORAGE_BACKEND=firebase,TASK_DISPATCH_MODE=cloud_run_jobs,FIREBASE_PROJECT_ID=${PROJECT_ID},FIREBASE_STORAGE_BUCKET=${STORAGE_BUCKET},CLOUD_RUN_REGION=${REGION},CLOUD_RUN_WORKER_JOB=doculens-worker-job,MAX_CONCURRENT_WORKER_JOBS=${MAX_CONCURRENT_JOBS},MAX_ACTIVE_JOBS_PER_USER=${MAX_ACTIVE_PER_USER}"

run_step "9. Deploy Firestore Rules, Indexes, Storage Rules & Hosting" \
  ./tests/emulator/node_modules/.bin/firebase deploy \
    --project "$PROJECT_ID" --only firestore:rules,firestore:indexes,storage,hosting
