"""Exports: Premiere Pro XML (FCP7 xmeml), CSV offset report, replaced-audio clips."""
from __future__ import annotations

import csv
import os
import subprocess
from collections import Counter
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import quote
from xml.sax.saxutils import escape

from .core import Clip, ffmpeg

STANDARD_RATES = [  # (label, actual fps, timebase, ntsc)
    ("23.976", 24000 / 1001, 24, True), ("24", 24.0, 24, False), ("25", 25.0, 25, False),
    ("29.97", 30000 / 1001, 30, True), ("30", 30.0, 30, False), ("48", 48.0, 48, False),
    ("50", 50.0, 50, False), ("59.94", 60000 / 1001, 60, True), ("60", 60.0, 60, False),
]


def match_rate(fps: float) -> Tuple[str, float, int, bool]:
    return min(STANDARD_RATES, key=lambda r: abs(r[1] - fps))


def pick_sequence_rate(clips: List[Clip], choice: str = "Auto") -> Tuple[str, float, int, bool]:
    if choice and choice != "Auto":
        for r in STANDARD_RATES:
            if r[0] == choice:
                return r
    votes = Counter()
    for c in clips:
        if c.has_video:
            votes[match_rate(c.fps)[0]] += c.duration
    label = votes.most_common(1)[0][0] if votes else "25"
    return next(r for r in STANDARD_RATES if r[0] == label)


def seconds_to_tc(t: float, fps: float) -> str:
    nominal = int(round(fps))
    frames = int(round(max(t, 0) * fps))
    ff = frames % nominal
    s = frames // nominal
    return f"{s // 3600:02d}:{(s // 60) % 60:02d}:{s % 60:02d}:{ff:02d}"


def _pathurl(path: str) -> str:
    return "file://localhost" + quote(os.path.abspath(path).replace("\\", "/"))


def _rate_xml(tb: int, ntsc: bool) -> str:
    return f"<rate><timebase>{tb}</timebase><ntsc>{'TRUE' if ntsc else 'FALSE'}</ntsc></rate>"


def _lanes(clips: List[Clip]) -> List[List[Clip]]:
    """Stack clips of one camera into as few non-overlapping lanes as possible."""
    lanes: List[List[Clip]] = []
    for c in sorted(clips, key=lambda c: c.start):
        for lane in lanes:
            if lane[-1].end <= c.start + 1e-6:
                lane.append(c)
                break
        else:
            lanes.append([c])
    return lanes


def export_premiere_xml(clips: List[Clip], out_path: str, seq_name: str = "Synced Multicam",
                        rate_choice: str = "Auto", replace_audio: bool = True,
                        cuts: Optional[list] = None) -> str:
    """cuts: optional Auto Edit result (objects with .start, .end, .camera). Each camera's
    clips are then split at the cuts and only the live angle is enabled, so every
    camera stays on its own track and any cut can be changed by enabling another angle."""
    label, fps, tb, ntsc = pick_sequence_rate(clips, rate_choice)
    rate = _rate_xml(tb, ntsc)

    def fr(t: float) -> int:
        return int(round(t * fps))

    vids = [c for c in clips if c.has_video and c.start is not None]
    width, height = (1920, 1080)
    if vids:
        width, height = Counter((c.width, c.height) for c in vids).most_common(1)[0][0]

    # ---- group into tracks: cameras (video) and recorders (audio-only)
    cam_order: List[str] = []
    for c in sorted(clips, key=lambda c: (not c.has_video, c.camera)):
        if c.camera not in cam_order:
            cam_order.append(c.camera)
    video_tracks: List[List[Clip]] = []
    cam_audio_lanes: List[List[Clip]] = []
    rec_audio_lanes: List[List[Clip]] = []
    for cam in cam_order:
        members = [c for c in clips if c.camera == cam and c.start is not None]
        v = [c for c in members if c.has_video]
        a = [c for c in members if not c.has_video and c.has_audio]
        for lane in _lanes(v):
            video_tracks.append(lane)
            with_audio = [c for c in lane if c.has_audio]
            if with_audio:
                cam_audio_lanes.append(with_audio)
        rec_audio_lanes.extend(_lanes(a))

    # Audio tracks: recorders first (A1..), then camera audio. Written the way Premiere's
    # own XML export does it, so Premiere doesn't drop clips on import:
    #   stereo file -> ONE stereo clipitem on a Stereo track
    #   mono file   -> a mono clipitem on a Mono track
    #   3+ channels -> one mono clipitem per channel, each on its own Mono track
    audio_tracks: List[Tuple[List[Clip], str, int]] = []   # (clips, "stereo"|"mono", source channel)
    for lane in rec_audio_lanes + cam_audio_lanes:
        stereo = [c for c in lane if c.channels == 2]
        mono = [c for c in lane if c.channels <= 1]
        multi = [c for c in lane if c.channels > 2]
        if stereo:
            audio_tracks.append((stereo, "stereo", 1))
        if mono:
            audio_tracks.append((mono, "mono", 1))
        if multi:
            for ch in range(1, min(8, max(c.channels for c in multi)) + 1):
                audio_tracks.append(([c for c in multi if c.channels >= ch], "mono", ch))

    # ---- ids and positions for linking
    file_ids: Dict[str, str] = {}
    clip_ids: Dict[Tuple[int, str, int], str] = {}        # (id(clip), 'v'/'a', ch) -> id
    positions: Dict[str, Tuple[str, int, int]] = {}       # id -> (mediatype, track, index)
    counter = [0]

    def new_id() -> str:
        counter[0] += 1
        return f"clipitem-{counter[0]}"

    for t, lane in enumerate(video_tracks, 1):
        for n, c in enumerate(lane, 1):
            cid = new_id()
            clip_ids[(id(c), "v", 0)] = cid
            positions[cid] = ("video", t, n)
    for t, (lane, mode, ch) in enumerate(audio_tracks, 1):
        n = 0
        for c in lane:
            n += 1
            cid = new_id()
            clip_ids[(id(c), "a", ch)] = cid
            positions[cid] = ("audio", t, n)

    def links(c: Clip) -> str:
        if cuts:
            return ""          # split clips: links would point at the wrong pieces
        out = []
        for (cid_c, kind, ch), cid in clip_ids.items():
            if cid_c != id(c):
                continue
            mt, tr, ix = positions[cid]
            out.append(f"<link><linkclipref>{cid}</linkclipref><mediatype>{mt}</mediatype>"
                       f"<trackindex>{tr}</trackindex><clipindex>{ix}</clipindex>"
                       + (f"<groupindex>1</groupindex>" if mt == "audio" else "") + "</link>")
        return "".join(out) if len(out) > 1 else ""

    def file_xml(c: Clip) -> str:
        p = c.media_path
        fid = file_ids[p]
        if p in defined:
            return f'<file id="{fid}"/>'
        defined.add(p)
        if c.has_video:
            src_label, src_fps, src_tb, src_ntsc = match_rate(c.fps)
        else:
            src_fps, src_tb, src_ntsc = fps, tb, ntsc
        dur = int(round(c.media_duration * src_fps))
        media = ""
        if c.has_video:
            media += (f"<video><samplecharacteristics>{_rate_xml(src_tb, src_ntsc)}"
                      f"<width>{c.width}</width><height>{c.height}</height>"
                      f"<anamorphic>FALSE</anamorphic><pixelaspectratio>square</pixelaspectratio>"
                      f"<fielddominance>none</fielddominance></samplecharacteristics></video>")
        if c.has_audio:
            media += (f"<audio><samplecharacteristics><depth>16</depth>"
                      f"<samplerate>{c.sample_rate}</samplerate></samplecharacteristics>"
                      f"<channelcount>{c.channels}</channelcount></audio>")
        return (f'<file id="{fid}"><name>{escape(os.path.basename(p))}</name>'
                f"<pathurl>{escape(_pathurl(p))}</pathurl>{_rate_xml(src_tb, src_ntsc)}"
                f"<duration>{dur}</duration>"
                f"<timecode>{_rate_xml(src_tb, src_ntsc)}<string>00:00:00:00</string><frame>0</frame>"
                f"<displayformat>NDF</displayformat></timecode>"
                f"<media>{media}</media></file>")

    def clipitem(c: Clip, cid: str, kind: str, ch: int, enabled: bool, mode: str = "mono") -> str:
        start = fr(c.start)
        length = max(1, fr(c.media_duration))
        name = escape(os.path.basename(c.media_path))
        label = "" if c.synced else "<labels><label2>Rose</label2></labels>"
        attr = f' premiereChannelType="{mode}"' if kind == "a" else ""
        src = ""
        if kind == "a":
            src = f"<sourcetrack><mediatype>audio</mediatype><trackindex>{ch}</trackindex></sourcetrack>"
        return (f'<clipitem id="{cid}"{attr}><masterclipid>master-{escape(file_ids.get(c.media_path, ""))}</masterclipid>'
                f"<name>{name}</name><enabled>{'TRUE' if enabled else 'FALSE'}</enabled>"
                f"<duration>{length}</duration>{rate}<start>{start}</start><end>{start + length}</end>"
                f"<in>0</in><out>{length}</out>{file_xml(c)}{src}{links(c)}{label}</clipitem>")

    defined = set()
    for c in clips:
        if c.start is not None and c.media_path not in file_ids:
            file_ids[c.media_path] = f"file-{len(file_ids) + 1}"
    def pieces(c: Clip) -> str:
        """Split a camera clip at the cut points; enable only the parts where it's live."""
        cs, ce = fr(c.start), fr(c.start) + max(1, fr(c.media_duration))
        bounds = sorted({fr(k.start) for k in cuts} | {fr(k.end) for k in cuts})
        pts = [cs] + [b for b in bounds if cs < b < ce] + [ce]
        runs = []
        for a, b in zip(pts, pts[1:]):
            mid = (a + b) / 2 / fps
            live = any(k.start <= mid < k.end and k.camera == c.camera for k in cuts)
            if runs and runs[-1][2] == live:
                runs[-1][1] = b
            else:
                runs.append([a, b, live])
        out = []
        name = escape(os.path.basename(c.media_path))
        for a, b, live in runs:
            counter[0] += 1
            out.append(f'<clipitem id="clipitem-{counter[0]}"><masterclipid>master-{escape(file_ids[c.media_path])}'
                       f"</masterclipid><name>{name}</name><enabled>{'TRUE' if live else 'FALSE'}</enabled>"
                       f"<duration>{ce - cs}</duration>{rate}<start>{a}</start><end>{b}</end>"
                       f"<in>{a - cs}</in><out>{b - cs}</out>{file_xml(c)}</clipitem>")
        return "".join(out)

    vxml = []
    for t, lane in enumerate(video_tracks, 1):
        if cuts:
            items = "".join(pieces(c) for c in lane)
        else:
            items = "".join(clipitem(c, clip_ids[(id(c), "v", 0)], "v", 0, True) for c in lane)
        vxml.append(f"<track>{items}<enabled>TRUE</enabled><locked>FALSE</locked></track>")
    axml = []
    for t, (lane, mode, ch) in enumerate(audio_tracks, 1):
        items = []
        for c in lane:
            enabled = not (replace_audio and c.has_video and c.replaced_by)
            items.append(clipitem(c, clip_ids[(id(c), "a", ch)], "a", ch, enabled, mode))
        if mode == "stereo":
            axml.append(f'<track PannerIsInverted="true" premiereTrackType="Stereo" currentExplodedTrackIndex="0" '
                        f'totalExplodedTrackCount="1">'
                        f"{''.join(items)}<enabled>TRUE</enabled><locked>FALSE</locked></track>")
        else:
            axml.append(f'<track PannerIsInverted="true" premiereTrackType="Mono">'
                        f"{''.join(items)}<enabled>TRUE</enabled><locked>FALSE</locked>"
                        f"<outputchannelindex>{1 if ch % 2 else 2}</outputchannelindex></track>")

    total = max([fr(c.end) for c in clips if c.start is not None] or [1])
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4">\n'
        f'<sequence id="sequence-1"><name>{escape(seq_name)}</name><duration>{total}</duration>{rate}'
        f"<timecode>{rate}<string>00:00:00:00</string><frame>0</frame><displayformat>NDF</displayformat></timecode>"
        f"<media><video><format><samplecharacteristics>{rate}<width>{width}</width><height>{height}</height>"
        f"<anamorphic>FALSE</anamorphic><pixelaspectratio>square</pixelaspectratio>"
        f"<fielddominance>none</fielddominance></samplecharacteristics></format>"
        f"{''.join(vxml)}</video>"
        f"<audio><numOutputChannels>2</numOutputChannels><format><samplecharacteristics>"
        f"<depth>16</depth><samplerate>48000</samplerate></samplecharacteristics></format>"
        f"<outputs><group><index>1</index><numchannels>1</numchannels><downmix>0</downmix>"
        f"<channel><index>1</index></channel></group><group><index>2</index><numchannels>1</numchannels>"
        f"<downmix>0</downmix><channel><index>2</index></channel></group></outputs>"
        f"{''.join(axml)}</audio></media></sequence>\n</xmeml>\n"
    )
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(xml)
    return out_path


def export_csv(clips: List[Clip], out_path: str, rate_choice: str = "Auto") -> str:
    _, fps, _, _ = pick_sequence_rate(clips, rate_choice)
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["File", "Camera", "Type", "Status", "Timeline start (s)", "Timeline start (TC)",
                    "Duration (s)", "Synced to", "Match score", "Peak ratio", "Drift (ppm)",
                    "Drift vs", "Drift over clip (ms)", "Drift corrected file",
                    "Camera audio replaced by", "Path"])
        for c in sorted(clips, key=lambda c: (not c.synced, c.start or 0)):
            drift_ms = "" if c.drift_ppm is None else f"{abs(c.drift_ppm) * c.duration / 1000:.1f}"
            w.writerow([c.name, c.camera, c.kind, c.status,
                        "" if c.start is None else f"{c.start:.4f}",
                        "" if c.start is None else seconds_to_tc(c.start, fps),
                        f"{c.duration:.3f}", c.partner,
                        f"{c.confidence:.1f}" if c.confidence else "",
                        f"{c.ratio:.2f}" if c.ratio else "",
                        "" if c.drift_ppm is None else f"{c.drift_ppm:+.1f}",
                        c.drift_ref, drift_ms,
                        os.path.basename(c.corrected_path) if c.corrected_path else "",
                        c.replaced_by, c.path])
    return out_path


def render_replaced_audio(clips: List[Clip], out_dir: str,
                          progress: Optional[Callable[[int, int, str], None]] = None,
                          cancel: Optional[Callable[[], bool]] = None,
                          log: Callable[[str], None] = print) -> List[str]:
    """Write new .mov files: original camera video (not re-encoded) + recorder audio."""
    os.makedirs(out_dir, exist_ok=True)
    by_name = {c.name: c for c in clips}
    todo = [c for c in clips if c.replaced_by and c.has_video]
    outs = []
    for n, c in enumerate(todo):
        if cancel and cancel():
            break
        rec = by_name[c.replaced_by]
        if progress:
            progress(n, len(todo), f"Rendering {c.name} with {rec.name}")
        offset = c.start - rec.start            # seconds into the recorder
        if offset >= 0:
            af = f"[1:a]atrim=start={offset:.6f},asetpts=PTS-STARTPTS,apad[a]"
        else:
            ms = int(round(-offset * 1000))
            af = f"[1:a]adelay={ms}:all=1,apad[a]"
        out = os.path.join(out_dir, os.path.splitext(c.name)[0] + "_synced.mov")
        cmd = [ffmpeg(), "-nostdin", "-y", "-v", "error", "-i", c.path, "-i", rec.media_path,
               "-filter_complex", af, "-map", "0:v:0", "-map", "[a]", "-c:v", "copy",
               "-c:a", "pcm_s24le", "-ar", str(rec.sample_rate or 48000),
               "-t", f"{c.duration:.6f}", "-map_metadata", "0", out]
        p = subprocess.run(cmd, capture_output=True)
        if p.returncode != 0:
            log(f"Render failed for {c.name}: {p.stderr.decode(errors='ignore').strip()[-200:]}")
            continue
        outs.append(out)
        log(f"Rendered {os.path.basename(out)}")
    return outs
