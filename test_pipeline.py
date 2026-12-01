import json
import os
import time
import cv2
import numpy as np
from detection import detect_corners, order_points
from dip_engine import process_scan


def _polygon_iou(poly_a: np.ndarray, poly_b: np.ndarray, width: int, height: int) -> float:
    """Computes IoU between two 4-point polygons."""
    mask_a = np.zeros((height, width), dtype=np.uint8)
    mask_b = np.zeros((height, width), dtype=np.uint8)
    cv2.fillPoly(mask_a, [np.int32(poly_a)], 1)
    cv2.fillPoly(mask_b, [np.int32(poly_b)], 1)
    intersection = int(np.logical_and(mask_a, mask_b).sum())
    union = int(np.logical_or(mask_a, mask_b).sum())
    return intersection / union if union > 0 else 0.0


def run_evaluation():
    dataset_dir = "doculens_dataset/images"
    with open("doculens_dataset/ground_truth.json", "r") as f:
        ground_truth = json.load(f)

    total_images = len(ground_truth)
    detection_successes = 0
    ious = []
    corner_errors = []
    failure_log = []
    color_means = []
    bw_white_ratios = []

    print(f"Starting evaluation on {total_images} images...")
    t_start = time.perf_counter()

    for idx, (filename, norm_pts) in enumerate(ground_truth.items()):
        filepath = os.path.join(dataset_dir, filename)
        image = cv2.imread(filepath)
        if image is None:
            failure_log.append(filename)
            continue

        h, w = image.shape[:2]
        gt_pts = order_points(np.array(norm_pts, dtype=np.float32) * np.array([w, h], dtype=np.float32))

        corners, detected = detect_corners(image)
        if detected:
            detection_successes += 1
            pred_pts = order_points(np.array(corners, dtype=np.float32))
            iou = _polygon_iou(gt_pts, pred_pts, w, h)
            norm_err = float(np.mean(np.linalg.norm(gt_pts - pred_pts, axis=1) / np.hypot(w, h)))
            ious.append(iou)
            corner_errors.append(norm_err)

            # Sample enhancement quality on every 5th detected image to keep runtime fast
            if idx % 5 == 0:
                res_color = process_scan(image, corners=corners, preset="color_scan", crop=True)
                res_bw = process_scan(image, corners=corners, preset="bw_crisp", crop=True)
                color_means.append(float(res_color["enhanced_image"].mean()))
                bw_white_ratios.append(float((res_bw["enhanced_image"] > 200).mean()))
        else:
            failure_log.append(filename)

    elapsed = time.perf_counter() - t_start
    det_rate = (detection_successes / total_images) * 100.0
    iou_80 = sum(i >= 0.80 for i in ious)
    iou_90 = sum(i >= 0.90 for i in ious)

    print("\n=== FINAL METRICS ===")
    print(f"Detection Rate: {detection_successes}/{total_images} ({det_rate:.2f}%)")
    print(f"Mean IoU (detected): {np.mean(ious):.4f} | Median IoU: {np.median(ious):.4f}")
    print(f"IoU >= 0.80: {iou_80}/{total_images} ({100.0 * iou_80 / total_images:.2f}%)")
    print(f"IoU >= 0.90: {iou_90}/{total_images} ({100.0 * iou_90 / total_images:.2f}%)")
    print(f"Mean Normalized Corner Error: {np.mean(corner_errors):.4f}")
    print(f"Sampled Color Scan Mean Brightness: {np.mean(color_means):.1f}/255")
    print(f"Sampled B&W Crisp White Paper Ratio: {np.mean(bw_white_ratios) * 100:.1f}%")
    print(f"Total Failures: {len(failure_log)} {failure_log}")
    print(f"Total Evaluation Time: {elapsed:.2f}s")


if __name__ == "__main__":
    run_evaluation()
