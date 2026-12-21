$ErrorActionPreference = "Stop"

Write-Output "=== [1/2] Running Firestore Rules, Storage Rules & Authenticated getBlob() Tests ==="
node tests/emulator/test_rules_and_getblob.mjs
$nodeExit = $LASTEXITCODE
Write-Output "NODE_RULES_EXIT=$nodeExit"

Write-Output ""
Write-Output "=== [2/2] Running Python Auth, Firestore Tx, Storage, Worker Subprocess & Recovery Emulator Tests ==="
$env:FIREBASE_PROJECT_ID = "demo-doculens"
$env:GOOGLE_CLOUD_PROJECT = "demo-doculens"
$env:FIREBASE_AUTH_EMULATOR_HOST = "127.0.0.1:9099"
$env:FIRESTORE_EMULATOR_HOST = "127.0.0.1:8080"
$env:STORAGE_EMULATOR_HOST = "http://127.0.0.1:9199"

python -W error::ResourceWarning -m unittest backend/tests/test_phase3_emulator_integration.py -v
$pyExit = $LASTEXITCODE
Write-Output "PYTHON_EMULATOR_EXIT=$pyExit"

if ($nodeExit -ne 0 -or $pyExit -ne 0) {
    exit 1
}
exit 0
