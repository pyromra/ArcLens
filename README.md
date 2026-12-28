# ArcLens

A desktop GUI application for analyzing archived security camera footage. Supports multiple detection modes with zone drawing, color selection, and efficient date-aware scanning of large video archives.

## Features

- **Detection Modes**
  - Color matching (with eyedropper, color wheel, and video sampling)
  - Motion detection within a user-drawn zone
  - Person / Car detection (YOLOv8) within a zone
  - Person / Car + color filter

- **Smart scanning**
  - Date-aware folder walking (skips day folders outside the selected range)
  - Works with local paths, `smb://` shares (via GVFS/gio on Linux), and Windows UNC paths
  - Live progress indicator during camera discovery

- **Zone drawing**
  - Draw exclusion / motion zones on a reference video frame
  - Normalized coordinates (works across different resolutions)

- **Other**
  - Incremental CSV output with resume support
  - Camera selection checkboxes
  - Default date range: last 7 days

## Requirements

- Python 3.10+
- A CUDA-capable GPU is recommended for YOLO modes (optional)

## Installation

```bash
# Clone the repo
git clone https://github.com/pyromra/ArcLens.git
cd ArcLens

# Create a virtual environment (recommended)
python -m venv venv
source venv/bin/activate   # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

## Usage

```bash
python arclens.py
```

1. Enter the root path to your camera recordings (local folder, `smb://server/share`, or `//server/share`).
2. Choose a date range.
3. Click **Scan for Cameras**.
4. Select the cameras you want to analyze.
5. (Optional) Load a reference video and draw zones / pick a color.
6. Choose a detection mode.
7. Click **Start Analysis** and select an output CSV.

## Notes

- On Linux (including Bazzite), `smb://` paths are mounted automatically via `gio` when possible.
- YOLO model (`yolov8n.pt`) is downloaded automatically on first use of person/car modes.
- The app keeps the GUI responsive by running scans and analysis in background threads.

## License

MIT
