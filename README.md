# DocuLens

**DocuLens** is a CPU-only classical OpenCV document scanner, enhancer, and OCR workspace with a Flask API backend and a React + Vite frontend.

## Core Capabilities
- **Document Corner Detection (`detection.py`)**: Multi-paradigm classical CV pipeline combining downscaled GrabCut, Lab multi-channel gradients, text-suppressed Canny, Otsu, HSV saturation, border Lab color-distance masks, and Hough-line 4-edge intersection, with an already-framed document guard to prevent false inner-photo crops.
- **Perspective Tilt Correction (`detection.py`)**: Centroid-angle corner ordering (`order_points`) and orthogonal vanishing-point aspect-ratio recovery (`warp_from_corners`) with `INTER_CUBIC` warping.
- **Document Enhancement (`dip_engine.py`)**:
  - `color_scan`: Two-stage 2D illumination field division, mild CLAHE (`clipLimit=1.5`), soft tone curve, and edge-masked sharpening.
  - `bw_crisp`: Division shadow normalization, multi-scale Sauvola local adaptive thresholding, and 1–2 px dust cleanup.
  - `original`: Untouched crop/frame for comparison.
- **Auto-Orientation & OCR (`dip_engine.py`, `backend/`)**: Verified Tesseract OSD `90°/180°/270°` rotation, confidence-filtered OCR text extraction (`GET /api/jobs/<id>/ocr`), and searchable PDF export (`GET /api/jobs/<id>/download?format=pdf`).
- **Interactive UI (`frontend/`)**: Live step-by-step output progression, manual 4-corner editor, and an image-bound Before/After split slider.

## Benchmark (`test_pipeline.py` — 150 Images)
| Metric | Value |
| :--- | :---: |
| **Detection Rate** | **98.67%** (`148/150`) |
| **Mean IoU (detected)** | **0.8694** |
| **Median IoU (detected)** | **0.9314** |
| **IoU ≥ 0.80** | **82.67%** (`124/150`) |
| **Mean Normalized Corner Error** | **0.0290** |

## Quick Start
See [SETUP_GUIDE.md](SETUP_GUIDE.md) for full environment setup.

```bash
# 1. Start Flask Backend (http://127.0.0.1:5000)
uv run python backend/app.py

# 2. Start OpenAuth Service (http://127.0.0.1:4000, optional when AUTH_ENABLED=false)
cd auth && npm start

# 3. Start React + Vite Frontend (http://127.0.0.1:5173)
cd frontend && npm run dev

# Run 150-image detection & enhancement evaluation
uv run python test_pipeline.py
```


## OCR Setup (Tesseract Requirement)

DocuLens uses **Tesseract OCR** via the Python `pytesseract` wrapper for:
- Text extraction (`GET /api/jobs/<job_id>/ocr`)
- Automatic document orientation detection (Tesseract OSD)
- Searchable PDF export (with automatic fallback to standard raster PDF if Tesseract is unavailable)

> **Important:** Installing the Python package `pytesseract` alone is **not** sufficient. You must also install the system **Tesseract OCR executable** and ensure it is available on your `PATH` (or set the `TESSERACT_CMD` environment variable). If the system binary is missing, `GET /api/jobs/<job_id>/ocr` returns `HTTP 503 Service Unavailable` (`code: "ocr_unavailable"`).

### Install System Tesseract Executable
- **Windows:**
  ```powershell
  winget install UB-Mannheim.TesseractOCR
  ```
  Ensure `C:\Program Files\Tesseract-OCR` is on `PATH`, or set `$env:TESSERACT_CMD = "C:\Program Files\Tesseract-OCR\tesseract.exe"`.
- **Ubuntu / Debian (and Cloud Run Docker images):**
  ```bash
  sudo apt-get update && sudo apt-get install -y tesseract-ocr tesseract-ocr-eng tesseract-ocr-osd
  ```
- **macOS:**
  ```bash
  brew install tesseract
  ```

### Verify Installation
```powershell
tesseract --version
```
