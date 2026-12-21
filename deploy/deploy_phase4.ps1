<#
.SYNOPSIS
    DocuLens — Parameterized Phase 4 Google Cloud & Firebase Deployment Script.
.DESCRIPTION
    Dry-run is the DEFAULT. Pass -Execute to run commands against GCP/Firebase.
    Requires explicit -ProjectId and -Region (D-01 — never guesses project or region).
    Prerequisites on operator machine / CI: gcloud CLI, project-local firebase-tools, Blaze plan enabled.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$ProjectId,

    [Parameter(Mandatory = $true)]
    [string]$Region,

    [string]$StorageBucket = "",
    [int]$MaxConcurrentJobs = 10,
    [int]$MaxActiveJobsPerUser = 3,
    [switch]$Execute
)

$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($StorageBucket)) {
    $StorageBucket = "$ProjectId.firebasestorage.app"
}

$ApiImage = "$Region-docker.pkg.dev/$ProjectId/doculens/doculens-api:latest"
$WorkerImage = "$Region-docker.pkg.dev/$ProjectId/doculens/doculens-worker:latest"
$ApiSa = "doculens-api-sa@$ProjectId.iam.gserviceaccount.com"
$WorkerSa = "doculens-worker-sa@$ProjectId.iam.gserviceaccount.com"
$ReconcilerSa = "doculens-reconciler-sa@$ProjectId.iam.gserviceaccount.com"

function Invoke-Step {
    param([string]$Label, [string]$Command)
    Write-Host "`n==> $Label" -ForegroundColor Cyan
    if (-not $Execute) {
        Write-Host "[DRY-RUN] $Command" -ForegroundColor Yellow
        return
    }
    Write-Host "[EXEC] $Command" -ForegroundColor Green
    Invoke-Expression $Command
    if ($LASTEXITCODE -ne 0) {
        throw "Step failed ($LASTEXITCODE): $Label"
    }
}

Write-Host "DocuLens Phase 4 Deployment Plan" -ForegroundColor White
Write-Host "  ProjectId     : $ProjectId"
Write-Host "  Region        : $Region"
Write-Host "  StorageBucket : $StorageBucket"
Write-Host "  Mode          : $(if ($Execute) { 'LIVE EXECUTE' } else { 'DRY-RUN (no cloud changes)' })"

Invoke-Step "1. Set active gcloud project" `
    "gcloud config set project $ProjectId"

Invoke-Step "2. Enable required Google Cloud APIs" `
    "gcloud services enable run.googleapis.com firestore.googleapis.com storage.googleapis.com cloudscheduler.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com"

Invoke-Step "3. Create Artifact Registry Docker repository (idempotent)" `
    "gcloud artifacts repositories create doculens --repository-format=docker --location=$Region --description='DocuLens containers' || exit 0"

Invoke-Step "4. Create least-privilege service accounts (API, Worker, Reconciler)" `
    "gcloud iam service-accounts create doculens-api-sa --display-name='DocuLens API SA'; gcloud iam service-accounts create doculens-worker-sa --display-name='DocuLens Worker SA'; gcloud iam service-accounts create doculens-reconciler-sa --display-name='DocuLens Reconciler SA'"

Invoke-Step "5. Grant scoped IAM roles (Firestore, Storage, Cloud Run Jobs invoker)" `
    "gcloud projects add-iam-policy-binding $ProjectId --member='serviceAccount:$ApiSa' --role='roles/datastore.user'; gcloud projects add-iam-policy-binding $ProjectId --member='serviceAccount:$ApiSa' --role='roles/storage.objectAdmin'; gcloud projects add-iam-policy-binding $ProjectId --member='serviceAccount:$ApiSa' --role='roles/run.invoker'; gcloud projects add-iam-policy-binding $ProjectId --member='serviceAccount:$WorkerSa' --role='roles/datastore.user'; gcloud projects add-iam-policy-binding $ProjectId --member='serviceAccount:$WorkerSa' --role='roles/storage.objectAdmin'; gcloud projects add-iam-policy-binding $ProjectId --member='serviceAccount:$ReconcilerSa' --role='roles/datastore.user'; gcloud projects add-iam-policy-binding $ProjectId --member='serviceAccount:$ReconcilerSa' --role='roles/storage.objectAdmin'; gcloud projects add-iam-policy-binding $ProjectId --member='serviceAccount:$ReconcilerSa' --role='roles/run.invoker'"

Invoke-Step "6. Apply Firebase Storage CORS configuration (storage-cors.json)" `
    "gcloud storage buckets update gs://$StorageBucket --cors-file=storage-cors.json"

Invoke-Step "7. Build and push API image (deploy/Dockerfile.api)" `
    "gcloud builds submit --tag $ApiImage --file deploy/Dockerfile.api ."

Invoke-Step "8. Build and push 1-Hour Worker & Reconciler image (deploy/Dockerfile.worker)" `
    "gcloud builds submit --tag $WorkerImage --file deploy/Dockerfile.worker ."

Invoke-Step "9. Deploy 1-Hour Cloud Run Job worker (4 GiB, 2 vCPU, 3600s, max-retries=0)" `
    "gcloud run jobs deploy doculens-worker-job --image $WorkerImage --region $Region --service-account $WorkerSa --memory 4Gi --cpu 2 --task-timeout 3600s --max-retries 0 --set-env-vars FIREBASE_PROJECT_ID=$ProjectId,FIREBASE_STORAGE_BUCKET=$StorageBucket,DB_BACKEND=firestore,STORAGE_BACKEND=firebase"

Invoke-Step "10. Deploy Reconciler Cloud Run Job (1 GiB, 1 vCPU, 300s)" `
    "gcloud run jobs deploy doculens-reconciler-job --image $WorkerImage --region $Region --service-account $ReconcilerSa --memory 1Gi --cpu 1 --task-timeout 300s --max-retries 0 --command python --args /app/backend/reconciler.py --set-env-vars FIREBASE_PROJECT_ID=$ProjectId,FIREBASE_STORAGE_BUCKET=$StorageBucket,CLOUD_RUN_REGION=$Region,CLOUD_RUN_WORKER_JOB=doculens-worker-job,MAX_CONCURRENT_WORKER_JOBS=$MaxConcurrentJobs"

Invoke-Step "11. Schedule Reconciler Job every 2 minutes via Cloud Scheduler" `
    "gcloud scheduler jobs create http doculens-reconciler-schedule --location $Region --schedule '*/2 * * * *' --uri 'https://$Region-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/$ProjectId/jobs/doculens-reconciler-job:run' --http-method POST --oauth-service-account-email $ReconcilerSa"

Invoke-Step "12. Deploy Cloud Run API Service (1 GiB, 1 vCPU, min-instances=0, 60s timeout)" `
    "gcloud run deploy doculens-api --image $ApiImage --region $Region --service-account $ApiSa --memory 1Gi --cpu 1 --min-instances 0 --max-instances 10 --timeout 60s --allow-unauthenticated --set-env-vars AUTH_ENABLED=true,AUTH_MODE=firebase,DB_BACKEND=firestore,STORAGE_BACKEND=firebase,TASK_DISPATCH_MODE=cloud_run_jobs,FIREBASE_PROJECT_ID=$ProjectId,FIREBASE_STORAGE_BUCKET=$StorageBucket,CLOUD_RUN_REGION=$Region,CLOUD_RUN_WORKER_JOB=doculens-worker-job,MAX_CONCURRENT_WORKER_JOBS=$MaxConcurrentJobs,MAX_ACTIVE_JOBS_PER_USER=$MaxActiveJobsPerUser"

Invoke-Step "13. Deploy Firestore Rules, Firestore Indexes, Storage Rules & Firebase Hosting" `
    ".\tests\emulator\node_modules\.bin\firebase.cmd deploy --project $ProjectId --only firestore:rules,firestore:indexes,storage,hosting"

Write-Host "`nDone. $(if (-not $Execute) { 'Re-run with -Execute after confirming D-01 and Blaze billing.' })" -ForegroundColor Green
