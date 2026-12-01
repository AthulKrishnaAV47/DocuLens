import cv2
import numpy as np


def order_points(pts: np.ndarray) -> np.ndarray:
    """Orders 4 corner points consistently as: top-left, top-right, bottom-right, bottom-left."""
    rect = np.zeros((4, 2), dtype="float32")
    s = pts.sum(axis=1)
    rect[0] = pts[np.argmin(s)]
    rect[2] = pts[np.argmax(s)]
    diff = np.diff(pts, axis=1)
    rect[1] = pts[np.argmin(diff)]
    rect[3] = pts[np.argmax(diff)]
    return rect


def _is_valid_quad(
    approx: np.ndarray,
    min_ratio: float = 0.2,
    max_ratio: float = 5.0,
    min_angle: float = 50.0,
    max_angle: float = 130.0,
) -> tuple[bool, float]:
    """
    Validates quad geometry (aspect ratio and interior angles) and returns
    (is_valid, angle_regularity_score in [0, 1]).
    """
    pts = order_points(approx.reshape(4, 2))
    (tl, tr, br, bl) = pts

    w = max(np.linalg.norm(br - bl), np.linalg.norm(tr - tl))
    h = max(np.linalg.norm(tr - br), np.linalg.norm(tl - bl))
    if h == 0 or w == 0 or not (min_ratio <= (w / h) <= max_ratio):
        return False, 0.0

    ordered = [tl, tr, br, bl]
    max_dev = 0.0
    for i in range(4):
        v1 = ordered[(i - 1) % 4] - ordered[i]
        v2 = ordered[(i + 1) % 4] - ordered[i]
        denom = np.linalg.norm(v1) * np.linalg.norm(v2)
        if denom == 0:
            return False, 0.0
        angle = np.degrees(np.arccos(np.clip(np.dot(v1, v2) / denom, -1.0, 1.0)))
        if not (min_angle <= angle <= max_angle):
            return False, 0.0
        max_dev = max(max_dev, abs(angle - 90.0))

    angle_score = max(0.0, 1.0 - (max_dev / 45.0))
    return True, angle_score


def _compute_color_edge_map(lab: np.ndarray) -> np.ndarray:
    """Computes a normalized [0, 1] multi-channel edge magnitude map from Lab image."""
    smoothed = cv2.medianBlur(lab, 5)
    l_ch, a_ch, b_ch = cv2.split(smoothed)

    def _grad(ch: np.ndarray) -> np.ndarray:
        gx = cv2.Sobel(ch, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(ch, cv2.CV_32F, 0, 1, ksize=3)
        return cv2.magnitude(gx, gy)

    g_l = _grad(l_ch)
    g_a = _grad(a_ch) * 1.4
    g_b = _grad(b_ch) * 1.4
    combined = np.maximum(g_l, np.maximum(g_a, g_b))
    max_val = float(np.percentile(combined, 99.5))
    if max_val <= 1e-6:
        return np.zeros_like(combined, dtype=np.float32)
    return np.clip(combined / max_val, 0.0, 1.0)


def _extract_quad_candidates(
    binary_map: np.ndarray,
    img_area: float,
    min_area_ratio: float = 0.06,
    max_area_ratio: float = 0.96,
) -> list[tuple[np.ndarray, float]]:
    """
    Extracts candidate 4-point convex quads from a binary edge or mask map.
    Pads by 2px so contours touching the image border close properly.
    """
    padded = cv2.copyMakeBorder(binary_map, 2, 2, 2, 2, cv2.BORDER_CONSTANT, value=0)
    contours, _ = cv2.findContours(padded, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    contours = sorted(contours, key=cv2.contourArea, reverse=True)[:8]

    candidates = []
    for c in contours:
        area = cv2.contourArea(c)
        if area < min_area_ratio * img_area or area > max_area_ratio * img_area:
            continue

        # Try direct polygon approximation, then convex hull approximation
        for poly_src in (c, cv2.convexHull(c)):
            peri = cv2.arcLength(poly_src, True)
            if peri <= 0:
                continue
            found_for_src = False
            for eps in np.linspace(0.01, 0.055, 10):
                approx = cv2.approxPolyDP(poly_src, eps * peri, True)
                if len(approx) == 4 and cv2.isContourConvex(approx):
                    pts = approx.reshape(4, 2).astype(np.float32) - 2.0
                    valid, angle_score = _is_valid_quad(pts)
                    if valid:
                        candidates.append((order_points(pts), angle_score))
                        found_for_src = True
                        break
            if found_for_src:
                break

    return candidates


def _score_quad(
    pts: np.ndarray,
    angle_score: float,
    grad_map: np.ndarray,
    lab_f32: np.ndarray,
) -> float:
    """
    Scores a candidate quad using edge alignment, interior-exterior contrast,
    area prior, and geometric regularity.
    """
    h, w = grad_map.shape
    img_area = float(h * w)
    area_ratio = cv2.contourArea(pts) / img_area

    # Dilate gradient map slightly so 1-2px contour jitter still hits the edge peak
    grad_dilated = cv2.dilate(grad_map, np.ones((5, 5), np.uint8))

    edge_scores = []
    contrast_scores = []
    border_touch_count = 0

    for i in range(4):
        p1 = pts[i]
        p2 = pts[(i + 1) % 4]

        # Penalize edges lying directly on the image frame
        if (
            (p1[0] <= 3 and p2[0] <= 3)
            or (p1[0] >= w - 4 and p2[0] >= w - 4)
            or (p1[1] <= 3 and p2[1] <= 3)
            or (p1[1] >= h - 4 and p2[1] >= h - 4)
        ):
            border_touch_count += 1

        ts = np.linspace(0.08, 0.92, 24)[:, None]
        seg_pts = p1[None, :] * (1.0 - ts) + p2[None, :] * ts
        xs = np.clip(np.round(seg_pts[:, 0]).astype(int), 0, w - 1)
        ys = np.clip(np.round(seg_pts[:, 1]).astype(int), 0, h - 1)
        edge_scores.append(float(np.mean(grad_dilated[ys, xs])))

        # Inward normal (points inside the clockwise-ordered quad)
        edge_vec = p2 - p1
        edge_len = float(np.linalg.norm(edge_vec))
        if edge_len > 1e-3:
            normal = np.array([-edge_vec[1], edge_vec[0]], dtype=np.float32) / edge_len
            # Ensure normal points toward quad centroid
            centroid = pts.mean(axis=0)
            mid = 0.5 * (p1 + p2)
            if np.dot(normal, centroid - mid) < 0:
                normal = -normal

            in_pts = seg_pts + normal[None, :] * 8.0
            out_pts = seg_pts - normal[None, :] * 8.0

            valid_mask = (
                (in_pts[:, 0] >= 0) & (in_pts[:, 0] < w)
                & (in_pts[:, 1] >= 0) & (in_pts[:, 1] < h)
                & (out_pts[:, 0] >= 0) & (out_pts[:, 0] < w)
                & (out_pts[:, 1] >= 0) & (out_pts[:, 1] < h)
            )
            if np.any(valid_mask):
                ix = in_pts[valid_mask, 0].astype(int)
                iy = in_pts[valid_mask, 1].astype(int)
                ox = out_pts[valid_mask, 0].astype(int)
                oy = out_pts[valid_mask, 1].astype(int)
                diff = np.linalg.norm(lab_f32[iy, ix] - lab_f32[oy, ox], axis=1)
                contrast_scores.append(float(np.clip(np.mean(diff) / 45.0, 0.0, 1.0)))

    mean_edge = float(np.mean(edge_scores)) if edge_scores else 0.0
    min_edge = float(np.min(edge_scores)) if edge_scores else 0.0
    mean_contrast = float(np.mean(contrast_scores)) if contrast_scores else 0.0

    # Penalize corners pinned to the image frame (classic background-contour artifact)
    border_corners = int(np.sum(
        (pts[:, 0] <= 3.0) | (pts[:, 0] >= w - 4.0) | (pts[:, 1] <= 3.0) | (pts[:, 1] >= h - 4.0)
    ))

    # Area prior prefers full documents over small inner boxes
    area_score = float(np.clip(area_ratio, 0.05, 0.90) ** 0.25)
    border_penalty = 0.12 * border_touch_count + 0.07 * max(0, border_corners - 1)

    return (
        0.40 * mean_edge
        + 0.22 * min_edge
        + 0.25 * mean_contrast
        + 0.13 * area_score
        + 0.10 * angle_score
        - border_penalty
    )


def _deduplicate_candidates(
    candidates: list[tuple[np.ndarray, float]], dist_thresh: float = 12.0
) -> list[tuple[np.ndarray, float]]:
    """Removes near-duplicate candidate quads to avoid redundant scoring."""
    unique: list[tuple[np.ndarray, float]] = []
    for pts, ang_score in candidates:
        is_dup = False
        for u_pts, _ in unique:
            if float(np.mean(np.linalg.norm(pts - u_pts, axis=1))) < dist_thresh:
                is_dup = True
                break
        if not is_dup:
            unique.append((pts, ang_score))
    return unique


def _orient_foreground_mask(mask: np.ndarray) -> np.ndarray:
    """Inverts a binary segmentation mask if the image border is mostly foreground."""
    border = np.concatenate([mask[0, :], mask[-1, :], mask[:, 0], mask[:, -1]])
    if float(np.mean(border > 127)) > 0.55:
        return cv2.bitwise_not(mask)
    return mask


def _intersect_lines(l1: tuple[float, float, float], l2: tuple[float, float, float]) -> np.ndarray | None:
    """Intersects two lines in normal form (nx, ny, rho) where nx*x + ny*y = rho."""
    nx1, ny1, r1 = l1
    nx2, ny2, r2 = l2
    det = nx1 * ny2 - nx2 * ny1
    if abs(det) < 1e-4:
        return None
    x = (r1 * ny2 - r2 * ny1) / det
    y = (nx1 * r2 - nx2 * r1) / det
    return np.array([x, y], dtype=np.float32)


def _cluster_parallel_lines(lines: list[tuple[float, float, float, float]], rho_tol: float = 14.0) -> list[tuple[float, float, float, float]]:
    """
    Merges collinear/nearby parallel lines (nx, ny, rho, weight) and returns
    representative lines sorted by rho.
    """
    if not lines:
        return []
    # Sort by weight descending so strongest lines anchor clusters
    sorted_lines = sorted(lines, key=lambda x: -x[3])
    clusters: list[tuple[float, float, float, float]] = []
    for nx, ny, rho, w in sorted_lines:
        merged = False
        for idx, (cnx, cny, crho, cw) in enumerate(clusters):
            # Align normal signs before comparing rho
            dot = nx * cnx + ny * cny
            if abs(dot) > 0.96:
                s_rho = rho if dot >= 0 else -rho
                if abs(s_rho - crho) < rho_tol:
                    tot = cw + w
                    snx, sny = (nx, ny) if dot >= 0 else (-nx, -ny)
                    nnx = (cnx * cw + snx * w) / tot
                    nny = (cny * cw + sny * w) / tot
                    norm = float(np.hypot(nnx, nny)) or 1.0
                    clusters[idx] = (nnx / norm, nny / norm, (crho * cw + s_rho * w) / tot, tot)
                    merged = True
                    break
        if not merged:
            clusters.append((nx, ny, rho, w))
    return sorted(clusters, key=lambda x: x[2])


def _extract_hough_quad_candidates(
    mask: np.ndarray,
    img_area: float,
) -> list[tuple[np.ndarray, float]]:
    """
    Extracts quad candidates by fitting 4 dominant boundary lines via HoughLinesP
    on the hole-filled external contour of a foreground mask. Robust to glare
    streaks or fingers touching one edge.
    """
    h, w = mask.shape
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return []
    largest = max(contours, key=cv2.contourArea)
    if cv2.contourArea(largest) < 0.06 * img_area:
        return []

    filled = np.zeros_like(mask)
    cv2.drawContours(filled, [largest], -1, 255, thickness=cv2.FILLED)
    outline = cv2.Canny(filled, 50, 150)

    min_len = max(40, int(min(h, w) * 0.14))
    raw_lines = cv2.HoughLinesP(outline, 1, np.pi / 180.0, threshold=30, minLineLength=min_len, maxLineGap=45)
    if raw_lines is None:
        return []

    segs = raw_lines.reshape(-1, 4)
    # Build (theta_deg, nx, ny, rho, length)
    parsed = []
    hist = np.zeros(18, dtype=np.float32)
    for x1, y1, x2, y2 in segs:
        dx, dy = float(x2 - x1), float(y2 - y1)
        length = float(np.hypot(dx, dy))
        if length < 1e-3:
            continue
        theta = float(np.degrees(np.arctan2(dy, dx)) % 180.0)
        # Canonical normal pointing consistently
        nx, ny = -dy / length, dx / length
        if nx < 0 or (abs(nx) < 1e-6 and ny < 0):
            nx, ny = -nx, -ny
        rho = nx * 0.5 * (x1 + x2) + ny * 0.5 * (y1 + y2)
        parsed.append((theta, nx, ny, rho, length))
        hist[int(theta // 10.0) % 18] += length

    dom_bin = int(np.argmax(hist))
    theta0 = dom_bin * 10.0 + 5.0
    theta1 = (theta0 + 90.0) % 180.0

    def _ang_diff(a: float, b: float) -> float:
        d = abs(a - b) % 180.0
        return min(d, 180.0 - d)

    fam_a = [(nx, ny, rho, ln) for th, nx, ny, rho, ln in parsed if _ang_diff(th, theta0) <= 28.0]
    fam_b = [(nx, ny, rho, ln) for th, nx, ny, rho, ln in parsed if _ang_diff(th, theta1) <= 28.0]

    lines_a = _cluster_parallel_lines(fam_a)
    lines_b = _cluster_parallel_lines(fam_b)
    if len(lines_a) < 2 or len(lines_b) < 2:
        return []

    # Pick up to 3 strongest lines on low-rho and high-rho sides
    def _pick_extremes(clines):
        if len(clines) <= 4:
            return clines
        top_by_w = sorted(clines, key=lambda x: -x[3])[:5]
        return sorted(top_by_w, key=lambda x: x[2])

    la = _pick_extremes(lines_a)
    lb = _pick_extremes(lines_b)
    min_sep = 0.15 * min(h, w)

    candidates = []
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
                        np.any(pts[:, 0] < -0.08 * w) or np.any(pts[:, 0] > 1.08 * w)
                        or np.any(pts[:, 1] < -0.08 * h) or np.any(pts[:, 1] > 1.08 * h)
                    ):
                        continue
                    pts[:, 0] = np.clip(pts[:, 0], 0.0, w - 1.0)
                    pts[:, 1] = np.clip(pts[:, 1], 0.0, h - 1.0)
                    area = cv2.contourArea(order_points(pts))
                    if area < 0.06 * img_area or area > 0.96 * img_area:
                        continue
                    valid, ang_score = _is_valid_quad(pts)
                    if valid:
                        candidates.append((order_points(pts), ang_score))
    return candidates


def _default_inset_corners(h: int, w: int, margin: float = 0.05) -> list:
    """Returns a 5% inset rectangle so the frontend always has draggable corner handles."""
    mx, my = w * margin, h * margin
    return [
        [round(mx, 1), round(my, 1)],
        [round(w - mx, 1), round(my, 1)],
        [round(w - mx, 1), round(h - my, 1)],
        [round(mx, 1), round(h - my, 1)],
    ]


def detect_corners(image_input) -> tuple[list, bool]:
    """
    Detects document corners using a multi-cue classical CV pipeline with
    candidate scoring across edge alignment, Lab contrast, and geometry:
      1. Text-suppressed multi-threshold Canny on L channel
      2. Multi-channel Lab color gradient segmentation
      3. Otsu luminance segmentation
      4. HSV saturation segmentation (low-saturation paper vs colored desks)
      5. Border-sampled Lab color-distance segmentation

    Accepts an in-memory BGR np.ndarray or a file path string.
    Returns: (corners, auto_detected)
      - corners: JSON-ready list of 4 [x, y] points (TL, TR, BR, BL)
      - auto_detected: True if detected, False if fallback inset corners were returned
    """
    image = cv2.imread(image_input) if isinstance(image_input, str) else image_input
    if image is None:
        return [], False

    orig_h, orig_w = image.shape[:2]
    max_dim = 640.0
    scale = max(orig_h, orig_w) / max_dim
    work_w = max(1, int(round(orig_w / scale)))
    work_h = max(1, int(round(orig_h / scale)))
    resized = cv2.resize(image, (work_w, work_h), interpolation=cv2.INTER_AREA)
    img_area = float(work_w * work_h)

    lab = cv2.cvtColor(resized, cv2.COLOR_BGR2LAB)
    lab_f32 = lab.astype(np.float32)
    l_ch = lab[:, :, 0]
    grad_map = _compute_color_edge_map(lab)

    morph_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
    edge_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))

    # Text-suppressed luminance
    text_removed = cv2.morphologyEx(l_ch, cv2.MORPH_CLOSE, morph_kernel)
    blurred_l = cv2.GaussianBlur(text_removed, (5, 5), 0)
    v = float(np.median(blurred_l))

    binary_maps = []

    # Cue 1: Multi-threshold Canny on text-suppressed L
    canny_auto = cv2.Canny(blurred_l, int(max(0, 0.60 * v)), int(min(255, 1.25 * v)))
    binary_maps.append(cv2.morphologyEx(canny_auto, cv2.MORPH_CLOSE, edge_kernel))

    canny_sensitive = cv2.Canny(blurred_l, 25, 90)
    binary_maps.append(cv2.morphologyEx(canny_sensitive, cv2.MORPH_CLOSE, edge_kernel))

    # Cue 2: Color-gradient binary map (catches white paper on colored/wood desks)
    grad_u8 = (grad_map * 255).astype(np.uint8)
    _, grad_bin = cv2.threshold(grad_u8, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    binary_maps.append(cv2.morphologyEx(grad_bin, cv2.MORPH_CLOSE, edge_kernel))

    # Cue 3: Otsu brightness segmentation (ensure foreground != border)
    _, otsu_mask = cv2.threshold(blurred_l, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    otsu_closed = cv2.morphologyEx(otsu_mask, cv2.MORPH_CLOSE, morph_kernel)
    otsu_fg = _orient_foreground_mask(otsu_closed)
    binary_maps.append(otsu_fg)

    # Cue 4: HSV saturation mask (ensure foreground != border)
    hsv = cv2.cvtColor(resized, cv2.COLOR_BGR2HSV)
    sat = cv2.GaussianBlur(hsv[:, :, 1], (5, 5), 0)
    _, sat_mask = cv2.threshold(sat, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    sat_closed = cv2.morphologyEx(sat_mask, cv2.MORPH_CLOSE, morph_kernel)
    binary_maps.append(_orient_foreground_mask(sat_closed))

    # Cue 5: Border-sampled Lab color-distance mask
    margin_x = max(2, int(work_w * 0.04))
    margin_y = max(2, int(work_h * 0.04))
    border_pixels = np.concatenate([
        lab_f32[:margin_y, :, :].reshape(-1, 3),
        lab_f32[-margin_y:, :, :].reshape(-1, 3),
        lab_f32[:, :margin_x, :].reshape(-1, 3),
        lab_f32[:, -margin_x:, :].reshape(-1, 3),
    ], axis=0)
    bg_lab = np.median(border_pixels, axis=0)
    lab_dist = np.linalg.norm(lab_f32 - bg_lab[None, None, :], axis=2)
    dist_u8 = np.clip(lab_dist * (255.0 / max(float(np.max(lab_dist)), 1.0)), 0, 255).astype(np.uint8)
    dist_blur = cv2.GaussianBlur(dist_u8, (5, 5), 0)
    _, dist_mask = cv2.threshold(dist_blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    dist_closed = cv2.morphologyEx(dist_mask, cv2.MORPH_CLOSE, morph_kernel)
    dist_fg = _orient_foreground_mask(dist_closed)
    binary_maps.append(dist_fg)

    all_candidates: list[tuple[np.ndarray, float]] = []
    for bmap in binary_maps:
        all_candidates.extend(_extract_quad_candidates(bmap, img_area))

    # Hough-line quad fitting on foreground masks (handles glare streaks / occluded corners)
    open_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (11, 11))
    for fg_mask in (otsu_fg, dist_fg):
        opened_fg = cv2.morphologyEx(fg_mask, cv2.MORPH_OPEN, open_kernel)
        all_candidates.extend(_extract_hough_quad_candidates(opened_fg, img_area))

    candidates = _deduplicate_candidates(all_candidates)
    if not candidates:
        return _default_inset_corners(orig_h, orig_w), False

    best_pts = None
    best_score = -1.0
    for pts, ang_score in candidates:
        score = _score_quad(pts, ang_score, grad_map, lab_f32)
        if score > best_score:
            best_score = score
            best_pts = pts

    if best_pts is None or best_score < 0.22:
        return _default_inset_corners(orig_h, orig_w), False

    scale_xy = np.array([orig_w / float(work_w), orig_h / float(work_h)], dtype=np.float32)
    final_pts = order_points(best_pts * scale_xy)
    return [[round(float(x), 1), round(float(y), 1)] for x, y in final_pts], True


def warp_from_corners(image: np.ndarray, corners) -> np.ndarray:
    """Applies a high-quality perspective transform using 4 [x, y] corner coordinates."""
    pts = np.array(corners, dtype="float32").reshape(4, 2)
    rect = order_points(pts)
    (tl, tr, br, bl) = rect

    max_w = max(int(np.linalg.norm(br - bl)), int(np.linalg.norm(tr - tl)), 1)
    max_h = max(int(np.linalg.norm(tr - br)), int(np.linalg.norm(tl - bl)), 1)

    dst = np.array([
        [0, 0],
        [max_w - 1, 0],
        [max_w - 1, max_h - 1],
        [0, max_h - 1],
    ], dtype="float32")

    M = cv2.getPerspectiveTransform(rect, dst)
    return cv2.warpPerspective(image, M, (max_w, max_h), flags=cv2.INTER_CUBIC)


def detect_and_warp(image_input):
    """Convenience wrapper for batch scripts like test_pipeline.py."""
    image = cv2.imread(image_input) if isinstance(image_input, str) else image_input
    if image is None:
        return None, None
    corners, detected = detect_corners(image)
    if not detected:
        return image, None
    return warp_from_corners(image, corners), np.array(corners, dtype="float32")
