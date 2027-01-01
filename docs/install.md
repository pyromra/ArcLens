# Installing ArcLens

Use Python 3.12. Newer system Pythons (3.14, 3.15) do not have wheels for InsightFace and onnxruntime.

Person matching uses facial-feature embeddings (InsightFace). It does not match people by image color.

## Linux (including Bazzite)

Bazzite and other atomic distros may not let you `dnf install` packages. The script below installs a user environment and does not change the system Python.

```bash
bash packaging/install.sh          # CPU
bash packaging/install.sh --gpu    # NVIDIA GPU
```

Launch from that environment:

```bash
source ~/arclens-venv/bin/activate
python launcher.py
```

Or install the desktop entry so a menu icon uses the environment:

```bash
mkdir -p ~/.local/bin ~/.local/share/applications
cp packaging/arclens-launch ~/.local/bin/
chmod +x ~/.local/bin/arclens-launch
```

Edit the launcher path inside `arclens-launch` if your copy is not in `~/Desktop/UniFi Analyzer/`.

## Windows

Install Python 3.12 from python.org, then:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\install.ps1
powershell -ExecutionPolicy Bypass -File packaging\install.ps1 --gpu
```

Activate and run:

```powershell
~\arclens-venv\Scripts\Activate.ps1
python launcher.py
```

## GPU notes

- `--gpu` replaces `onnxruntime` with `onnxruntime-gpu` and installs the NVIDIA CUDA libraries into the environment.
- On Linux those libraries are not on the default path. `packaging/arclens-launch` sets `LD_LIBRARY_PATH` for them.
- If the GPU cannot be used, ArcLens logs the error and asks whether to continue on CPU or abort. A fast CPU can finish a discovery pass; a slower CPU may take a long time.
- The face model downloads on first use to `~/.insightface/models/`.

## What you need for person matching

```text
pip install insightface
```

CPU runtime is in `requirements.txt`. GPU runtime is in `requirements-gpu.txt`. Do not install both at once.
