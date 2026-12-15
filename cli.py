#!/usr/bin/env python3
"""DZync – command line version.

Example:
    python3 cli.py "/Volumes/Shoot/Cam A" "/Volumes/Shoot/Cam B" "/Volumes/Shoot/Audio" -o ~/Desktop/Synced
"""
import argparse
import os
import sys

from dzync.core import render_pending_drift, SyncEngine, collect_media, guess_cameras, probe
from dzync.export import (STANDARD_RATES, export_csv, export_premiere_xml,
                             render_replaced_audio)


def main():
    ap = argparse.ArgumentParser(description="Sync multicam clips by audio and export a Premiere Pro XML.")
    ap.add_argument("inputs", nargs="+", help="Files or folders (one folder per camera works best)")
    ap.add_argument("-o", "--output", required=True, help="Output folder")
    ap.add_argument("--name", default="Synced Multicam", help="Sequence name")
    ap.add_argument("--fps", default="Auto", choices=["Auto"] + [r[0] for r in STANDARD_RATES])
    ap.add_argument("--no-drift", action="store_true", help="Don't correct recorder drift")
    ap.add_argument("--keep-camera-audio", action="store_true", help="Don't mute camera audio")
    ap.add_argument("--render", action="store_true", help="Also render camera clips with recorder audio")
    args = ap.parse_args()

    files = collect_media(args.inputs)
    if not files:
        sys.exit("No media files found.")
    clips = []
    for f in files:
        try:
            clips.append(probe(f))
        except Exception as e:
            print(f"Skipping {f}: {e}")
    guess_cameras(clips)
    for c in clips:
        print(f"  {c.camera:<14} {c.kind:<5} {c.name}")

    os.makedirs(args.output, exist_ok=True)
    replace = not args.keep_camera_audio
    eng = SyncEngine(clips, progress=lambda i, n, s: None)
    eng.run(drift_correct=not args.no_drift, replace_audio=replace,
            work_dir=os.path.join(args.output, "Drift Corrected Audio"))
    render_pending_drift(clips, os.path.join(args.output, "Drift Corrected Audio"))
    xml = export_premiere_xml(clips, os.path.join(args.output, f"{args.name}.xml"),
                              args.name, args.fps, replace)
    rep = export_csv(clips, os.path.join(args.output, f"{args.name} - offsets.csv"), args.fps)
    print(f"\nPremiere XML: {xml}\nReport:       {rep}")
    if args.render:
        render_replaced_audio(clips, os.path.join(args.output, "Clips With Recorder Audio"))


if __name__ == "__main__":
    main()
