import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

from detection import _draw_detected_contour, detect_corners, warp_from_corners
from dip_engine import DocuLensEngine

_engine = DocuLensEngine()
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="doculens-worker")

# Stages that are produced together by ONE underlying OpenCV call.
# Their timing is reported once, as the genuine measured duration of that call
# (timing="shared"), never split into fabricated per-stage fractions.
GROUP_BOUNDARY = {
    "id": "boundary_detection",
    "label": "Boundary detection",
    "operation": "detect_corners()",
}
GROUP_ENHANCE = {
    "id": "enhancement",
    "label": "Enhancement",
    "operation": "DocuLensEngine.enhance()",
}


def compute_image_analysis(image: np.ndarray) -> dict:
    """
    Runs existing traditional OpenCV quality diagnostics plus basic image metrics
    (resolution, channels, mean brightness).
    """
    quality = _engine.analyze_quality(image)
    h, w = image.shape[:2]
    channels = 1 if len(image.shape) == 2 else int(image.shape[2])
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if channels == 3 else image
    mean_brightness = round(float(np.mean(gray)), 1)

    return {
        "width": int(w),
        "height": int(h),
        "channels": channels,
        "color_mode": "RGB / BGR Color" if channels == 3 else "Grayscale",
        "mean_brightness": mean_brightness,
        "flags": quality["flags"],
        "raw": quality["raw"],
        "advice": quality["advice"],
    }


def _save_stage_image(job_dir: Path, filename: str, image: np.ndarray) -> dict:
    out_path = job_dir / filename
    ok = cv2.imwrite(str(out_path), image)
    if not ok:
        raise RuntimeError(f"Failed to save stage image '{filename}'.")
    h, w = image.shape[:2]
    return {"width": int(w), "height": int(h)}


def _stage(number, stage_id, name, description, *, group=None, status="pending", image_stage_id=None):
    return {
        "number": number,
        "id": stage_id,
        "name": name,
        "description": description,
        "status": status,
        "elapsed_ms": None,
        # "individual": elapsed_ms measures this stage alone.
        # "shared": elapsed_ms is the single measured duration of the group's
        #           underlying call, shared by every stage in that group.
        "timing": "shared" if group else "individual",
        "group": dict(group) if group else None,
        "dimensions": None,
        "image_stage_id": image_stage_id,
    }


def build_initial_stages(preset: str, crop: bool) -> list[dict]:
    """Defines the genuine sequential OpenCV stages for a given preset and crop mode."""
    illum_name = (
        "Illumination & Noise Reduction"
        if preset == "color_scan"
        else ("Shadow Removal & Denoising" if preset == "bw_crisp" else "Illumination Normalization")
    )
    illum_desc = (
        "Per-channel paper illumination normalization and bilateral noise filtering"
        if preset == "color_scan"
        else (
            "Division-based shadow removal and bilateral smoothing"
            if preset == "bw_crisp"
            else "Not applied for the Original preset"
        )
    )
    final_desc = (
        "Lab soft-knee white-point lift, ink contrast deepening, and chroma cleanup"
        if preset == "color_scan"
        else (
            "Vectorized Sauvola local adaptive thresholding for crisp B&W text"
            if preset == "bw_crisp"
            else "Final output without color/tone filtering"
        )
    )

    upload = _stage(
        1, "upload", "Image Upload & Storage",
        "Original image validated and preserved untouched",
        status="completed", image_stage_id="original",
    )
    upload["elapsed_ms"] = 0.0

    return [
        upload,
        _stage(
            2, "analysis", "Image Quality Analysis",
            "Laplacian sharpness, contrast std-dev, glare ratio, and brightness analysis",
        ),
        _stage(
            3, "grayscale_blurred", "Grayscale & Morphological Blur",
            "Lab luminance extraction, morphological text suppression, and Gaussian smoothing",
            group=GROUP_BOUNDARY,
        ),
        _stage(
            4, "edge_map", "Edge & Foreground Mask",
            "Multi-cue Lab gradient, Canny, Otsu, and foreground segmentation map",
            group=GROUP_BOUNDARY,
        ),
        _stage(
            5, "detected_contour", "Document Boundary Overlay",
            "4-point document polygon drawn using the active corners",
        ),
        _stage(
            6, "warped", "Perspective Correction",
            (
                "4-point perspective warp (INTER_CUBIC) to flatten document geometry"
                if crop
                else "Skipped (full uncropped image selected)"
            ),
        ),
        _stage(7, "illumination_cleanup", illum_name, illum_desc, group=GROUP_ENHANCE),
        _stage(8, "final", "Final Enhanced Output", final_desc, group=GROUP_ENHANCE),
    ]


def submit_processing_job(job_manager, job_id: str, preset: str, crop: bool, corners: list | None):
    """Submits a genuine multi-stage OpenCV job to the background worker pool."""
    _executor.submit(_run_pipeline_worker, job_manager, job_id, preset, crop, corners)


def _run_pipeline_worker(job_manager, job_id: str, preset: str, crop: bool, corners: list | None):
    t_total = time.perf_counter()
    active_stage = "analysis"

    try:
        job_dir = job_manager.get_job_dir(job_id)
        orig_path = job_manager.resolve_stage_file(job_id, "original")
        if job_dir is None or orig_path is None:
            job_manager.mark_failed(job_id, "Original image not found for job.")
            return

        image = cv2.imread(str(orig_path), cv2.IMREAD_COLOR)
        if image is None:
            job_manager.mark_failed(job_id, "Failed to read stored original image.")
            return

        h, w = image.shape[:2]
        job_manager.update_stage(
            job_id,
            "upload",
            status="completed",
            dimensions={"width": int(w), "height": int(h)},
            image_stage_id="original",
            progress=12,
            current_stage="analysis",
        )

        # Stage 2: Image Analysis (result is preserved and returned with the stage)
        active_stage = "analysis"
        job_manager.update_stage(job_id, "analysis", status="running", current_stage="analysis")
        t0 = time.perf_counter()
        analysis_result = compute_image_analysis(image)
        job_manager.update_stage(
            job_id,
            "analysis",
            status="completed",
            elapsed_ms=(time.perf_counter() - t0) * 1000,
            dimensions={"width": int(w), "height": int(h)},
            analysis=analysis_result,
            progress=24,
            current_stage="grayscale_blurred",
        )

        # Stages 3 & 4: produced together by ONE detect_corners() call.
        # Both stages report the same genuine measured duration (timing="shared").
        active_stage = "grayscale_blurred"
        job_manager.update_stage(
            job_id, "grayscale_blurred", status="running", current_stage="grayscale_blurred"
        )
        job_manager.update_stage(job_id, "edge_map", status="running")
        t0 = time.perf_counter()
        auto_corners, detected, det_steps = detect_corners(image, return_steps=True)
        det_ms = (time.perf_counter() - t0) * 1000

        active_corners = corners if (corners is not None and len(corners) == 4) else auto_corners

        gray_img = det_steps.get("grayscale_blurred")
        if gray_img is not None:
            dims = _save_stage_image(job_dir, "stage_grayscale_blurred.png", gray_img)
            job_manager.update_stage(
                job_id,
                "grayscale_blurred",
                status="completed",
                elapsed_ms=det_ms,
                dimensions=dims,
                image_stage_id="grayscale_blurred",
                image_filename="stage_grayscale_blurred.png",
                progress=38,
                current_stage="edge_map",
            )
        else:
            job_manager.update_stage(
                job_id, "grayscale_blurred", status="skipped", progress=38, current_stage="edge_map"
            )

        active_stage = "edge_map"
        edge_img = det_steps.get("edge_map")
        if edge_img is not None:
            dims = _save_stage_image(job_dir, "stage_edge_map.png", edge_img)
            job_manager.update_stage(
                job_id,
                "edge_map",
                status="completed",
                elapsed_ms=det_ms,
                dimensions=dims,
                image_stage_id="edge_map",
                image_filename="stage_edge_map.png",
                progress=50,
                current_stage="detected_contour",
            )
        else:
            job_manager.update_stage(
                job_id, "edge_map", status="skipped", progress=50, current_stage="detected_contour"
            )

        # Stage 5: boundary overlay drawn with the active corners (individually timed)
        active_stage = "detected_contour"
        job_manager.update_stage(
            job_id, "detected_contour", status="running", current_stage="detected_contour"
        )
        t_c = time.perf_counter()
        contour_img = _draw_detected_contour(image, active_corners)
        contour_ms = (time.perf_counter() - t_c) * 1000
        dims = _save_stage_image(job_dir, "stage_detected_contour.png", contour_img)
        job_manager.update_stage(
            job_id,
            "detected_contour",
            status="completed",
            elapsed_ms=contour_ms,
            dimensions=dims,
            image_stage_id="detected_contour",
            image_filename="stage_detected_contour.png",
            progress=62,
            current_stage="warped",
        )

        # Stage 6: Perspective Warp / Document Cropping (individually timed)
        active_stage = "warped"
        target = image
        was_cropped = False
        if crop and (corners is not None or detected):
            job_manager.update_stage(job_id, "warped", status="running", current_stage="warped")
            t_w = time.perf_counter()
            target = warp_from_corners(image, active_corners)
            warp_ms = (time.perf_counter() - t_w) * 1000
            was_cropped = True
            dims = _save_stage_image(job_dir, "stage_warped.png", target)
            job_manager.update_stage(
                job_id,
                "warped",
                status="completed",
                elapsed_ms=warp_ms,
                dimensions=dims,
                image_stage_id="warped",
                image_filename="stage_warped.png",
                progress=74,
                current_stage="illumination_cleanup",
            )
        else:
            job_manager.update_stage(
                job_id,
                "warped",
                status="skipped",
                progress=74,
                current_stage="illumination_cleanup",
            )

        # Stages 7 & 8: produced together by ONE DocuLensEngine.enhance() call.
        # Auto-orient upside-down or sideways documents via Tesseract OSD before enhancing.
        target, _rot_deg = _engine.detect_and_fix_orientation(target)

        active_stage = "illumination_cleanup"
        job_manager.update_stage(
            job_id, "illumination_cleanup", status="running", current_stage="illumination_cleanup"
        )
        job_manager.update_stage(job_id, "final", status="running")
        t_e = time.perf_counter()
        enhanced, enh_steps = _engine.enhance(target, preset=preset, return_steps=True)
        enh_ms = (time.perf_counter() - t_e) * 1000

        illum_key = None
        if "illumination_normalized" in enh_steps:
            illum_key = "illumination_normalized"
        elif "shadow_removed" in enh_steps:
            illum_key = "shadow_removed"

        if illum_key:
            fname = f"stage_{illum_key}.png"
            dims = _save_stage_image(job_dir, fname, enh_steps[illum_key])
            job_manager.update_stage(
                job_id,
                "illumination_cleanup",
                status="completed",
                elapsed_ms=enh_ms,
                dimensions=dims,
                image_stage_id=illum_key,
                image_filename=fname,
                progress=88,
                current_stage="final",
            )
        else:
            # The Original preset performs no illumination step; nothing to time.
            job_manager.update_stage(
                job_id,
                "illumination_cleanup",
                status="skipped",
                progress=88,
                current_stage="final",
            )

        active_stage = "final"
        final_dims = _save_stage_image(job_dir, "final.png", enhanced)
        final_analysis = compute_image_analysis(target)

        job_manager.update_stage(
            job_id,
            "final",
            status="completed",
            elapsed_ms=enh_ms,
            dimensions=final_dims,
            image_stage_id="final",
            image_filename="final.png",
            progress=100,
            current_stage="final",
        )

        total_ms = (time.perf_counter() - t_total) * 1000
        job_manager.mark_completed(
            job_id,
            cropped=was_cropped,
            final_dimensions=final_dims,
            final_analysis=final_analysis,
            processing_elapsed_ms=total_ms,
        )
    except Exception as exc:
        job_manager.mark_failed(
            job_id,
            f"Processing failed during stage '{active_stage}': {exc}",
            failed_stage_id=active_stage,
        )
