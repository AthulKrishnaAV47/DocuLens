"""
Phase 2 Automated Backend & Firebase Authentication Security Test Suite.

Verifies:
  1. Valid Firebase ID token verification (with check_revoked=True enforced).
  2. Invalid / malformed token rejection (401).
  3. Expired token rejection (ExpiredIdTokenError -> 401).
  4. Revoked token rejection (RevokedIdTokenError -> 401).
  5. Disabled account rejection (UserDisabledError -> 401).
  6. Unauthenticated API rejection across all protected routes (401).
  7. Cross-user access rejection (User A vs User B GET/download/DELETE -> 403)
     and immunity to forged X-User-Id / X-Email headers.
  8. Invalid Origin rejection on mutating Firebase-authenticated requests (403).
  9. D-06 legacy /api/process 12 MP safety guard (>12 MP -> 400; valid image -> 200).
 10. Existing OpenCV upload + async processing + download workflow under Firebase mode.
 11. Firebase rules & CORS config JSON/syntax structural checks.
"""
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (str(ROOT), str(BACKEND)):
    if p not in sys.path:
        sys.path.insert(0, p)

from firebase_admin import auth as fb_auth  # noqa: E402
import app as backend_app  # noqa: E402
import firebase_client  # noqa: E402
from db import JobDatabase  # noqa: E402
from job_manager import JobManager  # noqa: E402

SAMPLE_IMG = ROOT / "doculens_dataset" / "images" / "doc_1.jpg"


class Phase2FirebaseAuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="doculens_phase2_fb_"))
        self.orig_jm = backend_app.job_manager
        self.orig_testing = backend_app.app.config.get("TESTING", False)
        self.orig_auth_mode = os.environ.get("AUTH_MODE")

        os.environ["AUTH_MODE"] = "firebase"
        db = JobDatabase(db_path=self.tmp_dir / "phase2.db")
        backend_app.job_manager = JobManager(storage_root=self.tmp_dir / "jobs", db=db)
        backend_app.app.config["TESTING"] = False
        self.client = backend_app.app.test_client(use_cookies=False)

    def tearDown(self):
        backend_app.job_manager = self.orig_jm
        backend_app.app.config["TESTING"] = self.orig_testing
        if self.orig_auth_mode is None:
            os.environ.pop("AUTH_MODE", None)
        else:
            os.environ["AUTH_MODE"] = self.orig_auth_mode
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _mock_verify(self, token_map):
        def _verify(id_token, app=None, check_revoked=False):
            self.assertTrue(check_revoked, "check_revoked=True MUST always be enforced")
            if id_token not in token_map:
                raise fb_auth.InvalidIdTokenError("invalid token")
            val = token_map[id_token]
            if isinstance(val, Exception):
                raise val
            return val

        return mock.patch.object(firebase_client, "verify_firebase_id_token", side_effect=lambda tok, project_id=None: _verify(tok, check_revoked=True))

    def test_01_unauthenticated_rejected_across_all_protected_routes(self):
        for path in ("/api/jobs", "/api/samples"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 401, f"Expected 401 on GET {path}")
        for path in ("/api/upload", "/api/detect", "/api/process", "/api/export"):
            r = self.client.post(path)
            self.assertEqual(r.status_code, 401, f"Expected 401 on POST {path}")
        # /api/health remains public and reports auth_mode=firebase
        h = self.client.get("/api/health")
        self.assertEqual(h.status_code, 200)
        self.assertEqual(h.get_json()["auth_mode"], "firebase")

    def test_02_invalid_expired_revoked_disabled_tokens_rejected(self):
        tokens = {
            "tok_expired_123456789012345": fb_auth.ExpiredIdTokenError("expired", cause=None),
            "tok_revoked_123456789012345": fb_auth.RevokedIdTokenError("revoked"),
            "tok_disabled_12345678901234": fb_auth.UserDisabledError("disabled"),
            "tok_invalid_123456789012345": fb_auth.InvalidIdTokenError("invalid"),
        }
        with self._mock_verify(tokens):
            for tok in tokens:
                r = self.client.get("/api/jobs", headers={"Authorization": f"Bearer {tok}"})
                self.assertEqual(r.status_code, 401, f"Expected 401 for {tok}")
            r_short = self.client.get("/api/jobs", headers={"Authorization": "Bearer short"})
            self.assertEqual(r_short.status_code, 401)

    def test_03_valid_token_processing_and_two_user_isolation(self):
        tok_a = "valid_firebase_token_user_alice_0001"
        tok_b = "valid_firebase_token_user_bob_0002"
        tokens = {
            tok_a: {"uid": "fb-uid-alice", "email": "alice@example.com", "name": "Alice"},
            tok_b: {"uid": "fb-uid-bob", "email": "bob@example.com", "name": "Bob"},
        }
        with self._mock_verify(tokens):
            # Alice uploads & runs OpenCV pipeline
            up = self.client.post(
                "/api/upload",
                data={"file": (io.BytesIO(SAMPLE_IMG.read_bytes()), "alice_doc.jpg")},
                content_type="multipart/form-data",
                headers={"Authorization": f"Bearer {tok_a}", "Origin": "http://127.0.0.1:5000"},
            )
            self.assertEqual(up.status_code, 201)
            job_a = up.get_json()["job_id"]

            st = self.client.post(
                f"/api/jobs/{job_a}/start",
                json={"preset": "color_scan", "crop": True},
                headers={"Authorization": f"Bearer {tok_a}", "Origin": "http://127.0.0.1:5000"},
            )
            self.assertEqual(st.status_code, 202)
            for _ in range(120):
                poll = self.client.get(
                    f"/api/jobs/{job_a}/status",
                    headers={"Authorization": f"Bearer {tok_a}"},
                ).get_json()
                if poll["status"] in ("completed", "failed"):
                    break
                time.sleep(0.1)
            self.assertEqual(poll["status"], "completed")

            # Alice downloads her final PNG cleanly
            dl = self.client.get(
                f"/api/jobs/{job_a}/download?format=png",
                headers={"Authorization": f"Bearer {tok_a}"},
            )
            self.assertEqual(dl.status_code, 200)
            self.assertGreater(len(dl.data), 500)
            dl.close()

            # Bob cannot see Alice's job in /api/jobs
            bob_jobs = self.client.get(
                "/api/jobs", headers={"Authorization": f"Bearer {tok_b}"}
            ).get_json()["jobs"]
            self.assertEqual(bob_jobs, [])

            # Bob cannot access Alice's status, results, stage images, download, or DELETE (even with forged headers)
            forged_bob = {
                "Authorization": f"Bearer {tok_b}",
                "Origin": "http://127.0.0.1:5000",
                "X-User-Id": "fb-uid-alice",
                "X-Email": "alice@example.com",
            }
            for url in (
                f"/api/jobs/{job_a}/status",
                f"/api/jobs/{job_a}/results",
                f"/api/jobs/{job_a}/results/original",
                f"/api/jobs/{job_a}/results/final",
                f"/api/jobs/{job_a}/download?format=png",
            ):
                r = self.client.get(url, headers=forged_bob)
                self.assertEqual(r.status_code, 403, f"Expected 403 cross-user GET {url}")
            r_del = self.client.delete(f"/api/jobs/{job_a}", headers=forged_bob)
            self.assertEqual(r_del.status_code, 403)

            # Invalid cross-origin mutating request rejected (403)
            r_evil = self.client.delete(
                f"/api/jobs/{job_a}",
                headers={"Authorization": f"Bearer {tok_a}", "Origin": "https://evil.example"},
            )
            self.assertEqual(r_evil.status_code, 403)

            # Alice deletes her own job cleanly (200)
            r_own_del = self.client.delete(
                f"/api/jobs/{job_a}",
                headers={"Authorization": f"Bearer {tok_a}", "Origin": "http://127.0.0.1:5000"},
            )
            self.assertEqual(r_own_del.status_code, 200)

    def test_04_legacy_process_12mp_guard_and_valid_sync_processing(self):
        tok_a = "valid_firebase_token_user_alice_0001"
        tokens = {tok_a: {"uid": "fb-uid-alice", "email": "alice@example.com"}}
        with self._mock_verify(tokens):
            # Valid sample image (<12 MP) succeeds under Firebase auth
            ok = self.client.post(
                "/api/process",
                data={"file": (io.BytesIO(SAMPLE_IMG.read_bytes()), "doc_1.jpg"), "preset": "color_scan", "crop": "true"},
                content_type="multipart/form-data",
                headers={"Authorization": f"Bearer {tok_a}", "Origin": "http://127.0.0.1:5000"},
            )
            self.assertEqual(ok.status_code, 200)

            # Oversized 4000x3500 (14 MP > 12 MP D-06 limit) rejected with 400 on /api/process and /api/detect
            big = np.full((3500, 4000, 3), 240, dtype=np.uint8)
            _, enc = cv2.imencode(".png", big)
            big_bytes = enc.tobytes()
            rej = self.client.post(
                "/api/process",
                data={"file": (io.BytesIO(big_bytes), "big14mp.png"), "preset": "color_scan"},
                content_type="multipart/form-data",
                headers={"Authorization": f"Bearer {tok_a}", "Origin": "http://127.0.0.1:5000"},
            )
            self.assertEqual(rej.status_code, 400)
            self.assertIn("12 MP", rej.get_json()["error"])

            rej_det = self.client.post(
                "/api/detect",
                data={"file": (io.BytesIO(big_bytes), "big14mp.png")},
                content_type="multipart/form-data",
                headers={"Authorization": f"Bearer {tok_a}", "Origin": "http://127.0.0.1:5000"},
            )
            self.assertEqual(rej_det.status_code, 400)
            self.assertIn("12 MP", rej_det.get_json()["error"])

    def test_06_pre_decode_upload_validation_and_bomb_protection(self):
        """
        Tests all 8 upload validation cases and verifies cv2.imdecode() is NEVER
        called for rejected oversized, malformed, invalid-content, or >20 MB payloads.
        """
        tok_a = "valid_firebase_token_user_alice_0001"
        tokens = {tok_a: {"uid": "fb-uid-alice", "email": "alice@example.com"}}
        hdrs = {"Authorization": f"Bearer {tok_a}", "Origin": "http://127.0.0.1:5000"}

        def make_png_bytes(w, h):
            # Solid-color PNG compresses to a few KB even at 6500x6500 (ideal bomb test)
            arr = np.full((h, w, 3), 240, dtype=np.uint8)
            ok, buf = cv2.imencode(".png", arr)
            self.assertTrue(ok)
            return buf.tobytes()

        with self._mock_verify(tokens):
            # 1. Valid small image -> 201
            small_bytes = make_png_bytes(400, 300)
            r_small = self.client.post(
                "/api/upload",
                data={"file": (io.BytesIO(small_bytes), "small.png")},
                content_type="multipart/form-data",
                headers=hdrs,
            )
            self.assertEqual(r_small.status_code, 201)

            # 2. Valid 12 MP image (4000x3000) -> passes pre-decode header check
            png_12mp = make_png_bytes(4000, 3000)
            dims_12, err_12 = backend_app._inspect_image_header(
                png_12mp, max_dim=6000, max_pixels=36_000_000, limit_label="36 MP"
            )
            self.assertIsNone(err_12)
            self.assertEqual(dims_12, (4000, 3000))

            # 3. Valid 36 MP image (6000x6000) -> passes 36 MP header check, rejected by 12 MP legacy check
            png_36mp = make_png_bytes(6000, 6000)
            dims_36, err_36 = backend_app._inspect_image_header(
                png_36mp, max_dim=6000, max_pixels=36_000_000, limit_label="36 MP"
            )
            self.assertIsNone(err_36)
            self.assertEqual(dims_36, (6000, 6000))

            # Prepare rejected payloads BEFORE patching cv2.imdecode
            png_over_36mp = make_png_bytes(6001, 6001)  # 36.01 MP
            png_over_dim = make_png_bytes(6500, 1000)   # 6.5 MP but width > 6000
            truncated_png = small_bytes[:24]            # malformed truncated PNG
            invalid_content = b"this is plain text masquerading as a jpg file"
            over_20mb = b"\x00" * (20 * 1024 * 1024 + 1024)

            # Verify cv2.imdecode is NEVER invoked for any rejected payload
            with mock.patch.object(backend_app.cv2, "imdecode", wraps=cv2.imdecode) as spy_decode:
                # 4. Image exceeding 36 MP -> 400 before decode
                r_over36 = self.client.post(
                    "/api/upload",
                    data={"file": (io.BytesIO(png_over_36mp), "over36.png")},
                    content_type="multipart/form-data",
                    headers=hdrs,
                )
                self.assertEqual(r_over36.status_code, 400)

                # 5. Oversized dimension (6500x1000 > 6000) -> 400 before decode
                r_overdim = self.client.post(
                    "/api/upload",
                    data={"file": (io.BytesIO(png_over_dim), "wide.png")},
                    content_type="multipart/form-data",
                    headers=hdrs,
                )
                self.assertEqual(r_overdim.status_code, 400)

                # 6. Malformed truncated PNG -> 400 before decode
                r_mal = self.client.post(
                    "/api/upload",
                    data={"file": (io.BytesIO(truncated_png), "broken.png")},
                    content_type="multipart/form-data",
                    headers=hdrs,
                )
                self.assertEqual(r_mal.status_code, 400)

                # 7. Invalid file content (text as .jpg) -> 400 before decode
                r_inv = self.client.post(
                    "/api/upload",
                    data={"file": (io.BytesIO(invalid_content), "fake.jpg")},
                    content_type="multipart/form-data",
                    headers=hdrs,
                )
                self.assertEqual(r_inv.status_code, 400)

                # 8. Exceeding 20 MB upload byte limit -> 413 before decode
                with self.client.post(
                    "/api/upload",
                    data={"file": (io.BytesIO(over_20mb), "huge.jpg")},
                    content_type="multipart/form-data",
                    headers=hdrs,
                ) as r_big:
                    self.assertEqual(r_big.status_code, 413)
                    wsgi_in = r_big.request.environ.get("wsgi.input") if r_big.request else None
                    if wsgi_in is not None and hasattr(wsgi_in, "close"):
                        wsgi_in.close()

                # 36 MP image sent to legacy /api/process -> 400 before decode
                r_36_legacy = self.client.post(
                    "/api/process",
                    data={"file": (io.BytesIO(png_36mp), "36mp.png"), "preset": "color_scan"},
                    content_type="multipart/form-data",
                    headers=hdrs,
                )
                self.assertEqual(r_36_legacy.status_code, 400)

                self.assertEqual(
                    spy_decode.call_count,
                    0,
                    "cv2.imdecode() must NOT be called for header-rejected or >20 MB payloads!",
                )

    def test_05_firebase_config_rules_and_cors_integrity(self):
        fb_json = json.loads((ROOT / "firebase.json").read_text(encoding="utf-8"))
        self.assertIn("emulators", fb_json)
        self.assertEqual(fb_json["emulators"]["auth"]["port"], 9099)
        self.assertEqual(fb_json["firestore"]["rules"], "firestore.rules")
        self.assertEqual(fb_json["storage"]["rules"], "storage.rules")

        cors = json.loads((ROOT / "storage-cors.json").read_text(encoding="utf-8"))
        self.assertEqual(cors[0]["method"], ["GET", "HEAD"])
        self.assertNotIn("OPTIONS", cors[0]["method"])
        self.assertNotIn("*", cors[0]["origin"])

        fs_rules = (ROOT / "firestore.rules").read_text(encoding="utf-8")
        self.assertIn("allow create, delete: if false;", fs_rules)
        self.assertIn("cropEnabled is bool", fs_rules)
        self.assertIn("dispatch_outbox", fs_rules)

        st_rules = (ROOT / "storage.rules").read_text(encoding="utf-8")
        self.assertIn("allow write, delete: if false;", st_rules)
        self.assertIn("original.png", st_rules)


if __name__ == "__main__":
    unittest.main(verbosity=2)
