# Immich Setup for ArcLens

ArcLens can add detected videos to an Immich album so you can review and narrow results inside Immich. It does not upload video files. It only adds assets that already exist in Immich.

## Prerequisites

- Immich is running and reachable from the machine running ArcLens.
- Your camera archive is added to Immich as an **external library** (read-only is fine) and has been scanned.
- You have an Immich API key with the permissions below.

## 1. Create an API key in Immich

1. Open Immich in a browser and sign in.
2. Go to **Account Settings → API Keys**.
3. Create a new key. Give it a name such as `ArcLens`.
4. Enable these permissions:
   - `album.read`
   - `album.create`
   - `albumAsset.add`
   - `albumAsset.delete` (required so cleanup can remove overlapping clips)
   - `asset.read`
5. Copy the key. You will paste it into ArcLens Settings.

Without `albumAsset.delete`, hits are still added, but the cleanup step cannot remove discarded overlaps and the log will show a 403.

## 2. Confirm the external library

1. In Immich, go to **Administration → External Libraries**.
2. Confirm the library that points at your camera archive is present and has been scanned.
3. Note the path Immich uses for that library (for example `/data/library` or `/mnt/media/cameras`).

## 3. Configure ArcLens

1. Open ArcLens and click **Settings**.
2. Set **Default Output Mode** to `Immich Album` if you want that as the startup default.
3. Enter your **Immich Server URL** (for example `https://immich.example.com` or `http://192.168.1.50:2283`).
4. Paste the **API Key**.
5. Set the path mapping if the path ArcLens sees differs from the path Immich uses:
   - **ArcLens path prefix**: the root path ArcLens sees (for example `/mnt/cameras`).
   - **Immich path prefix**: the corresponding path inside Immich’s external library (for example `/data/library`).
6. Click **Test Connection** to verify.
7. Click **Save**.

Settings are stored locally in `arclens_settings.json` and are not part of the repository.

## 4. Run an analysis with Immich output

1. On the main window, set **Output** to `Immich Album`.
2. Click **Choose…** and select an existing album, or type a new album name.
3. Typing a new name selects the new-album option. Choosing from the dropdown selects the existing-album option and clears the new-name box.
4. Start the analysis.
5. Each hit is added to the album as soon as it is found. ArcLens looks the asset up by filename.
6. After the main pass, Step 2 (Cleanup) checks overlapping clips. Discarded overlaps are removed from the album.
7. Open the album in Immich to review. Remove items you do not want; the remaining items stay in the album.

## Resume and local log

- On a re-run, ArcLens reads the selected album and skips videos whose filename is already in it.
- A local CSV is also written, named from the start date, end date, and mode, for example:
  `ArcLens_immich_log_2026-11-05_to_2026-12-11_motion.csv`
- That file is reused only when the start date, end date, and detection mode match. A different range or mode uses a different file.
- **Settings → Clear local log files** deletes these CSVs and the app log files. It does not change the Immich album.

## Notes

- If a video cannot be matched in Immich, a message is written to the log and analysis continues. Check the path mapping if paths differ.
- If Immich is unreachable, analysis still completes and the local CSV is written.
- CSV output remains available at any time by switching the Output dropdown.
- ArcLens is not affiliated with or endorsed by Immich.
