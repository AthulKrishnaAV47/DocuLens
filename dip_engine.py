from __future__ import annotations

import io
import cv2
import numpy as np
from PIL import Image
import pytesseract

# Assumes detection module functions from the detection pipeline
from detection import _draw_detected_contour, detect_corners, warp_from_corners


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

    def _estimate_illumination_field(self, img: np.ndarray) -> np.ndarray:
        """
        Estimates the smooth 2D illumination surface at a fixed 300px working scale
        so shadow removal behaves consistently across all image resolutions.
        """
        h, w = img.shape[:2]
        work_max = 300.0
        scale = max(h, w) / work_max
        if scale > 1.0:
            sw = max(1, int(round(w / scale)))
            sh = max(1, int(round(h / scale)))
            small = cv2.resize(img, (sw, sh), interpolation=cv2.INTER_AREA)
        else:
            small = img

        k_small = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11))
        k_large = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (19, 19))
        closed = cv2.morphologyEx(small, cv2.MORPH_CLOSE, k_small)
        closed = cv2.morphologyEx(closed, cv2.MORPH_CLOSE, k_large)
        bg_small = cv2.GaussianBlur(closed, (0, 0), sigmaX=15.0, sigmaY=15.0)

        if scale > 1.0:
            return cv2.resize(bg_small, (w, h), interpolation=cv2.INTER_CUBIC)
        return bg_small

    def _remove_shadows(self, gray: np.ndarray) -> np.ndarray:
        """Division-based illumination normalization for shadow-free grayscale scans."""
        bg = self._estimate_illumination_field(gray).astype(np.float32)
        norm = (gray.astype(np.float32) / np.maximum(bg, 18.0)) * 255.0
        return np.clip(norm, 0, 255).astype(np.uint8)

    def _edge_sharpen(self, l_channel: np.ndarray, amount: float = 0.35) -> np.ndarray:
        """Sharpens real text/line edges without amplifying flat-paper grain."""
        l_f = l_channel.astype(np.float32)
        blurred = cv2.GaussianBlur(l_f, (0, 0), sigmaX=1.0)
        detail = l_f - blurred

        gx = cv2.Sobel(l_f, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(l_f, cv2.CV_32F, 0, 1, ksize=3)
        grad = cv2.magnitude(gx, gy)
        edge_mask = np.clip((grad - 6.0) / 28.0, 0.0, 1.0)

        return np.clip(l_f + amount * edge_mask * detail, 0, 255).astype(np.uint8)

    def apply_color_scan(self, bgr_image: np.ndarray, return_steps: bool = False):
        """
        Preset 1 (Default): Clean, natural document color scan.
        - Normalizes uneven lighting primarily via luminance division (preserving
          colored paper, stamps, and ink hues) with gentle 35% white-balance
        - Applies mild CLAHE (clipLimit=1.5) for local contrast in shadowed areas
        - Deepens ink cleanly without black-hat halos or paper-crease artifacts
        - Applies edge-masked sharpening so small text stays crisp
        """
        if len(bgr_image.shape) == 2:
            return self.apply_bw_crisp(bgr_image, return_steps=return_steps)

        # 1. Illumination normalization: 65% luminance-preserving + 35% white-balance
        bg_bgr = self._estimate_illumination_field(bgr_image).astype(np.float32)
        bg_floor = np.percentile(bg_bgr, 12, axis=(0, 1)) * 0.65
        bg_safe = np.maximum(bg_bgr, np.maximum(bg_floor, 24.0))

        bgr_f32 = bgr_image.astype(np.float32)
        wb_norm = np.clip((bgr_f32 / bg_safe) * 248.0, 0, 255)
        luma_bg = np.mean(bg_safe, axis=2, keepdims=True)
        luma_norm = np.clip((bgr_f32 / np.maximum(luma_bg, 24.0)) * 248.0, 0, 255)

        normalized = np.clip(0.35 * wb_norm + 0.65 * luma_norm, 0, 255).astype(np.uint8)

        # 2. Mild CLAHE on Lab L channel + clean tone curve
        lab = cv2.cvtColor(normalized, cv2.COLOR_BGR2LAB)
        l, a, b = cv2.split(lab)

        clahe = cv2.createCLAHE(clipLimit=1.5, tileGridSize=(8, 8))
        l_eq = clahe.apply(l)
        l_blend = cv2.addWeighted(l, 0.55, l_eq, 0.45, 0)

        l_f = l_blend.astype(np.float32)
        black_pt = float(np.percentile(l_f, 1.0))
        white_pt = max(float(np.percentile(l_f, 94.0)), black_pt + 30.0)
        l_rel = np.clip((l_f - black_pt * 0.6) / (white_pt - black_pt * 0.6), 0.0, 1.0)

        # Subtle S-curve: crisp dark text, clean bright paper
        l_curved = np.where(l_rel < 0.85, np.power(l_rel / 0.85, 1.15) * 0.85, l_rel)
        l_u8 = np.clip(l_curved * 255.0, 0, 255).astype(np.uint8)
        l_sharp = self._edge_sharpen(l_u8, amount=0.35)

        final_bgr = cv2.cvtColor(cv2.merge([l_sharp, a, b]), cv2.COLOR_LAB2BGR)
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
        try:
            data = pytesseract.image_to_data(
                gray, config="--oem 3 --psm 6", output_type=pytesseract.Output.DICT
            )
            confs = [
                float(c) for c, txt in zip(data.get("conf", []), data.get("text", []))
                if str(txt).strip() and float(c) > 25.0
            ]
            return float(sum(confs))
        except Exception:
            return 0.0

    def detect_and_fix_orientation(self, image: np.ndarray) -> tuple[np.ndarray, int]:
        """
        Uses Tesseract OSD to detect 90/180/270 degree text orientation, and
        verifies against 0-degree OCR confidence so upright documents are never flipped.
        Returns: (oriented_image, rotation_degrees_applied)
        """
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
        except Exception:
            pass
        return image, 0

    def extract_ocr_text(self, image: np.ndarray) -> str:
        """
        Extracts clean, readable text using resolution upscaling, shadow/watermark
        cleanup, and confidence-filtered line reconstruction via Tesseract.
        """
        try:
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
            data = pytesseract.image_to_data(
                norm, config="--oem 3 --psm 6", output_type=pytesseract.Output.DICT
            )
            lines: dict[tuple, list[str]] = {}
            for blk, par, ln, txt, conf in zip(
                data.get("block_num", []),
                data.get("par_num", []),
                data.get("line_num", []),
                data.get("text", []),
                data.get("conf", []),
            ):
                word = str(txt).strip()
                if not word or float(conf) < 55.0:
                    continue
                key = (blk, par, ln)
                lines.setdefault(key, []).append(word)

            rendered = [" ".join(words) for words in lines.values() if words]
            return "\n".join(rendered).strip()
        except Exception:
            return ""

    def export_searchable_pdf(self, image: np.ndarray) -> bytes:
        """
        Generates a searchable PDF with an embedded OCR text layer via Tesseract,
        falling back to a standard raster PDF if OCR fails.
        """
        rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB) if len(image.shape) == 3 else image
        pil_img = Image.fromarray(rgb)
        try:
            pdf_bytes = pytesseract.image_to_pdf_or_hocr(pil_img, extension="pdf")
            if pdf_bytes:
                return bytes(pdf_bytes)
        except Exception:
            pass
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