# Immich Setup for ArcLens

ArcLens can add detected videos to an Immich album so you can review and narrow results inside Immich.

## Prerequisites

- Immich is running and reachable from the machine running ArcLens.
- Your camera archive is added to Immich as an **external library** (read-only is fine).
- You have an Immich API key with permission to read albums and add assets to albums.

## 1. Create an API key in Immich

1. Open Immich in a browser and sign in.
2. Go to **Account Settings → API Keys**.
3. Create a new key. Give it a name such as `ArcLens`.
4. Copy the key. You will paste it into ArcLens Settings.

## 2. Confirm the external library

1. In Immich, go to **Administration → External Libraries**.
2. Confirm the library that points at your camera archive is present and has been scanned.
3. Note the path Immich uses for that library (for example `/data/library` or `/mnt/media/cameras`).

## 3. Configure ArcLens

1. Open ArcLens and click **Settings**.
2. Set **Default Output Mode** to `Immich album` if you want that as the startup default.
3. Enter your **Immich Server URL** (for example `https://immich.example.com` or `http://192.168.1.50:2283`).
4. Paste the **API Key**.
5. (Optional but recommended) Set the path mapping:
   - **ArcLens path prefix**: the root path ArcLens sees (for example `/mnt/cameras`).
   - **Immich path prefix**: the corresponding path inside Immich’s external library (for example `/data/library`).
6. Click **Test Connection** to verify.
7. Click **Save**.

## 4. Run an analysis with Immich output

1. On the main window, set **Output** to `Immich album`.
2. Click **Select album…**.
3. Choose an existing album or create a new one.
4. Start the analysis as usual.
5. Hits are added to the selected Immich album (ArcLens looks up each video by filename).
6. Open the album in Immich to review. Remove items you do not want; the remaining items stay in the album.

## Notes

- ArcLens does not upload videos. It only adds assets that already exist in Immich (via the external library) to an album.
- If a video cannot be matched in Immich, a message is written to the ArcLens log and analysis continues.
- If Immich is unreachable, analysis still completes and a CSV is written as a fallback.
- CSV output remains available at any time by switching the Output dropdown.
