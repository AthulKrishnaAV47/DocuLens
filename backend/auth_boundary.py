import hmac
import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from flask import current_app, g, request

logger = logging.getLogger(__name__)

BACKEND_ROOT = Path(__file__).resolve().parent
REPO_ROOT = BACKEND_ROOT.parent


def _parse_env_file(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    out: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
            v = v[1:-1]
        if k:
            out[k] = v
    return out


def _get_env(key: str, default: str = "") -> str:
    val = os.environ.get(key)
    if val is not None and val != "":
        return val
    # Check backend/.env then repo .env
    for env_path in (BACKEND_ROOT / ".env", REPO_ROOT / ".env"):
        file_vals = _parse_env_file(env_path)
        if key in file_vals and file_vals[key] != "":
            return file_vals[key]
    return default


def get_auth_mode() -> str:
    """
    Controlled authentication provider feature flag:
    - 'openauth' (default during transition): verifies HttpOnly cookie via Node.js OpenAuth.
    - 'firebase': verifies Authorization: Bearer <id_token> via Firebase Admin SDK.
    """
    mode = _get_env("AUTH_MODE", "openauth").strip().lower()
    return "firebase" if mode == "firebase" else "openauth"


def get_firebase_project_id() -> str:
    return _get_env("FIREBASE_PROJECT_ID", _get_env("GOOGLE_CLOUD_PROJECT", "")).strip()


def get_openauth_url() -> str:
    return _get_env("OPENAUTH_URL", "http://127.0.0.1:4000").rstrip("/")


def get_internal_secret() -> str:
    return _get_env("AUTH_INTERNAL_SECRET", "")


def is_auth_enabled() -> bool:
    raw = _get_env("AUTH_ENABLED", "true").strip().lower()
    return raw not in ("0", "false", "no", "off")


def get_allowed_origins() -> set[str]:
    raw = _get_env(
        "ALLOWED_ORIGINS",
        "http://127.0.0.1:5000,http://localhost:5000,http://127.0.0.1:5050,http://127.0.0.1:5173,http://localhost:5173",
    )
    return {
        item.strip().rstrip("/")
        for item in raw.split(",")
        if item.strip()
    }


@dataclass(frozen=True)
class Principal:
    """
    Verified authenticated principal established by either Firebase Admin SDK
    (`auth_mode="firebase_google"`) or OpenAuth (`auth_mode="openauth_google"`).
    Never populated from frontend-supplied user IDs, emails, or identity headers.
    """

    user_id: str
    auth_mode: str  # "firebase_google" | "openauth_google" | "test_principal"
    is_authenticated: bool
    email: str = ""
    name: str = ""
    picture: str = ""
    csrf_token: str = ""


def _verify_bearer_with_firebase(req) -> tuple[Principal | None, tuple[str, int] | None]:
    """
    Verifies Authorization: Bearer <Firebase ID Token> via Firebase Admin SDK
    with check_revoked=True. Rejects missing, malformed, expired, revoked,
    or disabled accounts with 401 Unauthorized.
    """
    auth_header = (req.headers.get("Authorization") or "").strip()
    if not auth_header.startswith("Bearer "):
        return None, ("Authentication required. Missing Bearer token.", 401)

    token = auth_header[7:].strip()
    if not token or len(token) < 20:
        return None, ("Invalid authentication token.", 401)

    try:
        from firebase_admin import auth as fb_auth
        from firebase_client import verify_firebase_id_token
    except ImportError:
        logger.error("firebase-admin package is not installed.")
        return None, ("Firebase authentication backend is not available.", 503)

    try:
        decoded = verify_firebase_id_token(token, project_id=get_firebase_project_id() or None)
    except fb_auth.ExpiredIdTokenError:
        return None, ("Authentication token has expired. Please sign in again.", 401)
    except fb_auth.RevokedIdTokenError:
        return None, ("Authentication session has been revoked. Please sign in again.", 401)
    except fb_auth.UserDisabledError:
        return None, ("This account has been disabled.", 401)
    except (fb_auth.InvalidIdTokenError, ValueError):
        return None, ("Invalid authentication token.", 401)
    except Exception as exc:
        logger.warning("Firebase ID token verification failed: %s", type(exc).__name__)
        return None, ("Authentication verification failed.", 401)

    uid = str(decoded.get("uid") or decoded.get("sub") or "").strip()
    if not uid:
        return None, ("Verified token is missing user identity.", 401)

    return (
        Principal(
            user_id=uid,
            auth_mode="firebase_google",
            is_authenticated=True,
            email=str(decoded.get("email") or ""),
            name=str(decoded.get("name") or decoded.get("email") or "Google User"),
            picture=str(decoded.get("picture") or ""),
            csrf_token="",
        ),
        None,
    )


def _verify_cookie_with_openauth(cookie_header: str) -> tuple[Principal | None, tuple[str, int] | None]:
    """
    Calls the separate Node.js OpenAuth service's internal session verification endpoint
    using the shared AUTH_INTERNAL_SECRET header (preserved during Phase 2 transition).
    """
    if not cookie_header or "doculens_sid=" not in cookie_header:
        return None, ("Authentication required. Please sign in with Google.", 401)

    internal_secret = get_internal_secret()
    if not internal_secret:
        logger.error("AUTH_INTERNAL_SECRET is not configured on the Flask backend.")
        return None, ("Authentication service misconfigured on server.", 503)

    verify_url = f"{get_openauth_url()}/internal/verify-session"
    req = urllib.request.Request(
        verify_url,
        method="GET",
        headers={
            "X-Internal-Auth": internal_secret,
            "X-Session-Cookie": cookie_header,
            "Accept": "application/json",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            return None, ("Session invalid or expired. Please sign in again.", 401)
        logger.warning("OpenAuth verify-session returned HTTP %s", exc.code)
        return None, ("Authentication verification failed.", 401)
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        logger.error("Could not reach OpenAuth service at %s: %s", verify_url, exc)
        return None, ("Authentication service is temporarily unavailable.", 503)

    if not data.get("valid") or not isinstance(data.get("user"), dict):
        return None, ("Session invalid or expired. Please sign in again.", 401)

    user = data["user"]
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return None, ("Authenticated identity missing user ID.", 401)

    return (
        Principal(
            user_id=user_id,
            auth_mode="openauth_google",
            is_authenticated=True,
            email=str(user.get("email") or ""),
            name=str(user.get("name") or ""),
            picture=str(user.get("picture") or ""),
            csrf_token=str(data.get("csrf_token") or ""),
        ),
        None,
    )


def resolve_principal(req=None) -> tuple[Principal | None, tuple[str, int] | None]:
    """
    Establishes the verified authenticated principal for the current Flask request.
    - Stage D local-development loopback fallback remains DISABLED.
    - Never trusts frontend-supplied user IDs, email addresses, or identity headers.
    - Switches cleanly between Firebase Admin SDK (`AUTH_MODE=firebase`) and
      Node.js OpenAuth (`AUTH_MODE=openauth`).
    """
    req = req or request

    # 1. Request-scoped cache (already verified during this request)
    cached = getattr(g, "authenticated_principal", None)
    if isinstance(cached, Principal) and cached.is_authenticated:
        return cached, None

    # 2. Automated test hook (ONLY when Flask TESTING=True)
    if current_app.config.get("TESTING"):
        if getattr(g, "force_unauthenticated", False):
            return None, ("Authentication required.", 401)
        test_principal = getattr(g, "test_principal", None)
        if isinstance(test_principal, Principal):
            g.authenticated_principal = test_principal
            return test_principal, None

    # 2b. Local dev bypass when AUTH_ENABLED=false (never active during TESTING)
    if not current_app.config.get("TESTING") and not is_auth_enabled():
        dev_principal = Principal(
            user_id="local-dev",
            auth_mode="local_dev",
            is_authenticated=True,
            email="local@doculens.dev",
            name="Local Developer",
        )
        g.authenticated_principal = dev_principal
        return dev_principal, None

    # 3. Provider dispatch via AUTH_MODE feature flag
    if get_auth_mode() == "firebase":
        principal, err = _verify_bearer_with_firebase(req)
    else:
        principal, err = _verify_cookie_with_openauth(req.headers.get("Cookie", ""))

    if err:
        return None, err

    g.authenticated_principal = principal
    return principal, None


def is_request_origin_allowed(req=None) -> bool:
    """Validates Origin (or Referer origin) against the explicit ALLOWED_ORIGINS allowlist."""
    req = req or request
    allowed = get_allowed_origins()
    origin = (req.headers.get("Origin") or "").strip().rstrip("/")
    if origin:
        return origin in allowed
    referer = (req.headers.get("Referer") or "").strip()
    if referer:
        parsed = urllib.parse.urlparse(referer)
        if parsed.scheme and parsed.netloc:
            ref_origin = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
            return ref_origin in allowed
    return False


def enforce_csrf_and_origin(principal: Principal | None, req=None) -> tuple[str, int] | None:
    """
    Protects all state-changing operations (POST, DELETE, PUT, PATCH):
    - In OpenAuth (cookie) mode: requires allowed Origin/Referer AND matching X-CSRF-Token.
    - In Firebase (Bearer ID token) mode: Bearer tokens are not ambiently attached by browsers
      (immune to cookie CSRF); enforces allowed Origin/Referer when present as defense-in-depth.
    """
    req = req or request
    if principal is None or not principal.is_authenticated:
        return ("Authentication required.", 401)

    if principal.auth_mode == "local_dev" and not is_auth_enabled():
        return None

    if principal.auth_mode == "firebase_google":
        origin = (req.headers.get("Origin") or "").strip()
        referer = (req.headers.get("Referer") or "").strip()
        if (origin or referer) and not is_request_origin_allowed(req):
            return ("Forbidden: invalid request origin.", 403)
        return None

    if not is_request_origin_allowed(req):
        return ("Forbidden: invalid or missing request origin.", 403)

    expected = principal.csrf_token or ""
    provided = (req.headers.get("X-CSRF-Token") or "").strip()
    if not expected or not provided or not hmac.compare_digest(provided, expected):
        return ("Forbidden: invalid or missing CSRF token.", 403)

    return None


def authorize_job_access(principal: Principal | None, job: dict | None) -> tuple[str, int] | None:
    """
    Enforces strict owner_id isolation for reading, starting, or downloading a job.
    Compensates for Admin SDK bypassing Firebase Security Rules.
    """
    if principal is None or not principal.is_authenticated:
        return ("Authentication required.", 401)

    if principal.auth_mode == "local_dev" and not is_auth_enabled():
        return None
    if job is None:
        return ("Processing job not found.", 404)
    if job.get("owner_id") != principal.user_id:
        return ("You do not have permission to access this processing record.", 403)
    return None


def authorize_job_delete(
    principal: Principal | None, job: dict | None, req=None
) -> tuple[str, int] | None:
    """
    Enforces authentication, origin/CSRF validation, and strict owner_id isolation
    for DELETE /api/jobs/<job_id>.
    """
    req = req or request
    if principal is None or not principal.is_authenticated:
        return ("Authentication required to delete processing records.", 401)

    csrf_err = enforce_csrf_and_origin(principal, req)
    if csrf_err:
        return csrf_err

    if job is None:
        return ("Processing job not found.", 404)

    if job.get("owner_id") != principal.user_id:
        return ("You do not have permission to delete this processing record.", 403)

    return None
