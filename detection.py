from __future__ import annotations

import cv2
import numpy as np


def order_points(pts: np.ndarray | list) -> np.ndarray:
    """
    Orders 4 corner points consistently as (TL, TR, BR, BL) using centroid-angle
    sorting so heavily rotated or perspective-tilted documents never twist.
    """
    pts = np.asarray(pts, dtype="float32").reshape(4, 2)
    center = pts.mean(axis=0)
    angles = np.arctan2(pts[:, 1] - center[1], pts[:, 0] - center[0])
    cw_order = pts[np.argsort(angles)]
    tl_idx = int(np.argmin(cw_order.sum(axis=1)))
    return np.roll(cw_order, -tl_idx, axis=0).astype("float32")


def _validate_quad(
    pts: np.ndarray,
    img_area: float,
    min_area_ratio: float = 0.05,
    max_area_ratio: float = 0.98,
    min_ratio: float = 0.15,
    max_ratio: float = 6.5,
    min_angle: float = 35.0,
    max_angle: float = 145.0,
) -> tuple[bool, float]:
    """Validates quad area, aspect ratio, convexity, and interior angles."""
    ordered = order_points(pts)
    area = float(cv2.contourArea(ordered))
    if area < min_area_ratio * img_area or area > max_area_ratio * img_area:
        return False, 0.0

    if not cv2.isContourConvex(ordered.reshape(-1, 1, 2).astype(np.int32)):
        return False, 0.0

    tl, tr, br, bl = ordered
    w = max(float(np.linalg.norm(br - bl)), float(np.linalg.norm(tr - tl)))
    h = max(float(np.linalg.norm(tr - br)), float(np.linalg.norm(tl - bl)))
    if h < 1.0 or w < 1.0 or not (min_ratio <= (w / h) <= max_ratio):
        return False, 0.0

    pts_list = [tl, tr, br, bl]
    max_dev = 0.0
    for i in range(4):
        v1 = pts_list[(i - 1) % 4] - pts_list[i]
        v2 = pts_list[(i + 1) % 4] - pts_list[i]
        denom = float(np.linalg.norm(v1) * np.linalg.norm(v2))
        if denom < 1e-6:
            return False, 0.0
        angle = float(np.degrees(np.arccos(np.clip(np.dot(v1, v2) / denom, -1.0, 1.0))))
        if not (min_angle <= angle <= max_angle):
            return False, 0.0
        max_dev = max(max_dev, abs(angle - 90.0))

    return True, max(0.0, 1.0 - (max_dev / 55.0))


def _default_inset_corners(h: int, w: int, margin: float = 0.05) -> list[list[float]]:
    """Returns a 5% inset rectangle so the UI always has draggable corner handles."""
    mx, my = w * margin, h * margin
    return [
        [round(mx, 1), round(my, 1)],
        [round(w - mx, 1), round(my, 1)],
        [round(w - mx, 1), round(h - my, 1)],
        [round(mx, 1), round(h - my, 1)],
    ]


def _draw_detected_contour(image: np.ndarray, corners: list | np.ndarray) -> np.ndarray:
    """Draws the detected 4-point polygon and corner markers on a copy of the image."""
    vis = image.copy()
    pts = np.asarray(corners, dtype=np.int32).reshape(-1, 1, 2)
    thickness = max(2, int(round(max(image.shape[:2]) / 300.0)))
    radius = max(5, thickness * 3)
    cv2.polylines(vis, [pts], isClosed=True, color=(0, 255, 0), thickness=thickness)
    for pt in pts.reshape(-1, 2):
        cv2.circle(vis, (int(pt[0]), int(pt[1])), radius, (0, 0, 255), -1)
    return vis


def _compute_edge_magnitude(lab: np.ndarray) -> np.ndarray:
    """Computes a normalized [0, 1] multi-channel edge magnitude map from Lab."""
    smooth = cv2.medianBlur(lab, 7)
    l_ch, a_ch, b_ch = cv2.split(smooth)

    def _grad(ch: np.ndarray) -> np.ndarray:
        gx = cv2.Sobel(ch, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(ch, cv2.CV_32F, 0, 1, ksize=3)
        return cv2.magnitude(gx, gy)

    combined = np.maximum(_grad(l_ch), np.maximum(_grad(a_ch) * 1.4, _grad(b_ch) * 1.4))
    scale = float(np.percentile(combined, 99.5))
    if scale <= 1e-6:
        return np.zeros_like(combined, dtype=np.float32)
    return np.clip(combined / scale, 0.0, 1.0)


def _orient_foreground_mask(mask: np.ndarray) -> np.ndarray:
    """Inverts a binary mask if more than 55% of the image border is white."""
    border = np.concatenate([mask[0, :], mask[-1, :], mask[:, 0], mask[:, -1]])
    if float(np.mean(border > 127)) > 0.55:
        return cv2.bitwise_not(mask)
    return mask


def _grabcut_mask(bgr_small: np.ndarray, work_w: int, work_h: int) -> np.ndarray | None:
    """Runs fast 2-iteration GrabCut on a downscaled thumbnail to isolate the document."""
    h, w = bgr_small.shape[:2]
    if h < 20 or w < 20:
        return None
    mask = np.zeros((h, w), dtype=np.uint8)
    rect = (
        max(1, int(w * 0.03)),
        max(1, int(h * 0.03)),
        min(w - 2, max(10, int(w * 0.94))),
        min(h - 2, max(10, int(h * 0.94))),
    )
    bgd_model = np.zeros((1, 65), np.float64)
    fgd_model = np.zeros((1, 65), np.float64)
    try:
        cv2.setRNGSeed(1)
        cv2.grabCut(bgr_small, mask, rect, bgd_model, fgd_model, 2, cv2.GC_INIT_WITH_RECT)
    except cv2.error:
        return None
    fg = np.where((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD), np.uint8(255), np.uint8(0))
    if float(np.mean(fg > 0)) < 0.04:
        return None
    return cv2.resize(fg, (work_w, work_h), interpolation=cv2.INTER_NEAREST)


def _contours_to_quads(binary_map: np.ndarray, img_area: float) -> list[tuple[np.ndarray, float]]:
    """Extracts valid 4-point convex quads from contours and their convex hulls."""
    padded = cv2.copyMakeBorder(binary_map, 2, 2, 2, 2, cv2.BORDER_CONSTANT, value=0)
    contours, _ = cv2.findContours(padded, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    contours = sorted(contours, key=cv2.contourArea, reverse=True)[:8]

    results = []
    for c in contours:
        area = cv2.contourArea(c)
        if area < 0.05 * img_area or area > 0.98 * img_area:
            continue

        for src in (c, cv2.convexHull(c)):
            peri = cv2.arcLength(src, True)
            if peri <= 0:
                continue
            found = False
            for eps in np.linspace(0.01, 0.08, 15):
                approx = cv2.approxPolyDP(src, eps * peri, True)
                if len(approx) == 4:
                    pts = approx.reshape(4, 2).astype(np.float32) - 2.0
                    ok, ang_score = _validate_quad(pts, img_area)
                    if ok:
                        results.append((order_points(pts), ang_score))
                        found = True
                        break
            if found:
                break
    return results


def _intersect_lines(l1: tuple[float, float, float], l2: tuple[float, float, float]) -> np.ndarray | None:
    nx1, ny1, r1 = l1
    nx2, ny2, r2 = l2
    det = nx1 * ny2 - nx2 * ny1
    if abs(det) < 1e-4:
        return None
    return np.array([(r1 * ny2 - r2 * ny1) / det, (nx1 * r2 - nx2 * r1) / det], dtype=np.float32)


def _cluster_lines(lines: list[tuple[float, float, float, float]], rho_tol: float = 14.0):
    if not lines:
        return []
    clusters: list[tuple[float, float, float, float]] = []
    for nx, ny, rho, w in sorted(lines, key=lambda x: -x[3]):
        merged = False
        for i, (cnx, cny, crho, cw) in enumerate(clusters):
            dot = nx * cnx + ny * cny
            if abs(dot) > 0.96:
                s_rho = rho if dot >= 0 else -rho
                if abs(s_rho - crho) < rho_tol:
                    tot = cw + w
                    snx, sny = (nx, ny) if dot >= 0 else (-nx, -ny)
                    nnx, nny = (cnx * cw + snx * w) / tot, (cny * cw + sny * w) / tot
                    norm = float(np.hypot(nnx, nny)) or 1.0
                    clusters[i] = (nnx / norm, nny / norm, (crho * cw + s_rho * w) / tot, tot)
                    merged = True
                    break
        if not merged:
            clusters.append((nx, ny, rho, w))
    return sorted(clusters, key=lambda x: x[2])


def _hough_quads_from_mask(mask: np.ndarray, img_area: float) -> list[tuple[np.ndarray, float]]:
    """Fits 4 boundary lines via HoughLinesP on the hole-filled external contour."""
    h, w = mask.shape
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return []
    largest = max(contours, key=cv2.contourArea)
    if cv2.contourArea(largest) < 0.05 * img_area:
        return []

    filled = np.zeros_like(mask)
    cv2.drawContours(filled, [largest], -1, 255, thickness=cv2.FILLED)
    # 1px black border ensures documents touching frame edges still yield boundary lines
    padded_filled = cv2.copyMakeBorder(filled, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
    outline = cv2.Canny(padded_filled, 50, 150)

    raw_lines = cv2.HoughLinesP(
        outline,
        1,
        np.pi / 180.0,
        threshold=28,
        minLineLength=max(35, int(min(h, w) * 0.14)),
        maxLineGap=45,
    )
    if raw_lines is None:
        return []

    parsed = []
    hist = np.zeros(18, dtype=np.float32)
    for x1, y1, x2, y2 in raw_lines.reshape(-1, 4):
        x1, y1, x2, y2 = x1 - 1, y1 - 1, x2 - 1, y2 - 1
        dx, dy = float(x2 - x1), float(y2 - y1)
        length = float(np.hypot(dx, dy))
        if length < 1e-3:
            continue
        theta = float(np.degrees(np.arctan2(dy, dx)) % 180.0)
        nx, ny = -dy / length, dx / length
        if nx < 0 or (abs(nx) < 1e-6 and ny < 0):
            nx, ny = -nx, -ny
        rho = nx * 0.5 * (x1 + x2) + ny * 0.5 * (y1 + y2)
        parsed.append((theta, nx, ny, rho, length))
        hist[int(theta // 10.0) % 18] += length

    theta0 = int(np.argmax(hist)) * 10.0 + 5.0
    theta1 = (theta0 + 90.0) % 180.0

    def _ang_diff(a: float, b: float) -> float:
        d = abs(a - b) % 180.0
        return min(d, 180.0 - d)

    la = _cluster_lines([(nx, ny, rho, ln) for th, nx, ny, rho, ln in parsed if _ang_diff(th, theta0) <= 28.0])
    lb = _cluster_lines([(nx, ny, rho, ln) for th, nx, ny, rho, ln in parsed if _ang_diff(th, theta1) <= 28.0])
    if len(la) < 2 or len(lb) < 2:
        return []

    if len(la) > 4:
        la = sorted(sorted(la, key=lambda x: -x[3])[:5], key=lambda x: x[2])
    if len(lb) > 4:
        lb = sorted(sorted(lb, key=lambda x: -x[3])[:5], key=lambda x: x[2])

    min_sep = 0.14 * min(h, w)
    out = []
    for i in range(len(la)):
        for j in range(i + 1, len(la)):
            if abs(la[j][2] - la[i][2]) < min_sep:
                continue
            for k in range(len(lb)):
                for m in range(k + 1, len(lb)):
                    if abs(lb[m][2] - lb[k][2]) < min_sep:
                        continue
                    pts_list = [
                        _intersect_lines(la[i][:3], lb[k][:3]),
                        _intersect_lines(la[i][:3], lb[m][:3]),
                        _intersect_lines(la[j][:3], lb[m][:3]),
                        _intersect_lines(la[j][:3], lb[k][:3]),
                    ]
                    if any(p is None for p in pts_list):
                        continue
                    pts = np.stack(pts_list, axis=0)
                    if (
                        np.any(pts[:, 0] < -0.08 * w)
                        or np.any(pts[:, 0] > 1.08 * w)
                        or np.any(pts[:, 1] < -0.08 * h)
                        or np.any(pts[:, 1] > 1.08 * h)
                    ):
                        continue
                    pts[:, 0] = np.clip(pts[:, 0], 0.0, w - 1.0)
                    pts[:, 1] = np.clip(pts[:, 1], 0.0, h - 1.0)
                    ok, ang_score = _validate_quad(pts, img_area)
                    if ok:
                        out.append((order_points(pts), ang_score))
    return out


def _trim_dark_corner_slivers(
    pts: np.ndarray,
    l_ch: np.ndarray,
    ink_mask: np.ndarray,
) -> np.ndarray:
    """
    Shaves small dark desk slivers trapped inside a convex-hull quad along
    curled corners/edges without cutting into interior text strokes.
    """
    h, w = l_ch.shape
    mask_poly = np.zeros((h, w), dtype=np.uint8)
    cv2.fillPoly(mask_poly, [pts.astype(np.int32)], 255)
    inside_l = l_ch[mask_poly > 0]
    if inside_l.size < 100:
        return pts

    paper_l = float(np.percentile(inside_l, 70))
    refined = pts.copy()
    centroid = refined.mean(axis=0)

    for i in range(4):
        p1 = refined[i]
        p2 = refined[(i + 1) % 4]
        # Skip edges hugging the camera frame boundary
        if (
            (p1[0] <= 4 and p2[0] <= 4)
            or (p1[0] >= w - 5 and p2[0] >= w - 5)
            or (p1[1] <= 4 and p2[1] <= 4)
            or (p1[1] >= h - 5 and p2[1] >= h - 5)
        ):
            continue

        vec = p2 - p1
        elen = float(np.linalg.norm(vec))
        if elen < 20.0:
            continue
        normal = np.array([-vec[1], vec[0]], dtype=np.float32) / elen
        if np.dot(normal, centroid - 0.5 * (p1 + p2)) < 0:
            normal = -normal

        # Sample a thin strip 1..7px inside the edge
        ts = np.linspace(0.05, 0.95, 24)[:, None]
        seg = p1[None, :] * (1.0 - ts) + p2[None, :] * ts
        best_shift = 0
        for shift in (2, 4, 6, 8):
            probe = seg + normal[None, :] * float(shift - 1)
            px = np.clip(np.round(probe[:, 0]).astype(int), 0, w - 1)
            py = np.clip(np.round(probe[:, 1]).astype(int), 0, h - 1)
            dark_frac = float(np.mean(l_ch[py, px] < (paper_l - 38.0)))
            ink_frac = float(np.mean(ink_mask[py, px] > 0))
            # Only nudge inward if the strip is mostly dark desk and not text
            if dark_frac > 0.35 and ink_frac < 0.12:
                best_shift = shift
            else:
                break

        if best_shift > 0:
            refined[i] = np.clip(p1 + normal * float(best_shift), [0, 0], [w - 1, h - 1])
            refined[(i + 1) % 4] = np.clip(p2 + normal * float(best_shift), [0, 0], [w - 1, h - 1])

    return order_points(refined)


def _score_quad(
    pts: np.ndarray,
    angle_score: float,
    grad_map: np.ndarray,
    lab_f32: np.ndarray,
    ink_mask: np.ndarray | None = None,
) -> float:
    """
    Scores a candidate quad by edge support, Lab boundary contrast, area,
    geometry, ink-crossing penalty, and paper-continuity guard.
    """
    h, w = grad_map.shape
    area_ratio = float(cv2.contourArea(pts)) / float(h * w)
    grad_dil = cv2.dilate(grad_map, np.ones((5, 5), np.uint8))

    edge_scores, contrast_scores = [], []
    in_ring_lab, out_ring_lab = [], []
    same_paper_edges = 0
    ink_cut_paper_edges = 0
    ink_hits, ink_total = 0, 0
    border_touch = 0
    centroid = pts.mean(axis=0)

    for i in range(4):
        p1, p2 = pts[i], pts[(i + 1) % 4]
        is_border_edge = (
            (p1[0] <= 4 and p2[0] <= 4)
            or (p1[0] >= w - 5 and p2[0] >= w - 5)
            or (p1[1] <= 4 and p2[1] <= 4)
            or (p1[1] >= h - 5 and p2[1] >= h - 5)
        )
        if is_border_edge:
            border_touch += 1

        ts = np.linspace(0.06, 0.94, 24)[:, None]
        seg = p1[None, :] * (1.0 - ts) + p2[None, :] * ts
        xs = np.clip(np.round(seg[:, 0]).astype(int), 0, w - 1)
        ys = np.clip(np.round(seg[:, 1]).astype(int), 0, h - 1)
        if is_border_edge:
            # Frame-hugging edge has no Sobel gradient; grant neutral support if it's paper
            edge_scores.append(0.55 if float(np.mean(lab_f32[ys, xs, 0])) > 140.0 else 0.10)
        else:
            edge_scores.append(float(np.mean(grad_dil[ys, xs])))

        vec = p2 - p1
        elen = float(np.linalg.norm(vec))
        if elen > 1e-3:
            normal = np.array([-vec[1], vec[0]], dtype=np.float32) / elen
            if np.dot(normal, centroid - 0.5 * (p1 + p2)) < 0:
                normal = -normal

            # Ink-crossing check along non-border edges (2..6px inside)
            edge_ink_frac = 0.0
            if ink_mask is not None and not is_border_edge:
                e_hits, e_tot = 0, 0
                for d_in in (2.0, 4.0, 6.0):
                    in_band = seg + normal[None, :] * d_in
                    ix = np.clip(np.round(in_band[:, 0]).astype(int), 0, w - 1)
                    iy = np.clip(np.round(in_band[:, 1]).astype(int), 0, h - 1)
                    e_hits += int(np.sum(ink_mask[iy, ix] > 0))
                    e_tot += len(ix)
                ink_hits += e_hits
                ink_total += e_tot
                if e_tot > 0:
                    edge_ink_frac = float(e_hits) / float(e_tot)

            in_pts = seg + normal[None, :] * 8.0
            out_pts = seg - normal[None, :] * 8.0
            valid = (
                (in_pts[:, 0] >= 0)
                & (in_pts[:, 0] < w)
                & (in_pts[:, 1] >= 0)
                & (in_pts[:, 1] < h)
                & (out_pts[:, 0] >= 0)
                & (out_pts[:, 0] < w)
                & (out_pts[:, 1] >= 0)
                & (out_pts[:, 1] < h)
            )
            if np.any(valid):
                in_lab_pts = lab_f32[in_pts[valid, 1].astype(int), in_pts[valid, 0].astype(int)]
                out_lab_pts = lab_f32[out_pts[valid, 1].astype(int), out_pts[valid, 0].astype(int)]
                in_ring_lab.append(in_lab_pts)
                out_ring_lab.append(out_lab_pts)
                diff = np.linalg.norm(in_lab_pts - out_lab_pts, axis=1)
                contrast_scores.append(float(np.clip(np.mean(diff) / 45.0, 0.0, 1.0)))
                if not is_border_edge and len(in_lab_pts) >= 6:
                    k_e = max(3, int(len(in_lab_pts) * 0.40))
                    e_in = in_lab_pts[np.argsort(in_lab_pts[:, 0])[-k_e:]]
                    e_out = out_lab_pts[np.argsort(out_lab_pts[:, 0])[-k_e:]]
                    e_de = float(np.linalg.norm(np.median(e_in, axis=0) - np.median(e_out, axis=0)))
                    if e_de < 6.5:
                        same_paper_edges += 1
                    if e_de < 7.5 and edge_ink_frac > 0.10:
                        ink_cut_paper_edges += 1

    mean_edge = float(np.mean(edge_scores)) if edge_scores else 0.0
    min_edge = float(np.min(edge_scores)) if edge_scores else 0.0
    mean_contrast = float(np.mean(contrast_scores)) if contrast_scores else 0.0
    border_corners = int(
        np.sum((pts[:, 0] <= 3.0) | (pts[:, 0] >= w - 4.0) | (pts[:, 1] <= 3.0) | (pts[:, 1] >= h - 4.0))
    )
    area_score = float(np.clip(area_ratio, 0.05, 0.90) ** 0.25)
    # Soften border_touch penalty when only 1-2 edges touch frame (e.g. tall receipt)
    penalty = 0.07 * border_touch + 0.06 * max(0, border_corners - 2)

    # 1. Ink-crossing penalty: penalize edges slicing through printed characters
    if ink_total > 0:
        ink_frac = float(ink_hits) / float(ink_total)
        if ink_frac > 0.10:
            penalty += min(0.55, 0.18 + (ink_frac - 0.10) * 2.5)

    # 2. Paper-continuity guard: compare brightest 40% Lab pixels inside vs outside rings
    if in_ring_lab and out_ring_lab:
        in_all = np.concatenate(in_ring_lab, axis=0)
        out_all = np.concatenate(out_ring_lab, axis=0)
        if len(in_all) >= 10 and len(out_all) >= 10:
            k_in = max(4, int(len(in_all) * 0.40))
            k_out = max(4, int(len(out_all) * 0.40))
            in_top = in_all[np.argsort(in_all[:, 0])[-k_in:]]
            out_top = out_all[np.argsort(out_all[:, 0])[-k_out:]]
            delta_e = float(np.linalg.norm(np.median(in_top, axis=0) - np.median(out_top, axis=0)))
            if delta_e < 4.5:
                penalty += 0.25 * (1.0 - delta_e / 4.5)
    if same_paper_edges >= 2:
        penalty += 0.30
    if ink_cut_paper_edges >= 1:
        penalty += 0.25

    # 3. Inner-photo / dark-graphic guard
    if area_ratio < 0.55:
        mask_in = np.zeros((h, w), dtype=np.uint8)
        cv2.fillPoly(mask_in, [pts.astype(np.int32)], 255)
        ring = cv2.dilate(mask_in, np.ones((21, 21), np.uint8)) - mask_in
        l_ch = lab_f32[:, :, 0]
        if np.any(mask_in > 0) and np.any(ring > 0):
            l_in = float(np.mean(l_ch[mask_in > 0]))
            l_out = float(np.mean(l_ch[ring > 0]))
            if l_out > 185.0 and l_in < l_out - 25.0:
                penalty += 0.45

    return 0.40 * mean_edge + 0.22 * min_edge + 0.25 * mean_contrast + 0.13 * area_score + 0.10 * angle_score - penalty


def detect_corners(image_input, return_steps: bool = False):
    """
    Detects document corners using a multi-paradigm classical CV pipeline:
      1. Multi-channel Lab edge & text-suppressed Canny contours
      2. Otsu, HSV Saturation, and Border-Lab distance foreground masks
      3. Fast downscaled GrabCut foreground segmentation
      4. Hough-line 4-edge intersection on foreground masks
      5. Unified geometric & boundary-evidence scoring

    Returns:
      - If return_steps=False: (corners, auto_detected)
      - If return_steps=True:  (corners, auto_detected, steps_dict)
    """
    image = cv2.imread(image_input) if isinstance(image_input, str) else image_input
    if image is None:
        return ([], False, {}) if return_steps else ([], False)

    orig_h, orig_w = image.shape[:2]
    scale = max(orig_h, orig_w) / 640.0
    work_w = max(1, int(round(orig_w / scale)))
    work_h = max(1, int(round(orig_h / scale)))
    resized = cv2.resize(image, (work_w, work_h), interpolation=cv2.INTER_AREA)
    img_area = float(work_w * work_h)

    lab = cv2.cvtColor(resized, cv2.COLOR_BGR2LAB)
    lab_f32 = lab.astype(np.float32)
    l_ch = lab[:, :, 0]
    grad_map = _compute_edge_magnitude(lab)

    k9 = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
    k17 = cv2.getStructuringElement(cv2.MORPH_RECT, (17, 17))
    k5 = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    k_open = cv2.getStructuringElement(cv2.MORPH_RECT, (11, 11))

    blurred_l = cv2.GaussianBlur(cv2.morphologyEx(l_ch, cv2.MORPH_CLOSE, k9), (5, 5), 0)
    v = float(np.median(blurred_l))

    canny_auto = cv2.morphologyEx(
        cv2.Canny(blurred_l, int(max(0, 0.60 * v)), int(min(255, 1.25 * v))), cv2.MORPH_CLOSE, k5
    )
    canny_sens = cv2.morphologyEx(cv2.Canny(blurred_l, 25, 90), cv2.MORPH_CLOSE, k5)

    _, grad_bin = cv2.threshold((grad_map * 255).astype(np.uint8), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    grad_bin = cv2.morphologyEx(grad_bin, cv2.MORPH_CLOSE, k5)

    _, otsu = cv2.threshold(blurred_l, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    otsu_fg = _orient_foreground_mask(cv2.morphologyEx(otsu, cv2.MORPH_CLOSE, k9))

    hsv = cv2.cvtColor(resized, cv2.COLOR_BGR2HSV)
    _, sat_mask = cv2.threshold(cv2.GaussianBlur(hsv[:, :, 1], (5, 5), 0), 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    sat_fg = _orient_foreground_mask(cv2.morphologyEx(sat_mask, cv2.MORPH_CLOSE, k9))

    mx, my = max(2, int(work_w * 0.04)), max(2, int(work_h * 0.04))
    border_px = np.concatenate(
        [
            lab_f32[:my, :, :].reshape(-1, 3),
            lab_f32[-my:, :, :].reshape(-1, 3),
            lab_f32[:, :mx, :].reshape(-1, 3),
            lab_f32[:, -mx:, :].reshape(-1, 3),
        ],
        axis=0,
    )
    bg_lab = np.median(border_px, axis=0)
    lab_dist = np.linalg.norm(lab_f32 - bg_lab[None, None, :], axis=2)
    dist_u8 = np.clip(lab_dist * (255.0 / max(float(np.max(lab_dist)), 1.0)), 0, 255).astype(np.uint8)
    _, dist_mask = cv2.threshold(cv2.GaussianBlur(dist_u8, (5, 5), 0), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    dist_fg = _orient_foreground_mask(cv2.morphologyEx(dist_mask, cv2.MORPH_CLOSE, k9))

    # Low-threshold border distance mask: catches light/pastel documents
    dist_low = np.where(lab_dist > 12.0, np.uint8(255), np.uint8(0))
    dist_low_fg = _orient_foreground_mask(cv2.morphologyEx(dist_low, cv2.MORPH_CLOSE, k9))

    # High-saturation foreground mask: catches colored cards
    sat_high = np.where(hsv[:, :, 1] > 22, np.uint8(255), np.uint8(0))
    sat_high_fg = _orient_foreground_mask(cv2.morphologyEx(sat_high, cv2.MORPH_CLOSE, k9))

    # Bright-colored card mask: separates pastel/light documents from both white bg and dark objects
    pastel_fg = _orient_foreground_mask(
        cv2.morphologyEx(np.where((lab_dist > 10.0) & (l_ch > 150), np.uint8(255), np.uint8(0)), cv2.MORPH_CLOSE, k9)
    )

    gc_scale = max(work_w, work_h) / 220.0
    gc_small = cv2.resize(
        resized,
        (max(20, int(work_w / gc_scale)), max(20, int(work_h / gc_scale))),
        interpolation=cv2.INTER_AREA,
    )
    gc_fg = _grabcut_mask(gc_small, work_w, work_h)

    tagged: list[tuple[np.ndarray, float, np.ndarray]] = []
    cue_maps = [canny_auto, canny_sens, grad_bin, otsu_fg, sat_fg, sat_high_fg, dist_fg, dist_low_fg, pastel_fg]
    if gc_fg is not None:
        cue_maps.append(gc_fg)

    for cmap in cue_maps:
        for pts, ang in _contours_to_quads(cmap, img_area):
            tagged.append((pts, ang, cmap))

    blurred_large = cv2.GaussianBlur(cv2.morphologyEx(l_ch, cv2.MORPH_CLOSE, k17), (5, 5), 0)
    _, otsu_l = cv2.threshold(blurred_large, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    otsu_large_fg = _orient_foreground_mask(cv2.morphologyEx(otsu_l, cv2.MORPH_CLOSE, k17))

    hough_masks = [otsu_fg, otsu_large_fg, dist_fg]
    if gc_fg is not None:
        hough_masks.append(gc_fg)
    for fg_mask in hough_masks:
        opened = cv2.morphologyEx(fg_mask, cv2.MORPH_OPEN, k_open)
        for pts, ang in _hough_quads_from_mask(opened, img_area):
            tagged.append((pts, ang, opened))

    if not tagged:
        adap = cv2.adaptiveThreshold(blurred_l, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 6)
        adap_closed = cv2.morphologyEx(adap, cv2.MORPH_CLOSE, k5)
        for pts, ang in _contours_to_quads(adap_closed, img_area):
            tagged.append((pts, ang, adap_closed))

    deduped: list[tuple[np.ndarray, float, np.ndarray]] = []
    for pts, ang, src_map in tagged:
        if not any(float(np.mean(np.linalg.norm(pts - u_pts, axis=1))) < 12.0 for u_pts, _, _ in deduped):
            deduped.append((pts, ang, src_map))

    if not deduped:
        fallback = _default_inset_corners(orig_h, orig_w)
        if not return_steps:
            return fallback, False
        return fallback, False, {
            "grayscale_blurred": blurred_l,
            "edge_map": canny_auto,
            "detected_contour": _draw_detected_contour(image, fallback),
        }

    ink_mask = cv2.adaptiveThreshold(
        l_ch, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 21, 10
    )

    best_pts, best_score, best_map = None, -1.0, canny_auto
    for pts, ang, src_map in deduped:
        score = _score_quad(pts, ang, grad_map, lab_f32, ink_mask=ink_mask)
        if score > best_score:
            best_score, best_pts, best_map = score, pts, src_map

    # If the image's outer border is already mostly bright paper (>60%), the document
    # fills the frame — reject any small interior sub-crop (<75% area) like a photo/shirt.
    border_l = np.concatenate([
        l_ch[:my, :].ravel(), l_ch[-my:, :].ravel(),
        l_ch[:, :mx].ravel(), l_ch[:, -mx:].ravel(),
    ])
    border_s = np.concatenate([
        hsv[:my, :, 1].ravel(), hsv[-my:, :, 1].ravel(),
        hsv[:, :mx, 1].ravel(), hsv[:, -mx:, 1].ravel(),
    ])
    border_paper_frac = float(np.mean((border_l > 185) & (border_s < 40)))
    if best_pts is not None and border_paper_frac > 0.60:
        if (cv2.contourArea(best_pts) / img_area) < 0.75:
            # Reject dark interior sub-crops (e.g. photo/shirt) inside a full-frame white card,
            # while allowing bright/pastel cards on a pure white studio background
            m_in = np.zeros((work_h, work_w), dtype=np.uint8)
            cv2.fillPoly(m_in, [best_pts.astype(np.int32)], 255)
            if float(np.mean(l_ch[m_in > 0])) < 140.0:
                best_pts = None

    if best_pts is None or best_score < 0.20:
        fallback = _default_inset_corners(orig_h, orig_w)
        if not return_steps:
            return fallback, False
        return fallback, False, {
            "grayscale_blurred": blurred_l,
            "edge_map": canny_auto,
            "detected_contour": _draw_detected_contour(image, fallback),
        }

    best_pts = _trim_dark_corner_slivers(best_pts, l_ch, ink_mask)

    scale_xy = np.array([orig_w / float(work_w), orig_h / float(work_h)], dtype=np.float32)
    final_pts = order_points(best_pts * scale_xy)
    corners_out = [[round(float(x), 1), round(float(y), 1)] for x, y in final_pts]

    if not return_steps:
        return corners_out, True

    return corners_out, True, {
        "grayscale_blurred": blurred_l,
        "edge_map": best_map,
        "detected_contour": _draw_detected_contour(image, corners_out),
    }


def _estimate_true_aspect_ratio(rect: np.ndarray, img_w: int, img_h: int) -> float | None:
    """
    Estimates the true width/height aspect ratio of a perspective-tilted rectangle
    using vanishing points. Returns None if sides are nearly parallel.
    """
    tl, tr, br, bl = rect
    p1 = np.array([tl[0], tl[1], 1.0], dtype=np.float64)
    p2 = np.array([tr[0], tr[1], 1.0], dtype=np.float64)
    p3 = np.array([bl[0], bl[1], 1.0], dtype=np.float64)
    p4 = np.array([br[0], br[1], 1.0], dtype=np.float64)

    u0, v0 = img_w * 0.5, img_h * 0.5

    # Vanishing points of opposite edges
    m1 = np.cross(p1, p2)
    m2 = np.cross(p3, p4)
    vp_h = np.cross(m1, m2)

    n1 = np.cross(p1, p3)
    n2 = np.cross(p2, p4)
    vp_v = np.cross(n1, n2)

    if abs(vp_h[2]) < 1e-6 or abs(vp_v[2]) < 1e-6:
        return None

    vh_x, vh_y = vp_h[0] / vp_h[2] - u0, vp_h[1] / vp_h[2] - v0
    vv_x, vv_y = vp_v[0] / vp_v[2] - u0, vp_v[1] / vp_v[2] - v0
    f2 = -(vh_x * vv_x + vh_y * vv_y)
    if f2 <= 100.0:
        return None

    # Camera intrinsic inverse K^-1
    K_inv = np.array(
        [[1.0, 0.0, -u0], [0.0, 1.0, -v0], [0.0, 0.0, np.sqrt(f2)]],
        dtype=np.float64,
    )

    try:
        M = np.column_stack([p1, p2, p3])
        lam = np.linalg.solve(M, p4)
    except np.linalg.LinAlgError:
        return None

    if abs(lam[0]) < 1e-6:
        return None

    n2_s = lam[1] / lam[0]
    n3_s = lam[2] / lam[0]
    v_w = K_inv @ (n2_s * p2 - p1)
    v_h = K_inv @ (n3_s * p3 - p1)
    norm_h = float(np.linalg.norm(v_h))
    if norm_h < 1e-6:
        return None

    ratio = float(np.linalg.norm(v_w)) / norm_h
    if 0.2 <= ratio <= 5.0:
        return ratio
    return None


def warp_from_corners(image: np.ndarray, corners: list | np.ndarray) -> np.ndarray:
    """
    Applies a perspective transform with vanishing-point aspect-ratio recovery
    so tilted/foreshortened documents warp to natural proportions.
    """
    pts = np.asarray(corners, dtype="float32").reshape(4, 2)
    rect = order_points(pts)
    tl, tr, br, bl = rect

    max_w = max(int(np.linalg.norm(br - bl)), int(np.linalg.norm(tr - tl)), 1)
    max_h = max(int(np.linalg.norm(tr - br)), int(np.linalg.norm(tl - bl)), 1)

    img_h, img_w = image.shape[:2]
    true_ratio = _estimate_true_aspect_ratio(rect, img_w, img_h)
    if true_ratio is not None:
        if true_ratio >= 1.0:
            max_h = max(1, int(round(max_w / true_ratio)))
        else:
            max_w = max(1, int(round(max_h * true_ratio)))

    # Ensure small/thumbnail crops upscale cleanly to a readable minimum resolution
    min_long_side = 800
    long_side = max(max_w, max_h)
    if 0 < long_side < min_long_side:
        up = float(min_long_side) / float(long_side)
        max_w = max(1, int(round(max_w * up)))
        max_h = max(1, int(round(max_h * up)))

    dst = np.array([[0, 0], [max_w - 1, 0], [max_w - 1, max_h - 1], [0, max_h - 1]], dtype="float32")
    M = cv2.getPerspectiveTransform(rect, dst)
    return cv2.warpPerspective(image, M, (max_w, max_h), flags=cv2.INTER_CUBIC)


def detect_and_warp(image_input) -> tuple[np.ndarray | None, np.ndarray | None]:
    """Convenience wrapper for batch document scanning scripts."""
    image = cv2.imread(image_input) if isinstance(image_input, str) else image_input
    if image is None:
        return None, None
    corners, detected = detect_corners(image)
    if not detected:
        return image, None
    return warp_from_corners(image, corners), np.array(corners, dtype="float32")