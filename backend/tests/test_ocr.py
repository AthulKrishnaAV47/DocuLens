"""
Automated OCR Unit & API Test Suite for DocuLens.

Verifies:
  1. Successful OCR text extraction, confidence filtering (>= 55), and line reconstruction.
  2. Missing Tesseract executable raises OcrUnavailableError and returns HTTP 503 on /api/jobs/<id>/ocr.
  3. Empty / unreadable documents return empty text (HTTP 200, 0 words) safely.
  4. API auth (401), ownership (403), invalid ID (400), incomplete job (409), and runtime failure (500).
  5. Orientation detection and searchable PDF export log warnings and fall back gracefully without crashing.
"""
import io
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
import pytesseract

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (str(ROOT), str(BACKEND)):
    if p not in sys.path:
        sys.path.insert(0, p)

import app as backend_app  # noqa: E402
import dip_engine  # noqa: E402
from auth_boundary import Principal  # noqa: E402
from db import JobDatabase  # noqa: E402
from dip_engine import DocuLensEngine, OcrUnavailableError  # noqa: E402
from flask import g  # noqa: E402
from job_manager import JobManager  # noqa: E402


class TestDocuLensOcr(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="doculens_ocr_test_"))
        self.orig_jm = backend_app.job_manager
        self.orig_testing = backend_app.app.config.get("TESTING", False)
        self.orig_auth_mode = os.environ.get("AUTH_MODE")

        os.environ["AUTH_MODE"] = "firebase"
        db = JobDatabase(db_path=self.tmp_dir / "ocr_test.db")
        self.jm = JobManager(storage_root=self.tmp_dir / "jobs", db=db)
        backend_app.job_manager = self.jm
        backend_app.app.config["TESTING"] = True
        self.client = backend_app.app.test_client()
        self.engine = DocuLensEngine()

        # Create a sample completed job with a real PNG on disk
        self.sample_img = np.full((240, 360, 3), 255, dtype=np.uint8)
        cv2.putText(
            self.sample_img, "DocuLens OCR", (20, 120),
            cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 2,
        )
        snap, job_dir = self.jm.create_job(
            original_filename="ocr_sample.png",
            file_size=1024,
            width=360,
            height=240,
            channels=3,
            auto_corners=[[0, 0], [359, 0], [359, 239], [0, 239]],
            auto_detected=True,
            detect_elapsed_ms=5.0,
            initial_analysis={},
            owner_id="user-ocr-owner",
        )
        self.job_id = snap["job_id"]
        cv2.imwrite(str(job_dir / "original.png"), self.sample_img)
        cv2.imwrite(str(job_dir / "final.png"), self.sample_img)
        self.jm.register_stage_file(self.job_id, "original", "original.png")
        self.jm.register_stage_file(self.job_id, "final", "final.png")
        self.jm.mark_completed(
            self.job_id,
            cropped=False,
            final_dimensions={"width": 360, "height": 240},
            final_analysis={},
            processing_elapsed_ms=12.0,
        )

        # Create an incomplete (uploaded-only) job for 409 testing
        snap_inc, _ = self.jm.create_job(
            original_filename="incomplete.png",
            file_size=512,
            width=360,
            height=240,
            channels=3,
            auto_corners=[[0, 0], [359, 0], [359, 239], [0, 239]],
            auto_detected=True,
            detect_elapsed_ms=2.0,
            initial_analysis={},
            owner_id="user-ocr-owner",
        )
        self.incomplete_job_id = snap_inc["job_id"]

    def tearDown(self):
        backend_app.job_manager = self.orig_jm
        backend_app.app.config["TESTING"] = self.orig_testing
        if self.orig_auth_mode is None:
            os.environ.pop("AUTH_MODE", None)
        else:
            os.environ["AUTH_MODE"] = self.orig_auth_mode
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _get_as_user(self, path: str, user_id: str | None):
        with backend_app.app.test_request_context(path):
            pass

        def _set_principal():
            if user_id is None:
                g.force_unauthenticated = True
            else:
                g.test_principal = Principal(
                    user_id=user_id,
                    auth_mode="firebase_google",
                    is_authenticated=True,
                )

        # Temporarily attach before_request hook for this single request
        backend_app.app.before_request_funcs.setdefault(None, []).append(_set_principal)
        try:
            return self.client.get(path)
        finally:
            backend_app.app.before_request_funcs[None].remove(_set_principal)

    def test_01_successful_ocr_extraction_and_confidence_filtering(self):
        fake_data = {
            "block_num": [1, 1, 1, 1, 1],
            "par_num": [1, 1, 1, 1, 1],
            "line_num": [1, 1, 1, 2, 2],
            "text": ["Invoice", "Total:", "noise", "$42.50", ""],
            "conf": ["92", "88", "30", "95", "-1"],
        }
        with mock.patch.object(pytesseract, "image_to_data", return_value=fake_data):
            text = self.engine.extract_ocr_text(self.sample_img)
            self.assertEqual(text, "Invoice Total:\n$42.50")

            resp = self._get_as_user(f"/api/jobs/{self.job_id}/ocr", "user-ocr-owner")
            self.assertEqual(resp.status_code, 200)
            payload = resp.get_json()
            self.assertEqual(payload["job_id"], self.job_id)
            self.assertEqual(payload["text"], "Invoice Total:\n$42.50")
            self.assertEqual(payload["word_count"], 3)
            self.assertEqual(payload["char_count"], len("Invoice Total:\n$42.50"))

    def test_02_missing_tesseract_raises_error_and_returns_503(self):
        with mock.patch.object(
            pytesseract,
            "image_to_data",
            side_effect=pytesseract.TesseractNotFoundError(),
        ):
            with self.assertRaises(OcrUnavailableError):
                self.engine.extract_ocr_text(self.sample_img)

            resp = self._get_as_user(f"/api/jobs/{self.job_id}/ocr", "user-ocr-owner")
            self.assertEqual(resp.status_code, 503)
            payload = resp.get_json()
            self.assertEqual(payload.get("code"), "ocr_unavailable")
            self.assertIn("Tesseract OCR", payload.get("error", ""))

    def test_03_empty_or_unreadable_document_returns_empty_text(self):
        # None / empty ndarray handled safely without calling Tesseract
        self.assertEqual(self.engine.extract_ocr_text(None), "")
        self.assertEqual(self.engine.extract_ocr_text(np.array([], dtype=np.uint8)), "")

        # Blank document where Tesseract finds only low-confidence noise
        blank_data = {
            "block_num": [1, 1],
            "par_num": [1, 1],
            "line_num": [1, 1],
            "text": ["", "???"],
            "conf": ["-1", "12.5"],
        }
        with mock.patch.object(pytesseract, "image_to_data", return_value=blank_data):
            resp = self._get_as_user(f"/api/jobs/{self.job_id}/ocr", "user-ocr-owner")
            self.assertEqual(resp.status_code, 200)
            payload = resp.get_json()
            self.assertEqual(payload["text"], "")
            self.assertEqual(payload["word_count"], 0)
            self.assertEqual(payload["char_count"], 0)

    def test_04_api_error_and_auth_responses(self):
        # Unauthenticated -> 401
        r_unauth = self._get_as_user(f"/api/jobs/{self.job_id}/ocr", None)
        self.assertEqual(r_unauth.status_code, 401)

        # Different user -> 403
        r_other = self._get_as_user(f"/api/jobs/{self.job_id}/ocr", "other-user")
        self.assertEqual(r_other.status_code, 403)

        # Invalid job ID -> 400
        r_bad = self._get_as_user("/api/jobs/not-a-valid-id!!/ocr", "user-ocr-owner")
        self.assertEqual(r_bad.status_code, 400)

        # Incomplete job -> 409
        r_inc = self._get_as_user(f"/api/jobs/{self.incomplete_job_id}/ocr", "user-ocr-owner")
        self.assertEqual(r_inc.status_code, 409)

        # Tesseract runtime failure -> 500
        with mock.patch.object(
            pytesseract,
            "image_to_data",
            side_effect=pytesseract.TesseractError(1, "corrupt tessdata"),
        ):
            r_err = self._get_as_user(f"/api/jobs/{self.job_id}/ocr", "user-ocr-owner")
            self.assertEqual(r_err.status_code, 500)
            self.assertEqual(r_err.get_json().get("code"), "ocr_failed")

    def test_05_orientation_and_pdf_fallback_warn_without_breaking(self):
        dip_engine._tesseract_missing_warned = False
        with mock.patch.object(
            pytesseract,
            "image_to_osd",
            side_effect=pytesseract.TesseractNotFoundError(),
        ), self.assertLogs("dip_engine", level="WARNING") as cm_osd:
            out_img, angle = self.engine.detect_and_fix_orientation(self.sample_img)
            self.assertEqual(angle, 0)
            self.assertEqual(out_img.shape, self.sample_img.shape)
            self.assertTrue(any("Tesseract OCR executable not found" in m for m in cm_osd.output))

        dip_engine._tesseract_missing_warned = False
        with mock.patch.object(
            pytesseract,
            "image_to_pdf_or_hocr",
            side_effect=pytesseract.TesseractNotFoundError(),
        ), self.assertLogs("dip_engine", level="WARNING") as cm_pdf:
            pdf_bytes = self.engine.export_searchable_pdf(self.sample_img)
            self.assertTrue(pdf_bytes.startswith(b"%PDF"))
            self.assertTrue(any("Tesseract OCR executable not found" in m for m in cm_pdf.output))

    def test_06_configure_tesseract_windows_default_path_detection(self):
        orig_cmd = pytesseract.pytesseract.tesseract_cmd
        orig_env = os.environ.pop("TESSERACT_CMD", None)
        try:
            pytesseract.pytesseract.tesseract_cmd = "tesseract"
            win_path = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
            with mock.patch.object(dip_engine.os, "name", "nt"), \
                 mock.patch.object(dip_engine.shutil, "which", return_value=None), \
                 mock.patch.object(
                     dip_engine.os.path,
                     "isfile",
                     side_effect=lambda p: p == win_path,
                 ):
                resolved = dip_engine._configure_tesseract_cmd()
                self.assertEqual(resolved, win_path)
                self.assertEqual(pytesseract.pytesseract.tesseract_cmd, win_path)
        finally:
            pytesseract.pytesseract.tesseract_cmd = orig_cmd
            if orig_env is not None:
                os.environ["TESSERACT_CMD"] = orig_env

    def test_07_configure_tesseract_env_override_and_linux_path(self):
        orig_cmd = pytesseract.pytesseract.tesseract_cmd
        orig_env = os.environ.get("TESSERACT_CMD")
        try:
            # 1. TESSERACT_CMD env override takes highest priority
            os.environ["TESSERACT_CMD"] = r"D:\custom\tesseract.exe"
            resolved = dip_engine._configure_tesseract_cmd()
            self.assertEqual(resolved, r"D:\custom\tesseract.exe")
            self.assertEqual(pytesseract.pytesseract.tesseract_cmd, r"D:\custom\tesseract.exe")

            # 2. Linux / Docker PATH resolution when env override is unset
            os.environ.pop("TESSERACT_CMD", None)
            pytesseract.pytesseract.tesseract_cmd = "tesseract"
            with mock.patch.object(dip_engine.os, "name", "posix"), \
                 mock.patch.object(dip_engine.os.path, "isfile", return_value=False), \
                 mock.patch.object(dip_engine.shutil, "which", return_value="/usr/bin/tesseract"):
                resolved_linux = dip_engine._configure_tesseract_cmd()
                self.assertEqual(resolved_linux, "tesseract")

            # 3. Missing executable on all paths falls back to default "tesseract"
            pytesseract.pytesseract.tesseract_cmd = "nonexistent_cmd"
            with mock.patch.object(dip_engine.os, "name", "nt"), \
                 mock.patch.object(dip_engine.os.path, "isfile", return_value=False), \
                 mock.patch.object(dip_engine.shutil, "which", return_value=None):
                resolved_missing = dip_engine._configure_tesseract_cmd()
                self.assertEqual(resolved_missing, "tesseract")
                self.assertEqual(pytesseract.pytesseract.tesseract_cmd, "tesseract")
        finally:
            pytesseract.pytesseract.tesseract_cmd = orig_cmd
            if orig_env is None:
                os.environ.pop("TESSERACT_CMD", None)
            else:
                os.environ["TESSERACT_CMD"] = orig_env


if __name__ == "__main__":
    unittest.main()
