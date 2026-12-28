from __future__ import annotations

import io
import logging
import os
import shutil
import cv2
import numpy as np
from PIL import Image
import pytesseract

# Assumes detection module functions from the detection pipeline
from detection import _draw_detected_contour, detect_corners, warp_from_corners

logger = logging.getLogger(__name__)
_tesseract_missing_warned = False

WINDOWS_TESSERACT_CANDIDATES = (
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
)


class OcrUnavailableError(RuntimeError):
    """Raised when the system Tesseract OCR executable is missing or unavailable."""


def _configure_tesseract_cmd() -> str:
    """
    Resolves and configures `pytesseract.pytesseract.tesseract_cmd` safely across OSes:
      1. Explicit `TESSERACT_CMD` environment variable override (highest priority).
      2. Executable already available via PATH (`shutil.which("tesseract")` or current cmd).
      3. Standard Windows installation paths (e.g. `C:\\Program Files\\Tesseract-OCR\\tesseract.exe`).
    Returns the active configured command string.
    """
    env_cmd = (os.environ.get("TESSERACT_CMD") or "").strip()
    if env_cmd:
        pytesseract.pytesseract.tesseract_cmd = env_cmd
        return env_cmd

    current_cmd = (getattr(pytesseract.pytesseract, "tesseract_cmd", "") or "").strip()
    if current_cmd and (os.path.isfile(current_cmd) or shutil.which(current_cmd)):
        return current_cmd

    which_default = shutil.which("tesseract")
    if which_default:
        pytesseract.pytesseract.tesseract_cmd = which_default
        return which_default

    if os.name == "nt":
        candidates = (
            *WINDOWS_TESSERACT_CANDIDATES,
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
        )
        for candidate in candidates:
            if candidate and os.path.isfile(candidate):
                pytesseract.pytesseract.tesseract_cmd = candidate
                return candidate

    pytesseract.pytesseract.tesseract_cmd = "tesseract"
    return "tesseract"


# Configure at import time so direct pytesseract usage after importing dip_engine works seamlessly.
_configure_tesseract_cmd()


def _warn_tesseract_missing_once(context: str) -> None:
    global _tesseract_missing_warned
    if not _tesseract_missing_warned:
        _tesseract_missing_warned = True
        logger.warning(
            "Tesseract OCR executable not found during %s. "
            "Install the system Tesseract OCR binary and ensure it is in PATH "
            "(or set TESSERACT_CMD).",
            context,
        )


class DocuLensEngine:
    """
    Classical CPU-only document enhancement and quality diagnostic engine.
    Designed for reliable, halo-free enhancement across white paper, colored forms,
    shadowed receipts, and low-contrast phone captures.
    """

    def analyze_quality(self, image: np.ndarray) -> dict:
        """Evaluates sharpness, contrast, and specular glare for UI warnings."""
        if image is None or image.size == 0:
            return {
                "flags": {"sharpness": "Red", "contrast": "Red", "glare": "Red"},
                "raw": {"laplacian_var": 0.0, "std_dev": 0.0, "glare_ratio": 0.0},
                "advice": "Empty or invalid image provided.",
            }

        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if len(image.shape) == 3 else image

        lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        sharpness = "Green" if lap_var >= 150 else ("Yellow" if lap_var >= 60 else "Red")

        std_dev = float(np.std(gray))
        contrast = "Green" if std_dev >= 55 else ("Yellow" if std_dev >= 35 else "Red")

        glare_ratio = float(np.sum(gray >= 245)) / float(gray.size)
        glare = "Green" if glare_ratio <= 0.05 else ("Yellow" if glare_ratio <= 0.15 else "Red")

        advice_parts = []
        if sharpness == "Red":
            advice_parts.append("Image is blurry; hold steady or tap to focus.")
        if contrast == "Red":
            advice_parts.append("Low contrast; improve ambient lighting.")
        if glare == "Red":
            advice_parts.append("Heavy glare detected; tilt camera slightly away from light.")
        advice = " ".join(advice_parts) if advice_parts else "Good capture quality."

        return {
            "flags": {"sharpness": sharpness, "contrast": contrast, "glare": glare},
            "raw": {
                "laplacian_var": round(lap_var, 2),
                "std_dev": round(std_dev, 2),
                "glare_ratio": round(glare_ratio, 4),
            },
            "advice": advice,
        }

    def _estimate_illumination_field(self, img: np.ndarray, work_max: float = 600.0) -> np.ndarray:
        """
        Estimates a multi-scale 2D illumination surface at ~600px working scale
        so narrow fold creases track closely while bold headers are excluded.
        """
        h, w = img.shape[:2]
        scale = max(h, w) / work_max
        if scale > 1.0:
            sw = max(1, int(round(w / scale)))
            sh = max(1, int(round(h / scale)))
            small = cv2.resize(img, (sw, sh), interpolation=cv2.INTER_AREA)
        else:
            small = img

        k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (21, 21))
        closed = cv2.morphologyEx(small, cv2.MORPH_CLOSE, k_close)
        fine_bg = cv2.GaussianBlur(closed, (0, 0), sigmaX=8.0, sigmaY=8.0)
        coarse_bg = cv2.GaussianBlur(closed, (0, 0), sigmaX=24.0, sigmaY=24.0)
        bg_small = cv2.addWeighted(fine_bg, 0.70, coarse_bg, 0.30, 0)

        if scale > 1.0:
            return cv2.resize(bg_small, (w, h), interpolation=cv2.INTER_CUBIC)
        return bg_small

    def _remove_shadows(self, gray: np.ndarray) -> np.ndarray:
        """Division-based illumination normalization for shadow-free grayscale scans."""
        bg = self._estimate_illumination_field(gray, work_max=360.0).astype(np.float32)
        norm = (gray.astype(np.float32) / np.maximum(bg, 18.0)) * 255.0
        return np.clip(norm, 0, 255).astype(np.uint8)

    def _edge_sharpen(self, l_channel: np.ndarray, amount: float = 0.30) -> np.ndarray:
        """Cored edge-only sharpening that tightens text strokes without ringing or grain."""
        l_f = l_channel.astype(np.float32)
        blurred = cv2.GaussianBlur(l_f, (0, 0), sigmaX=1.0)
        detail = l_f - blurred

        gx = cv2.Sobel(l_f, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(l_f, cv2.CV_32F, 0, 1, ksize=3)
        grad = cv2.magnitude(gx, gy)
        # Cored threshold: zero sharpening on flat paper/creases (grad <= 10)
        edge_mask = np.clip((grad - 10.0) / 30.0, 0.0, 1.0)

        return np.clip(l_f + amount * edge_mask * detail, 0, 255).astype(np.uint8)

    def apply_color_scan(self, bgr_image: np.ndarray, return_steps: bool = False):
        """
        Preset 1 (Default): Clean, neutral-white document color scan.
        - Pre-denoises L and smooths chroma a/b in Lab to suppress ISO/JPEG speckle
        - Estimates multi-scale 600px illumination field (0.7 fine + 0.3 coarse)
        - Applies saturation-gated white balance (95% on paper, ~48% on colored ink)
        - Uses a soft highlight knee + ink anchor (and mild CLAHE only on low-contrast inputs)
        - Finishes with noise-gated (cored) edge sharpening
        """
        if len(bgr_image.shape) == 2:
            return self.apply_bw_crisp(bgr_image, return_steps=return_steps)

        # 1. Mild edge-preserving denoise in Lab before normalization
        lab_in = cv2.cvtColor(bgr_image, cv2.COLOR_BGR2LAB)
        l_in, a_in, b_in = cv2.split(lab_in)
        l_den = cv2.bilateralFilter(l_in, d=5, sigmaColor=10, sigmaSpace=10)
        a_den = cv2.GaussianBlur(a_in, (5, 5), 0)
        b_den = cv2.GaussianBlur(b_in, (5, 5), 0)
        denoised_bgr = cv2.cvtColor(cv2.merge([l_den, a_den, b_den]), cv2.COLOR_LAB2BGR)

        # 2. Multi-scale illumination field + saturation-gated white balance
        bg_bgr = self._estimate_illumination_field(denoised_bgr, work_max=600.0).astype(np.float32)
        bg_floor = np.percentile(bg_bgr, 12, axis=(0, 1)) * 0.65
        bg_safe = np.maximum(bg_bgr, np.maximum(bg_floor, 40.0))

        bgr_f32 = denoised_bgr.astype(np.float32)
        wb_norm = np.clip((bgr_f32 / bg_safe) * 250.0, 0, 255)
        luma_bg = np.mean(bg_safe, axis=2, keepdims=True)
        luma_norm = np.clip((bgr_f32 / np.maximum(luma_bg, 40.0)) * 250.0, 0, 255)

        sat = cv2.cvtColor(denoised_bgr, cv2.COLOR_BGR2HSV)[:, :, 1].astype(np.float32) / 255.0
        wb_weight = (0.95 - 0.47 * np.clip(sat / 0.35, 0.0, 1.0))[:, :, None]
        normalized = np.clip(wb_weight * wb_norm + (1.0 - wb_weight) * luma_norm, 0, 255).astype(np.uint8)

        # 3. Tone mapping in Lab: mild CLAHE only if low-contrast, plus soft highlight knee
        lab = cv2.cvtColor(normalized, cv2.COLOR_BGR2LAB)
        l, a, b = cv2.split(lab)

        contrast_flag = self.analyze_quality(bgr_image)["flags"]["contrast"]
        if contrast_flag in ("Yellow", "Red"):
            clahe = cv2.createCLAHE(clipLimit=0.9, tileGridSize=(8, 8))
            l = cv2.addWeighted(l, 0.60, clahe.apply(l), 0.40, 0)

        l_f = l.astype(np.float32)
        black_pt = float(np.percentile(l_f, 1.0))
        white_pt = max(float(np.percentile(l_f, 92.0)), black_pt + 30.0)
        l_rel = np.clip((l_f - black_pt * 0.55) / (white_pt - black_pt * 0.55), 0.0, 1.0)

        # Soft highlight knee gently lifts near-white paper (l_rel >= 0.86) without clipping
        paper_knee = np.clip((l_rel - 0.86) / 0.14, 0.0, 1.0)
        l_ink = np.where(l_rel < 0.86, np.power(l_rel / 0.86, 1.12) * 0.86, l_rel)
        l_toned = np.clip((l_ink * (1.0 - 0.35 * paper_knee) + 0.35 * paper_knee) * 255.0, 0, 255).astype(np.uint8)

        l_sharp = self._edge_sharpen(l_toned, amount=0.30)

        # Gently clean residual chroma noise on flat paper while keeping colored ink intact
        chroma_keep = (1.0 - 0.55 * paper_knee * np.clip(1.0 - sat / 0.25, 0.0, 1.0))
        a_out = np.clip(128.0 + (a.astype(np.float32) - 128.0) * chroma_keep, 0, 255).astype(np.uint8)
        b_out = np.clip(128.0 + (b.astype(np.float32) - 128.0) * chroma_keep, 0, 255).astype(np.uint8)

        final_bgr = cv2.cvtColor(cv2.merge([l_sharp, a_out, b_out]), cv2.COLOR_LAB2BGR)
        if return_steps:
            return final_bgr, {"illumination_normalized": normalized}
        return final_bgr

    def apply_bw_crisp(self, image: np.ndarray, return_steps: bool = False):
        """
        Preset 2: Multi-scale Sauvola B&W document scan.
        Produces crisp, printer-ready black-and-white text while preserving thin
        strokes and keeping margins spotless white.
        """
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if len(image.shape) == 3 else image
        norm = self._remove_shadows(gray)
        smooth = cv2.bilateralFilter(norm, d=5, sigmaColor=16, sigmaSpace=16)

        h, w = smooth.shape
        img_f = smooth.astype(np.float32)

        win_med = max(21, (min(h, w) // 26) | 1)
        win_lg = max(41, (min(h, w) // 10) | 1)

        def _sauvola(win: int, k: float) -> tuple[np.ndarray, np.ndarray]:
            m = cv2.boxFilter(img_f, -1, (win, win), borderType=cv2.BORDER_REPLICATE)
            sq = cv2.boxFilter(img_f * img_f, -1, (win, win), borderType=cv2.BORDER_REPLICATE)
            s = np.sqrt(np.maximum(sq - m * m, 0.0))
            return m * (1.0 + k * (s / 128.0 - 1.0)), s

        t_med, std_med = _sauvola(win_med, 0.16)
        t_lg, _ = _sauvola(win_lg, 0.14)
        thresh = np.maximum(t_med, t_lg * 0.96)

        is_text = (img_f < thresh) & ((std_med > 5.0) | (img_f < 140.0))
        bw = np.where(is_text, np.uint8(0), np.uint8(255))

        # Remove isolated 1-2px dust speckles without eroding thin strokes
        inv = 255 - bw
        num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(inv, connectivity=8)
        if num_labels > 1:
            areas = stats[:, cv2.CC_STAT_AREA]
            tiny = np.where((areas <= 2) & (np.arange(num_labels) > 0))[0]
            if tiny.size > 0:
                bw[np.isin(labels, tiny)] = 255

        if return_steps:
            return bw, {"shadow_removed": norm}
        return bw

    def _ocr_score(self, gray: np.ndarray) -> float:
        """Computes sum of word confidences for an orientation candidate."""
        _configure_tesseract_cmd()
        try:
            data = pytesseract.image_to_data(
                gray, config="--oem 3 --psm 6", output_type=pytesseract.Output.DICT
            )
            confs = [
                float(c) for c, txt in zip(data.get("conf", []), data.get("text", []))
                if str(txt).strip() and float(c) > 25.0
            ]
            return float(sum(confs))
        except pytesseract.TesseractNotFoundError:
            _warn_tesseract_missing_once("orientation scoring")
            return 0.0
        except Exception as exc:
            logger.debug("OCR orientation scoring skipped: %s", exc)
            return 0.0

    def detect_and_fix_orientation(self, image: np.ndarray) -> tuple[np.ndarray, int]:
        """
        Uses Tesseract OSD to detect 90/180/270 degree text orientation, and
        verifies against 0-degree OCR confidence so upright documents are never flipped.
        Gracefully preserves original orientation if Tesseract or OSD data is unavailable.
        Returns: (oriented_image, rotation_degrees_applied)
        """
        if image is None or image.size == 0:
            return image, 0
        _configure_tesseract_cmd()
        try:
            rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB) if len(image.shape) == 3 else image
            osd = pytesseract.image_to_osd(rgb, output_type=pytesseract.Output.DICT)
            angle = int(osd.get("rotate", 0) or 0)
            conf = float(osd.get("orientation_conf", 0.0) or 0.0)
            if conf >= 5.0 and angle in (90, 180, 270):
                rot_map = {
                    90: cv2.ROTATE_90_CLOCKWISE,
                    180: cv2.ROTATE_180,
                    270: cv2.ROTATE_90_COUNTERCLOCKWISE,
                }
                rotated = cv2.rotate(image, rot_map[angle])
                g_orig = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if len(image.shape) == 3 else image
                g_rot = cv2.cvtColor(rotated, cv2.COLOR_BGR2GRAY) if len(rotated.shape) == 3 else rotated
                if self._ocr_score(g_rot) > self._ocr_score(g_orig) * 1.15:
                    return rotated, angle
        except pytesseract.TesseractNotFoundError:
            _warn_tesseract_missing_once("orientation detection")
        except pytesseract.TesseractError as exc:
            logger.warning("Tesseract OSD orientation detection unavailable; keeping original orientation: %s", exc)
        except Exception as exc:
            logger.warning("Unexpected error during orientation detection; keeping original orientation: %s", exc)
        return image, 0

    def extract_ocr_text(self, image: np.ndarray) -> str:
        """
        Extracts clean, readable text using resolution upscaling, shadow/watermark
        cleanup, and confidence-filtered line reconstruction via Tesseract.
        Raises OcrUnavailableError if the system Tesseract executable is missing.
        """
        if image is None or image.size == 0:
            return ""

        _configure_tesseract_cmd()
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if len(image.shape) == 3 else image
        h, w = gray.shape[:2]
        if max(h, w) < 1200:
            scale = min(2.5, 1400.0 / max(h, w, 1))
            gray = cv2.resize(
                gray,
                (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                interpolation=cv2.INTER_CUBIC,
            )

        norm = self._remove_shadows(gray)
        try:
            data = pytesseract.image_to_data(
                norm, config="--oem 3 --psm 6", output_type=pytesseract.Output.DICT
            )
        except pytesseract.TesseractNotFoundError as exc:
            _warn_tesseract_missing_once("text extraction")
            raise OcrUnavailableError(
                "Tesseract OCR engine is not installed or not found in PATH. "
                "Install the system Tesseract OCR binary to enable text extraction."
            ) from exc
        except pytesseract.TesseractError as exc:
            logger.warning("Tesseract OCR execution failed: %s", exc)
            raise RuntimeError("OCR engine failed to process this document.") from exc

        lines: dict[tuple, list[str]] = {}
        for blk, par, ln, txt, conf in zip(
            data.get("block_num", []),
            data.get("par_num", []),
            data.get("line_num", []),
            data.get("text", []),
            data.get("conf", []),
        ):
            word = str(txt).strip()
            try:
                conf_val = float(conf)
            except (TypeError, ValueError):
                continue
            if not word or conf_val < 55.0:
                continue
            key = (blk, par, ln)
            lines.setdefault(key, []).append(word)

        rendered = [" ".join(words) for words in lines.values() if words]
        return "\n".join(rendered).strip()

    def export_searchable_pdf(self, image: np.ndarray) -> bytes:
        """
        Generates a searchable PDF with an embedded OCR text layer via Tesseract,
        logging a warning and falling back to a standard raster PDF if Tesseract is unavailable.
        """
        _configure_tesseract_cmd()
        rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB) if len(image.shape) == 3 else image
        pil_img = Image.fromarray(rgb)
        try:
            pdf_bytes = pytesseract.image_to_pdf_or_hocr(pil_img, extension="pdf")
            if pdf_bytes:
                return bytes(pdf_bytes)
        except pytesseract.TesseractNotFoundError:
            _warn_tesseract_missing_once("searchable PDF export")
        except pytesseract.TesseractError as exc:
            logger.warning("Tesseract searchable PDF generation failed; falling back to raster PDF: %s", exc)
        except Exception as exc:
            logger.warning("Unexpected error during searchable PDF export; falling back to raster PDF: %s", exc)
        buf = io.BytesIO()
        pil_img.convert("RGB").save(buf, format="PDF", resolution=150.0)
        return buf.getvalue()

    def enhance(self, image: np.ndarray, preset: str = "color_scan", return_steps: bool = False):
        """
        Applies the selected enhancement preset.
        preset: 'color_scan' | 'bw_crisp' | 'original'
        """
        if preset == "bw_crisp":
            return self.apply_bw_crisp(image, return_steps=return_steps)
        if preset == "original":
            out = image.copy()
            return (out, {}) if return_steps else out
        return self.apply_color_scan(image, return_steps=return_steps)


_engine = DocuLensEngine()


def process_scan(
    image: np.ndarray,
    corners: list | np.ndarray | None = None,
    preset: str = "color_scan",
    crop: bool = True,
    return_steps: bool = False,
) -> dict:
    """
    Production entry point for backend/frontend integration.
    - crop=True + corners provided: warps using user-adjusted corners.
    - crop=True + corners=None: auto-detects (falls back to full image if missed).
    - crop=False: enhances the full uncropped image.
    - return_steps=True: includes 'intermediate_steps' dict in the response.
    """
    target = image
    was_cropped = False
    steps: dict = {}

    if crop:
        if corners is not None:
            if return_steps:
                _, _, det_steps = detect_corners(image, return_steps=True)
                det_steps["detected_contour"] = _draw_detected_contour(image, corners)
                steps.update(det_steps)
            target = warp_from_corners(image, corners)
            was_cropped = True
        else:
            if return_steps:
                auto_corners, detected, det_steps = detect_corners(image, return_steps=True)
                steps.update(det_steps)
            else:
                auto_corners, detected = detect_corners(image)
            if detected:
                target = warp_from_corners(image, auto_corners)
                was_cropped = True

    if return_steps:
        steps["warped"] = target.copy()
        enhanced, enh_steps = _engine.enhance(target, preset=preset, return_steps=True)
        steps.update(enh_steps)
        steps["final"] = enhanced
    else:
        enhanced = _engine.enhance(target, preset=preset)

    diagnostics = _engine.analyze_quality(target)

    result = {
        "enhanced_image": enhanced,
        "cropped": was_cropped,
        "preset": preset,
        "diagnostics": diagnostics,
    }
    if return_steps:
        result["intermediate_steps"] = steps
    return result