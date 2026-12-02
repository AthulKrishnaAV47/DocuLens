import time
import cv2
import numpy as np
import streamlit as st
from detection import detect_corners
from dip_engine import process_scan

st.set_page_config(page_title="DocuLens Engine Tester", layout="wide")
st.title("DocuLens — Engine Test UI")


def draw_crop_overlay(image: np.ndarray, corners: list) -> np.ndarray:
    """Draws the 4-point crop polygon and labeled corner handles on the image."""
    overlay = image.copy()
    pts = np.array(corners, dtype=np.int32)
    cv2.polylines(overlay, [pts], isClosed=True, color=(0, 255, 0), thickness=3)

    labels = ["1: TL", "2: TR", "3: BR", "4: BL"]
    for (x, y), label in zip(pts, labels):
        cv2.circle(overlay, (int(x), int(y)), 10, (0, 0, 255), -1)
        cv2.putText(
            overlay, label, (int(x) + 12, int(y) + 5),
            cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2
        )
    return overlay


preset = st.selectbox("Enhancement Preset", ["color_scan", "bw_crisp", "original"], index=0)
uploaded_file = st.file_uploader("Upload a document photo", type=["jpg", "jpeg", "png"])

if uploaded_file is not None:
    file_bytes = np.frombuffer(uploaded_file.read(), np.uint8)
    original_bgr = cv2.imdecode(file_bytes, cv2.IMREAD_COLOR)

    if original_bgr is None:
        st.error("Could not decode the uploaded image.")
        st.stop()

    h, w = original_bgr.shape[:2]

    # Step 1: Run Auto-Crop detection
    auto_corners, auto_detected = detect_corners(original_bgr)

    # Step 2: Decide between Auto-Crop, Manual Fallback, or No Crop
    use_crop = True
    manual_mode = False

    if auto_detected:
        st.success("Auto-crop detected the document boundaries.")
        crop_choice = st.radio(
            "Do you want to keep the auto-crop or manually choose the points?",
            ["Keep Auto-Crop", "Manually Choose Points", "No Crop (Full Image)"],
            horizontal=True
        )
        if crop_choice == "Manually Choose Points":
            manual_mode = True
        elif crop_choice == "No Crop (Full Image)":
            use_crop = False
    else:
        st.warning("Auto-crop could not find clean edges. Please manually choose the 4 corner points below (or skip cropping).")
        crop_choice = st.radio(
            "Fallback Option",
            ["Manually Choose Points", "No Crop (Full Image)"],
            horizontal=True
        )
        if crop_choice == "Manually Choose Points":
            manual_mode = True
        else:
            use_crop = False

    # Step 3: Manual 4-point corner controls (pre-filled with auto or 5% inset corners)
    active_corners = auto_corners
    if manual_mode:
        st.markdown("#### Adjust Corner Points (X, Y)")
        c1, c2, c3, c4 = st.columns(4)
        corner_names = ["1: Top-Left (TL)", "2: Top-Right (TR)", "3: Bottom-Right (BR)", "4: Bottom-Left (BL)"]
        cols = [c1, c2, c3, c4]

        manual_corners = []
        for idx, (col, name) in enumerate(zip(cols, corner_names)):
            with col:
                st.caption(name)
                x_val = st.slider(f"X{idx+1}", 0, w - 1, int(auto_corners[idx][0]), key=f"x_{idx}")
                y_val = st.slider(f"Y{idx+1}", 0, h - 1, int(auto_corners[idx][1]), key=f"y_{idx}")
                manual_corners.append([float(x_val), float(y_val)])
        active_corners = manual_corners

    # Step 4: Warp + Enhance
    t0 = time.perf_counter()
    out = process_scan(
        original_bgr,
        corners=active_corners if use_crop else None,
        preset=preset,
        crop=use_crop,
        return_steps=True,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000

    enhanced = out["enhanced_image"]
    diag = out["diagnostics"]

    mode_label = "Manual Crop" if manual_mode else ("Auto-Crop" if use_crop else "Uncropped")
    st.caption(
        f"**Mode:** {mode_label} | "
        f"**Preset:** `{out['preset']}` | "
        f"**Quality:** {diag['advice']} | "
        f"**Time:** {elapsed_ms:.0f} ms"
    )

    # Intermediate Processing Steps (1s-per-image Slideshow at the top)
    steps = out.get("intermediate_steps", {})
    if steps:
        ordered_stages = [
            ("grayscale_blurred", "1. Grayscale & Blur"),
            ("edge_map", "2. Edge / Mask Map"),
            ("detected_contour", "3. Detected Boundary"),
            ("warped", "4. Perspective Warp"),
            ("illumination_normalized", "5. Lighting / Shadow Normalization"),
            ("shadow_removed", "5. Lighting / Shadow Normalization"),
            ("final", "6. Final Output"),
        ]
        visible_stages = [
            (
                label,
                cv2.cvtColor(steps[key], cv2.COLOR_BGR2RGB)
                if len(steps[key].shape) == 3
                else steps[key],
            )
            for key, label in ordered_stages
            if key in steps
        ]

        file_sig = f"{uploaded_file.name}_{uploaded_file.size}_{out['preset']}_{use_crop}"
        if st.session_state.get("slideshow_sig") != file_sig:
            st.session_state["slideshow_sig"] = file_sig
            st.session_state["slideshow_idx"] = 0
            st.session_state.setdefault("slideshow_playing", True)

        @st.fragment(run_every=3.0)
        def render_steps_slideshow(stages: list):
            if not stages:
                return
            playing = st.session_state.get("slideshow_playing", True)
            idx = min(st.session_state.get("slideshow_idx", 0), len(stages) - 1)

            c_prev, c_play, c_next, c_replay, c_info = st.columns([1, 1, 1, 1, 4])
            with c_prev:
                if st.button("⏮ Prev", key="ss_prev"):
                    idx = max(0, idx - 1)
                    st.session_state["slideshow_idx"] = idx
                    st.session_state["slideshow_playing"] = False
                    playing = False
            with c_play:
                toggle_label = "⏸ Pause" if playing else "▶ Play"
                if st.button(toggle_label, key="ss_toggle"):
                    playing = not playing
                    st.session_state["slideshow_playing"] = playing
            with c_next:
                if st.button("Next ⏭", key="ss_next"):
                    idx = min(len(stages) - 1, idx + 1)
                    st.session_state["slideshow_idx"] = idx
                    st.session_state["slideshow_playing"] = False
                    playing = False
            with c_replay:
                if st.button("🔁 Replay", key="ss_replay"):
                    idx = 0
                    st.session_state["slideshow_idx"] = 0
                    st.session_state["slideshow_playing"] = True
                    playing = True
            with c_info:
                label, _ = stages[idx]
                status_txt = "" if playing or idx < len(stages) - 1 else " (Finished)"
                st.markdown(f"**Step {idx + 1} / {len(stages)} — {label}{status_txt}**")

            label, img_disp = stages[idx]
            _, mid_col, _ = st.columns([1.2, 2.0, 1.2])
            with mid_col:
                st.image(img_disp, caption=label, width=380)

            if playing:
                if idx < len(stages) - 1:
                    st.session_state["slideshow_idx"] = idx + 1
                else:
                    st.session_state["slideshow_playing"] = False

        with st.expander("Intermediate Processing Steps (Slideshow — 3s/image)", expanded=True):
            render_steps_slideshow(visible_stages)

    # Side-by-side preview (shows live crop box on Original when cropping is enabled)
    col1, col2 = st.columns(2)
    with col1:
        st.subheader("Original" + (" (Crop Box)" if use_crop else ""))
        preview_orig = draw_crop_overlay(original_bgr, active_corners) if use_crop else original_bgr
        st.image(cv2.cvtColor(preview_orig, cv2.COLOR_BGR2RGB), use_container_width=True)

    with col2:
        st.subheader("Enhanced Output")
        display_img = cv2.cvtColor(enhanced, cv2.COLOR_BGR2RGB) if len(enhanced.shape) == 3 else enhanced
        st.image(display_img, use_container_width=True)

    success, png_buffer = cv2.imencode(".png", enhanced)
    if success:
        st.download_button(
            label="Download Enhanced PNG",
            data=png_buffer.tobytes(),
            file_name=f"doculens_{out['preset']}.png",
            mime="image/png"
        )