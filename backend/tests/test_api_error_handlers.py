"""
DocuLens — Backend API JSON Error Handler Tests (Phase 4).
Verifies consistent JSON error responses across 400, 401, 403, 404, 405, 413, and 500
for all /api/* routes while preserving non-API SPA behavior and hiding internal tracebacks.
"""
import importlib.util
import io
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = ROOT_DIR / "backend"
for p in (str(ROOT_DIR), str(BACKEND_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from auth_boundary import Principal  # noqa: E402


class TestApiErrorHandlers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("doculens_err_app", str(BACKEND_DIR / "app.py"))
        cls.backend_app = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.backend_app)

        # Register a test-only route that intentionally raises an unhandled exception
        @cls.backend_app.app.route("/api/_test_boom", methods=["GET"])
        def _test_boom():
            raise RuntimeError("sensitive internal detail: /secret/path/leak")

        cls.client = cls.backend_app.app.test_client()

    def test_404_unknown_api_route_returns_json(self):
        resp = self.client.get("/api/does_not_exist_xyz")
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp.mimetype, "application/json")
        body = resp.get_json()
        self.assertEqual(body["status"], 404)
        self.assertIn("not found", body["error"].lower())

    def test_405_wrong_method_returns_json(self):
        resp = self.client.post("/api/health")
        self.assertEqual(resp.status_code, 405)
        self.assertEqual(resp.mimetype, "application/json")
        body = resp.get_json()
        self.assertEqual(body["status"], 405)
        self.assertIn("not allowed", body["error"].lower())

    def test_401_unauthenticated_returns_json(self):
        with mock.patch.dict(os.environ, {"AUTH_ENABLED": "true", "AUTH_MODE": "openauth"}):
            resp = self.client.get("/api/jobs")
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.mimetype, "application/json")
        self.assertIn("error", resp.get_json())

    def test_403_csrf_origin_mismatch_returns_json(self):
        principal = Principal(
            user_id="google:test-1",
            auth_mode="openauth_google",
            is_authenticated=True,
            email="t@example.com",
            name="T",
            picture="",
            csrf_token="expected-token",
        )
        with mock.patch.object(self.backend_app, "resolve_principal", return_value=(principal, None)):
            resp = self.client.post(
                "/api/upload",
                headers={"Origin": "https://evil.example", "X-CSRF-Token": "wrong"},
            )
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.mimetype, "application/json")
        self.assertIn("error", resp.get_json())

    def test_400_missing_upload_file_returns_json(self):
        principal = Principal(
            user_id="google:test-2",
            auth_mode="firebase_google",
            is_authenticated=True,
            email="t@example.com",
            name="T",
            picture="",
            csrf_token="",
        )
        with mock.patch.object(self.backend_app, "resolve_principal", return_value=(principal, None)):
            resp = self.client.post("/api/upload", data={}, content_type="multipart/form-data")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.mimetype, "application/json")
        self.assertIn("error", resp.get_json())

    def test_413_payload_too_large_returns_json(self):
        principal = Principal(
            user_id="google:test-413",
            auth_mode="firebase_google",
            is_authenticated=True,
            email="t@example.com",
            name="T",
            picture="",
            csrf_token="",
        )
        prev_max = self.backend_app.app.config["MAX_CONTENT_LENGTH"]
        self.backend_app.app.config["MAX_CONTENT_LENGTH"] = 64
        try:
            with mock.patch.object(self.backend_app, "resolve_principal", return_value=(principal, None)):
                resp = self.client.post(
                    "/api/upload",
                    data={"file": (io.BytesIO(b"A" * 256), "big.png")},
                    content_type="multipart/form-data",
                )
            self.assertEqual(resp.status_code, 413)
            self.assertEqual(resp.mimetype, "application/json")
            self.assertIn("too large", resp.get_json()["error"].lower())
        finally:
            self.backend_app.app.config["MAX_CONTENT_LENGTH"] = prev_max

    def test_500_unhandled_api_exception_returns_safe_json_without_traceback(self):
        prev_prop = self.backend_app.app.config.get("PROPAGATE_EXCEPTIONS")
        self.backend_app.app.config["PROPAGATE_EXCEPTIONS"] = False
        try:
            resp = self.client.get("/api/_test_boom")
            self.assertEqual(resp.status_code, 500)
            self.assertEqual(resp.mimetype, "application/json")
            raw = resp.get_data(as_text=True)
            body = resp.get_json()
            self.assertEqual(body["status"], 500)
            self.assertNotIn("sensitive internal detail", raw)
            self.assertNotIn("Traceback", raw)
        finally:
            self.backend_app.app.config["PROPAGATE_EXCEPTIONS"] = prev_prop

    def test_non_api_root_remains_html(self):
        resp = self.client.get("/")
        try:
            self.assertEqual(resp.status_code, 200)
            self.assertIn("text/html", resp.content_type)
        finally:
            resp.close()


if __name__ == "__main__":
    unittest.main()
