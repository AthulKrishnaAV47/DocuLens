import cv2
import numpy as np
from detection import _draw_detected_contour, detect_corners, warp_from_corners


class DocuLensEngine:
    """Classical CPU-based document enhancement and quality diagnostic engine."""

    def analyze_quality(self, image: np.ndarray) -> dict:
        """Evaluates sharpness, contrast, and specular glare for UI warnings."""
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if len(image.shape) == 3 else image

        lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        sharpness = "Green" if lap_var >= 150 else ("Yellow" if lap_var >= 60 else "Red")

        std_dev = float(np.std(gray))
        contrast = "Green" if std_dev >= 55 else ("Yellow" if std_dev >= 35 else "Red")

        glare_ratio = float(np.sum(gray >= 245)) / gray.size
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

    def _estimate_background(self, channel_or_img: np.ndarray) -> np.ndarray:
        """
        Estimates the smooth illumination / paper background field at a fixed
        working scale so behavior is consistent across 640px and 4000px images.
        """
        h, w = channel_or_img.shape[:2]
        work_max = 240.0
        scale = max(h, w) / work_max
        if scale > 1.0:
            sw = max(1, int(round(w / scale)))
            sh = max(1, int(round(h / scale)))
            small = cv2.resize(channel_or_img, (sw, sh), interpolation=cv2.INTER_AREA)
        else:
            small = channel_or_img

        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
        closed = cv2.morphologyEx(small, cv2.MORPH_CLOSE, kernel)
        bg_small = cv2.GaussianBlur(closed, (0, 0), sigmaX=14.0, sigmaY=14.0)

        if scale > 1.0:
            return cv2.resize(bg_small, (w, h), interpolation=cv2.INTER_LINEAR)
        return bg_small

    def _remove_shadows(self, gray: np.ndarray) -> np.ndarray:
        """
        Division-based illumination normalization: removes shadows and uneven
        lighting while preserving ink density and avoiding text halos.
        """
        bg = self._estimate_background(gray).astype(np.float32)
        norm = (gray.astype(np.float32) / np.maximum(bg, 15.0)) * 255.0
        return np.clip(norm, 0, 255).astype(np.uint8)

    def apply_color_scan(self, bgr_image: np.ndarray, return_steps: bool = False):
        """
        Preset 1 (Default): Clean, halo-free illumination-normalized color scan.
        Neutralizes shadows and lighting casts to smooth neutral white paper
        while keeping text crisp and colored logos/ink rich and natural.
        """
        if len(bgr_image.shape) == 2:
            return self.apply_bw_crisp(bgr_image, return_steps=return_steps)

        # 1. Estimate smooth per-channel illumination field for paper white-balance
        bg_bgr = self._estimate_background(bgr_image).astype(np.float32)
        bg_floor = np.percentile(bg_bgr, 15, axis=(0, 1)) * 0.65
        bg_safe = np.maximum(bg_bgr, np.maximum(bg_floor, 25.0))

        bgr_f32 = bgr_image.astype(np.float32)
        wb_norm = np.clip((bgr_f32 / bg_safe) * 250.0, 0, 255)

        # Blend 70% white-balanced division + 30% luminance-only division to preserve ink hues
        gray_bg = np.mean(bg_safe, axis=2, keepdims=True)
        luma_norm = np.clip((bgr_f32 / np.maximum(gray_bg, 25.0)) * 250.0, 0, 255)
        balanced = np.clip(0.70 * wb_norm + 0.30 * luma_norm, 0, 255).astype(np.uint8)

        # 2. Edge-preserving smoothing to eliminate paper grain and JPEG ringing
        denoised = cv2.bilateralFilter(balanced, d=7, sigmaColor=24, sigmaSpace=24)

        # 3. Clean paper-white soft-knee + gentle ink deepening in Lab (no haloing)
        lab = cv2.cvtColor(denoised, cv2.COLOR_BGR2LAB)
        l, a, b = cv2.split(lab)

        l_f = l.astype(np.float32)
        # Soft-knee white-point: lift near-white paper (L >= 210) smoothly toward 255
        white_ref = max(float(np.percentile(l_f, 90.0)), 215.0)
        l_norm = np.clip(l_f / white_ref, 0.0, 1.0)
        # Gentle S-shaped ink contrast without crushing paper noise
        l_toned = np.where(
            l_norm < 0.82,
            np.power(l_norm / 0.82, 1.15) * 0.82,
            0.82 + (l_norm - 0.82) * (0.18 / 0.18),
        )
        # Smoothly push top 12% paper luminance to pure white
        paper_mask = np.clip((l_norm - 0.84) / 0.16, 0.0, 1.0)
        l_final = np.clip((l_toned * (1.0 - 0.35 * paper_mask) + 0.35 * paper_mask) * 255.0, 0, 255).astype(np.uint8)

        # Gently neutralize residual color cast in bright paper pixels only
        chroma_keep = 1.0 - 0.65 * paper_mask
        a_clean = np.clip(128.0 + (a.astype(np.float32) - 128.0) * chroma_keep, 0, 255).astype(np.uint8)
        b_clean = np.clip(128.0 + (b.astype(np.float32) - 128.0) * chroma_keep, 0, 255).astype(np.uint8)

        final_bgr = cv2.cvtColor(cv2.merge([l_final, a_clean, b_clean]), cv2.COLOR_LAB2BGR)
        if return_steps:
            return final_bgr, {"illumination_normalized": balanced}
        return final_bgr

    def apply_bw_crisp(self, image: np.ndarray, return_steps: bool = False):
        """
        Preset 2: Illumination-normalized Sauvola adaptive B&W scan.
        Produces razor-sharp text with clean white margins and intact thin strokes.
        """
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if len(image.shape) == 3 else image
        norm = self._remove_shadows(gray)
        smooth = cv2.bilateralFilter(norm, d=5, sigmaColor=20, sigmaSpace=20)

        # Vectorized Sauvola local adaptive thresholding
        h, w = smooth.shape
        win = max(21, (min(h, w) // 24) | 1)
        img_f = smooth.astype(np.float32)

        mean = cv2.boxFilter(img_f, -1, (win, win), borderType=cv2.BORDER_REPLICATE)
        sq_mean = cv2.boxFilter(img_f * img_f, -1, (win, win), borderType=cv2.BORDER_REPLICATE)
        std = np.sqrt(np.maximum(sq_mean - mean * mean, 0.0))

        # Sauvola threshold with low-variance blank-paper guard
        sauvola_t = mean * (1.0 + 0.18 * (std / 128.0 - 1.0))
        is_text = (img_f < sauvola_t) & ((std > 6.0) | (img_f < 145.0))
        bw = np.where(is_text, np.uint8(0), np.uint8(255))
        if return_steps:
            return bw, {"shadow_removed": norm}
        return bw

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
    corners: list | None = None,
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
