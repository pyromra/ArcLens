import sys
import cv2
import numpy as np
from pathlib import Path
import json
import pandas as pd
from datetime import datetime, timedelta
import time
import re
import os
import logging
import subprocess
import multiprocessing as mp
from concurrent.futures import ProcessPoolExecutor, as_completed
from ultralytics import YOLO
from urllib.request import urlopen, Request
from urllib.error import URLError, HTTPError
import ssl
from sklearn.cluster import KMeans

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QComboBox, QFileDialog, QDateEdit,
    QSpinBox, QDoubleSpinBox, QProgressBar, QTextEdit, QListWidget,
    QListWidgetItem, QScrollArea, QGridLayout, QGroupBox, QRadioButton,
    QButtonGroup, QMessageBox, QLineEdit, QSlider, QColorDialog, QSizePolicy
)
from PyQt6.QtCore import Qt, QDate, QThread, pyqtSignal, QPoint, QTimer
from PyQt6.QtGui import QImage, QPixmap, QPainter, QPen, QColor, QIcon, QBrush

# ====================== CONFIG ======================
APP_VERSION = "1.1.6"
DEFAULT_ROOT = Path("/mnt/cameras")
ZONES_FILE = Path("motion_zones.json")
SETTINGS_FILE = Path("arclens_settings.json")
DISCOVERY_DIR = Path("cache") / "discovery"

# ====================== FILE LOGGING ======================
# Logs live next to the script so they are easy to find regardless of cwd
LOG_DIR = Path(__file__).parent.resolve() / "logs"
LOG_DIR.mkdir(exist_ok=True)

def _rotate_logs(keep=10):
    logs = sorted(LOG_DIR.glob("arclens_*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in logs[keep:]:
        try:
            old.unlink()
        except Exception:
            pass

def setup_file_logger() -> logging.Logger:
    _rotate_logs(10)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = LOG_DIR / f"arclens_{stamp}.log"
    logger = logging.getLogger("arclens")
    logger.setLevel(logging.DEBUG)
    # Clear any existing handlers
    logger.handlers.clear()
    fh = logging.FileHandler(log_path, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s  %(message)s", datefmt="%H:%M:%S"))
    fh.flush = lambda: None  # placeholder, real flush below
    logger.addHandler(fh)
    # Force immediate writes
    for h in logger.handlers:
        h.flush()
    logger.info(f"=== ArcLens session started ===")
    logger.info(f"Log file: {log_path}")
    return logger, log_path

# ====================================================

OUTPUT_CSV = Path("detections.csv")
PROCESS_EVERY_N_FRAMES = 15

# Asset paths — search several locations so it works both when run
# directly and when launched from the updater (script lives in app/).
SCRIPT_DIR = Path(__file__).parent.resolve()
_SEARCH_DIRS = [
    SCRIPT_DIR,                  # next to the script
    SCRIPT_DIR / "assets",
    SCRIPT_DIR.parent,           # parent (launcher folder when script is in app/)
    SCRIPT_DIR.parent / "assets",
    SCRIPT_DIR.parent.parent / "assets",
]

def _find_asset(name: str) -> Path:
    for d in _SEARCH_DIRS:
        candidate = d / name
        if candidate.exists():
            return candidate
    return SCRIPT_DIR / name  # fallback (won't exist, but keeps a Path)

HEADER_LOGO = _find_asset("header_logo.png")
APP_ICON = _find_asset("app_icon.png")
# ====================================================

STANDARD_COLORS = {
    "Red": (0, 0, 255),
    "Orange": (0, 128, 255),
    "Yellow": (0, 255, 255),
    "Green": (0, 255, 0),
    "Teal": (255, 200, 80),
    "Blue": (255, 0, 0),
    "Purple": (128, 0, 128),
    "Pink": (203, 192, 255),
    "White": (255, 255, 255),
    "Black": (0, 0, 0),
}


# ====================== IMMICH CLIENT ======================
class ImmichClient:
    def __init__(self, base_url: str, api_key: str):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.headers = {
            "x-api-key": api_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _request(self, method: str, path: str, data=None):
        url = f"{self.base_url}/api{path}"
        body = json.dumps(data).encode() if data is not None else None
        req = Request(url, data=body, headers=self.headers, method=method)
        ctx = ssl.create_default_context()
        try:
            with urlopen(req, context=ctx, timeout=30) as resp:
                return json.loads(resp.read().decode())
        except HTTPError as e:
            raise RuntimeError(f"Immich API error {e.code}: {e.read().decode()[:200]}")
        except URLError as e:
            raise RuntimeError(f"Immich connection failed: {e.reason}")

    def test_connection(self) -> bool:
        try:
            self._request("GET", "/server/ping")
            return True
        except Exception:
            return False

    def list_albums(self) -> list:
        return self._request("GET", "/albums") or []

    def create_album(self, name: str) -> dict:
        return self._request("POST", "/albums", {"albumName": name})

    def add_assets_to_album(self, album_id: str, asset_ids: list) -> dict:
        return self._request("PUT", f"/albums/{album_id}/assets", {"ids": asset_ids})

    def remove_assets_from_album(self, album_id: str, asset_ids: list) -> dict:
        return self._request("DELETE", f"/albums/{album_id}/assets", {"ids": asset_ids})

    def album_filenames(self, album_id: str) -> set:
        """Return original filenames already in the album."""
        names = set()
        try:
            data = self._request("GET", f"/albums/{album_id}")
            assets = data.get("assets", []) if isinstance(data, dict) else []
            for a in assets:
                name = a.get("originalFileName") or a.get("originalPath") or ""
                if name:
                    names.add(Path(name).name)
        except Exception:
            pass
        return names

    def search_asset_by_filename(self, filename: str) -> str | None:
        """Best-effort search for an asset by original filename."""
        try:
            results = self._request("POST", "/search/metadata", {
                "originalFileName": filename,
                "size": 5,
            })
            assets = results.get("assets", {}).get("items", []) if isinstance(results, dict) else []
            if assets:
                return assets[0].get("id")
        except Exception:
            pass
        return None


def load_settings() -> dict:
    defaults = {
        "output_mode": "csv",
        "immich_url": "",
        "immich_api_key": "",
        "path_map_arclens": "",
        "path_map_immich": "",
        "default_root_path": str(DEFAULT_ROOT),
    }
    if SETTINGS_FILE.exists():
        try:
            data = json.loads(SETTINGS_FILE.read_text())
            defaults.update(data)
        except Exception:
            pass
    return defaults


def save_settings(data: dict):
    SETTINGS_FILE.write_text(json.dumps(data, indent=2))

def _other_instance_running() -> bool:
    """True if another ArcLens process is already running."""
    import os, subprocess
    me = os.getpid()
    try:
        out = subprocess.check_output(["pgrep", "-f", "arclens.py"], text=True)
        pids = [int(x) for x in out.split() if x.strip().isdigit()]
        return any(pid != me for pid in pids)
    except Exception:
        return False

def cleanup_discovery_files():
    """Remove session discovery images."""
    if DISCOVERY_DIR.exists():
        for f in DISCOVERY_DIR.glob("*"):
            try:
                f.unlink()
            except Exception:
                pass

class FaceEmbedder:
    """Face embeddings via InsightFace. Identity is compared by embedding, not color."""
    _app = None
    _gpu_ok = None
    _gpu_error = ""

    @classmethod
    def available(cls) -> bool:
        try:
            import insightface  # noqa: F401
            return True
        except Exception:
            return False

    @classmethod
    def probe(cls):
        """Load the model once. Returns (using_gpu, error_text)."""
        if cls._gpu_ok is not None:
            return cls._gpu_ok, cls._gpu_error
        import io, contextlib
        buf = io.StringIO()
        try:
            with contextlib.redirect_stderr(buf):
                cls._get()
        except Exception as e:
            cls._gpu_ok = False
            cls._gpu_error = str(e)
            return False, cls._gpu_error
        err = buf.getvalue()
        cuda_failed = any(s in err for s in (
            "Failed to load", "libcurand", "CUDAExecutionProvider", "cannot open shared object",
            "cublas", "cudnn", "ProviderLibrary",
        ))
        try:
            import onnxruntime as ort
            providers = ort.get_available_providers()
            has_cuda = "CUDAExecutionProvider" in providers
        except Exception:
            has_cuda = False
            providers = []
        if cuda_failed or not has_cuda:
            cls._gpu_ok = False
            cls._gpu_error = err.strip() or "CUDA provider is not available. Face matching will use the CPU."
        else:
            cls._gpu_ok = True
            cls._gpu_error = ""
        return cls._gpu_ok, cls._gpu_error

    @classmethod
    def _get(cls):
        if cls._app is None:
            from insightface.app import FaceAnalysis
            app = FaceAnalysis(name="buffalo_s", providers=["CUDAExecutionProvider", "CPUExecutionProvider"])
            app.prepare(ctx_id=0, det_size=(640, 640))
            cls._app = app
        return cls._app

    @classmethod
    def embed(cls, bgr):
        """Return a normalized embedding for the most prominent face, or None."""
        if bgr is None or bgr.size == 0:
            return None
        try:
            faces = cls._get().get(bgr)
        except Exception:
            return None
        if not faces:
            return None
        face = max(faces, key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]))
        emb = np.array(face.embedding, dtype=np.float32)
        n = np.linalg.norm(emb)
        return emb / n if n else None

    @staticmethod
    def same_person(a, b, threshold=0.45):
        if a is None or b is None:
            return False
        return float(np.dot(a, b)) >= threshold

def resolve_root_path(raw: str, log_fn=None) -> Path:
    r"""
    Normalize a root path. Supports:
      - normal local paths
      - Windows UNC (\\server\\share or //server/share)
      - smb://server/share  (tries gio mount on Linux)
    Returns a Path that can be used with rglob / OpenCV.
    """
    raw = raw.strip()
    if not raw:
        return Path.cwd()

    p = Path(raw)
    if p.exists():
        return p

    smb_url = None
    if raw.lower().startswith("smb://"):
        smb_url = raw
    elif raw.startswith("//") or raw.startswith("\\\\"):
        cleaned = raw.replace("\\", "/").lstrip("/")
        smb_url = f"smb://{cleaned}"

    if smb_url and sys.platform != "win32":
        try:
            if log_fn:
                log_fn(f"Attempting to mount {smb_url} via gio...")
            subprocess.run(["gio", "mount", smb_url], check=False, capture_output=True, timeout=30)
            uid = os.getuid()
            gvfs_base = Path(f"/run/user/{uid}/gvfs")
            if gvfs_base.exists():
                for entry in gvfs_base.iterdir():
                    if entry.is_dir() and "smb-share" in entry.name:
                        if log_fn:
                            log_fn(f"Using GVFS mount: {entry}")
                        return entry
            if log_fn:
                log_fn("gio mount succeeded but could not locate the gvfs folder. Falling back to original path.")
        except Exception as e:
            if log_fn:
                log_fn(f"gio mount failed: {e}")

    if raw.startswith("//") or raw.startswith("\\\\"):
        return Path(raw)
    return Path(raw)

def parse_video_time_range(path: Path):
    """Parse UniFi-style filename into (camera, start_dt, end_dt) or None.
    Example: 'Front Door 12-7-2026, 5.40.18pm EST - 12-7-2026, 5.41.00pm EST'
    """
    import re
    from datetime import datetime
    name = path.stem
    # Match: optional camera, date, time am/pm, dash, date, time am/pm
    m = re.search(
        r"(.+?)\s+(\d{1,2}-\d{1,2}-\d{4}),\s*(\d{1,2}\.\d{2}\.\d{2})(am|pm)\s+[A-Z]+\s*-\s*"
        r"(\d{1,2}-\d{1,2}-\d{4}),\s*(\d{1,2}\.\d{2}\.\d{2})(am|pm)",
        name, re.IGNORECASE
    )
    if not m:
        return None
    camera = m.group(1).strip()
    def to_dt(date_s, time_s, ampm):
        # time is like 5.40.18 -> 5:40:18
        t = time_s.replace(".", ":")
        dt_s = f"{date_s} {t} {ampm.upper()}"
        try:
            return datetime.strptime(dt_s, "%m-%d-%Y %I:%M:%S %p")
        except ValueError:
            return None
    start = to_dt(m.group(2), m.group(3), m.group(4))
    end = to_dt(m.group(5), m.group(6), m.group(7))
    if start is None or end is None or end <= start:
        return None
    return camera, start, end


def filter_contained_videos(videos, log=None):
    """Drop videos whose entire time range is contained within another video of the same camera."""
    parsed = []
    unparsed = []
    for v in videos:
        info = parse_video_time_range(v)
        if info:
            parsed.append((v, info[0], info[1], info[2]))
        else:
            unparsed.append(v)
    # Group by camera
    from collections import defaultdict
    by_cam = defaultdict(list)
    for item in parsed:
        by_cam[item[1]].append(item)
    keep = list(unparsed)
    removed = 0
    for cam, items in by_cam.items():
        # Sort by duration descending so longer videos are kept first
        items.sort(key=lambda x: (x[3] - x[2]).total_seconds(), reverse=True)
        kept_ranges = []
        for v, c, start, end in items:
            contained = False
            for ks, ke in kept_ranges:
                if start >= ks and end <= ke:
                    contained = True
                    break
            if contained:
                removed += 1
            else:
                keep.append(v)
                kept_ranges.append((start, end))
    if log:
        if removed:
            log(f"Removed {removed} video(s) fully contained within a longer clip")
        if unparsed:
            log(f"{len(unparsed)} video(s) had no time range in the filename and were kept")
    return keep


def parse_date_from_string(text: str):
    """Try to extract a datetime from common camera date patterns."""
    patterns = [
        r"(20\d{2})[-/](\d{1,2})[-/](\d{1,2})",
        r"(\d{1,2})[-/](\d{1,2})[-/](20\d{2})",
    ]
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            try:
                if len(m.group(1)) == 4:
                    return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                else:
                    return datetime(int(m.group(3)), int(m.group(1)), int(m.group(2)))
            except ValueError:
                continue
    return None

class ZoneCanvas(QLabel):
    zone_updated = pyqtSignal(list)
    color_picked = pyqtSignal(tuple)

    def __init__(self):
        super().__init__()
        self.setMinimumSize(960, 540)
        self.setStyleSheet("background: #222; border: 1px solid #555;")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.image = None
        self.original_frame = None
        self.inclusion_zones = []  # list of {"points": [(nx,ny), ...]}
        self.exclusion_zones = []
        self.drawing = False
        self.start_point = None
        self.current_rect = None
        self.current_mode = None
        self.eyedropper_mode = False
        self.scale_x = 1.0
        self.scale_y = 1.0
        self.offset_x = 0
        self.offset_y = 0
        self._undo_stack = []
        self._redo_stack = []
        self._drag_point = None  # (zone_list, zone_idx, point_idx)
        self._drag_shape = None  # (zone_list, zone_idx, start_norm)
        self._selected = None    # (zone_list, zone_idx)

    def set_frame(self, frame: np.ndarray):
        if frame is None:
            return
        self.original_frame = frame.copy()
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        h, w, ch = rgb.shape
        qimg = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888)
        self.image = QPixmap.fromImage(qimg)
        self._update_pixmap_and_scales()

    def _update_pixmap_and_scales(self):
        if self.image is None:
            return
        scaled = self.image.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self.setPixmap(scaled)
        if scaled.width() > 0 and scaled.height() > 0 and self.original_frame is not None:
            self.scale_x = self.original_frame.shape[1] / scaled.width()
            self.scale_y = self.original_frame.shape[0] / scaled.height()
            self.offset_x = max(0, (self.width() - scaled.width()) // 2)
            self.offset_y = max(0, (self.height() - scaled.height()) // 2)
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_pixmap_and_scales()

    def widget_to_normalized(self, x, y):
        if self.original_frame is None:
            return None, None
        px = x - self.offset_x
        py = y - self.offset_y
        pix = self.pixmap()
        if pix is None or pix.width() == 0 or pix.height() == 0:
            return None, None
        if px < 0 or py < 0 or px >= pix.width() or py >= pix.height():
            return None, None
        nx = px / pix.width()
        ny = py / pix.height()
        return max(0.0, min(1.0, nx)), max(0.0, min(1.0, ny))

    def set_drawing_enabled(self, enabled: bool):
        self._drawing_enabled = enabled

    def _push_undo(self):
        import copy
        self._undo_stack.append(copy.deepcopy({
            "inclusion": self.inclusion_zones,
            "exclusion": self.exclusion_zones,
        }))
        if len(self._undo_stack) > 50:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def undo(self):
        if not self._undo_stack:
            return
        import copy
        self._redo_stack.append(copy.deepcopy({
            "inclusion": self.inclusion_zones,
            "exclusion": self.exclusion_zones,
        }))
        state = self._undo_stack.pop()
        self.inclusion_zones = state["inclusion"]
        self.exclusion_zones = state["exclusion"]
        self.zone_updated.emit(self.inclusion_zones + self.exclusion_zones)
        self.update()

    def redo(self):
        if not self._redo_stack:
            return
        import copy
        self._undo_stack.append(copy.deepcopy({
            "inclusion": self.inclusion_zones,
            "exclusion": self.exclusion_zones,
        }))
        state = self._redo_stack.pop()
        self.inclusion_zones = state["inclusion"]
        self.exclusion_zones = state["exclusion"]
        self.zone_updated.emit(self.inclusion_zones + self.exclusion_zones)
        self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Z and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.undo()
        else:
            super().keyPressEvent(event)

    def _norm_to_widget(self, nx, ny):
        pix = self.pixmap()
        if pix is None:
            return 0, 0
        return int(nx * pix.width()) + self.offset_x, int(ny * pix.height()) + self.offset_y

    def _hit_point(self, pos, radius=8):
        """Return (zone_list, zone_idx, point_idx) if near a corner."""
        for zones in (self.inclusion_zones, self.exclusion_zones):
            for zi, z in enumerate(zones):
                for pi, (nx, ny) in enumerate(z.get("points", [])):
                    wx, wy = self._norm_to_widget(nx, ny)
                    if abs(pos.x() - wx) <= radius and abs(pos.y() - wy) <= radius:
                        return zones, zi, pi
        return None

    def _hit_edge(self, pos, threshold=10):
        """Return (zone_list, zone_idx, insert_index, norm_point) if near an edge."""
        pix = self.pixmap()
        if pix is None:
            return None
        for zones in (self.inclusion_zones, self.exclusion_zones):
            for zi, z in enumerate(zones):
                pts = z.get("points", [])
                if len(pts) < 2:
                    continue
                for i in range(len(pts)):
                    a = pts[i]
                    b = pts[(i + 1) % len(pts)]
                    ax, ay = self._norm_to_widget(*a)
                    bx, by = self._norm_to_widget(*b)
                    # Distance from point to segment
                    dx, dy = bx - ax, by - ay
                    if dx == 0 and dy == 0:
                        continue
                    t = max(0, min(1, ((pos.x() - ax) * dx + (pos.y() - ay) * dy) / (dx * dx + dy * dy)))
                    px, py = ax + t * dx, ay + t * dy
                    if abs(pos.x() - px) <= threshold and abs(pos.y() - py) <= threshold:
                        nx, ny = self.widget_to_normalized(pos.x(), pos.y())
                        if nx is not None:
                            return zones, zi, i + 1, (nx, ny)
        return None

    def _point_in_poly(self, pos, points):
        """Ray-cast test in widget coordinates."""
        if len(points) < 3:
            return False
        wpts = [self._norm_to_widget(nx, ny) for nx, ny in points]
        x, y = pos.x(), pos.y()
        inside = False
        n = len(wpts)
        j = n - 1
        for i in range(n):
            xi, yi = wpts[i]
            xj, yj = wpts[j]
            if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi + 1e-9) + xi):
                inside = not inside
            j = i
        return inside

    def _hit_shape(self, pos):
        """Return (zone_list, zone_idx) if click is inside a polygon."""
        for zones in (self.inclusion_zones, self.exclusion_zones):
            for zi, z in enumerate(zones):
                if self._point_in_poly(pos, z.get("points", [])):
                    return zones, zi
        return None

    def _show_zone_menu(self, pos, shape, point_hit):
        from PyQt6.QtWidgets import QMenu
        menu = QMenu(self)
        if point_hit:
            zones, zi, pi = point_hit
            act_del_pt = menu.addAction("Delete point")
        else:
            act_del_pt = None
        if shape:
            zones_s, zi_s = shape
            act_del_shape = menu.addAction("Delete shape")
        else:
            act_del_shape = None
        menu.addSeparator()
        menu.addAction("Cancel")
        chosen = menu.exec(self.mapToGlobal(pos))
        if chosen is None:
            return
        if act_del_pt and chosen == act_del_pt:
            self._push_undo()
            pts = zones[zi]["points"]
            if len(pts) > 3:
                pts.pop(pi)
            else:
                # Too few points — remove the shape
                zones.pop(zi)
            self.zone_updated.emit(self.inclusion_zones + self.exclusion_zones)
            self.update()
        elif act_del_shape and chosen == act_del_shape:
            self._push_undo()
            zones_s.pop(zi_s)
            self.zone_updated.emit(self.inclusion_zones + self.exclusion_zones)
            self.update()

    def mousePressEvent(self, event):
        if not getattr(self, "_drawing_enabled", True):
            return
        if self.eyedropper_mode and self.original_frame is not None:
            self._pick_color(event.pos())
            return
        if self.image is None:
            return

        # Editing existing shapes takes priority
        hit = self._hit_point(event.pos())
        if hit and event.button() == Qt.MouseButton.LeftButton:
            self._push_undo()
            self._drag_point = hit
            self._selected = (hit[0], hit[1])
            return

        edge = self._hit_edge(event.pos())
        # Click on an edge adds a point (and starts dragging it)
        if edge and event.button() == Qt.MouseButton.LeftButton:
            zones, zi, insert_at, npt = edge
            self._push_undo()
            zones[zi]["points"].insert(insert_at, npt)
            self._drag_point = (zones, zi, insert_at)
            self._selected = (zones, zi)
            self.update()
            return

        # Drag whole shape if clicking inside it
        shape = self._hit_shape(event.pos())
        if shape and event.button() == Qt.MouseButton.LeftButton:
            zones, zi = shape
            nx, ny = self.widget_to_normalized(event.pos().x(), event.pos().y())
            if nx is not None:
                self._push_undo()
                self._drag_shape = (zones, zi, (nx, ny))
                self._selected = (zones, zi)
                return

        if event.button() == Qt.MouseButton.RightButton:
            # Context menu if over a shape; otherwise start exclusion draw
            shape = self._hit_shape(event.pos())
            pt = self._hit_point(event.pos())
            if shape or pt:
                self._show_zone_menu(event.pos(), shape, pt)
                return
            self.current_mode = "exclude"
        elif event.button() == Qt.MouseButton.LeftButton:
            self.current_mode = "include"
        else:
            return

        self.drawing = True
        self.start_point = event.pos()

    def _pick_color(self, pos):
        pixmap = self.pixmap()
        if pixmap is None:
            return
        x = pos.x() - self.offset_x
        y = pos.y() - self.offset_y
        if x < 0 or y < 0 or x >= pixmap.width() or y >= pixmap.height():
            return
        ix = int(x * self.scale_x)
        iy = int(y * self.scale_y)
        ix = max(0, min(ix, self.original_frame.shape[1] - 1))
        iy = max(0, min(iy, self.original_frame.shape[0] - 1))
        bgr = self.original_frame[iy, ix]
        self.color_picked.emit((int(bgr[0]), int(bgr[1]), int(bgr[2])))
        self.eyedropper_mode = False
        self.setCursor(Qt.CursorShape.ArrowCursor)

    def mouseMoveEvent(self, event):
        if not getattr(self, "_drawing_enabled", True):
            return
        if self._drag_point:
            zones, zi, pi = self._drag_point
            nx, ny = self.widget_to_normalized(event.pos().x(), event.pos().y())
            if nx is not None:
                zones[zi]["points"][pi] = (nx, ny)
                self.update()
            return
        if self._drag_shape:
            zones, zi, (sx, sy) = self._drag_shape
            nx, ny = self.widget_to_normalized(event.pos().x(), event.pos().y())
            if nx is not None:
                dx, dy = nx - sx, ny - sy
                zones[zi]["points"] = [(px + dx, py + dy) for px, py in zones[zi]["points"]]
                self._drag_shape = (zones, zi, (nx, ny))
                self.update()
            return
        if self.drawing and self.start_point:
            self.current_rect = (self.start_point, event.pos())
            self.update()

    def mouseReleaseEvent(self, event):
        if not getattr(self, "_drawing_enabled", True):
            return
        # Always clear drag state first so the next click starts clean
        if self._drag_point or self._drag_shape:
            self._drag_point = None
            self._drag_shape = None
            self.zone_updated.emit(self.inclusion_zones + self.exclusion_zones)
            self.update()
            return
        if not self.drawing or not self.start_point or self.current_mode is None:
            return

        end = event.pos()
        nx1, ny1 = self.widget_to_normalized(self.start_point.x(), self.start_point.y())
        nx2, ny2 = self.widget_to_normalized(end.x(), end.y())
        if nx1 is not None and nx2 is not None and abs(nx2 - nx1) > 0.005 and abs(ny2 - ny1) > 0.005:
            self._push_undo()
            zone = {
                "points": [
                    (min(nx1, nx2), min(ny1, ny2)),
                    (max(nx1, nx2), min(ny1, ny2)),
                    (max(nx1, nx2), max(ny1, ny2)),
                    (min(nx1, nx2), max(ny1, ny2)),
                ]
            }
            if self.current_mode == "include":
                self.inclusion_zones.append(zone)
            else:
                self.exclusion_zones.append(zone)
            self.zone_updated.emit(self.inclusion_zones + self.exclusion_zones)

        self.drawing = False
        self.current_rect = None
        self.current_mode = None
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.image is None:
            return
        painter = QPainter(self)
        pix = self.pixmap()
        if pix is None:
            return

        def draw_zones(zones, pen_color, fill_color):
            pen = QPen(pen_color, 2)
            painter.setPen(pen)
            brush = QBrush(fill_color)
            painter.setBrush(brush)
            from PyQt6.QtGui import QPolygon
            for z in zones:
                pts = z.get("points", [])
                if len(pts) < 3:
                    continue
                poly = QPolygon([QPoint(*self._norm_to_widget(nx, ny)) for nx, ny in pts])
                painter.drawPolygon(poly)
                # Corner handles
                painter.setBrush(QBrush(pen_color))
                for nx, ny in pts:
                    wx, wy = self._norm_to_widget(nx, ny)
                    painter.drawEllipse(QPoint(wx, wy), 4, 4)
                painter.setBrush(brush)
            painter.setBrush(Qt.BrushStyle.NoBrush)

        green_fill = QColor(0, 255, 0, 64)
        draw_zones(self.inclusion_zones, QColor(0, 255, 0), green_fill)

        red_fill = QColor(255, 0, 0, 64)
        draw_zones(self.exclusion_zones, QColor(255, 0, 0), red_fill)

        if self.current_rect and self.current_mode:
            p1, p2 = self.current_rect
            color = QColor(0, 255, 0) if self.current_mode == "include" else QColor(255, 0, 0)
            fill = QColor(0, 255, 0, 64) if self.current_mode == "include" else QColor(255, 0, 0, 64)
            painter.setPen(QPen(color, 2))
            painter.setBrush(QBrush(fill))
            painter.drawRect(min(p1.x(), p2.x()), min(p1.y(), p2.y()),
                             abs(p2.x() - p1.x()), abs(p2.y() - p1.y()))
            painter.setBrush(Qt.BrushStyle.NoBrush)

    def clear_zones(self):
        self.inclusion_zones = []
        self.exclusion_zones = []
        self.zone_updated.emit([])
        self.update()

    def get_all_zones(self):
        return {
            "inclusion": self.inclusion_zones[:],
            "exclusion": self.exclusion_zones[:],
        }

class CameraScanWorker(QThread):
    finished = pyqtSignal(list)
    log = pyqtSignal(str)
    progress = pyqtSignal(int)

    def __init__(self, root, start_dt, end_dt):
        super().__init__()
        self.root = root
        self.start_dt = start_dt
        self.end_dt = end_dt
        self._running = True

    def stop(self):
        self._running = False

    def _should_enter_dir(self, path: Path) -> bool:
        date = parse_date_from_string(path.name)
        if date is None:
            return True
        return self.start_dt <= date <= self.end_dt

    def _walk(self, current: Path, cameras: set, checked: list):
        try:
            for entry in current.iterdir():
                if not self._running:
                    return
                checked[0] += 1
                if checked[0] % 50 == 0:
                    self.progress.emit(checked[0])

                if entry.is_dir():
                    if self._should_enter_dir(entry):
                        self._walk(entry, cameras, checked)
                    continue

                if entry.suffix.lower() not in {".mp4", ".mkv", ".avi", ".mov", ".ts", ".m4v", ".wmv"}:
                    continue

                date = parse_date_from_string(str(entry))
                if date is None or not (self.start_dt <= date <= self.end_dt):
                    continue

                filename = entry.stem
                date_in_name = re.search(r"\d{1,2}[-/]\d{1,2}[-/]20\d{2}|20\d{2}[-/]\d{1,2}[-/]\d{1,2}", filename)
                if date_in_name:
                    cam = filename[:date_in_name.start()].strip(" -_")
                else:
                    cam = re.split(r"\s+\d", filename, maxsplit=1)[0].strip()
                if cam and len(cam) > 2 and not cam.isdigit():
                    cameras.add(cam)
        except Exception as e:
            self.log.emit(f"Scan error in {current}: {e}")

    def run(self):
        cameras = set()
        checked = [0]
        try:
            self._walk(self.root, cameras, checked)
        except Exception as e:
            self.log.emit(f"Scan error: {e}")
        self.progress.emit(checked[0])
        self.finished.emit(sorted(cameras))


class DiscoveryWorker(QThread):
    """Sample videos, cluster people/cars, keep one crop per cluster for this session."""
    log = pyqtSignal(str)
    progress = pyqtSignal(int, int)
    finished = pyqtSignal(list)  # list of {path, kind, hist}

    def __init__(self, videos, target, zones):
        super().__init__()
        self.videos = videos
        self.target = target  # 0 person, 1 car, 2 both
        self.zones = zones
        self._running = True
        self.clusters = []  # {hist, emb, path, kind}

    def stop(self):
        self._running = False

    def _hist(self, crop):
        small = cv2.resize(crop, (32, 32))
        hist = cv2.calcHist([small], [0, 1, 2], None, [8, 8, 8], [0, 256, 0, 256, 0, 256])
        cv2.normalize(hist, hist)
        return hist.flatten()

    def _similar(self, h1, h2, kind):
        if h1 is None or h2 is None:
            return False
        dist = cv2.compareHist(h1.astype("float32"), h2.astype("float32"), cv2.HISTCMP_CORREL)
        return dist > (0.82 if kind == "person" else 0.75)

    def _in_zones(self, cx, cy, frame_w, frame_h):
        """True if the point is inside inclusion (or full frame) and not in exclusion."""
        nx, ny = cx / frame_w, cy / frame_h
        inc = self.zones.get("inclusion", []) if isinstance(self.zones, dict) else []
        exc = self.zones.get("exclusion", []) if isinstance(self.zones, dict) else []
        def inside(zones):
            for z in zones:
                pts = z.get("points", [])
                if len(pts) < 3:
                    continue
                arr = np.array(pts, dtype=np.float32)
                if cv2.pointPolygonTest(arr, (nx, ny), False) >= 0:
                    return True
            return False
        if inc and not inside(inc):
            return False
        if exc and inside(exc):
            return False
        return True

    def run(self):
        DISCOVERY_DIR.mkdir(parents=True, exist_ok=True)
        model = YOLO("yolov8n.pt")
        classes = []
        if self.target in (0, 2):
            classes.append(0)  # person
        if self.target in (1, 2):
            classes.append(2)  # car
        total = len(self.videos)
        saved = 0
        for i, path in enumerate(self.videos):
            if not self._running:
                break
            self.progress.emit(i + 1, total)
            cap = cv2.VideoCapture(str(path))
            if not cap.isOpened():
                continue
            # Sample about 1 frame per second
            fps = cap.get(cv2.CAP_PROP_FPS) or 15
            step = max(1, int(fps))
            n = 0
            while self._running and n < 30:  # cap samples per video
                cap.set(cv2.CAP_PROP_POS_FRAMES, n * step)
                ret, frame = cap.read()
                if not ret:
                    break
                n += 1
                res = model(frame, classes=classes, conf=0.4, verbose=False)
                if not res or len(res[0].boxes) == 0:
                    continue
                fh, fw = frame.shape[:2]
                for box in res[0].boxes:
                    cls = int(box.cls[0])
                    kind = "person" if cls == 0 else "car"
                    x1, y1, x2, y2 = [int(v) for v in box.xyxy[0]]
                    cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
                    if not self._in_zones(cx, cy, fw, fh):
                        continue
                    # For people, prefer the upper portion as a face-like crop
                    if kind == "person":
                        h = y2 - y1
                        y2 = y1 + max(1, int(h * 0.4))
                    crop = frame[max(0, y1):max(0, y2), max(0, x1):max(0, x2)]
                    if crop.size == 0 or crop.shape[0] < 20 or crop.shape[1] < 20:
                        continue
                    emb = None
                    hist = None
                    if kind == "person":
                        emb = FaceEmbedder.embed(crop)
                        if emb is None:
                            continue  # no face found; skip rather than match on color
                        matched = any(c["kind"] == "person" and FaceEmbedder.same_person(emb, c.get("emb")) for c in self.clusters)
                    else:
                        hist = self._hist(crop)
                        matched = any(c["kind"] == "car" and self._similar(hist, c.get("hist"), "car") for c in self.clusters)
                    if matched:
                        continue
                    saved += 1
                    out = DISCOVERY_DIR / f"{kind}_{saved}.jpg"
                    cv2.imwrite(str(out), crop)
                    self.clusters.append({"hist": hist, "emb": emb, "path": str(out), "kind": kind})
                    if len(self.clusters) >= 60:
                        break
                if len(self.clusters) >= 60:
                    break
            cap.release()
            if len(self.clusters) >= 60:
                self.log.emit("Reached 60 unique people/cars; stopping discovery.")
                break
        self.log.emit(f"Found {len(self.clusters)} unique people/cars")
        self.finished.emit([{k: c[k] for k in ("path", "kind")} for c in self.clusters])

class AnalysisWorker(QThread):
    progress = pyqtSignal(int, int)
    cleanup_progress = pyqtSignal(int, int)
    log = pyqtSignal(str)
    finished = pyqtSignal()
    result_written = pyqtSignal(str)
    hit_count = pyqtSignal(int)

    def __init__(self, videos, mode, zones, color, variance, output_csv, immich_config=None, motion_sensitivity=5, selected_refs=None, target=2):
        super().__init__()
        self.videos = videos
        self.mode = mode
        self.inclusion_zones = zones.get("inclusion", []) if isinstance(zones, dict) else []
        self.exclusion_zones = zones.get("exclusion", []) if isinstance(zones, dict) else []
        self.color = color
        self.variance = variance
        self.motion_sensitivity = max(1, min(10, int(motion_sensitivity)))
        self.selected_refs = selected_refs or []
        self.target = target
        self._ref_hists = []
        self._ref_embs = []
        for ref in self.selected_refs:
            img = cv2.imread(ref)
            if img is None or not img.size:
                continue
            emb = FaceEmbedder.embed(img)
            if emb is not None:
                self._ref_embs.append(emb)
            else:
                small = cv2.resize(img, (32, 32))
                hist = cv2.calcHist([small], [0, 1, 2], None, [8, 8, 8], [0, 256, 0, 256, 0, 256])
                cv2.normalize(hist, hist)
                self._ref_hists.append(hist.flatten())
        self.output_csv = output_csv
        self.immich_config = immich_config or {}
        self._running = True
        self._immich_client = None
        if self.immich_config.get("enabled"):
            try:
                self._immich_client = ImmichClient(
                    self.immich_config["url"],
                    self.immich_config["api_key"],
                )
            except Exception:
                pass

    def stop(self):
        self._running = False

    def run(self):
        total = len(self.videos)
        results = []
        model = None
        if self.mode in (2, 3):
            model = YOLO("yolov8n.pt")

        for i, video_path in enumerate(self.videos):
            if not self._running:
                self.log.emit("Analysis aborted by user.")
                break
            self.progress.emit(i + 1, total)
            if i % 50 == 0 or i == total - 1:
                self.log.emit(f"Processing {i+1}/{total}: {Path(video_path).name}")
            try:
                hit = self.analyze_video(video_path, model)
            except Exception as e:
                self.log.emit(f"Error on {Path(video_path).name}: {e}")
                hit = False
            if hit:
                results.append({"video": str(video_path), "hit": True, "mode": self.mode})
                self.result_written.emit(str(video_path))
                pd.DataFrame(results).to_csv(self.output_csv, index=False)
                # Add to Immich immediately
                if self._immich_client and self.immich_config.get("album_id"):
                    try:
                        asset_id = self._immich_client.search_asset_by_filename(Path(video_path).name)
                        if asset_id:
                            self._immich_client.add_assets_to_album(
                                self.immich_config["album_id"], [asset_id]
                            )
                            results[-1]["asset_id"] = asset_id
                            self.log.emit(f"Added to Immich album: {Path(video_path).name}")
                        else:
                            self.log.emit(f"Immich: asset not found for {Path(video_path).name}. Check the path mapping in Settings if paths differ.")
                    except Exception as e:
                        self.log.emit(f"Immich error: {e}")

        # After the main pass, resolve overlaps and remove discarded clips from the album
        if results and self._running:
            self.log.emit("Resolving overlapping hits...")
            self.cleanup_progress.emit(0, len(results))
            kept_paths = set(str(v) for v in self._resolve_overlaps(results, model))
            discarded = [r for r in results if r["video"] not in kept_paths]
            self.log.emit(f"Kept {len(kept_paths)} of {len(results)} hits after overlap check")
            if discarded and self._immich_client and self.immich_config.get("album_id"):
                ids = [r["asset_id"] for r in discarded if r.get("asset_id")]
                if ids:
                    try:
                        self._immich_client.remove_assets_from_album(
                            self.immich_config["album_id"], ids
                        )
                        self.log.emit(f"Removed {len(ids)} overlapping clip(s) from Immich album")
                    except Exception as e:
                        self.log.emit(f"Immich remove error: {e}")
                        if "albumAsset.delete" in str(e):
                            self.log.emit("Add the albumAsset.delete permission to your Immich API key, then re-run to clean overlaps.")
            results = [r for r in results if r["video"] in kept_paths]
            pd.DataFrame(results).to_csv(self.output_csv, index=False)

        hit_count = sum(1 for r in results if r.get("hit"))
        self.hit_count.emit(hit_count)
        self.finished.emit()

    def _resolve_overlaps(self, results, model):
        """Group overlapping hits by camera. Keep a clip if its unique time has a hit.
        If no unique portion has a hit, keep the longest clip in the group."""
        from datetime import datetime
        parsed = []
        unparsed = []
        for r in results:
            info = parse_video_time_range(Path(r["video"]))
            if info:
                parsed.append((Path(r["video"]), info[0], info[1], info[2]))
            else:
                unparsed.append(Path(r["video"]))
        # Group by camera, then cluster overlaps
        from collections import defaultdict
        by_cam = defaultdict(list)
        for item in parsed:
            by_cam[item[1]].append(item)
        kept = list(unparsed)
        # Build all clusters first so cleanup progress has a total
        all_clusters = []
        for cam, items in by_cam.items():
            items.sort(key=lambda x: x[2])  # by start
            clusters = []
            for item in items:
                if not clusters or item[2] > clusters[-1][-1][3]:
                    clusters.append([item])
                else:
                    clusters[-1].append(item)
            all_clusters.extend(clusters)
        for ci, cluster in enumerate(all_clusters):
            self.cleanup_progress.emit(ci + 1, max(1, len(all_clusters)))
            if len(cluster) == 1:
                kept.append(cluster[0][0])
                continue
            # Unique ranges and recheck
            unique_hits = []
            for v, c, start, end in cluster:
                # Unique = parts not covered by any other clip in the cluster
                others = [(s, e) for vv, cc, s, e in cluster if vv != v]
                unique = self._subtract_ranges(start, end, others)
                hit_unique = False
                for us, ue in unique:
                    if self._range_has_hit(v, us, ue, start, model):
                        hit_unique = True
                        break
                unique_hits.append((v, start, end, hit_unique))
            winners = [v for v, s, e, h in unique_hits if h]
            if winners:
                kept.extend(winners)
                dropped = [v.name for v, s, e, h in unique_hits if not h]
                if dropped:
                    self.log.emit(f"Dropped (unique portion had no hit): {', '.join(dropped)}")
            else:
                # Neither unique portion hit — keep the longest
                longest = max(cluster, key=lambda x: (x[3] - x[2]).total_seconds())
                kept.append(longest[0])
                self.log.emit(f"Unique portions had no hit; kept longest: {longest[0].name}")
        return kept

    def _subtract_ranges(self, start, end, others):
        """Return sub-ranges of [start, end] not covered by others."""
        segs = [(start, end)]
        for os_, oe in others:
            new_segs = []
            for s, e in segs:
                if oe <= s or os_ >= e:
                    new_segs.append((s, e))
                else:
                    if s < os_:
                        new_segs.append((s, os_))
                    if e > oe:
                        new_segs.append((oe, e))
            segs = [(s, e) for s, e in new_segs if e > s]
        return segs

    def _range_has_hit(self, path, range_start, range_end, clip_start, model):
        """Seek to the unique range and run detection only there."""
        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            return False
        fps = cap.get(cv2.CAP_PROP_FPS) or 15
        offset = (range_start - clip_start).total_seconds()
        duration = (range_end - range_start).total_seconds()
        if duration <= 0:
            cap.release()
            return False
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0, offset * 1000))
        frame_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        frame_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        roi_mask = self._build_roi_mask(frame_w, frame_h)
        prev_gray = None
        frames_to_check = max(1, int(duration * fps / PROCESS_EVERY_N_FRAMES))
        hit = False
        for _ in range(frames_to_check * 2):  # small buffer
            ret, frame = cap.read()
            if not ret:
                break
            # Stop if we've passed the unique range
            pos_sec = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
            if pos_sec > offset + duration + 0.5:
                break
            if self.mode == 0:
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                gray = cv2.GaussianBlur(gray, (21, 21), 0)
                if prev_gray is not None:
                    diff = cv2.absdiff(prev_gray, gray)
                    _, thresh = cv2.threshold(diff, 40, 255, cv2.THRESH_BINARY)
                    thresh = cv2.bitwise_and(thresh, thresh, mask=roi_mask)
                    if np.count_nonzero(thresh) > 1000:
                        hit = True
                        break
                prev_gray = gray
            elif self.mode in (2, 3) and model is not None:
                res = model(frame, classes=[0, 2], conf=0.4, verbose=False)
                if res and len(res[0].boxes) > 0:
                    for box in res[0].boxes.xyxy.cpu().numpy():
                        cx = int((box[0] + box[2]) / 2)
                        cy = int((box[1] + box[3]) / 2)
                        if 0 <= cy < frame_h and 0 <= cx < frame_w and roi_mask[cy, cx] > 0:
                            hit = True
                            break
                if hit:
                    break
        cap.release()
        return hit

    def _build_roi_mask(self, frame_w, frame_h):
        mask = np.zeros((frame_h, frame_w), dtype=np.uint8)

        def fill_poly(zones, value):
            for z in zones:
                pts = z.get("points", [])
                if len(pts) < 3:
                    # Legacy rectangle support
                    if "x1" in z:
                        pts = [(z["x1"], z["y1"]), (z["x2"], z["y1"]), (z["x2"], z["y2"]), (z["x1"], z["y2"])]
                    else:
                        continue
                arr = np.array([[int(nx * frame_w), int(ny * frame_h)] for nx, ny in pts], dtype=np.int32)
                cv2.fillPoly(mask, [arr], value)

        if not self.inclusion_zones:
            mask[:] = 255
        else:
            fill_poly(self.inclusion_zones, 255)
        fill_poly(self.exclusion_zones, 0)
        return mask

    def analyze_video(self, path, model):
        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            return False
        frame_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        frame_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        frame_count = 0
        prev_gray = None
        hit = False
        self._motion_streak = 0

        roi_mask = self._build_roi_mask(frame_w, frame_h)
        has_any_search_area = np.count_nonzero(roi_mask) > 0

        while True:
            ret, frame = cap.read()
            if not ret:
                break
            frame_count += 1
            if frame_count % PROCESS_EVERY_N_FRAMES != 0:
                continue

            if not has_any_search_area:
                continue

            masked = cv2.bitwise_and(frame, frame, mask=roi_mask)

            if self.mode == 1 and self.color is not None:  # Color
                lower = np.array([max(0, c - self.variance) for c in self.color])
                upper = np.array([min(255, c + self.variance) for c in self.color])
                color_mask = cv2.inRange(masked, lower, upper)
                if np.count_nonzero(color_mask) > 500:
                    hit = True
                    break

            elif self.mode == 0:  # Motion in Zone
                gray = cv2.cvtColor(masked, cv2.COLOR_BGR2GRAY)
                gray = cv2.GaussianBlur(gray, (21, 21), 0)
                if prev_gray is not None and prev_gray.shape == gray.shape:
                    diff = cv2.absdiff(prev_gray, gray)
                    # Map sensitivity 1 (strict) .. 10 (sensitive) to threshold and area
                    # 5 is roughly the previous default
                    sens = self.motion_sensitivity
                    diff_thresh = int(70 - (sens - 1) * 5)          # 70 down to 25
                    area_factor = 0.006 - (sens - 1) * 0.0005       # 0.6% down to 0.15%
                    _, thresh = cv2.threshold(diff, max(15, diff_thresh), 255, cv2.THRESH_BINARY)
                    thresh = cv2.bitwise_and(thresh, thresh, mask=roi_mask)
                    # Remove small noise blobs
                    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
                    thresh = cv2.morphologyEx(thresh, cv2.MORPH_OPEN, kernel)
                    # Require a meaningful area relative to the search zone, not the full frame
                    zone_pixels = max(1, np.count_nonzero(roi_mask))
                    min_area = max(500, int(zone_pixels * max(0.01, area_factor * 2)))
                    changed = np.count_nonzero(thresh)
                    if changed > min_area:
                        motion_streak = getattr(self, "_motion_streak", 0) + 1
                        self._motion_streak = motion_streak
                        # Require two consecutive sampled frames to confirm
                        if motion_streak >= 2:
                            hit = True
                            break
                    else:
                        self._motion_streak = 0
                prev_gray = gray

            elif self.mode in (2, 3):
                classes = []
                if self.target in (0, 2):
                    classes.append(0)
                if self.target in (1, 2):
                    classes.append(2)
                results = model(frame, classes=classes, conf=0.4, verbose=False)
                if results and len(results[0].boxes) > 0:
                    for box in results[0].boxes:
                        cls = int(box.cls[0])
                        bx1, by1, bx2, by2 = map(int, box.xyxy[0])
                        cx = (bx1 + bx2) // 2
                        cy = (by1 + by2) // 2
                        if not (0 <= cx < frame_w and 0 <= cy < frame_h and roi_mask[cy, cx] > 0):
                            continue
                        crop = frame[max(0, by1):max(0, by2), max(0, bx1):max(0, bx2)]
                        if crop.size == 0:
                            continue
                        # If the user picked identities, require a match to one of them
                        if self._ref_embs or self._ref_hists:
                            if cls == 0:
                                emb = FaceEmbedder.embed(crop)
                                matched = emb is not None and any(FaceEmbedder.same_person(emb, ref) for ref in self._ref_embs)
                            else:
                                small = cv2.resize(crop, (32, 32))
                                hist = cv2.calcHist([small], [0, 1, 2], None, [8, 8, 8], [0, 256, 0, 256, 0, 256])
                                cv2.normalize(hist, hist)
                                matched = any(cv2.compareHist(hist.flatten().astype("float32"), rh.astype("float32"), cv2.HISTCMP_CORREL) > 0.8 for rh in self._ref_hists)
                            if not matched:
                                continue
                        if self.mode == 3 and self.color is not None:
                            lower = np.array([max(0, c - self.variance) for c in self.color])
                            upper = np.array([min(255, c + self.variance) for c in self.color])
                            if np.count_nonzero(cv2.inRange(frame, lower, upper)) < 200:
                                continue
                        hit = True
                        break
                    if hit:
                        break

        cap.release()
        return hit

class CollapsibleSection(QWidget):
    """Header with a caret that expands/collapses its content."""
    def __init__(self, title: str, parent=None, start_open=True):
        super().__init__(parent)
        self._open = start_open
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.header = QPushButton()
        self.header.setCheckable(False)
        self.header.setFlat(True)
        self.header.setStyleSheet(
            "QPushButton { text-align: left; padding: 6px 8px; font-weight: bold; "
            "border: none; background: transparent; }"
            "QPushButton:hover { background: rgba(255,255,255,0.06); }"
        )
        self.header.clicked.connect(self.toggle)
        layout.addWidget(self.header)

        self.content = QWidget()
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(8, 4, 8, 8)
        layout.addWidget(self.content)

        self.set_title(title)
        self.content.setVisible(start_open)

    def set_title(self, title: str):
        caret = "▼" if self._open else "▶"
        self.header.setText(f"{caret}  {title}")

    def toggle(self):
        self._open = not self._open
        self.content.setVisible(self._open)
        # When collapsed, ignore the content's minimum size so the window can shrink
        if self._open:
            self.content.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        else:
            self.content.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.set_title(self.header.text().split("  ", 1)[-1])
        # Ask the top-level window to shrink/grow to fit in both directions
        win = self.window()
        if win is not None:
            win.layout().activate()
            def _fit():
                # Resize to content but don't force a new minimum that jumps the window
                win.adjustSize()
            QTimer.singleShot(0, _fit)

    def set_open(self, open_: bool):
        if self._open != open_:
            self.toggle()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        # Set up file logging first so crashes are captured
        self.file_logger, self.log_file_path = setup_file_logger()
        # Persistent reference frame cache (max 5 frames on disk + memory)
        self._frame_cache_dir = Path("cache") / "frames"
        self._frame_cache_dir.mkdir(parents=True, exist_ok=True)
        self._frame_cache = {}
        self._frame_cache_order = []
        self._FRAME_CACHE_MAX = 10
        self._restore_last_frame()
        self.setWindowTitle("ArcLens")
        self.resize(1280, 800)
        if APP_ICON.exists():
            self.setWindowIcon(QIcon(str(APP_ICON)))

        self.zones = {"inclusion": [], "exclusion": []}
        self._camera_zones = {}  # camera name -> {"inclusion": [...], "exclusion": [...]}
        self.selected_faces = []
        self.selected_cars = []
        self.discovered_cameras = []
        self.selected_color = None
        self.color_variance = 30
        self.sampled_color_buttons = []
        self.worker = None
        self.scan_worker = None

        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)

        # Header with logo and About button
        header = QHBoxLayout()
        self.logo_label = QLabel()
        self.logo_label.setMinimumHeight(80)
        if HEADER_LOGO.exists():
            pix = QPixmap(str(HEADER_LOGO))
            # Crop excess dark background
            img = pix.toImage()
            w, h = img.width(), img.height()
            min_x, min_y, max_x, max_y = w, h, 0, 0
            for y in range(0, h, 3):
                for x in range(0, w, 3):
                    c = img.pixelColor(x, y)
                    if c.lightness() > 20:
                        min_x = min(min_x, x)
                        min_y = min(min_y, y)
                        max_x = max(max_x, x)
                        max_y = max(max_y, y)
            if max_x > min_x and max_y > min_y:
                pad = 8
                cropped = pix.copy(
                    max(0, min_x - pad),
                    max(0, min_y - pad),
                    min(w - max(0, min_x - pad), max_x - min_x + pad * 2),
                    min(h - max(0, min_y - pad), max_y - min_y + pad * 2),
                )
            else:
                cropped = pix
            # Force a wide header size (twice as wide as before)
            scaled = cropped.scaled(1040, 160, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self.logo_label.setPixmap(scaled)
            self.logo_label.setMinimumWidth(scaled.width())
            self.logo_label.setMaximumHeight(160)
            self.logo_label.setMinimumHeight(120)
        else:
            self.logo_label.setText("ArcLens")
            self.logo_label.setStyleSheet("font-size: 24px; font-weight: bold; color: #50C8C7;")
            self.logo_label.setMinimumWidth(480)
        # Logo in its own centered header section
        header.addStretch()
        header.addWidget(self.logo_label)
        header.addStretch()
        layout.addLayout(header)

        # About button on its own row, right-aligned
        about_row = QHBoxLayout()
        about_row.addStretch()
        self.about_btn = QPushButton("Settings")
        self.about_btn.clicked.connect(self.show_settings)
        about_row.addWidget(self.about_btn)
        layout.addLayout(about_row)

        # Two-column controls: left = setup (above red line), right = scan/actions (below red line)
        controls_row = QHBoxLayout()

        # LEFT COLUMN — Detection Mode (vertical) on left, Root Path + Dates on right
        left_col = QHBoxLayout()

        # Red area: Detection Mode stacked vertically
        mode_group = QGroupBox("Detection Mode")
        mode_layout = QVBoxLayout()
        self.mode_group = QButtonGroup()
        modes = ["Motion in Zone", "Color", "Person/Car in Zone", "Person/Car + Color"]
        for i, m in enumerate(modes):
            rb = QRadioButton(m)
            if i == 0:
                rb.setChecked(True)
            self.mode_group.addButton(rb, i)
            mode_layout.addWidget(rb)
        mode_group.setLayout(mode_layout)
        mode_group.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        left_col.addWidget(mode_group)

        # Right side of left column: Root Path (top) + Dates (bottom)
        right_of_left = QVBoxLayout()

        # Blue area: Root Path
        root_layout = QHBoxLayout()
        root_layout.addWidget(QLabel("Root Path:"))
        settings = load_settings()
        self.root_input = QLineEdit(settings.get("default_root_path", str(DEFAULT_ROOT)))
        self.root_input.setPlaceholderText("/mnt/cameras  or  smb://server/share  or  //server/share")
        root_layout.addWidget(self.root_input)
        self.root_btn = QPushButton("Browse...")
        self.root_btn.clicked.connect(self.select_root)
        root_layout.addWidget(self.root_btn)
        right_of_left.addLayout(root_layout)

        # Green area: Dates stacked vertically
        today = QDate.currentDate()
        date_layout = QVBoxLayout()

        start_row = QHBoxLayout()
        start_row.addWidget(QLabel("Start:"))
        self.start_date = QDateEdit(today.addDays(-7))
        self.start_date.setToolTip("Default is the last 7 days. Change this if you need an older range.")
        self.start_date.setCalendarPopup(True)
        self.start_date.setDisplayFormat("yyyy-MM-dd (ddd)")
        start_row.addWidget(self.start_date)
        date_layout.addLayout(start_row)

        end_row = QHBoxLayout()
        end_row.addWidget(QLabel("End:"))
        self.end_date = QDateEdit(today)
        self.end_date.setCalendarPopup(True)
        self.end_date.setDisplayFormat("yyyy-MM-dd (ddd)")
        end_row.addWidget(self.end_date)
        date_layout.addLayout(end_row)

        # Person / Car / Both (only for person/car modes)
        self.target_group = QGroupBox("Look for")
        target_layout = QHBoxLayout()
        self.target_group_btns = QButtonGroup()
        for i, label in enumerate(["Person", "Car", "Both"]):
            rb = QRadioButton(label)
            if i == 0:
                rb.setChecked(True)
            self.target_group_btns.addButton(rb, i)
            target_layout.addWidget(rb)
        self.target_group.setLayout(target_layout)
        self.target_group.setVisible(False)
        date_layout.addWidget(self.target_group)

        right_of_left.addLayout(date_layout)

        # Motion sensitivity (only visible for Motion in Zone)
        self.motion_group = QGroupBox("Motion Sensitivity")
        self.motion_group.setMinimumHeight(70)
        motion_outer = QVBoxLayout()
        motion_layout = QHBoxLayout()
        motion_layout.addWidget(QLabel("Low"))
        # Slider + default marker stacked so the marker sits under the track
        slider_col = QVBoxLayout()
        slider_col.setSpacing(0)
        self.motion_slider = QSlider(Qt.Orientation.Horizontal)
        self.motion_slider.setRange(1, 10)
        self.motion_slider.setValue(5)
        self.motion_slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.motion_slider.setTickInterval(1)
        slider_col.addWidget(self.motion_slider)
        # Marker under the default value (5 of 1-10 is at 4/9 ≈ 44% of the track)
        marker_row = QHBoxLayout()
        marker_row.setContentsMargins(6, 0, 6, 0)  # match slider groove inset
        marker_row.addStretch(4)
        default_mark = QLabel("▲")
        default_mark.setStyleSheet("color: #50C8C7; font-size: 10px;")
        default_mark.setToolTip("Default (5)")
        marker_row.addWidget(default_mark)
        marker_row.addStretch(5)
        slider_col.addLayout(marker_row)
        motion_layout.addLayout(slider_col)
        motion_layout.addWidget(QLabel("High"))
        self.motion_value = QLabel("5")
        self.motion_slider.valueChanged.connect(lambda v: self.motion_value.setText(str(v)))
        motion_layout.addWidget(self.motion_value)
        motion_outer.addLayout(motion_layout)
        self.motion_group.setLayout(motion_outer)
        self.motion_group.setVisible(True)  # default mode is Motion
        right_of_left.addWidget(self.motion_group)

        self.start_date.dateChanged.connect(self.on_start_date_changed)
        self.end_date.dateChanged.connect(self.on_end_date_changed)
        self.on_start_date_changed(self.start_date.date())

        right_of_left.addStretch()
        left_col.addLayout(right_of_left, stretch=1)

        controls_row.addLayout(left_col, stretch=1)

        # RIGHT COLUMN
        right_col = QVBoxLayout()

        scan_row = QHBoxLayout()
        self.scan_btn = QPushButton("Scan for Cameras")
        self.scan_btn.clicked.connect(self.on_scan_cameras)
        scan_row.addWidget(self.scan_btn)
        self.cancel_scan_btn = QPushButton("Cancel Scan")
        self.cancel_scan_btn.setEnabled(False)
        self.cancel_scan_btn.clicked.connect(self.cancel_scan)
        scan_row.addWidget(self.cancel_scan_btn)
        right_col.addLayout(scan_row)

        self.camera_list = QListWidget()
        self.camera_list.setMaximumHeight(120)
        self.camera_list.itemChanged.connect(self.update_run_button_state)
        self.camera_list.currentItemChanged.connect(self._on_camera_selection_changed)
        right_col.addWidget(self.camera_list)

        # Output mode
        output_row = QHBoxLayout()
        output_row.addWidget(QLabel("Output:"))
        self.output_combo = QComboBox()
        self.output_combo.addItems(["CSV file", "Immich Album"])
        settings = load_settings()
        self.output_combo.setCurrentIndex(0 if settings.get("output_mode") == "csv" else 1)
        self.output_combo.currentIndexChanged.connect(self.on_output_mode_changed)
        output_row.addWidget(self.output_combo)
        self.output_detail_btn = QPushButton("Choose...")
        self.output_detail_btn.clicked.connect(self.on_output_detail)
        output_row.addWidget(self.output_detail_btn)
        right_col.addLayout(output_row)
        self.immich_album_id = None
        self.immich_album_name = ""

        right_col.addStretch()
        controls_row.addLayout(right_col, stretch=1)

        layout.addLayout(controls_row)

        self.color_group = QGroupBox("Color Selection")
        color_layout = QVBoxLayout()
        color_btn_layout = QHBoxLayout()
        for name, bgr in STANDARD_COLORS.items():
            btn = QPushButton(name)
            btn.setStyleSheet(f"background-color: rgb({bgr[2]},{bgr[1]},{bgr[0]}); color: {'black' if name in ('Yellow','White','Teal') else 'white'};")
            btn.clicked.connect(lambda checked, n=name, c=bgr: self.select_color(n, c))
            color_btn_layout.addWidget(btn)
        color_layout.addLayout(color_btn_layout)

        tools_layout = QHBoxLayout()
        self.dropper_btn = QPushButton("Eyedropper")
        self.dropper_btn.setEnabled(False)
        self.dropper_btn.clicked.connect(self.start_eyedropper)
        tools_layout.addWidget(self.dropper_btn)
        self.wheel_btn = QPushButton("Color Wheel")
        self.wheel_btn.clicked.connect(self.open_color_wheel)
        tools_layout.addWidget(self.wheel_btn)
        self.sample_btn = QPushButton("Sample from Video")
        self.sample_btn.setEnabled(False)
        self.sample_btn.clicked.connect(self.sample_colors_from_video)
        tools_layout.addWidget(self.sample_btn)
        color_layout.addLayout(tools_layout)

        self.sampled_layout = QHBoxLayout()
        color_layout.addLayout(self.sampled_layout)

        var_layout = QHBoxLayout()
        var_layout.addWidget(QLabel("Variance:"))
        self.variance_slider = QSlider(Qt.Orientation.Horizontal)
        self.variance_slider.setRange(0, 100)
        self.variance_slider.setValue(30)
        self.variance_slider.valueChanged.connect(self.on_variance_changed)
        var_layout.addWidget(self.variance_slider)
        self.variance_label = QLabel("30")
        var_layout.addWidget(self.variance_label)
        color_layout.addLayout(var_layout)
        self.color_group.setLayout(color_layout)
        layout.addWidget(self.color_group)

        # Collapsible drawing zone (caret header)
        self.canvas_group = CollapsibleSection("Drawing Zone", start_open=True)
        self.canvas = ZoneCanvas()
        self.canvas.zone_updated.connect(self.on_zones_updated)
        self.canvas.color_picked.connect(self.on_color_picked)
        self.canvas_group.content_layout.addWidget(self.canvas)

        ref_layout = QHBoxLayout()
        self.ref_btn = QPushButton("Set Zone from Video")
        self.ref_btn.clicked.connect(self.select_reference)
        ref_layout.addWidget(self.ref_btn)
        self.clear_zones_btn = QPushButton("Clear Zones")
        self.clear_zones_btn.clicked.connect(self.clear_current_zones)
        ref_layout.addWidget(self.clear_zones_btn)
        self.undo_btn = QPushButton("Undo")
        self.undo_btn.setMaximumWidth(70)
        self.undo_btn.clicked.connect(lambda: self.canvas.undo())
        ref_layout.addWidget(self.undo_btn)
        self.redo_btn = QPushButton("Redo")
        self.redo_btn.setMaximumWidth(70)
        self.redo_btn.clicked.connect(lambda: self.canvas.redo())
        ref_layout.addWidget(self.redo_btn)
        self.accept_zones_btn = QPushButton("Accept Zones")
        self.accept_zones_btn.clicked.connect(self.accept_zones)
        ref_layout.addWidget(self.accept_zones_btn)
        self.canvas_group.content_layout.addLayout(ref_layout)

        zone_help = QLabel("Left-drag = inclusion  |  Right-drag = exclusion  |  Drag inside to move  |  Drag corners  |  Click edge to add point  |  Right-click shape for menu  |  Ctrl+Z undo")
        zone_help.setStyleSheet("color: #aaa; font-size: 11px;")
        self.canvas_group.content_layout.addWidget(zone_help)
        self.canvas_group.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        layout.addWidget(self.canvas_group, stretch=0)

        # Status row aligned with the zone help line
        status_row = QHBoxLayout()
        self.status = QLabel("Ready")
        status_row.addWidget(self.status)
        self.spinner = QLabel("")
        self.spinner.setFixedWidth(24)
        self.spinner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        status_row.addWidget(self.spinner)
        status_row.addStretch()
        layout.addLayout(status_row)
        self._spinner_frames = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
        self._spinner_idx = 0
        self._spinner_timer = QTimer()
        self._spinner_timer.timeout.connect(self._spin)
        self._spinner_active = False

        # Processed / remaining counts under the status
        counts_row = QHBoxLayout()
        self.processed_label = QLabel("Processed: 0")
        self.remaining_label = QLabel("Remaining: 0")
        self.processed_label.setVisible(False)
        self.remaining_label.setVisible(False)
        counts_row.addWidget(self.processed_label)
        counts_row.addWidget(self.remaining_label)
        counts_row.addStretch()
        layout.addLayout(counts_row)
        self.step_label = QLabel("Step: idle")
        layout.addWidget(self.step_label)

        # Collapsible extracted faces / cars (caret header)
        self.gallery_group = CollapsibleSection("Extracted Faces / Cars (select to search for)", start_open=False)
        self.gallery = QListWidget()
        self.gallery.setViewMode(QListWidget.ViewMode.IconMode)
        self.gallery.setIconSize(self.gallery.sizeHint())
        self.gallery.setSelectionMode(QListWidget.SelectionMode.MultiSelection)
        self.gallery_group.content_layout.addWidget(self.gallery)
        self.extract_btn = QPushButton("Find people/cars")
        self.extract_btn.setToolTip("Scan the date range (up to 7 days) and list unique people/cars. Images last for this session only.")
        self.extract_btn.clicked.connect(self.find_people_cars)
        self.gallery_group.content_layout.addWidget(self.extract_btn)
        self.gallery.setMinimumHeight(120)
        layout.addWidget(self.gallery_group, stretch=1)

        run_layout = QHBoxLayout()
        self.run_btn = QPushButton("Start Analysis")
        self.run_btn.clicked.connect(self.on_run_or_abort)
        self.run_btn.setEnabled(False)
        self._analyzing = False
        self._discovering = False
        run_layout.addWidget(self.run_btn)
        self.progress = QProgressBar()
        run_layout.addWidget(self.progress)
        layout.addLayout(run_layout)
        self.cleanup_progress = QProgressBar()
        self.cleanup_progress.setVisible(False)
        layout.addWidget(self.cleanup_progress)

        self.log = QTextEdit()
        self.log.setReadOnly(True)
        layout.addWidget(self.log)
        # Forward every screen log line to the file logger
        _orig_append = self.log.append
        def _logging_append(msg):
            _orig_append(msg)
            try:
                self.file_logger.info(str(msg))
                for h in self.file_logger.handlers:
                    h.flush()
            except Exception:
                pass
        self.log.append = _logging_append
        # Show where logs are going
        self.log.append(f"Log file: {self.log_file_path}")
        self.log.append("Zones are kept for this session only, per highlighted camera. Analysis uses the checked cameras.")
        # Session discovery images: clear only if we are the only instance
        DISCOVERY_DIR.mkdir(parents=True, exist_ok=True)
        if not _other_instance_running():
            cleanup_discovery_files()
            self.log.append("Cleared previous discovery images (no other instance running).")
        else:
            self.log.append("Another instance is running; keeping existing discovery images.")

        self.current_frame = None
        self.reference_path = None

        self.mode_group.idClicked.connect(self.update_mode_visibility)
        self.update_mode_visibility()
        # Global undo shortcut
        from PyQt6.QtGui import QShortcut, QKeySequence
        self._undo_shortcut = QShortcut(QKeySequence("Ctrl+Z"), self)
        self._undo_shortcut.activated.connect(self.canvas.undo)
        self._redo_shortcut = QShortcut(QKeySequence("Ctrl+Y"), self)
        self._redo_shortcut.activated.connect(self.canvas.redo)
        self._redo_shortcut2 = QShortcut(QKeySequence("Ctrl+Shift+Z"), self)
        self._redo_shortcut2.activated.connect(self.canvas.redo)

    def closest_color_name(self, bgr):
        b, g, r = [int(c) for c in bgr]
        hsv = cv2.cvtColor(np.uint8([[[b, g, r]]]), cv2.COLOR_BGR2HSV)[0][0]
        h, s, v = int(hsv[0]), int(hsv[1]), int(hsv[2])
        if s < 30 or v < 40:
            if v > 200: return "White"
            if v < 50: return "Black"
            return "Gray"
        if h <= 8 or h >= 170: return "Red"
        if 9 <= h <= 22: return "Orange"
        if 23 <= h <= 35: return "Yellow"
        if 36 <= h <= 75: return "Green"
        if 76 <= h <= 95: return "Teal"
        if 96 <= h <= 130: return "Blue"
        if 131 <= h <= 155: return "Purple"
        if 156 <= h <= 169: return "Pink"
        min_dist = float("inf")
        closest = "Unknown"
        bgr_arr = np.array(bgr)
        for name, std in STANDARD_COLORS.items():
            dist = np.linalg.norm(bgr_arr - np.array(std))
            if dist < min_dist:
                min_dist = dist
                closest = name
        return closest

    def show_settings(self):
        from PyQt6.QtWidgets import QDialog, QFormLayout, QDialogButtonBox
        settings = load_settings()
        dlg = QDialog(self)
        dlg.setWindowTitle("Settings")
        dlg.setMinimumWidth(480)
        form = QFormLayout(dlg)

        # Default output mode
        mode_combo = QComboBox()
        mode_combo.addItems(["CSV file", "Immich Album"])
        mode_combo.setCurrentIndex(0 if settings.get("output_mode") == "csv" else 1)
        form.addRow("Default Output Mode:", mode_combo)

        # Default root path
        root_edit = QLineEdit(settings.get("default_root_path", str(DEFAULT_ROOT)))
        root_edit.setPlaceholderText("/mnt/cameras or smb://server/share")
        form.addRow("Default Root Path:", root_edit)

        # Immich connection
        url_edit = QLineEdit(settings.get("immich_url", ""))
        url_edit.setPlaceholderText("https://immich.example.com")
        form.addRow("Immich Server URL:", url_edit)

        key_edit = QLineEdit(settings.get("immich_api_key", ""))
        key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        key_edit.setPlaceholderText("API key")
        key_edit.setToolTip("Needs: album.read, album.create, albumAsset.add, albumAsset.delete, asset.read")
        form.addRow("Immich API Key:", key_edit)

        test_btn = QPushButton("Test Connection")
        def do_test():
            try:
                client = ImmichClient(url_edit.text().strip(), key_edit.text().strip())
                if client.test_connection():
                    QMessageBox.information(dlg, "Immich", "Connection successful.")
                else:
                    QMessageBox.warning(dlg, "Immich", "Connection failed.")
            except Exception as e:
                QMessageBox.warning(dlg, "Immich", str(e))
        test_btn.clicked.connect(do_test)
        form.addRow("", test_btn)

        # Path mapping
        map_arclens = QLineEdit(settings.get("path_map_arclens", ""))
        map_arclens.setPlaceholderText("/mnt/cameras")
        form.addRow("ArcLens path prefix:", map_arclens)

        map_immich = QLineEdit(settings.get("path_map_immich", ""))
        map_immich.setPlaceholderText("/data/library")
        form.addRow("Immich path prefix:", map_immich)

        # About section
        about_label = QLabel(
            f"<b>ArcLens v{APP_VERSION}</b><br>"
            "Open-source MIT license.<br>"
            "AI was used in development for transparency.<br><br>"
            "<b>Legal Note:</b> ArcLens is an independent tool and is not affiliated with, "
            "endorsed by, or sponsored by any camera system manufacturer."
        )
        about_label.setWordWrap(True)
        form.addRow(about_label)

        clear_btn = QPushButton("Clear local log files")
        clear_btn.setToolTip("Delete ArcLens CSV logs and the rotating app log files in the logs folder")
        def _clear_logs():
            reply = QMessageBox.question(
                dlg, "Clear logs",
                "Delete local ArcLens CSV logs and the app log files in the logs folder?\n\n"
                "This does not change the Immich album.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            removed = 0
            for pattern in ("ArcLens_immich_log_*.csv", "ArcLens_*.csv"):
                for f in Path.cwd().glob(pattern):
                    try:
                        f.unlink()
                        removed += 1
                    except Exception:
                        pass
            log_dir = Path("logs")
            if log_dir.exists():
                for f in log_dir.glob("arclens_*.log"):
                    try:
                        f.unlink()
                        removed += 1
                    except Exception:
                        pass
            QMessageBox.information(dlg, "Clear logs", f"Removed {removed} file(s).")
            self.log.append(f"Cleared {removed} local log file(s).")
        clear_btn.clicked.connect(_clear_logs)
        form.addRow("", clear_btn)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        form.addRow(buttons)

        if dlg.exec() == QDialog.DialogCode.Accepted:
            new_settings = {
                "output_mode": "csv" if mode_combo.currentIndex() == 0 else "immich",
                "immich_url": url_edit.text().strip(),
                "immich_api_key": key_edit.text().strip(),
                "path_map_arclens": map_arclens.text().strip(),
                "path_map_immich": map_immich.text().strip(),
                "default_root_path": root_edit.text().strip() or str(DEFAULT_ROOT),
            }
            save_settings(new_settings)
            QMessageBox.information(self, "Settings", "Settings saved.")
            # Update main window
            self.output_combo.setCurrentIndex(0 if new_settings["output_mode"] == "csv" else 1)
            self.root_input.setText(new_settings["default_root_path"])
            self.log.append("Settings saved.")

    def on_output_mode_changed(self, idx):
        if idx == 0:
            self.output_detail_btn.setText("Choose file...")
        else:
            self.output_detail_btn.setText("Select album...")

    def on_output_detail(self):
        if self.output_combo.currentIndex() == 0:
            # CSV file picker (existing behavior handled at start)
            path, _ = QFileDialog.getSaveFileName(self, "Choose CSV output", "ArcLens_detections.csv", "CSV (*.csv)")
            if path:
                self._csv_override = path
                self.log.append(f"CSV output: {path}")
        else:
            self.select_immich_album()

    def select_immich_album(self):
        settings = load_settings()
        url = settings.get("immich_url", "").strip()
        key = settings.get("immich_api_key", "").strip()
        if not url or not key:
            QMessageBox.warning(self, "Immich", "Set Immich URL and API key in Settings first.")
            return
        try:
            client = ImmichClient(url, key)
            albums = client.list_albums()
        except Exception as e:
            QMessageBox.warning(self, "Immich", f"Could not load albums: {e}")
            return

        from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout
        dlg = QDialog(self)
        dlg.setWindowTitle("Select Immich Album")
        form = QFormLayout(dlg)

        existing_radio = QRadioButton("Use existing album")
        existing_radio.setChecked(True)
        form.addRow(existing_radio)
        album_combo = QComboBox()
        for a in albums:
            album_combo.addItem(a.get("albumName", "Unnamed"), a.get("id"))
        form.addRow(album_combo)

        new_radio = QRadioButton("Create new album")
        form.addRow(new_radio)
        new_name = QLineEdit()
        new_name.setPlaceholderText("Album name")
        form.addRow(new_name)

        # Typing a new name selects the new-album radio
        def on_new_text(t):
            if t.strip():
                new_radio.setChecked(True)
        new_name.textChanged.connect(on_new_text)

        # Selecting from the dropdown clears the text and selects existing
        def on_combo(idx):
            existing_radio.setChecked(True)
            new_name.clear()
        album_combo.currentIndexChanged.connect(on_combo)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        form.addRow(buttons)

        if dlg.exec() == QDialog.DialogCode.Accepted:
            if new_radio.isChecked():
                name = new_name.text().strip()
                if not name:
                    QMessageBox.warning(self, "Immich", "Enter an album name.")
                    return
                try:
                    created = client.create_album(name)
                    self.immich_album_id = created.get("id")
                    self.immich_album_name = name
                    self.log.append(f"Created Immich album: {name}")
                except Exception as e:
                    QMessageBox.warning(self, "Immich", f"Could not create album: {e}")
                    return
            else:
                self.immich_album_id = album_combo.currentData()
                self.immich_album_name = album_combo.currentText()
                self.log.append(f"Selected Immich album: {self.immich_album_name}")


    def on_start_date_changed(self, date):
        self.end_date.setMinimumDate(date)

    def on_end_date_changed(self, date):
        if date < self.start_date.date():
            self.start_date.setDate(date)

    def select_color(self, name, bgr):
        self.selected_color = bgr
        hex_code = f"#{bgr[2]:02x}{bgr[1]:02x}{bgr[0]:02x}".upper()
        self.log.append(f"Selected color: {name} ({hex_code})")

    def on_variance_changed(self, value):
        self.color_variance = value
        self.variance_label.setText(str(value))

    def start_eyedropper(self):
        self.canvas.eyedropper_mode = True
        self.canvas.setCursor(Qt.CursorShape.CrossCursor)
        self.log.append("Eyedropper active — click on the video to pick a color")

    def on_color_picked(self, bgr):
        hex_code = f"#{bgr[2]:02x}{bgr[1]:02x}{bgr[0]:02x}".upper()
        name = self.closest_color_name(bgr)
        self.selected_color = bgr
        self.log.append(f"Color chosen: {name} ({hex_code})")

    def open_color_wheel(self):
        color = QColorDialog.getColor()
        if color.isValid():
            bgr = (color.blue(), color.green(), color.red())
            self.select_color("Custom", bgr)

    def sample_colors_from_video(self):
        if self.current_frame is None or self.reference_path is None:
            return
        for btn in self.sampled_color_buttons:
            btn.deleteLater()
        self.sampled_color_buttons.clear()
        cap = cv2.VideoCapture(str(self.reference_path))
        frames = []
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        step = max(1, total // 12)
        for i in range(0, min(total, 400), step):
            cap.set(cv2.CAP_PROP_POS_FRAMES, i)
            ret, frame = cap.read()
            if ret:
                small = cv2.resize(frame, (160, 90))
                frames.append(small.reshape(-1, 3))
        cap.release()
        if not frames:
            return
        data = np.vstack(frames).astype(np.float32)
        kmeans = KMeans(n_clusters=12, random_state=0, n_init=5).fit(data)
        centers = kmeans.cluster_centers_.astype(int)
        labels = kmeans.labels_
        unique, counts = np.unique(labels, return_counts=True)
        sorted_idx = np.argsort(-counts)
        centers = centers[sorted_idx]
        selected = []
        for c in centers:
            if all(np.linalg.norm(c - s) > 45 for s in selected):
                selected.append(c)
            if len(selected) >= 8:
                break
        for i, bgr in enumerate(selected):
            bgr = tuple(int(x) for x in bgr)
            btn = QPushButton(f"Sample {i+1}")
            btn.setStyleSheet(f"background-color: rgb({bgr[2]},{bgr[1]},{bgr[0]}); min-width: 60px;")
            btn.clicked.connect(lambda checked, c=bgr: self.select_color("Sample", c))
            self.sampled_layout.addWidget(btn)
            self.sampled_color_buttons.append(btn)
        self.log.append(f"Added {len(selected)} distinct sampled colors from video")

    def update_mode_visibility(self):
        mode = self.mode_group.checkedId()
        self.motion_group.setVisible(mode == 0)
        self.color_group.setVisible(mode in (1, 3))
        self.gallery_group.setVisible(mode in (2, 3))
        self.target_group.setVisible(mode in (2, 3))
        if mode in (2, 3):
            self.canvas_group.set_open(True)
            self.gallery_group.set_open(True)
        # Collapse unused space so the window shrinks cleanly
        for w in (self.motion_group, self.color_group, self.gallery_group, self.target_group):
            if w.isVisible():
                w.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            else:
                w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.layout().activate()

    def select_root(self):
        path = QFileDialog.getExistingDirectory(self, "Select Root Folder", self.root_input.text())
        if path:
            self.root_input.setText(path)

    def _cache_key(self, camera_name: str) -> str:
        """Safe filename key from a camera name."""
        import hashlib
        return hashlib.md5(camera_name.encode()).hexdigest()[:16]

    def _get_cached_frame(self, camera_name: str):
        """Return a cached frame for a camera from memory or disk, or None."""
        if not camera_name:
            return None
        if camera_name in self._frame_cache:
            self._frame_cache_order.remove(camera_name)
            self._frame_cache_order.append(camera_name)
            return self._frame_cache[camera_name]
        key = self._cache_key(camera_name)
        img_path = self._frame_cache_dir / f"{key}.jpg"
        if img_path.exists():
            try:
                frame = cv2.imread(str(img_path))
                if frame is not None:
                    self._cache_frame(camera_name, frame, write_disk=False)
                    return frame
            except Exception:
                pass
        return None

    def _cache_frame(self, camera_name: str, frame, write_disk=True):
        """Store a frame for a camera in memory and (optionally) on disk."""
        if not camera_name:
            return
        if camera_name in self._frame_cache:
            self._frame_cache_order.remove(camera_name)
        elif len(self._frame_cache_order) >= self._FRAME_CACHE_MAX:
            oldest = self._frame_cache_order.pop(0)
            self._frame_cache.pop(oldest, None)
            old_key = self._cache_key(oldest)
            p = self._frame_cache_dir / f"{old_key}.jpg"
            p.unlink(missing_ok=True)
        self._frame_cache[camera_name] = frame.copy()
        self._frame_cache_order.append(camera_name)

        if write_disk:
            key = self._cache_key(camera_name)
            img_path = self._frame_cache_dir / f"{key}.jpg"
            cv2.imwrite(str(img_path), frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
            (self._frame_cache_dir / "last_camera.txt").write_text(camera_name)

    def _restore_last_frame(self):
        """On startup, restore the most recent camera frame if available."""
        last_file = self._frame_cache_dir / "last_camera.txt"
        if not last_file.exists():
            return
        try:
            camera_name = last_file.read_text().strip()
            if not camera_name:
                return
            frame = self._get_cached_frame(camera_name)
            if frame is not None:
                self.current_frame = frame
                self._pending_restore_frame = frame
                self._pending_restore_camera = camera_name
        except Exception:
            pass

    def _apply_pending_restore(self):
        """Apply a restored frame once the canvas exists."""
        if hasattr(self, "_pending_restore_frame") and self._pending_restore_frame is not None:
            self.canvas.set_frame(self._pending_restore_frame)
            self.dropper_btn.setEnabled(True)
            self.sample_btn.setEnabled(True)
            cam = getattr(self, "_pending_restore_camera", "unknown")
            self.log.append(f"Restored cached frame for camera: {cam}")
            self._pending_restore_frame = None

    def select_reference(self):
        raw = self.root_input.text().strip()
        resolved = resolve_root_path(raw, self.log.append)
        start_dir = str(resolved) if resolved.exists() else str(Path.home())
        path, _ = QFileDialog.getOpenFileName(
            self, "Set Zone from Video", start_dir,
            "Video Files (*.mp4 *.mkv *.avi *.mov *.ts *.m4v)"
        )
        if not path:
            return

        self.status.setText("Loading frame…")
        self.show_spinner(True)
        self.log.append(f"Loading reference frame: {Path(path).name}")
        QApplication.processEvents()

        # Always load the newly selected file and update the cache for this camera
        # (cache auto-load only happens when switching cameras in the list)

        # Load in background so the UI does not freeze on slow/network files
        from PyQt6.QtCore import QThread, pyqtSignal
        class _FrameLoader(QThread):
            done = pyqtSignal(object, bool)
            status = pyqtSignal(str)
            def __init__(self, video_path):
                super().__init__()
                self.video_path = video_path
            def run(self):
                import time
                start = time.time()
                self.status.emit("Opening video…")
                try:
                    cap = cv2.VideoCapture(self.video_path)
                    if not cap.isOpened():
                        self.status.emit("Could not open video")
                        self.done.emit(None, False)
                        return
                    self.status.emit("Seeking to frame…")
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 15)
                    ret, frame = cap.read()
                    if not ret:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        ret, frame = cap.read()
                    cap.release()
                    elapsed = time.time() - start
                    self.status.emit(f"Frame read in {elapsed:.1f}s")
                    self.done.emit(frame if ret else None, ret)
                except Exception as e:
                    self.status.emit(f"Frame load error: {e}")
                    self.done.emit(None, False)

        self._frame_loader = _FrameLoader(path)
        self._frame_loader.status.connect(self.log.append)
        self._frame_loader.done.connect(lambda frame, ok: self._on_frame_loaded(path, frame, ok))
        self._frame_loader.start()

    def _on_frame_loaded(self, path, frame, ok):
        camera = self._current_camera_name()
        if ok and frame is not None:
            if camera:
                self._cache_frame(camera, frame)
            self._apply_reference_frame(path, frame, from_cache=False, camera=camera)
        else:
            self.status.setText("Ready")
            self.show_spinner(False)
            self.log.append(f"Could not read frame from: {path}")

    def _apply_reference_frame(self, path, frame, from_cache=False, camera=None):
        self.reference_path = Path(path) if path else None
        self.current_frame = frame
        self.canvas.set_frame(frame)
        # Restore this camera's saved zones (or none)
        saved = self._camera_zones.get(camera, {"inclusion": [], "exclusion": []}) if camera else {"inclusion": [], "exclusion": []}
        self.canvas.inclusion_zones = [dict(z) for z in saved.get("inclusion", [])]
        self.canvas.exclusion_zones = [dict(z) for z in saved.get("exclusion", [])]
        self.zones = {"inclusion": list(self.canvas.inclusion_zones), "exclusion": list(self.canvas.exclusion_zones)}
        self.canvas.update()
        self.dropper_btn.setEnabled(True)
        self.sample_btn.setEnabled(True)
        self.status.setText("Ready")
        self.show_spinner(False)
        src = " (cached)" if from_cache else ""
        cam_note = f" for {camera}" if camera else ""
        n_inc = len(self.zones["inclusion"])
        n_exc = len(self.zones["exclusion"])
        self.log.append(f"Loaded reference{src}{cam_note}: {Path(path).name if path else 'cached'} ({n_inc} inclusion, {n_exc} exclusion)")

    def _current_camera_name(self) -> str | None:
        """Return the currently highlighted camera in the list, or None."""
        item = self.camera_list.currentItem()
        if item:
            return item.text()
        # Fall back to first checked if nothing is highlighted
        for i in range(self.camera_list.count()):
            it = self.camera_list.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                return it.text()
        return None

    def _on_camera_selection_changed(self, current=None, previous=None):
        """When a camera is highlighted, save previous zones and load the new camera's frame/zones."""
        # Save zones for the camera we are leaving
        if previous is not None:
            prev_name = previous.text()
            current_z = self.canvas.get_all_zones()
            if current_z.get("inclusion") or current_z.get("exclusion"):
                self._camera_zones[prev_name] = {
                    "inclusion": [dict(z) for z in current_z["inclusion"]],
                    "exclusion": [dict(z) for z in current_z["exclusion"]],
                }
        camera = current.text() if current else self._current_camera_name()
        if not camera:
            return
        frame = self._get_cached_frame(camera)
        if frame is not None:
            self._apply_reference_frame(None, frame, from_cache=True, camera=camera)
            self.log.append(f"Auto-loaded cached frame for {camera}")
        else:
            self.log.append(f"No cached frame for {camera} — select a reference video")

    def get_selected_cameras(self):
        selected = []
        for i in range(self.camera_list.count()):
            item = self.camera_list.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                selected.append(item.text())
        return selected

    def update_run_button_state(self):
        selected = self.get_selected_cameras()
        self.run_btn.setEnabled(len(selected) > 0)

    def on_scan_progress(self, count):
        self.status.setText(f"Scanning… {count:,} files checked")
        if count % 200 == 0:
            self.log.append(f"Scan progress: {count:,} files checked")

    def set_controls_enabled(self, enabled: bool):
        """Enable/disable everything except the cancel button."""
        widgets = [
            self.scan_btn, self.root_btn, self.ref_btn,
            self.clear_zones_btn, self.accept_zones_btn,
            self.run_btn, self.dropper_btn, self.wheel_btn,
            self.sample_btn, self.start_date, self.end_date,
            self.root_input, self.camera_list, self.canvas,
        ]
        for w in widgets:
            if w is not None:
                w.setEnabled(enabled)
        # Color buttons
        for i in range(self.color_group.layout().count()):
            item = self.color_group.layout().itemAt(i)
            if item and item.layout():
                for j in range(item.layout().count()):
                    child = item.layout().itemAt(j)
                    if child and child.widget():
                        child.widget().setEnabled(enabled)
        self.cancel_scan_btn.setEnabled(not enabled)

    def cancel_scan(self):
        if self.scan_worker and self.scan_worker.isRunning():
            self.scan_worker.stop()
            self.log.append("Scan cancelled by user.")
            self.status.setText("Scan cancelled")
            self.set_controls_enabled(True)
            self.cancel_scan_btn.setEnabled(False)

    def on_scan_cameras(self):
        raw = self.root_input.text().strip()
        root = resolve_root_path(raw, self.log.append)
        if not root.exists():
            self.log.append(f"Root path does not exist: {root}")
            return

        start = self.start_date.date().toPyDate()
        end = self.end_date.date().toPyDate()
        start_dt = datetime(start.year, start.month, start.day)
        end_dt = datetime(end.year, end.month, end.day)

        self.set_controls_enabled(False)
        self.status.setText("Scanning for cameras...")
        self.show_spinner(True)
        self.log.append("Scanning for cameras in background (date-aware)...")
        self.log.append("Large or network folders can take several minutes.")

        self.scan_worker = CameraScanWorker(root, start_dt, end_dt)
        self.scan_worker.finished.connect(self.on_scan_finished)
        self.scan_worker.log.connect(self.log.append)
        self.scan_worker.progress.connect(self.on_scan_progress)
        self.scan_worker.start()

    def on_scan_finished(self, cameras):
        self.discovered_cameras = cameras
        self.camera_list.clear()
        for cam in cameras:
            item = QListWidgetItem(cam)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.camera_list.addItem(item)
        self.log.append(f"Discovered cameras: {cameras}")
        self.set_controls_enabled(True)
        self.cancel_scan_btn.setEnabled(False)
        self.status.setText("Ready")
        self.show_spinner(False)
        self.update_run_button_state()

    def _update_zone_status(self):
        cam = self._current_camera_name() or "no camera"
        inc = len(self.canvas.inclusion_zones)
        exc = len(self.canvas.exclusion_zones)
        accepted = bool(self.zones.get("inclusion") or self.zones.get("exclusion"))
        state = "accepted" if accepted else "not accepted"
        self.status.setText(f"{cam}: {inc} inclusion, {exc} exclusion ({state})")

    def on_zones_updated(self, zones):
        inc = len(self.canvas.inclusion_zones)
        exc = len(self.canvas.exclusion_zones)
        self.log.append(f"Zones updated: {inc} inclusion, {exc} exclusion")
        self._update_zone_status()

    def clear_current_zones(self):
        reply = QMessageBox.question(
            self, "Clear Zones",
            "Clear all zones for the current camera? This cannot be undone except with Undo.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.canvas.clear_zones()
        self.zones = {"inclusion": [], "exclusion": []}
        camera = self._current_camera_name()
        if camera and camera in self._camera_zones:
            del self._camera_zones[camera]
            self.log.append(f"Cleared zones for {camera}")
        else:
            self.log.append("Zones cleared")
        self._update_zone_status()

    def accept_zones(self):
        all_z = self.canvas.get_all_zones()
        if not all_z["inclusion"] and not all_z["exclusion"]:
            self.log.append("No zones drawn yet.")
            return
        self.zones = all_z
        camera = self._current_camera_name()
        if camera:
            self._camera_zones[camera] = {
                "inclusion": [dict(z) for z in all_z["inclusion"]],
                "exclusion": [dict(z) for z in all_z["exclusion"]],
            }
            self.log.append(f"Saved zones for {camera}")
        cam = camera or "no camera selected"
        self.log.append(f"Accepted zones for {cam} — inclusion: {len(all_z['inclusion'])}, exclusion: {len(all_z['exclusion'])}")
        self._update_zone_status()
        self.status.setText(f"Zones ready for {cam}")


    def find_people_cars(self):
        if self.mode_group.checkedId() not in (2, 3):
            return
        if self.target_group_btns.checkedId() in (0, 2) and not FaceEmbedder.available():
            QMessageBox.warning(self, "Face matching", "InsightFace is not installed. Person matching needs it.\n\nInstall with: pip install insightface onnxruntime")
            return
        if self.target_group_btns.checkedId() in (0, 2):
            using_gpu, gpu_err = FaceEmbedder.probe()
            if not using_gpu:
                self.log.append("Face model GPU unavailable; CPU fallback.")
                if gpu_err:
                    for line in gpu_err.splitlines()[:8]:
                        self.log.append(line)
                reply = QMessageBox.question(
                    self, "GPU unavailable",
                    "The face model could not use the GPU and will run on the CPU.\n\n"
                    "This is slower. A fast CPU can still finish a discovery pass; a slower CPU may take a long time.\n\n"
                    "Continue on CPU, or abort?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Abort,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    self.log.append("Discovery aborted — GPU unavailable and CPU was declined.")
                    return
                self.log.append("Continuing face discovery on CPU.")
            else:
                self.log.append("Face model using GPU.")
        start = self.start_date.date().toPyDate()
        end = self.end_date.date().toPyDate()
        if (end - start).days > 7:
            QMessageBox.information(self, "Date range", "Discovery is limited to 7 days. Narrow the range and try again.")
            return
        # Reuse the same video collection as analysis, but cap work
        raw = self.root_input.text().strip()
        if not raw:
            QMessageBox.warning(self, "Root", "Set a root path first.")
            return
        root = resolve_root_path(raw, self.log.append)
        if not root.exists():
            self.log.append(f"Root path does not exist: {root}")
            return
        selected = [self.camera_list.item(i).text() for i in range(self.camera_list.count())
                    if self.camera_list.item(i).checkState() == Qt.CheckState.Checked]
        if not selected:
            QMessageBox.warning(self, "Cameras", "Select at least one camera.")
            return
        start_dt = datetime(start.year, start.month, start.day)
        end_dt = datetime(end.year, end.month, end.day)
        video_exts = {".mp4", ".mkv", ".avi", ".mov", ".ts", ".m4v", ".wmv"}
        videos = []
        def collect(current):
            try:
                for entry in current.iterdir():
                    if entry.is_dir():
                        d = parse_date_from_string(entry.name)
                        if d is None or (start_dt <= d <= end_dt):
                            collect(entry)
                        continue
                    if entry.suffix.lower() not in video_exts:
                        continue
                    date = parse_date_from_string(str(entry))
                    if date is None or not (start_dt <= date <= end_dt):
                        continue
                    if any(entry.stem.startswith(cam) for cam in selected):
                        videos.append(entry)
            except Exception:
                pass
        collect(root)
        if not videos:
            self.log.append("No videos found for discovery.")
            return
        # Sample a subset so the pass stays bounded
        if len(videos) > 200:
            reply = QMessageBox.question(
                self, "Many videos",
                f"Found {len(videos)} videos in this range.\n\n"
                "Discovery samples the first 200 only. Narrow the dates if you need the rest.\n\n"
                "Continue with the first 200?",
                QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            )
            if reply != QMessageBox.StandardButton.Ok:
                self.log.append("Discovery cancelled — more than 200 videos.")
                return
            self.log.append(f"Warning: {len(videos)} videos found; sampling the first 200.")
        videos = videos[:200]
        self.log.append(f"Finding people/cars in {len(videos)} video(s) (sampled)...")
        self.step_label.setText("Step: Finding people/cars")
        self.run_btn.setText("Abort")
        self._discovering = True
        self.gallery.clear()
        self._discovery_items = []
        zones = self.zones if (self.zones.get("inclusion") or self.zones.get("exclusion")) else self.canvas.get_all_zones()
        if not zones.get("inclusion"):
            reply = QMessageBox.question(
                self, "No Inclusion Zone",
                "No inclusion zone is set for the current camera.\n\n"
                "People/cars will be searched on the FULL FRAME.\n\n"
                "Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self.log.append("Discovery cancelled — no inclusion zone.")
                return
            self.log.append("Warning: no inclusion zone — searching the full frame")
        self.discovery_worker = DiscoveryWorker(videos, self.target_group_btns.checkedId(), zones)
        self.discovery_worker.log.connect(self.log.append)
        self.discovery_worker.progress.connect(lambda c, t: self.status.setText(f"Finding {c}/{t}"))
        self.discovery_worker.finished.connect(self.on_discovery_finished)
        self.discovery_worker.start()
        self.show_spinner(True)

    def on_discovery_finished(self, items):
        self.show_spinner(False)
        self.status.setText("Ready")
        self.step_label.setText("Step: idle")
        self.run_btn.setText("Start Analysis")
        self._discovering = False
        self._discovery_items = items
        for it in items:
            item = QListWidgetItem(f"{it['kind']}")
            pix = QPixmap(it["path"])
            if not pix.isNull():
                item.setIcon(QIcon(pix.scaled(96, 96, Qt.AspectRatioMode.KeepAspectRatio)))
            item.setData(Qt.ItemDataRole.UserRole, it["path"])
            self.gallery.addItem(item)
        self.log.append(f"Discovery ready: {len(items)} unique item(s). Select one or more, then Start Analysis.")
        if items:
            self.gallery_group.set_open(True)

    def extract_references(self):
        if self.mode_group.checkedId() not in (2, 3):
            return
        if self.target_group_btns.checkedId() in (0, 2) and not FaceEmbedder.available():
            QMessageBox.warning(self, "Face matching", "InsightFace is not installed. Person matching needs it.\n\nInstall with: pip install insightface onnxruntime")
            return
        if self.target_group_btns.checkedId() in (0, 2):
            using_gpu, gpu_err = FaceEmbedder.probe()
            if not using_gpu:
                self.log.append("Face model GPU unavailable; CPU fallback.")
                if gpu_err:
                    for line in gpu_err.splitlines()[:8]:
                        self.log.append(line)
                reply = QMessageBox.question(
                    self, "GPU unavailable",
                    "The face model could not use the GPU and will run on the CPU.\n\n"
                    "This is slower. A fast CPU can still finish a discovery pass; a slower CPU may take a long time.\n\n"
                    "Continue on CPU, or abort?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Abort,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    self.log.append("Discovery aborted — GPU unavailable and CPU was declined.")
                    return
                self.log.append("Continuing face discovery on CPU.")
            else:
                self.log.append("Face model using GPU.")
        if self.reference_path is None or self.current_frame is None:
            QMessageBox.warning(self, "No Reference", "Select a reference video first.")
            return
        self.gallery.clear()
        model = YOLO("yolov8n.pt")
        results = model(self.current_frame, classes=[0, 2], conf=0.4, verbose=False)
        if results and len(results[0].boxes) > 0:
            boxes = results[0].boxes.xyxy.cpu().numpy()
            for i, box in enumerate(boxes):
                x1, y1, x2, y2 = map(int, box)
                crop = self.current_frame[y1:y2, x1:x2]
                if crop.size == 0:
                    continue
                rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
                h, w, ch = rgb.shape
                qimg = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888)
                pixmap = QPixmap.fromImage(qimg).scaled(120, 120, Qt.AspectRatioMode.KeepAspectRatio)
                item = QListWidgetItem()
                item.setIcon(QIcon(pixmap))
                item.setText(f"Item {i}")
                item.setData(Qt.ItemDataRole.UserRole, crop)
                self.gallery.addItem(item)
        self.log.append(f"Extracted {self.gallery.count()} items")
        if self.gallery.count() > 0:
            self.gallery_group.set_open(True)

    def on_run_or_abort(self):
        if getattr(self, "_discovering", False):
            if hasattr(self, "discovery_worker") and self.discovery_worker is not None:
                self.discovery_worker.stop()
            self.log.append("Discovery aborted.")
            self._discovering = False
            self.run_btn.setText("Start Analysis")
            self.step_label.setText("Step: idle")
            self.show_spinner(False)
            return
        if self._analyzing:
            self.abort_analysis()
        else:
            self.start_analysis()

    def abort_analysis(self):
        if hasattr(self, "worker") and self.worker is not None:
            self.worker.stop()
            self.log.append("Abort requested...")
        done = self.progress.value()
        total = self.progress.maximum()
        flagged = getattr(self, "_last_hit_count", 0)
        self.log.append(f"Stopped at {done} of {total}. {flagged} video(s) flagged so far. Partial results were kept.")
        self.run_btn.setText("Start Analysis")
        self._analyzing = False
        self._discovering = False
        self.show_spinner(False)
        self.set_controls_enabled(True)
        self.canvas.set_drawing_enabled(True)

    def _spin(self):
        if self._spinner_active:
            self.spinner.setText(self._spinner_frames[self._spinner_idx])
            self._spinner_idx = (self._spinner_idx + 1) % len(self._spinner_frames)

    def show_spinner(self, on: bool):
        self._spinner_active = on
        if on:
            self._spinner_timer.start(80)
        else:
            self._spinner_timer.stop()
            self.spinner.setText("")

    def start_analysis(self):
        selected_cameras = self.get_selected_cameras()
        if not selected_cameras:
            self.log.append("No cameras selected.")
            return

        raw = self.root_input.text().strip()
        root = resolve_root_path(raw, self.log.append)
        if not root.exists():
            self.log.append(f"Root path does not exist: {root}")
            return

        start = self.start_date.date().toPyDate()
        end = self.end_date.date().toPyDate()
        start_dt = datetime(start.year, start.month, start.day)
        end_dt = datetime(end.year, end.month, end.day)

        # Only prompt for CSV when CSV mode is selected
        if self.output_combo.currentIndex() == 0:
            default_name = f"ArcLens_{start.strftime('%Y-%m-%d')}_to_{end.strftime('%Y-%m-%d')}.csv"
            path, _ = QFileDialog.getSaveFileName(
                self, "Save Detection Results",
                str(Path.cwd() / default_name),
                "CSV Files (*.csv);;All Files (*)"
            )
            if not path:
                self.log.append("Export cancelled.")
                return
            output_csv = Path(path)
        else:
            # Immich mode: still write a local CSV as a silent fallback log
            mode_names = {0: "motion", 1: "color", 2: "person", 3: "person_color"}
            mode_tag = mode_names.get(self.mode_group.checkedId(), "mode")
            output_csv = Path.cwd() / f"ArcLens_immich_log_{start.strftime('%Y-%m-%d')}_to_{end.strftime('%Y-%m-%d')}_{mode_tag}.csv"
            self.log.append(f"Immich mode: local log CSV is {output_csv.name}")
            self.log.append("This file is reused only when the start date, end date, and detection mode match. A different range or mode uses a different file.")
            if not self.immich_album_id:
                QMessageBox.warning(self, "Immich", "Select an Immich album first (click Choose...).")
                return

        video_exts = {".mp4", ".mkv", ".avi", ".mov", ".ts", ".m4v", ".wmv"}
        videos = []
        self.log.append(f"Scanning {root} for videos from the selected cameras...")
        QApplication.processEvents()

        def collect(current):
            try:
                for entry in current.iterdir():
                    if entry.is_dir():
                        d = parse_date_from_string(entry.name)
                        if d is None or (start_dt <= d <= end_dt):
                            collect(entry)
                        continue
                    if entry.suffix.lower() not in video_exts:
                        continue
                    date = parse_date_from_string(str(entry))
                    if date is None or not (start_dt <= date <= end_dt):
                        continue
                    stem = entry.stem
                    if any(stem.startswith(cam) for cam in selected_cameras):
                        videos.append(entry)
            except Exception as e:
                self.log.append(f"Collect error: {e}")

        collect(root)

        self.log.append(f"Found {len(videos)} videos.")
        self.log.append(f"Date range: {start_dt.date()} to {end_dt.date()} (inclusive)")
        # Per-day counts so missing days are obvious
        from collections import Counter
        day_counts = Counter()
        for v in videos:
            d = parse_date_from_string(str(v))
            if d:
                day_counts[d.date()] += 1
        if day_counts:
            days = sorted(day_counts)
            self.log.append(f"Videos span {days[0]} to {days[-1]}")
            for d in days:
                self.log.append(f"  {d}: {day_counts[d]} video(s)")
        videos = filter_contained_videos(videos, self.log.append)
        self.log.append(f"{len(videos)} videos after removing contained clips.")
        if not videos:
            return

        already_done = set()
        # Immich mode: skip clips already in the selected album
        if self.output_combo.currentIndex() == 1 and self.immich_album_id:
            settings = load_settings()
            try:
                client = ImmichClient(settings.get("immich_url", ""), settings.get("immich_api_key", ""))
                in_album = client.album_filenames(self.immich_album_id)
                if in_album:
                    for v in videos:
                        if v.name in in_album:
                            already_done.add(str(v))
                    self.log.append(f"Immich album already has {len(in_album)} asset(s); skipping {sum(1 for v in videos if v.name in in_album)} matching video(s).")
            except Exception as e:
                self.log.append(f"Could not read Immich album contents: {e}")
        if output_csv.exists():
            try:
                existing = pd.read_csv(output_csv)
                if "video" in existing.columns:
                    already_done = set(existing["video"].astype(str))
                self.log.append(f"Resuming: skipping {len(already_done)} already processed from the existing output file.")
                self.log.append("To start fresh, choose a new CSV or a different Immich album.")
            except Exception as e:
                self.log.append(f"Could not read existing CSV: {e}")

        videos = [v for v in videos if str(v) not in already_done]
        self.log.append(f"{len(videos)} videos left to process.")
        if not videos:
            self.log.append("All videos already processed.")
            return

        mode = self.mode_group.checkedId()
        # If the user drew zones but forgot to Accept, use the current canvas zones
        if not self.zones.get("inclusion") and not self.zones.get("exclusion"):
            current = self.canvas.get_all_zones()
            if current.get("inclusion") or current.get("exclusion"):
                self.zones = current
                self.log.append("Using current canvas zones (Accept was not clicked)")
        zones = self.zones
        # Log zone bounds so false positives can be diagnosed
        for z in zones.get("inclusion", []):
            n = len(z.get("points", []))
            self.log.append(f"Inclusion zone: {n} points")
        if mode == 0 and not zones.get("inclusion"):
            reply = QMessageBox.question(
                self, "No Inclusion Zone",
                "No inclusion zone is set for the current camera.\n\n"
                "Motion will be searched on the FULL FRAME.\n\n"
                "Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self.log.append("Analysis cancelled — no inclusion zone.")
                return
            self.log.append("Warning: no inclusion zone — searching the full frame")
        self.progress.setMaximum(len(videos))
        self.progress.setValue(0)
        self.run_btn.setText("Abort")
        self.run_btn.setEnabled(True)
        self._analyzing = True
        self.status.setText("Analyzing...")
        self.show_spinner(True)
        # Disable other controls and canvas drawing; keep Settings and Abort available
        self.set_controls_enabled(False)
        self.about_btn.setEnabled(True)
        self.run_btn.setEnabled(True)
        self.canvas.set_drawing_enabled(False)

        immich_config = {}
        if self.output_combo.currentIndex() == 1 and self.immich_album_id:
            settings = load_settings()
            if not settings.get("path_map_arclens") or not settings.get("path_map_immich"):
                self.log.append("Note: Immich path mapping is not set. Asset lookup may fail if paths differ.")
            try:
                client = ImmichClient(settings.get("immich_url", ""), settings.get("immich_api_key", ""))
                albums = client.list_albums()
                if not any(a.get("id") == self.immich_album_id for a in albums):
                    QMessageBox.warning(self, "Immich", "The selected album was not found. Choose it again.")
                    return
            except Exception as e:
                QMessageBox.warning(self, "Immich", f"Could not reach Immich before starting: {e}")
                return
            settings = load_settings()
            immich_config = {
                "enabled": True,
                "url": settings.get("immich_url", ""),
                "api_key": settings.get("immich_api_key", ""),
                "album_id": self.immich_album_id,
            }
        selected_refs = []
        if mode in (2, 3):
            for item in self.gallery.selectedItems():
                path = item.data(Qt.ItemDataRole.UserRole)
                if path:
                    selected_refs.append(path)
            if not selected_refs:
                QMessageBox.information(self, "Select people/cars", "Run Find people/cars and select one or more results first.")
                return
        self.worker = AnalysisWorker(videos, mode, zones, self.selected_color, self.color_variance, output_csv, immich_config, self.motion_slider.value(), selected_refs, self.target_group_btns.checkedId())
        self.worker.progress.connect(self.on_analysis_progress)
        self.worker.cleanup_progress.connect(self.on_cleanup_progress)
        self.worker.log.connect(self.log.append)
        self.worker.result_written.connect(lambda v: self.log.append(f"Hit: {Path(v).name}"))
        self.worker.hit_count.connect(self.on_hit_count)
        self.worker.finished.connect(self.on_analysis_finished)
        self.worker.start()

    def on_analysis_progress(self, current, total):
        self.progress.setMaximum(total)
        self.progress.setValue(current)
        self.processed_label.setText(f"Processed: {current}")
        self.remaining_label.setText(f"Remaining: {max(0, total - current)}")
        self.status.setText(f"Analyzing {current}/{total}")
        self.processed_label.setVisible(True)
        self.remaining_label.setVisible(True)
        self.step_label.setText("Step 1 of 2: Analyzing")

    def on_cleanup_progress(self, current, total):
        self.cleanup_progress.setVisible(True)
        self.cleanup_progress.setMaximum(max(1, total))
        self.cleanup_progress.setValue(current)
        self.status.setText(f"Cleanup {current}/{total}")
        self.step_label.setText("Step 2 of 2: Cleanup")

    def on_hit_count(self, count):
        self._last_hit_count = count

    def on_analysis_finished(self):
        self.run_btn.setText("Start Analysis")
        self.run_btn.setEnabled(True)
        self._analyzing = False
        self._discovering = False
        self.status.setText("Finished")
        self.show_spinner(False)
        self.set_controls_enabled(True)
        self.canvas.set_drawing_enabled(True)
        count = getattr(self, "_last_hit_count", 0)
        total = self.progress.maximum()
        self.processed_label.setVisible(False)
        self.remaining_label.setVisible(False)
        self.step_label.setText("Step: idle")
        self.log.append(f"Analysis complete. Processed {total} video(s). {count} flagged.")
        if self.output_combo.currentIndex() == 1:
            self.log.append(f"Immich album: {self.immich_album_name or 'selected album'}")
        else:
            self.log.append("Results written to the CSV you chose.")
        self.progress.setValue(self.progress.maximum())

    def closeEvent(self, event):
        if not _other_instance_running():
            cleanup_discovery_files()
        event.accept()

def _excepthook(exc_type, exc_value, exc_tb):
    import traceback
    msg = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    try:
        logging.getLogger("arclens").error("UNCAUGHT EXCEPTION:\n" + msg)
    except Exception:
        pass
    sys.__excepthook__(exc_type, exc_value, exc_tb)

if __name__ == "__main__":
    sys.excepthook = _excepthook
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())