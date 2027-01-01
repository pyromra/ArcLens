# ArcLens

A desktop GUI application for analyzing archived security camera footage. Supports multiple detection modes with zone drawing, color selection, Immich album integration, and efficient date-aware scanning of large video archives.

ArcLens is camera-agnostic. It is not affiliated with or endorsed by Ubiquiti or UniFi.

**This project does not accept pull requests.** You are welcome to fork it.

## Features

- **Detection Modes**
  - Motion detection within a user-drawn zone (default), with a sensitivity slider
  - Color matching (eyedropper, color wheel, video sampling, variance slider)
  - Person / Car detection (YOLOv8) within a zone
  - Person / Car + color filter

- **Finding a person**
  - **Find people/cars** scans the date range (up to 7 days, first 200 videos unless you continue) and lists unique results
  - People are matched by facial features (InsightFace embeddings), not by clothing or image color. Two images are treated as the same person only when their face signatures are close
  - You can select more than one result, which helps if one person was split across a few photos
  - Cars are matched by appearance. That path is not used for people
  - Person/Car + Color means the selected person or car is present and the chosen color also appears somewhere in the frame

- **Zone drawing**
  - Inclusion zones (left-drag, green) and exclusion zones (right-drag, red)
  - Semi-transparent fills
  - Editable polygons: drag corners, click an edge to add a point, drag inside to move
  - Right-click a shape for Delete point / Delete shape
  - Undo / Redo (Ctrl+Z / Ctrl+Y)
  - Zones are stored per camera for the session
  - No inclusion zone means the full frame (with a confirmation)

- **Smart scanning**
  - Date-aware folder walking (skips day folders outside the selected range)
  - Works with local paths, `smb://` shares (via GVFS/gio on Linux), and Windows UNC paths
  - Live progress during camera discovery, with a cancel button
  - Per-day video counts in the log

- **Output**
  - CSV file, or Immich Album
  - Immich: add hits as they are found; remove overlapping clips after cleanup
  - Resume: skips clips already in the Immich album, and skips entries in the matching local log
  - Immich log CSV is named from start date, end date, and mode

- **Overlap handling**
  - Drops a shorter clip only when its entire time range is inside a longer clip
  - For overlapping hits, keeps a clip if its unique portion has a hit
  - If neither unique portion has a hit, keeps the longest so the event is not lost

- **Progress**
  - Step tracker (Step 1 of 2: Analyzing, Step 2 of 2: Cleanup)
  - Processed / Remaining counts
  - Second progress bar during the cleanup phase
  - Start Analysis becomes Abort while running

- **Other**
  - Settings dialog: default output mode, default root path, Immich connection, clear local logs
  - Reference frame cache per camera (survives a restart, size-limited)
  - Rotating file logs (last 10)
  - Collapsible Drawing Zone and Extracted Faces / Cars sections

## Requirements

- Python 3.12 (recommended). System Pythons newer than 3.13 may not have InsightFace or onnxruntime wheels
- A CUDA-capable GPU is optional. Without it, face matching runs on the CPU after a confirmation
- InsightFace for person matching. The face model downloads on first use
- See [docs/install.md](docs/install.md) for Linux (including Bazzite) and Windows setup

## Installation

Use Python 3.12. Full steps for Linux and Windows, including the GPU libraries, are in [docs/install.md](docs/install.md).

```bash
git clone https://github.com/pyromra/ArcLens.git
cd ArcLens
bash packaging/install.sh          # Linux, CPU
bash packaging/install.sh --gpu    # Linux, NVIDIA GPU
```

Windows:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\install.ps1
```

## Usage

```bash
python arclens.py
```

1. Enter the root path (local folder, `smb://server/share`, or `//server/share`).
2. Choose a date range (default is the last 7 days).
3. Click **Scan for Cameras** and check the cameras to analyze.
4. Load a reference video and draw zones. Click **Accept Zones**.
5. Choose a detection mode and an output (CSV or Immich Album).
6. For Person/Car modes, click **Find people/cars**, select one or more results, then **Start Analysis**. Other modes can start analysis directly.

## Immich

For album integration the API key needs:

- `album.read`
- `album.create`
- `albumAsset.add`
- `albumAsset.delete`
- `asset.read`

Set the server URL and key in Settings. If ArcLens paths differ from Immich paths, set the path mapping there. Hits are added as they are found. After the run, overlapping clips that are discarded are removed from the album.

See [docs/immich-setup.md](docs/immich-setup.md) for the full setup, permissions, resume behavior, and the local log file.

The launcher (see [BUILD_LAUNCHER.md](BUILD_LAUNCHER.md)) can track **main** or **dev**. No token is required for this public repository.

## Video File Naming Scheme

ArcLens does not require UniFi. It needs the camera name and a date (and, for overlap filtering, a time range) in the **filename** or a parent folder name.

### Required for scanning and date filtering

The filename or a parent folder must contain a date in one of these forms:

- `MM-DD-YYYY` or `MM/DD/YYYY` (example: `12-07-2026`)
- `YYYY-MM-DD` or `YYYY/MM/DD` (example: `2026-12-07`)

The camera name is taken from the start of the filename, before the first date.  
Example: `Front Door 12-7-2026, ....mp4` → camera is `Front Door`.

### Required for overlap filtering

To drop contained clips and to check unique portions of overlaps, the filename should include a start and end time, for example:

```
Front Door 12-2-2026, 1.46.03pm EST - 12-2-2026, 1.47.41pm EST.mp4
```

Clips without a parseable time range are kept.

## Notes

- On Linux (including Bazzite), `smb://` paths are mounted automatically via `gio` when possible.
- YOLO model (`yolov8n.pt`) is downloaded automatically on first use of person/car modes.
- Scans and analysis run in background threads so the GUI stays responsive.
- Zones are kept for the current session only, per highlighted camera. Analysis uses the checked cameras.
- See [CHANGELOG.md](CHANGELOG.md) for what changed in each minor version.
