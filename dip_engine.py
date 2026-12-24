import cv2
import numpy as np
from detection import _draw_detected_contour, detect_corners, warp_from_corners


class DocuLensEngine:
    """
    Studio-grade CPU-only classical document enhancement and quality diagnostic engine.
    Combines multi-scale illumination field normalization, chroma-gated paper whitening,
    edge-preserving denoising, gradient-masked sharpening, and multi-scale Sauvola B&W.
    """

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

    def _estimate_illumination_field(self, img: np.ndarray) -> np.ndarray:
        """
        Estimates the smooth 2D paper illumination & color-cast field at a fixed
        working scale so shadows and lighting gradients are removed uniformly
        regardless of input resolution.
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

    def _gradient_masked_sharpen(self, l_channel: np.ndarray, amount: float = 0.65) -> np.ndarray:
        """
        Applies edge-only sharpening weighted by local gradient magnitude so small
        text and thin table lines become crisp while flat paper stays grain-free.
        """
        l_f = l_channel.astype(np.float32)
        blurred = cv2.GaussianBlur(l_f, (0, 0), sigmaX=1.0)
        detail = l_f - blurred

        gx = cv2.Sobel(l_f, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(l_f, cv2.CV_32F, 0, 1, ksize=3)
        grad = cv2.magnitude(gx, gy)
        edge_mask = np.clip((grad - 4.0) / 22.0, 0.0, 1.0)

        sharpened = l_f + amount * edge_mask * detail
        return np.clip(sharpened, 0, 255).astype(np.uint8)

    def apply_color_scan(self, bgr_image: np.ndarray, return_steps: bool = False):
        """
        Preset 1 (Default): Studio-grade Magic Color document scan.
        - Removes uneven shadows & lighting casts via 2D illumination division
        - Boosts local ink depth (morphological black-hat) so faint small text
          and 1px table lines become dark and crisp without blurring
        - Whitens only flat, low-chroma, edge-free paper background
        - Applies gradient-masked sharpening for razor-sharp readability
        """
        if len(bgr_image.shape) == 2:
            return self.apply_bw_crisp(bgr_image, return_steps=return_steps)

        # 1. Per-channel illumination field normalization + luminance-preserving blend
        bg_bgr = self._estimate_illumination_field(bgr_image).astype(np.float32)
        bg_floor = np.percentile(bg_bgr, 12, axis=(0, 1)) * 0.65
        bg_safe = np.maximum(bg_bgr, np.maximum(bg_floor, 24.0))

        bgr_f32 = bgr_image.astype(np.float32)
        wb_norm = np.clip((bgr_f32 / bg_safe) * 252.0, 0, 255)
        luma_bg = np.mean(bg_safe, axis=2, keepdims=True)
        luma_norm = np.clip((bgr_f32 / np.maximum(luma_bg, 24.0)) * 252.0, 0, 255)

        normalized = np.clip(0.75 * wb_norm + 0.25 * luma_norm, 0, 255).astype(np.uint8)

        # 2. Lab conversion (no pre-blur so 1px small text stays 100% sharp)
        lab = cv2.cvtColor(normalized, cv2.COLOR_BGR2LAB)
        l, a, b = cv2.split(lab)

        l_f = l.astype(np.float32)
        a_f = a.astype(np.float32) - 128.0
        b_f = b.astype(np.float32) - 128.0
        chroma = np.hypot(a_f, b_f)

        # Local ink-depth boosting: darken pixels that are locally darker than nearby paper
        local_paper = cv2.dilate(l_f, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)))
        local_paper = cv2.GaussianBlur(local_paper, (0, 0), sigmaX=3.0)
        ink_depth = np.clip(local_paper - l_f, 0.0, 255.0)
        # Boost faint ink (ink_depth 8..60) strongly while ignoring flat paper noise (< 6)
        ink_boost = np.where(ink_depth > 6.0, (ink_depth - 6.0) * 0.75, 0.0)
        l_boosted = np.clip(l_f - ink_boost, 0.0, 255.0)

        # Edge- & chroma-gated paper whitening on flat background only
        gx = cv2.Sobel(l_boosted, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(l_boosted, cv2.CV_32F, 0, 1, ksize=3)
        grad = cv2.magnitude(gx, gy)
        flat_gate = np.clip(1.0 - (grad - 4.0) / 14.0, 0.0, 1.0) * np.clip(1.0 - (ink_depth - 4.0) / 8.0, 0.0, 1.0)

        white_ref = max(float(np.percentile(l_boosted, 92.0)), 220.0)
        l_rel = np.clip(l_boosted / white_ref, 0.0, 1.0)

        luma_gate = np.clip((l_rel - 0.90) / 0.09, 0.0, 1.0)
        chroma_gate = np.clip(1.0 - (chroma - 8.0) / 14.0, 0.0, 1.0)
        paper_mask = luma_gate * chroma_gate * flat_gate

        # Smoothly lift flat paper to pure white while keeping boosted ink dark
        l_clean = np.clip((l_rel * (1.0 - paper_mask) + 1.0 * paper_mask) * 255.0, 0, 255).astype(np.uint8)
        l_sharp = self._gradient_masked_sharpen(l_clean, amount=0.65)

        vibrance = 1.15 * (1.0 - paper_mask) + 0.15 * paper_mask
        a_out = np.clip(128.0 + a_f * vibrance, 0, 255).astype(np.uint8)
        b_out = np.clip(128.0 + b_f * vibrance, 0, 255).astype(np.uint8)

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
        smooth = cv2.bilateralFilter(norm, d=5, sigmaColor=18, sigmaSpace=18)

        h, w = smooth.shape
        img_f = smooth.astype(np.float32)

        # Combine medium & large Sauvola windows so both small text and bold headers stay solid
        win_med = max(21, (min(h, w) // 26) | 1)
        win_lg = max(41, (min(h, w) // 10) | 1)

        def _sauvola(win: int, k: float) -> tuple[np.ndarray, np.ndarray]:
            m = cv2.boxFilter(img_f, -1, (win, win), borderType=cv2.BORDER_REPLICATE)
            sq = cv2.boxFilter(img_f * img_f, -1, (win, win), borderType=cv2.BORDER_REPLICATE)
            s = np.sqrt(np.maximum(sq - m * m, 0.0))
            return m * (1.0 + k * (s / 128.0 - 1.0)), s

        t_med, std_med = _sauvola(win_med, 0.18)
        t_lg, _ = _sauvola(win_lg, 0.15)
        thresh = np.maximum(t_med, t_lg * 0.96)

        is_text = (img_f < thresh) & ((std_med > 5.5) | (img_f < 140.0))
        bw = np.where(is_text, np.uint8(0), np.uint8(255))

        # Remove isolated 1px salt-and-pepper noise without eroding thin strokes
        inv = 255 - bw
        num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(inv, connectivity=8)
        if num_labels > 1:
            areas = stats[:, cv2.CC_STAT_AREA]
            tiny = np.where((areas <= 2) & (np.arange(num_labels) > 0))[0]
            if tiny.size > 0:
                mask_tiny = np.isin(labels, tiny)
                bw[mask_tiny] = 255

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
