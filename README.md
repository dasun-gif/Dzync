# DZync

Your own audio-based multicam sync tool for Mac, in the spirit of PluralEyes. Drop in camera clips and recorder files, and it lines them up by their sound. Then it exports a Premiere Pro timeline.

## Install (easiest)

1. Open the latest release on GitHub: https://github.com/dasun-gif/Dzync/releases/latest
2. Download the DMG for your Mac: **arm64** for Apple Silicon (M1–M4), **x86_64** for Intel.
3. Open the DMG and drag **DZync** into **Applications**. ffmpeg is built in. Needs macOS 14 Sonoma or newer.
4. On first launch, macOS blocks the app because it isn't notarized yet. Try to open it once. Then go to **System Settings → Privacy & Security** and click **Open Anyway**.

## Updating

DZync checks for a new version each time it opens. When one is available, a green **Update to x.y.z** button appears at the top. You can also click **Check for Updates** (or use **Help → Check for Updates…**). Click **Install Update** and DZync downloads the right version for your Mac, replaces itself and reopens. This works when DZync is in your Applications folder; otherwise it opens the new DMG for you to drag in.

## Run from source (Mac)

1. Install Homebrew from https://brew.sh if you don't have it yet.
2. In Terminal, run: `brew install ffmpeg python`
3. Unzip this folder somewhere permanent, for example `~/Applications/DZync`.
4. Double-click **Start DZync.command**. The first launch takes about a minute to set itself up.
   - If macOS says the file is from an unidentified developer, right-click it, choose **Open**, then click **Open** again. You only need to do this once.

Optional: run `./build_mac_app.sh` in Terminal to build a real `DZync.app` that you can keep in Applications.

## Using it

1. **Add clips.** Drag folders or files into the window. One folder per camera works best (for example `Cam A/`, `Cam B/`, `Audio/`).
2. **Check the Camera column.** Cameras are detected automatically from folders and metadata. Double-click a cell to rename or regroup clips. Clips that share a camera name are never compared with each other, and each camera gets its own track.
3. Click **Sync**. Every clip is drawn with its audio waveform: green is synced video, blue/purple is synced audio, and red means no match. Use **+ / − / Fit** (or ⌘ + scroll) to zoom in and check that the waveform peaks line up.
4. **Play it back to check.** Press ▶ (or the spacebar) and the Media panel switches to **Preview**, with a live tile for each camera. You hear every camera and recorder mixed together. If they're in sync it sounds like one clean source; an echo means something is off. Click a camera's speaker icon to mute it, and click or drag on the timeline to jump around.
5. Click **Export to Premiere**. In Premiere, go to **File → Import…** and choose the `.xml` file.

## What you get in the output folder

| File | What it is |
|---|---|
| `Synced Multicam.xml` | Premiere sequence: one video track per camera, recorder audio on A1/A2, and camera audio below it |
| `Synced Multicam - offsets.csv` | Every clip's timeline position, match score, drift and replacement source |
| `Drift Corrected Audio/` | Speed-corrected copies of recorder files that drifted (originals aren't touched) |
| `Clips With Recorder Audio/` | Optional: camera video (not re-encoded) with the recorder audio embedded, as .mov |

## Auto Multicam Edit

DZync can cut your multicam automatically, based on who is talking. It works best when each speaker has their own mic (lavs or podcast mics, as separate recorder files or separate channels of one recorder).

1. Sync your clips, then click **✂ Auto Edit** next to "Timeline".
2. Turn on each speaker's mic and choose the camera that shows them. Pick a **Wide shot** camera, which is used when two or more people talk at once, and set the **Shortest shot** (2 s by default).
3. Click **Create Edit**. The cuts appear in the **Edit** row on the timeline. Press ▶ to watch: the live camera has a red LIVE frame in Preview.
4. **Export to Premiere** now also writes `… - Auto Edit.xml`. Every camera stays on its own track, split at each cut, with only the live angle switched on. To change a cut in Premiere, switch a different angle's clip on.

How it decides: each mic is measured 10 times a second against its own quiet level, so a voice leaking into someone else's mic isn't mistaken for them speaking. Short sounds like "mm-hm" and coughs are ignored, silence holds the current shot, and each cut lands a moment before the new person speaks.

## Appearance

Use the **System / Light / Dark** switch at the top right. **System** follows your Mac's appearance and changes when it does. DZync remembers your choice.

## Options

- **Correct drift:** For long takes, it measures how fast the recorder's clock slides against the camera. Results are in parts per million (ppm). It writes a re-timed WAV only when the drift adds up to 8 ms or more. The sample-rate trick it uses is accurate to about 1.3 ppm, which is under 5 ms per hour.
- **Replace camera audio:** Camera audio stays on the timeline but is disabled wherever a recorder covers at least half of that clip.
- **Render new clips:** Use these as source clips for Premiere's *Create Multi-Camera Source Sequence* if you prefer that workflow.
- **Sequence frame rate:** Auto uses the frame rate that covers the most video.

## Command line

```
.venv/bin/python cli.py "Cam A" "Cam B" "Audio" -o ~/Desktop/Synced --render
```

## Speed

- Audio is read from several files at once, and matches are found on a light 2 kHz version of the audio, then refined to full precision.
- Comparison results are remembered, so syncing the same clips again (for example after renaming a camera) takes about a second.
- Drift-corrected recorder files are written when you export, not while syncing.
- Most of the remaining time is reading audio out of large video files. Footage on a fast internal or SSD drive syncs much faster than footage on a slow external hard drive or a network share.

## Tips and limits

- Every camera needs some usable scratch audio. Clips with no audio track can't be synced.
- If a clip won't sync, check that it's on a different camera than the clips it overlaps.
- Groups of clips that match each other but not the main group are laid out after it, with a 10-second gap. Unsynced clips go at the end with a Rose label.
- Timeline placement is accurate to the frame, because Premiere XML uses whole frames.
- Analysis audio is cached in `~/Library/Caches/DZync`. You can delete that folder at any time.
