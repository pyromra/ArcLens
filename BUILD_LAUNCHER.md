# Build the launcher into a standalone executable

The launcher checks the selected branch (`main` or `dev`), updates the local copy of the app and assets, and then starts ArcLens. The repository is public, so no token is required for normal use.

## Windows (.exe)

```bat
pip install pyinstaller pyqt6
pyinstaller --onefile --windowed --name "ArcLens" launcher.py
```

The .exe will appear in `dist/ArcLens.exe`.  
Double-click it. It will create an `app/` folder next to itself, download the latest code if needed, and launch.

## Linux / Bazzite

```bash
pip install pyinstaller pyqt6
pyinstaller --onefile --name "arclens" launcher.py
```

Or run it from the ArcLens environment (recommended):

```bash
source ~/arclens-venv/bin/activate
python launcher.py
```

See [docs/install.md](docs/install.md) for the environment, GPU libraries, and a desktop entry that works on Bazzite.

You can also create a desktop entry:

```ini
# ~/.local/share/applications/arclens.desktop
[Desktop Entry]
Name=ArcLens
Exec=python3 /path/to/launcher.py
Type=Application
Terminal=false
Categories=Utility;
```

## Branches

- The launcher window lets you choose **main** or **dev** before you click Launch.
- **main** is the stable release. **dev** has the latest changes and may be ahead of main.
- The choice is saved locally in `.branch` next to the launcher.

## Optional token

A token is only needed if you point the launcher at a private repository. For the public ArcLens repo you can ignore this.

If you do need one:

1. Create a fine-grained or classic token with `repo` scope.
2. Either:
   - Set the environment variable `GITHUB_TOKEN` or `GH_TOKEN`, or
   - Put the token in a file named `.github_token` next to the launcher (one line, no extra spaces).

`.github_token` is gitignored and must not be committed.

## Notes

- The launcher keeps a local copy of the application in an `app/` folder next to itself.
- On every start it checks for updates to the app, assets, and itself.
- If the network is unavailable it falls back to the local copy (if one exists).
- The status window stays on top and closes automatically after the main app launches.
