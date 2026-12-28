# Build the launcher into a standalone executable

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

Or simply run the script directly (recommended on Bazzite):

```bash
python3 launcher.py
```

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

## Private repository support

The launcher prefers `git` when it is installed (recommended).  
If you have already authenticated with GitHub (`gh auth login` or a credential helper), `git clone` / `git pull` will work for private repos.

If git is not available, you can provide a personal access token:

1. Create a fine-grained or classic token with `repo` scope.
2. Either:
   - Set the environment variable `GITHUB_TOKEN` or `GH_TOKEN`, or
   - Put the token in a file named `.github_token` next to the launcher (one line, no extra spaces).

## Notes

- The launcher keeps a local copy of the application in an `app/` folder next to itself.
- On every start it checks for updates.
- If the network is unavailable it falls back to the local copy (if one exists).
- The status window stays on top and closes automatically after the main app launches.
