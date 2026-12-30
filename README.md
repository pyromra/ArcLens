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


## Video File Naming Scheme

ArcLens is camera-agnostic. It does not require UniFi (or any specific brand). It only needs the camera name and a date (and, for overlap filtering, a time range) to be present in the **filename** or a parent folder name.

### Required for basic scanning and date filtering

The filename or a parent folder must contain a date in one of these forms:

- `MM-DD-YYYY` or `MM/DD/YYYY` (example: `12-07-2026`)
- `YYYY-MM-DD` or `YYYY/MM/DD` (example: `2026-12-07`)

The camera name is taken from the start of the filename, before the first date.  
Example: `Front Door 12-7-2026, ....mp4` → camera is `Front Door`.

### Required for skipping clips fully contained inside a longer clip

To remove shorter videos that sit entirely inside a longer one of the same camera, the filename must include a start and end time in this UniFi-style pattern:

```
<Camera Name> <MM-DD-YYYY>, <H.MM.SSam/pm> <TZ> - <MM-DD-YYYY>, <H.MM.SSam/pm> <TZ>.mp4
```

Example:

```
Front Door 12-7-2026, 5.40.18pm EST - 12-7-2026, 5.41.00pm EST.mp4
```

Notes on this pattern:
- Time uses dots (`.`) as separators and includes seconds.
- `am`/`pm` is required.
- A timezone abbreviation (e.g. `EST`) may appear; it is ignored.
- The camera name is everything before the first date.
- If a filename does not match this full pattern, the file is still analyzed; it is simply not eligible for the “contained clip” filter.

### Folder layout

Day folders are optional. If you use them, name them with a date in one of the formats above (example: `2026-12-07` or `12-07-2026`). ArcLens will skip day folders outside the selected date range.

### Supported video extensions

`.mp4`, `.mkv`, `.avi`, `.mov`, `.ts`, `.m4v`, `.wmv`

### Making other camera systems work

If your cameras use a different naming scheme, you can either:
- Rename or symlink files to match the patterns above, or
- Adjust the date and time-range parsers in `arclens.py` (`parse_date_from_string` and `parse_video_time_range`).

The rest of the application (zones, detection modes, output) does not depend on the camera brand.

## License

MIT
