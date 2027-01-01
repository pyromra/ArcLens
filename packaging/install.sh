#!/usr/bin/env bash
# ArcLens environment setup for Linux. Works on Bazzite and other distros.
# Uses Python 3.12. Does not modify the system Python.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VENV="${ARCLENS_VENV:-$HOME/arclens-venv}"

if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

uv python install 3.12
uv venv "$VENV" --python 3.12
# shellcheck disable=SC1091
source "$VENV/bin/activate"
uv pip install -r "$ROOT/requirements.txt"

if [[ "${1:-}" == "--gpu" ]]; then
  uv pip uninstall onnxruntime || true
  uv pip install -r "$ROOT/requirements-gpu.txt"
  echo "GPU libraries installed. Launch with packaging/arclens-launch so LD_LIBRARY_PATH is set."
fi

echo "Environment ready at $VENV"
echo "Activate with: source $VENV/bin/activate"
