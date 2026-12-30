#!/usr/bin/env python3
"""
ArcLens Launcher
Cross-platform (Windows + Linux/Bazzite).
On launch it:
  - Checks for updates to the main app, assets, and itself
  - Downloads anything that has changed
  - Then starts the main application
Supports private repos via token or git.
"""

import sys
import os
import subprocess
import json
import base64
from pathlib import Path
from urllib.request import urlopen, Request
from urllib.error import URLError, HTTPError

from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QLabel, QProgressBar, QTextEdit
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QTimer
from PyQt6.QtGui import QFont, QIcon

# ====================== CONFIG ======================
GITHUB_OWNER = "pyromra"
GITHUB_REPO = "ArcLens"
DEFAULT_BRANCH = "dev"
BRANCH_FILE = None  # set after BASE_DIR is known
MAIN_SCRIPT = "arclens.py"
LAUNCHER_SCRIPT = "launcher.py"

# Local storage
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).parent
else:
    BASE_DIR = Path(__file__).parent.resolve()

LOCAL_DIR = BASE_DIR / "app"                 # where the main app lives
LOCAL_SCRIPT = LOCAL_DIR / MAIN_SCRIPT
LOCAL_ASSETS = LOCAL_DIR / "assets"
LOCAL_SHA_DIR = LOCAL_DIR / ".shas"          # store per-file SHAs
TOKEN_FILE = BASE_DIR / ".github_token"
BRANCH_FILE = BASE_DIR / ".branch"

def get_selected_branch() -> str:
    if BRANCH_FILE and BRANCH_FILE.exists():
        b = BRANCH_FILE.read_text().strip()
        if b in ("main", "dev"):
            return b
    return DEFAULT_BRANCH

def set_selected_branch(branch: str):
    if BRANCH_FILE:
        BRANCH_FILE.write_text(branch)

CLONE_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}.git"
API_BASE = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
# ====================================================

def get_token() -> str | None:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        return token.strip()
    if TOKEN_FILE.exists():
        return TOKEN_FILE.read_text().strip()
    return None


def git_available() -> bool:
    try:
        subprocess.run(["git", "--version"], capture_output=True, check=True)
        return True
    except Exception:
        return False


def api_headers() -> dict:
    headers = {"User-Agent": "ArcLens-Launcher", "Accept": "application/vnd.github+json"}
    token = get_token()
    if token:
        headers["Authorization"] = f"token {token}"
    return headers


class UpdateWorker(QThread):
    status = pyqtSignal(str)
    progress = pyqtSignal(int)
    finished = pyqtSignal(bool, str)

    def __init__(self, branch: str = "dev"):
        super().__init__()
        self.branch = branch

    def run(self):
        try:
            LOCAL_DIR.mkdir(parents=True, exist_ok=True)
            LOCAL_ASSETS.mkdir(parents=True, exist_ok=True)
            LOCAL_SHA_DIR.mkdir(parents=True, exist_ok=True)

            if get_token():
                self._update_with_http()
                return

            if git_available():
                self._update_with_git()
                return

            self._update_with_http()

        except Exception as e:
            self.status.emit(f"Error: {e}")
            if LOCAL_SCRIPT.exists():
                self.finished.emit(True, "Using local copy")
            else:
                self.finished.emit(False, str(e))

    # ---------- Git path (full clone/pull) ----------
    def _update_with_git(self):
        self.status.emit("Checking for updates (git)...")
        self.progress.emit(15)

        git_dir = LOCAL_DIR / ".git"
        if not git_dir.exists():
            self.status.emit("Cloning repository...")
            self.progress.emit(40)
            subprocess.run(
                ["git", "clone", "--depth", "1", "--branch", self.branch, CLONE_URL, str(LOCAL_DIR)],
                check=True, capture_output=True, text=True
            )
            self.progress.emit(80)
            self.status.emit("Cloned latest version.")
        else:
            self.status.emit("Pulling latest changes...")
            self.progress.emit(40)
            result = subprocess.run(
                ["git", "-C", str(LOCAL_DIR), "pull", "origin", self.branch],
                capture_output=True, text=True
            )
            if result.returncode != 0:
                self.status.emit("Git pull failed, using local copy.")
                self.finished.emit(True, "Using local copy")
                return
            msg = "Updated" if "Already up to date" not in result.stdout else "Already up to date"
            self.status.emit(msg + ".")

        # Also try to update the launcher itself from the cloned copy
        self._sync_launcher_from_clone()
        self.progress.emit(100)
        self.finished.emit(True, "Ready")

    def _sync_launcher_from_clone(self):
        cloned_launcher = LOCAL_DIR / LAUNCHER_SCRIPT
        if not cloned_launcher.exists():
            return
        local_launcher = BASE_DIR / LAUNCHER_SCRIPT
        if local_launcher.exists() and local_launcher.read_bytes() == cloned_launcher.read_bytes():
            return
        try:
            local_launcher.write_bytes(cloned_launcher.read_bytes())
            self.status.emit("Launcher updated (will take effect next launch).")
        except Exception as e:
            self.status.emit(f"Could not update launcher: {e}")

    # ---------- HTTP / API path ----------
    def _update_with_http(self):
        headers = api_headers()
        self.status.emit("Checking for updates...")
        self.progress.emit(10)

        # Files we always want
        files_to_sync = [
            (MAIN_SCRIPT, LOCAL_SCRIPT),
            (LAUNCHER_SCRIPT, BASE_DIR / LAUNCHER_SCRIPT),
        ]

        # Discover assets
        try:
            assets = self._list_dir("assets", headers)
            for name, sha, download_url in assets:
                files_to_sync.append((f"assets/{name}", LOCAL_ASSETS / name))
        except Exception as e:
            self.status.emit(f"Could not list assets: {e}")

        total = len(files_to_sync)
        updated = 0

        for idx, (remote_path, local_path) in enumerate(files_to_sync):
            self.progress.emit(15 + int(70 * idx / max(total, 1)))
            try:
                changed = self._sync_file(remote_path, local_path, headers)
                if changed:
                    updated += 1
                    self.status.emit(f"Updated {remote_path}")
            except Exception as e:
                self.status.emit(f"Failed {remote_path}: {e}")

        self.progress.emit(100)
        if updated:
            self.status.emit(f"Update complete ({updated} file(s)).")
            # If the launcher itself was updated, note it
            if any(p == LAUNCHER_SCRIPT for p, _ in files_to_sync) and updated:
                self.status.emit("Launcher was updated — changes apply on next launch.")
        else:
            self.status.emit("Already up to date.")
        self.finished.emit(True, "Ready")

    def _list_dir(self, path: str, headers: dict):
        """Return list of (name, sha, download_url) for files in a directory."""
        url = f"{API_BASE}/contents/{path}?ref={self.branch}"
        req = Request(url, headers=headers)
        with urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode())
        results = []
        for item in data:
            if item.get("type") == "file":
                results.append((item["name"], item["sha"], item.get("download_url")))
        return results

    def _sync_file(self, remote_path: str, local_path: Path, headers: dict) -> bool:
        """Download remote_path if its SHA differs from the local copy. Returns True if updated."""
        sha_file = LOCAL_SHA_DIR / remote_path.replace("/", "_")
        local_sha = sha_file.read_text().strip() if sha_file.exists() else None

        # Get remote SHA (and content if small enough)
        url = f"{API_BASE}/contents/{remote_path}?ref={self.branch}"
        req = Request(url, headers=headers)
        with urlopen(req, timeout=20) as resp:
            info = json.loads(resp.read().decode())

        remote_sha = info["sha"]
        if local_sha == remote_sha and local_path.exists():
            return False

        # Download content
        content_b64 = info.get("content")
        if content_b64:
            content = base64.b64decode(content_b64)
        else:
            # Fallback to download_url
            dl = info.get("download_url")
            if not dl:
                raise RuntimeError("No content or download URL")
            dl_req = Request(dl, headers=headers)
            with urlopen(dl_req, timeout=30) as resp:
                content = resp.read()

        local_path.parent.mkdir(parents=True, exist_ok=True)
        local_path.write_bytes(content)
        sha_file.parent.mkdir(parents=True, exist_ok=True)
        sha_file.write_text(remote_sha)
        return True


class LauncherWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("ArcLens")
        self.setFixedSize(420, 180)

        # Set app icon
        icon_candidates = [
            BASE_DIR / "assets" / "app_icon.png",
            BASE_DIR / "app" / "assets" / "app_icon.png",
            LOCAL_ASSETS / "app_icon.png",
        ]
        for cand in icon_candidates:
            if cand.exists():
                self.setWindowIcon(QIcon(str(cand)))
                break
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        # Title and instructions (top / red area)
        title = QLabel("ArcLens")
        title.setFont(QFont("Sans Serif", 16, QFont.Weight.Bold))
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        self.status_label = QLabel("Choose a branch, then click Launch")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        # Branch selector (blue line)
        from PyQt6.QtWidgets import QComboBox, QHBoxLayout, QPushButton
        branch_row = QHBoxLayout()
        branch_row.addStretch()
        branch_row.addWidget(QLabel("Branch:"))
        self.branch_combo = QComboBox()
        self.branch_combo.addItems(["dev", "main"])
        current = get_selected_branch()
        self.branch_combo.setCurrentText(current)
        self.branch_combo.currentTextChanged.connect(self.on_branch_changed)
        branch_row.addWidget(self.branch_combo)
        branch_row.addStretch()
        layout.addLayout(branch_row)

        # Launch button (green)
        self.launch_btn = QPushButton("Check for Updates && Launch")
        self.launch_btn.clicked.connect(self.start_update)
        layout.addWidget(self.launch_btn)

        # Progress and log — hidden until launch
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.hide()
        layout.addWidget(self.progress)

        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(110)
        self.log.setFont(QFont("Monospace", 9))
        self.log.hide()
        layout.addWidget(self.log)

        self.worker = None

    def on_branch_changed(self, branch: str):
        set_selected_branch(branch)
        self.status_label.setText(f"Branch set to {branch}")

    def start_update(self):
        self.launch_btn.setEnabled(False)
        self.branch_combo.setEnabled(False)
        self.progress.show()
        self.log.show()
        self.setFixedSize(420, 320)
        self.worker = UpdateWorker(get_selected_branch())
        self.worker.status.connect(self.on_status)
        self.worker.progress.connect(self.progress.setValue)
        self.worker.finished.connect(self.on_finished)
        self.worker.start()

    def on_status(self, text: str):
        self.status_label.setText(text)
        self.log.append(text)

    def on_finished(self, success: bool, message: str):
        self.log.append(message)
        if not success:
            self.status_label.setText("Failed to start")
            QTimer.singleShot(5000, self.close)
            return

        self.status_label.setText("Launching application...")
        QTimer.singleShot(600, self.launch_app)

    def launch_app(self):
        if not LOCAL_SCRIPT.exists():
            self.status_label.setText("Main script missing")
            return

        python = sys.executable
        if getattr(sys, "frozen", False):
            python = "python" if sys.platform == "win32" else "python3"

        try:
            subprocess.Popen(
                [python, str(LOCAL_SCRIPT)],
                cwd=str(LOCAL_DIR),
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0,
            )
            self.status_label.setText("Application started")
            QTimer.singleShot(800, self.close)
        except Exception as e:
            self.status_label.setText(f"Failed to launch: {e}")
            self.log.append(str(e))


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    window = LauncherWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
