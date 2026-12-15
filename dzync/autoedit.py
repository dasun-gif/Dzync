"""DZync Auto Multicam Editor: cut to whoever is talking.

Each speaker has their own mic (a recorder file, or a channel of a multitrack
recorder or camera). Every mic is measured 10 times a second and scaled between its
own quiet level and its speech level, so differences in gain between mics don't
matter and a voice leaking into other people's mics (always much quieter there) is
not mistaken for them speaking.

Rules
  * one person speaking            -> that person's camera
  * two or more speaking for > 1 s -> the wide camera (if one is set)
  * silence                        -> hold the current shot
  * no shot shorter than `min_shot` seconds
  * cuts land `lead` seconds before the new speaker starts
"""
from __future__ import annotations

import hashlib
import os
import subprocess
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

from .core import Clip, default_cache_dir, ffmpeg

RATE = 10                 # decisions per second
ENV_SR = 8000


@dataclass
class MicSource:
    lane: str             # camera / recorder name in DZync
    channel: int          # 1-based
    channels: int
    is_recorder: bool

    @property
    def label(self) -> str:
        return self.lane if self.channels == 1 else f"{self.lane} · Ch {self.channel}"


@dataclass
class Cut:
    start: float
    end: float
    camera: str
    reason: str = ""      # speaker label, "wide", …


@dataclass
class EditResult:
    cuts: List[Cut] = field(default_factory=list)
    speaking: Dict[str, np.ndarray] = field(default_factory=dict)   # label -> bool per 0.1 s

    @property
    def cut_count(self) -> int:
        return max(0, len(self.cuts) - 1)


def find_mic_sources(clips: List[Clip]) -> List[MicSource]:
    """Every channel of every synced lane that has audio. Recorders first."""
    lanes: Dict[str, Tuple[int, bool]] = {}
    for c in clips:
        if not (c.synced and c.has_audio):
            continue
        ch = max(1, min(8, c.channels or 1))
        prev = lanes.get(c.camera, (0, True))
        lanes[c.camera] = (max(prev[0], ch), prev[1] and not c.has_video)
    out = []
    for lane, (ch, rec) in sorted(lanes.items(), key=lambda kv: (not kv[1][1], kv[0])):
        for k in range(1, ch + 1):
            out.append(MicSource(lane, k, ch, rec))
    return out


def video_cameras(clips: List[Clip]) -> List[str]:
    cams = []
    for c in sorted(clips, key=lambda c: c.camera):
        if c.synced and c.has_video and c.camera not in cams:
            cams.append(c.camera)
    return cams


def channel_levels(clip: Clip, cache_dir: Optional[str] = None) -> np.ndarray:
    """Loudness in dB of every channel, 10 times a second: shape (frames, channels)."""
    cache_dir = cache_dir or default_cache_dir()
    st = os.stat(clip.path)
    key = hashlib.sha1(f"lv|{clip.path}|{st.st_size}|{st.st_mtime}|{RATE}".encode()).hexdigest()[:20]
    path = os.path.join(cache_dir, key + ".npy")
    if os.path.exists(path):
        try:
            return np.load(path)
        except Exception:
            pass
    ch = max(1, min(8, clip.channels or 1))
    cmd = [ffmpeg(), "-nostdin", "-v", "error", "-i", clip.path, "-map", "0:a:0", "-vn",
           "-ac", str(ch), "-ar", str(ENV_SR), "-af", "highpass=f=80",
           "-f", "f32le", "-acodec", "pcm_f32le", "-"]
    p = subprocess.run(cmd, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError(f"Couldn't read audio of {clip.name}")
    x = np.frombuffer(p.stdout, np.float32)
    hop = ENV_SR // RATE
    n = len(x) // (ch * hop)
    x = x[: n * ch * hop].reshape(n, hop, ch)
    rms = np.sqrt(np.mean(x.astype(np.float64) ** 2, axis=1)) + 1e-9
    db = (20 * np.log10(rms)).astype(np.float32)
    try:
        np.save(path, db)
    except OSError:
        pass
    return db


def _smooth(a: np.ndarray, k: int) -> np.ndarray:
    if k <= 1:
        return a
    return np.convolve(a, np.ones(k) / k, mode="same")


def _hysteresis(x: np.ndarray, on: float, off: float) -> np.ndarray:
    out = np.zeros(len(x), bool)
    state = False
    for i, v in enumerate(x):
        state = v >= on if not state else v >= off
        out[i] = state
    return out


def _drop_short(mask: np.ndarray, min_len: int, value: bool) -> np.ndarray:
    """Remove runs of `value` shorter than min_len frames."""
    m = mask.copy()
    i, n = 0, len(m)
    while i < n:
        if m[i] == value:
            j = i
            while j < n and m[j] == value:
                j += 1
            if j - i < min_len:
                m[i:j] = not value
            i = j
        else:
            i += 1
    return m


def build_edit(clips: List[Clip], mapping: Dict[str, str], wide: Optional[str] = None,
               min_shot: float = 2.0, lead: float = 0.15,
               progress: Optional[Callable[[int, int, str], None]] = None,
               cache_dir: Optional[str] = None) -> EditResult:
    """mapping: mic label -> camera name. Returns the cut list for the whole timeline."""
    placed = [c for c in clips if c.start is not None and c.synced]
    end = max((c.end for c in placed), default=0.0)
    n = int(np.ceil(end * RATE)) + 1
    sources = {s.label: s for s in find_mic_sources(clips)}
    mics = [lbl for lbl in mapping if lbl in sources and mapping[lbl]]
    if not mics:
        raise RuntimeError("Choose a camera for at least one speaker's mic.")

    # ---- per-mic loudness on the global timeline
    levels: Dict[str, np.ndarray] = {}
    lane_clips = {}
    for lbl in mics:
        lane_clips.setdefault(sources[lbl].lane, [c for c in placed if c.camera == sources[lbl].lane
                                                   and c.has_audio])
    todo = sum(len(v) for v in lane_clips.values())
    done = 0
    per_clip: Dict[int, np.ndarray] = {}
    for lane, cl in lane_clips.items():
        for c in cl:
            if progress:
                progress(done, todo, f"Listening to {c.name}")
            per_clip[id(c)] = channel_levels(c, cache_dir)
            done += 1
    for lbl in mics:
        s = sources[lbl]
        arr = np.full(n, np.nan, np.float32)
        for c in lane_clips[s.lane]:
            db = per_clip[id(c)]
            if s.channel > db.shape[1]:
                continue
            stretch = c.media_duration / c.duration if c.duration else 1.0
            k0 = int(round(c.start * RATE))
            idx = k0 + np.round(np.arange(len(db)) * stretch).astype(int)
            ok = (idx >= 0) & (idx < n)
            arr[idx[ok]] = db[ok, s.channel - 1]
        levels[lbl] = arr

    # ---- normalise each mic between its own quiet level and speech level
    norm: Dict[str, np.ndarray] = {}
    speaking: Dict[str, np.ndarray] = {}
    for lbl, arr in levels.items():
        valid = arr[~np.isnan(arr)]
        if len(valid) < RATE * 5:
            continue
        floor, peak = np.percentile(valid, 15), np.percentile(valid, 97)
        span = max(6.0, peak - floor)
        v = np.nan_to_num((arr - floor) / span, nan=0.0)
        v = np.clip(_smooth(v, 3), 0, 1)
        norm[lbl] = v
        act = _hysteresis(v, 0.55, 0.38)
        act = _drop_short(act, 5, False)        # bridge pauses between words (< 0.5 s)
        act = _drop_short(act, 4, True)         # ignore blips shorter than 0.4 s
        speaking[lbl] = act
    if not speaking:
        raise RuntimeError("None of the chosen mics has enough audio to analyse.")

    # ---- which cameras have picture at each moment
    cams = sorted(set(mapping[m] for m in speaking) | ({wide} if wide else set()))
    has_pic = {}
    for cam in cams:
        m = np.zeros(n, bool)
        for c in placed:
            if c.camera == cam and c.has_video:
                m[max(0, int(np.ceil(c.start * RATE))): min(n, int(c.end * RATE))] = True
        has_pic[cam] = m

    # ---- decide a shot for every 0.1 s
    labels = list(speaking)
    A = np.stack([speaking[l] for l in labels])           # (mics, n)
    V = np.stack([norm[l] for l in labels]) * A
    n_active = A.sum(axis=0)
    top = np.argmax(V, axis=0)
    overlap = n_active >= 2
    overlap = _drop_short(overlap, 6, False)               # bridge short gaps inside crosstalk
    overlap = _drop_short(overlap, RATE, True)             # only overlaps longer than 1 s
    choice: List[Optional[str]] = [None] * n
    reason: List[str] = [""] * n
    for k in range(n):
        if n_active[k] == 0:
            continue
        if overlap[k] and wide:
            choice[k], reason[k] = wide, "Wide (2+ talking)"
        else:
            lbl = labels[top[k]]
            choice[k], reason[k] = mapping[lbl], lbl
    # hold through silence; start on the first decision (or the wide)
    first = next((c for c in choice if c), wide or mapping[labels[0]])
    cur, cur_r = first, "Start"
    for k in range(n):
        if choice[k] is None:
            choice[k], reason[k] = cur, cur_r
        else:
            cur, cur_r = choice[k], reason[k]
    # use a camera that actually has picture
    for k in range(n):
        cam = choice[k]
        if cam in has_pic and has_pic[cam][k]:
            continue
        alt = wide if wide and has_pic.get(wide, np.zeros(n, bool))[k] else \
            next((c for c in cams if has_pic[c][k]), None)
        if alt:
            choice[k], reason[k] = alt, "Fallback (no picture)"

    # ---- frames -> segments, enforce minimum shot length, cut slightly early
    segs: List[List] = []
    for k in range(n):
        if segs and segs[-1][2] == choice[k]:
            segs[-1][1] = k + 1
        else:
            segs.append([k, k + 1, choice[k], reason[k]])
    min_f = max(1, int(round(min_shot * RATE)))
    changed = True
    while changed and len(segs) > 1:
        changed = False
        for i, s in enumerate(segs):
            if s[1] - s[0] < min_f:
                if i == 0:
                    segs[1][0] = s[0]
                else:
                    segs[i - 1][1] = s[1]
                del segs[i]
                # merge neighbours that now share a camera
                merged = []
                for t in segs:
                    if merged and merged[-1][2] == t[2]:
                        merged[-1][1] = t[1]
                    else:
                        merged.append(t)
                segs = merged
                changed = True
                break
    lead_f = int(round(lead * RATE))
    cuts = []
    for i, (a, b, cam, why) in enumerate(segs):
        a2 = a if i == 0 else max(segs[i - 1][0] + 1, a - lead_f)
        b2 = b if i == len(segs) - 1 else max(a2 + 1, b - lead_f)
        cuts.append(Cut(a2 / RATE, min(end, b2 / RATE), cam or "", why))
    if cuts:
        cuts[0].start, cuts[-1].end = 0.0, end
    return EditResult(cuts=[c for c in cuts if c.camera and c.end > c.start], speaking=speaking)


def camera_at(cuts: List[Cut], t: float) -> Optional[str]:
    for c in cuts:
        if c.start <= t < c.end:
            return c.camera
    return None
