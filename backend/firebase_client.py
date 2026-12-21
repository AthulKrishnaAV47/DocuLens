import logging
import os
import threading

logger = logging.getLogger(__name__)

_init_lock = threading.Lock()
_initialized = False


def get_firebase_app(project_id: str | None = None):
    """
    Lazily initializes and returns the default Firebase Admin SDK app.
    - Supports Firebase Auth Emulator (`FIREBASE_AUTH_EMULATOR_HOST`) with zero key files.
    - Supports Cloud Run Application Default Credentials (ADC) in production.
    - Supports local service-account JSON via `GOOGLE_APPLICATION_CREDENTIALS` (Git-ignored).
    Never logs or exposes private key contents.
    """
    global _initialized
    import firebase_admin
    from firebase_admin import credentials

    with _init_lock:
        if _initialized and firebase_admin._apps:
            return firebase_admin.get_app()

        if firebase_admin._apps:
            _initialized = True
            return firebase_admin.get_app()

        resolved_project = (
            project_id
            or os.environ.get("FIREBASE_PROJECT_ID")
            or os.environ.get("GOOGLE_CLOUD_PROJECT")
            or ""
        ).strip()

        options = {}
        if resolved_project:
            options["projectId"] = resolved_project

        cred_path = (os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") or "").strip()
        emulator_host = (os.environ.get("FIREBASE_AUTH_EMULATOR_HOST") or "").strip()

        if cred_path and os.path.isfile(cred_path) and not emulator_host:
            cred = credentials.Certificate(cred_path)
            app = firebase_admin.initialize_app(cred, options=options or None)
        else:
            # Uses ADC on Cloud Run or anonymous emulator client when FIREBASE_AUTH_EMULATOR_HOST is set
            app = firebase_admin.initialize_app(options=options or None)

        _initialized = True
        logger.info(
            "Firebase Admin SDK initialized (emulator=%s, project_configured=%s)",
            bool(emulator_host),
            bool(resolved_project),
        )
        return app


def verify_firebase_id_token(id_token: str, project_id: str | None = None) -> dict:
    """
    Verifies a Firebase ID token using Firebase Admin SDK with `check_revoked=True`.
    Raises firebase_admin.auth.* exceptions on invalid, expired, revoked, or disabled accounts.
    """
    from firebase_admin import auth as fb_auth

    app = get_firebase_app(project_id=project_id)
    return fb_auth.verify_id_token(id_token, app=app, check_revoked=True)
