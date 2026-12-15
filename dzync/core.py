"""DZync core: media probing, audio analysis and the sync engine.

How syncing works
-----------------
1. Every clip's first audio stream is decoded to mono 8 kHz float audio (cached).
2. Clips are compared pairwise with a whitened cross-correlation (GCC-PHAT),
   which is robust to different microphones, gain and room tone.
3. Clips are placed greedily: start from the longest clip, then keep attaching
   the unplaced clip with the most confident match to anything already placed.
   Clips that never match start a new "island" (e.g. a separate scene).
4. Long overlapping pairs are measured in many short windows to estimate clock
   drift. Audio-only recorders can be re-rendered at a corrected speed so they
   stay locked to the camera for the whole take.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np


class _FFT:
    """Small stand-in for scipy.fft using NumPy (keeps float32 precision on NumPy 2)."""

    @staticmethod
    def next_fast_len(n: int, real: bool = True) -> int:
        best = 1 << max(0, (n - 1).bit_length())
        p5 = 1
        while p5 < best:
            p35 = p5
            while p35 < best:
                q = p35
                while q < n:
                    q *= 2
                if q < best:
                    best = q
                p35 *= 3
            p5 *= 5
        return best

    @staticmethod
    def rfft(x, n, workers=None):
        return np.fft.rfft(x, n)

    @staticmethod
    def irfft(x, n, workers=None):
        return np.fft.irfft(x, n)


sfft = _FFT()

ANALYSIS_SR = 8000           # analysis sample rate (Hz) -> 0.125 ms resolution
COARSE_SR = 2000             # fast search rate: matches are found here, then refined at 8 kHz
WORKERS = max(1, min(4, (os.cpu_count() or 2)))
Z_MIN = 9.0                  # minimum peak z-score to accept a match
RATIO_MIN = 1.35             # minimum peak / second-peak ratio to accept a match
STRONG_Z = 25.0              # "obviously right" match -> place immediately
STRONG_RATIO = 2.5
MIN_OVERLAP_S = 4.0          # never accept a match with less overlap than this
DRIFT_MIN_SPAN_S = 60.0      # need at least this much overlap to measure drift
DRIFT_MIN_MS = 8.0           # only correct drift that adds up to this much
ISLAND_GAP_S = 10.0          # gap between unrelated groups on the timeline

VIDEO_EXT = {".mov", ".mp4", ".m4v", ".mxf", ".mts", ".m2ts", ".avi", ".mkv",
             ".3gp", ".mpg", ".mpeg", ".webm", ".insv", ".dv"}
AUDIO_EXT = {".wav", ".mp3", ".aif", ".aiff", ".m4a", ".flac", ".bwf", ".caf",
             ".aac", ".ogg", ".opus", ".wma"}
MEDIA_EXT = VIDEO_EXT | AUDIO_EXT


# --------------------------------------------------------------------------- tools
_TOOL_CACHE: Dict[str, str] = {}


def find_tool(name: str) -> str:
    """Locate ffmpeg/ffprobe, including Homebrew paths that Finder-launched apps miss."""
    if name in _TOOL_CACHE:
        return _TOOL_CACHE[name]
    candidates = []
    base = getattr(sys, "_MEIPASS", None)
    if base:
        candidates.append(os.path.join(base, name))
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "bin", name))
    found = shutil.which(name)
    if found:
        candidates.append(found)
    candidates += [f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}", f"/usr/bin/{name}"]
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            _TOOL_CACHE[name] = c
            return c
    raise RuntimeError(f"Couldn't find {name}. Install it with Homebrew:  brew install ffmpeg")


def ffmpeg() -> str:
    return find_tool("ffmpeg")


def ffprobe() -> str:
    return find_tool("ffprobe")


def default_cache_dir() -> str:
    if sys.platform == "darwin":
        d = os.path.expanduser("~/Library/Caches/DZync")
    else:
        d = os.path.join(tempfile.gettempdir(), "dzync_cache")
    os.makedirs(d, exist_ok=True)
    return d


# --------------------------------------------------------------------------- model
@dataclass
class Clip:
    path: str
    name: str = ""
    folder: str = ""
    has_video: bool = False
    has_audio: bool = False
    duration: float = 0.0
    fps: float = 0.0
    width: int = 0
    height: int = 0
    sample_rate: int = 48000
    channels: int = 0
    timecode: str = ""
    model: str = ""
    camera: str = ""
    # --- sync results
    start: Optional[float] = None        # seconds on the output timeline
    island: int = -1
    synced: bool = False
    partner: str = ""
    confidence: float = 0.0
    ratio: float = 0.0
    drift_ppm: Optional[float] = None
    drift_ref: str = ""
    corrected_path: Optional[str] = None
    corrected_duration: Optional[float] = None
    pending_drift: Optional[float] = None   # speed factor still to be rendered at export
    replaced_by: str = ""                # recorder used to replace camera audio
    status: str = "Ready"
    wave: Optional[np.ndarray] = field(default=None, repr=False, compare=False)  # 50 Hz envelope, 0..1

    def __post_init__(self):
        if not self.name:
            self.name = os.path.basename(self.path)
        if not self.folder:
            self.folder = os.path.dirname(os.path.abspath(self.path))

    @property
    def kind(self) -> str:
        return "Video" if self.has_video else "Audio"

    @property
    def media_path(self) -> str:
        return self.corrected_path or self.path

    @property
    def media_duration(self) -> float:
        return self.corrected_duration or self.duration

    @property
    def file_key(self) -> str:
        try:
            st = os.stat(self.path)
            return f"{self.path}|{st.st_size}|{st.st_mtime}"
        except OSError:
            return self.path

    @property
    def end(self) -> float:
        return (self.start or 0.0) + self.media_duration

    def reset_sync(self):
        self.start = None
        self.island = -1
        self.synced = False
        self.partner = ""
        self.confidence = 0.0
        self.ratio = 0.0
        self.drift_ppm = None
        self.drift_ref = ""
        self.corrected_path = None
        self.corrected_duration = None
        self.pending_drift = None
        self.replaced_by = ""
        self.status = "Ready"


def _rate(r: str) -> float:
    try:
        n, d = r.split("/")
        return float(n) / float(d) if float(d) else 0.0
    except Exception:
        return 0.0


def probe_ffprobe(path: str) -> Clip:
    out = subprocess.run([ffprobe(), "-v", "error", "-print_format", "json",
                          "-show_streams", "-show_format", path],
                         capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"Can't read {os.path.basename(path)}: {out.stderr.strip()[:200]}")
    info = json.loads(out.stdout or "{}")
    streams = info.get("streams", [])
    fmt = info.get("format", {})
    ext = os.path.splitext(path)[1].lower()

    v = None
    if ext not in AUDIO_EXT:
        v = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)

    c = Clip(path=os.path.abspath(path))
    c.has_video = v is not None
    c.has_audio = a is not None
    try:
        c.duration = float(fmt.get("duration") or (v or a or {}).get("duration") or 0)
    except ValueError:
        c.duration = 0.0
    if v:
        fps = _rate(v.get("avg_frame_rate", "0/1"))
        if not (1 < fps < 241):
            fps = _rate(v.get("r_frame_rate", "0/1"))
        c.fps = fps if 1 < fps < 241 else 25.0
        c.width = int(v.get("width") or 0)
        c.height = int(v.get("height") or 0)
    if a:
        c.sample_rate = int(a.get("sample_rate") or 48000)
        c.channels = int(a.get("channels") or 1)

    ftags = {k.lower(): str(val) for k, val in (fmt.get("tags") or {}).items()}
    c.timecode = ftags.get("timecode", "")
    for s in streams:
        tc = (s.get("tags") or {}).get("timecode")
        if tc and not c.timecode:
            c.timecode = tc
    for key in ("com.apple.quicktime.model", "model", "com.android.model",
                "com.apple.quicktime.make", "make"):
        if ftags.get(key):
            c.model = ftags[key]
            break
    if not c.model and v:
        enc = str((v.get("tags") or {}).get("encoder", "") or ftags.get("encoder", ""))
        if enc and not enc.lower().startswith(("lav", "lavf", "lavc")):
            c.model = enc
    return c


_CH_WORDS = {"mono": 1, "stereo": 2, "2.1": 3, "quad": 4, "4.0": 4, "5.0": 5, "5.1": 6,
             "5.1(side)": 6, "6.1": 7, "7.1": 8, "downmix": 2}


def probe_ffmpeg(path: str) -> Clip:
    """Read clip details from `ffmpeg -i` (so the app only needs to bundle ffmpeg)."""
    out = subprocess.run([ffmpeg(), "-hide_banner", "-nostdin", "-i", path],
                         capture_output=True, text=True, errors="replace")
    text = out.stderr
    if "Stream #" not in text:
        last = text.strip().splitlines()[-1] if text.strip() else "unknown error"
        raise RuntimeError(f"Can't read {os.path.basename(path)}: {last[:200]}")
    ext = os.path.splitext(path)[1].lower()
    c = Clip(path=os.path.abspath(path))
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if m:
        c.duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))

    meta = {}
    for line in text.splitlines():
        mm = re.match(r"\s{4,}([A-Za-z0-9_.\-]+)\s*:\s(.*)$", line)
        if mm and mm.group(1).lower() not in meta:
            meta[mm.group(1).lower()] = mm.group(2).strip()
        if "Stream #" not in line:
            continue
        sm = re.search(r"Stream #\d+:\d+.*?: (Video|Audio): (.*)", line)
        if not sm:
            continue
        kind, desc = sm.group(1), sm.group(2)
        if kind == "Video" and not c.has_video and ext not in AUDIO_EXT and "attached pic" not in desc:
            c.has_video = True
            size = re.search(r"\b(\d{2,5})x(\d{2,5})\b", desc)
            if size:
                c.width, c.height = int(size.group(1)), int(size.group(2))
            fps = re.search(r"([\d.]+)(k?) fps", desc) or re.search(r"([\d.]+)(k?) tbr", desc)
            val = float(fps.group(1)) * (1000 if fps and fps.group(2) else 1) if fps else 0.0
            c.fps = val if 1 < val < 241 else 25.0
        elif kind == "Audio" and not c.has_audio:
            c.has_audio = True
            hz = re.search(r"(\d+) Hz", desc)
            c.sample_rate = int(hz.group(1)) if hz else 48000
            parts = [x.strip() for x in desc.split(",")]
            ch = 0
            for part in parts:
                word = part.split(" ")[0].lower()
                if word in _CH_WORDS:
                    ch = _CH_WORDS[word]
                    break
                n = re.match(r"(\d+) channels", part)
                if n:
                    ch = int(n.group(1))
                    break
            c.channels = ch or 2
    c.timecode = meta.get("timecode", "")
    for key in ("com.apple.quicktime.model", "model", "com.android.model",
                "com.apple.quicktime.make", "make"):
        if meta.get(key):
            c.model = meta[key]
            break
    if not c.model and c.has_video:
        enc = meta.get("encoder", "")
        if enc and not enc.lower().startswith(("lav", "lavf", "lavc")):
            c.model = enc
    return c


def probe(path: str) -> Clip:
    """Use ffprobe when it's installed (Homebrew), otherwise parse ffmpeg's output."""
    try:
        find_tool("ffprobe")
    except RuntimeError:
        return probe_ffmpeg(path)
    return probe_ffprobe(path)


def collect_media(paths: List[str]) -> List[str]:
    """Expand folders recursively into media files (skips hidden/proxy files)."""
    files = []
    for p in paths:
        if os.path.isdir(p):
            for root, dirs, names in os.walk(p):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for n in sorted(names):
                    if n.startswith(".") or n.startswith("._"):
                        continue
                    if os.path.splitext(n)[1].lower() in MEDIA_EXT:
                        files.append(os.path.join(root, n))
        elif os.path.isfile(p) and os.path.splitext(p)[1].lower() in MEDIA_EXT:
            files.append(p)
    seen, out = set(), []
    for f in files:
        a = os.path.abspath(f)
        if a not in seen:
            seen.add(a)
            out.append(a)
    return out


def guess_cameras(clips: List[Clip]) -> None:
    """Group clips into cameras/recorders.

    If clips come from several folders, the folder is the main hint (Cam A/, Cam B/,
    Audio/). Within a folder, clips are split by device model, resolution and fps
    (video) or sample rate and channel count (audio)."""
    folders = {c.folder for c in clips}
    multi = len(folders) > 1
    groups: Dict[tuple, List[Clip]] = {}
    for c in clips:
        if c.has_video:
            sig = ("V", c.model, c.width, c.height, round(c.fps, 2))
        else:
            sig = ("A", c.sample_rate, c.channels)
        groups.setdefault(((c.folder if multi else ""),) + sig, []).append(c)

    per_folder = Counter(k[0] for k in groups)
    used: Dict[str, int] = {}
    n_video = n_audio = 0

    def unique(name: str) -> str:
        if name not in used:
            used[name] = 1
            return name
        used[name] += 1
        return f"{name} {used[name]}"

    for key in sorted(groups, key=lambda k: (k[1] != "V", k[0], str(k[2:]))):
        is_video = key[1] == "V"
        if is_video:
            n_video += 1
        else:
            n_audio += 1
        if multi and per_folder[key[0]] == 1:
            name = os.path.basename(key[0].rstrip("/")) or key[0]
        else:
            name = f"Cam {n_video}" if is_video else f"Audio {n_audio}"
            if multi:
                name = f"{os.path.basename(key[0].rstrip('/'))} – {name}"
        name = unique(name)
        for c in groups[key]:
            c.camera = name


# --------------------------------------------------------------------------- audio
def load_analysis_audio(clip: Clip, cache_dir: str) -> np.ndarray:
    st = os.stat(clip.path)
    key = hashlib.sha1(f"{clip.path}|{st.st_size}|{st.st_mtime}|{ANALYSIS_SR}|v1"
                       .encode()).hexdigest()[:20]
    cache = os.path.join(cache_dir, key + ".npy")
    if os.path.exists(cache):
        try:
            return np.load(cache)
        except Exception:
            pass
    cmd = [ffmpeg(), "-nostdin", "-v", "error", "-i", clip.path, "-map", "0:a:0", "-vn", "-sn", "-dn",
           "-ac", "1", "-ar", str(ANALYSIS_SR), "-af", "highpass=f=60",
           "-f", "f32le", "-acodec", "pcm_f32le", "-"]
    p = subprocess.run(cmd, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError(f"Audio decode failed for {clip.name}: "
                           f"{p.stderr.decode(errors='ignore').strip()[-200:]}")
    x = np.frombuffer(p.stdout, dtype=np.float32).copy()
    if len(x):
        x -= x.mean()
        rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2)))
        if rms > 1e-9:
            x /= rms
    try:
        np.save(cache, x)
    except OSError:
        pass
    return x


WAVE_RATE = 50   # waveform envelope points per second (for drawing)


def waveform_envelope(x: np.ndarray, sr: int = ANALYSIS_SR) -> np.ndarray:
    """Peak level every 20 ms, scaled 0..1 for drawing waveforms."""
    hop = sr // WAVE_RATE
    n = len(x) // hop
    if n == 0:
        return np.zeros(1, np.float32)
    env = np.abs(x[: n * hop]).reshape(n, hop).max(axis=1)
    ref = float(np.percentile(env, 99.5)) or 1.0
    return np.sqrt(np.clip(env / ref, 0, 1)).astype(np.float32)


@dataclass
class Match:
    lag: float      # seconds: clip b starts `lag` seconds into clip a
    z: float        # peak height in standard deviations
    ratio: float    # peak / best competing peak
    sign: int = 1


def gcc_phat(a: np.ndarray, b: np.ndarray, sr: int = ANALYSIS_SR,
             min_overlap: int = 0, beta: float = 0.85,
             fmin: float = 80.0, fmax: float = 3800.0) -> Optional[Match]:
    """Generalised cross-correlation with (partial) phase transform."""
    la, lb = len(a), len(b)
    if la < 16 or lb < 16:
        return None
    kmin = max(-(lb - 1), min_overlap - lb)
    kmax = min(la - 1, la - min_overlap)
    if kmin > kmax:
        return None
    nfft = sfft.next_fast_len(la + lb - 1, real=True)
    A = sfft.rfft(a.astype(np.float32, copy=False), nfft, workers=-1)
    B = sfft.rfft(b.astype(np.float32, copy=False), nfft, workers=-1)
    A *= np.conj(B)
    del B
    mag = np.abs(A)
    np.power(mag, beta, out=mag)
    mag += mag.max() * 1e-7 + 1e-20
    A /= mag
    del mag
    lo = int(fmin * nfft / sr)
    hi = int(fmax * nfft / sr)
    A[:lo] = 0
    A[hi:] = 0
    cc = sfft.irfft(A, nfft, workers=-1)
    del A

    parts = []
    if kmin < 0:
        parts.append(cc[nfft + kmin: nfft + min(kmax, -1) + 1])
    if kmax >= 0:
        parts.append(cc[max(kmin, 0): kmax + 1])
    vals = parts[0] if len(parts) == 1 else np.concatenate(parts)
    del cc
    av = np.abs(vals)
    p = int(np.argmax(av))
    peak = float(av[p])
    std = float(av.std()) or 1e-12
    z = (peak - float(av.mean())) / std
    excl = int(0.05 * sr)
    left = av[:max(0, p - excl)]
    right = av[p + excl + 1:]
    second = max(float(left.max()) if len(left) else 0.0,
                 float(right.max()) if len(right) else 0.0)
    ratio = peak / second if second > 0 else 99.0
    delta = 0.0
    if 0 < p < len(av) - 1:
        y0, y1, y2 = av[p - 1], av[p], av[p + 1]
        den = y0 - 2 * y1 + y2
        if den != 0:
            delta = float(np.clip(0.5 * (y0 - y2) / den, -0.5, 0.5))
    return Match(lag=(kmin + p + delta) / sr, z=z, ratio=min(ratio, 99.0),
                 sign=1 if vals[p] >= 0 else -1)


def accepted(m: Optional[Match]) -> bool:
    return m is not None and m.z >= Z_MIN and m.ratio >= RATIO_MIN


def strong(m: Optional[Match]) -> bool:
    return m is not None and m.z >= STRONG_Z and m.ratio >= STRONG_RATIO


_LP = None


def to_coarse(x: np.ndarray) -> np.ndarray:
    """8 kHz -> 2 kHz (low-pass + decimate) for the fast search."""
    global _LP
    if _LP is None:
        n = np.arange(-24, 25)
        h = np.sinc(n / 4.0) * np.hamming(len(n))
        _LP = (h / h.sum()).astype(np.float32)
    if len(x) < len(_LP):
        return x[::4].copy()
    y = np.convolve(x, _LP, mode="same")[::4]
    return y.astype(np.float32, copy=False)


def _coarse_match(a: np.ndarray, b: np.ndarray, sr: int) -> Optional[Match]:
    """Whole-clip search; for long takes also three 60 s chunks (drift smears the peak)."""
    kw = dict(fmax=950.0)
    mo = int(min(MIN_OVERLAP_S, 0.5 * min(len(a), len(b)) / sr) * sr)
    full = gcc_phat(a, b, sr, min_overlap=mo, **kw)
    if strong(full) or min(len(a), len(b)) < 240 * sr:
        return full
    chunk = 45 * sr
    if len(b) < 4 * chunk:
        return full
    hits = []
    for frac in (0.2, 0.4, 0.6, 0.8):
        off = int(frac * len(b)) - chunk // 2
        m = gcc_phat(a, b[off: off + chunk], sr, min_overlap=chunk, **kw)
        if accepted(m):
            hits.append(Match(lag=m.lag - off / sr, z=m.z, ratio=m.ratio, sign=m.sign))
    if len(hits) >= 2:
        lags = sorted(h.lag for h in hits)
        med = lags[len(lags) // 2]
        agree = [h for h in hits if abs(h.lag - med) < 0.25]
        if len(agree) >= 2:
            best = max(agree, key=lambda h: h.z)
            m = Match(lag=med, z=best.z, ratio=best.ratio, sign=best.sign)
            if full is None or not accepted(full) or m.z > full.z:
                return m
    return full


def refine_lag(a: np.ndarray, b: np.ndarray, lag: float, sr: int = ANALYSIS_SR,
               win: float = 30.0, search: float = 0.02) -> float:
    """Sharpen a coarse lag to full 8 kHz precision on a short stretch of the overlap."""
    L = int(round(lag * sr))
    o0, o1 = max(0, -L), min(len(b), len(a) - L)
    W, S = int(min(win * sr, o1 - o0 - 2 * search * sr)), int(search * sr)
    if W < 2 * sr:
        return lag
    s = o0 + (o1 - o0 - W) // 2
    ra = s + L - S
    seg_b = b[s: s + W]
    seg_a = a[max(0, ra): ra + W + 2 * S]
    if ra < 0 or len(seg_a) < W + 2 * S:
        return lag
    m = gcc_phat(seg_a, seg_b, sr, min_overlap=W)
    if m is None or m.ratio < 1.2:
        return lag
    new = (ra + m.lag * sr - s) / sr
    return new if abs(new - lag) <= 2 * search else lag


def match_pair(a: np.ndarray, b: np.ndarray, sr: int = ANALYSIS_SR,
               ac: Optional[np.ndarray] = None, bc: Optional[np.ndarray] = None) -> Optional[Match]:
    """Find where clip b starts inside clip a: fast 2 kHz search, then 8 kHz refinement."""
    ac = to_coarse(a) if ac is None else ac
    bc = to_coarse(b) if bc is None else bc
    m = _coarse_match(ac, bc, COARSE_SR)
    if m is None or not accepted(m):
        return m
    return Match(lag=refine_lag(a, b, m.lag, sr), z=m.z, ratio=m.ratio, sign=m.sign)


@dataclass
class DriftFit:
    alpha: float    # ref_time = alpha + beta * clip_time
    beta: float
    resid_ms: float
    points: int
    span: float

    @property
    def ppm(self) -> float:
        return (self.beta - 1.0) * 1e6


def measure_drift(ref: np.ndarray, x: np.ndarray, lag: float,
                  sr: int = ANALYSIS_SR, win: float = 8.0,
                  search: float = 0.3) -> Optional[DriftFit]:
    """Measure how clip `x` (starting `lag` s into `ref`) slides against `ref`."""
    lr, lx = len(ref) / sr, len(x) / sr
    t0 = max(0.0, -lag) + win / 2 + search
    t1 = min(lx, lr - lag) - win / 2 - search
    if t1 - t0 < DRIFT_MIN_SPAN_S:
        return None
    n = int(min(60, max(10, (t1 - t0) / 15)))
    W, S = int(win * sr), int(search * sr)
    xs_list, rs_list = [], []
    for c in np.linspace(t0, t1, n):
        xs = int(round((c - win / 2) * sr))
        rs = int(round((c + lag - win / 2 - search) * sr))
        seg_x = x[xs: xs + W]
        seg_r = ref[rs: rs + W + 2 * S]
        if rs < 0 or len(seg_x) < W or len(seg_r) < W + 2 * S:
            continue
        if float(np.mean(seg_x.astype(np.float64) ** 2)) < 0.01:
            continue    # near-silence in this window
        m = gcc_phat(seg_r, seg_x, sr, min_overlap=W)
        if m is None or m.ratio < 1.5:
            continue
        xs_list.append(xs / sr + win / 2)
        rs_list.append(rs / sr + m.lag + win / 2)
    if len(xs_list) < 6:
        return None
    X, Y = np.array(xs_list), np.array(rs_list)
    keep = np.ones(len(X), bool)
    for _ in range(3):
        if keep.sum() < 6:
            return None
        b, a = np.polyfit(X[keep], Y[keep], 1)
        res = Y - (a + b * X)
        mad = np.median(np.abs(res[keep] - np.median(res[keep]))) * 1.4826
        keep = np.abs(res) <= max(3 * mad, 0.0008)
    if keep.sum() < 6:
        return None
    b, a = np.polyfit(X[keep], Y[keep], 1)
    res = Y[keep] - (a + b * X[keep])
    span = float(X[keep].max() - X[keep].min())
    if span < DRIFT_MIN_SPAN_S * 0.8:
        return None
    return DriftFit(alpha=float(a), beta=float(b), resid_ms=float(res.std() * 1000),
                    points=int(keep.sum()), span=span)


def drift_actual_factor(clip: Clip, beta: float) -> float:
    """The exact speed factor render_drift_corrected will produce (rate is rounded)."""
    hi = (clip.sample_rate or 48000) * 8
    return hi / int(round(hi / beta))


def render_pending_drift(clips: List[Clip], out_dir: str,
                         progress: Optional[Callable[[int, int, str], None]] = None,
                         log: Callable[[str], None] = print) -> None:
    """Write the drift-corrected recorder files that syncing planned (done at export)."""
    todo = [c for c in clips if c.pending_drift and not c.corrected_path]
    for n, c in enumerate(todo):
        if progress:
            progress(n, len(todo), f"Correcting drift: {c.name}")
        out, _ = render_drift_corrected(c, c.pending_drift, out_dir)
        c.corrected_path = out
        log(f"Corrected drift on {c.name} → {os.path.basename(out)}")


def render_drift_corrected(clip: Clip, beta: float, out_dir: str) -> Tuple[str, float]:
    """Re-time an audio file by factor `beta` (no pitch concerns at ppm scale).

    asetrate only takes whole numbers, so the audio is first upsampled 8x to make
    the speed change precise to ~1.3 ppm (< 5 ms per hour)."""
    os.makedirs(out_dir, exist_ok=True)
    sr = clip.sample_rate or 48000
    hi = sr * 8
    set_rate = int(round(hi / beta))
    actual = hi / set_rate
    stem = os.path.splitext(clip.name)[0]
    out = os.path.join(out_dir, f"{stem}_driftfix.wav")
    cmd = [ffmpeg(), "-nostdin", "-y", "-v", "error", "-i", clip.path, "-map", "0:a:0",
           "-af", f"aresample={hi},asetrate={set_rate},aresample={sr}",
           "-c:a", "pcm_s24le", out]
    p = subprocess.run(cmd, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError(f"Drift render failed for {clip.name}: "
                           f"{p.stderr.decode(errors='ignore').strip()[-200:]}")
    return out, actual


# --------------------------------------------------------------------------- engine
class Cancelled(Exception):
    pass


class SyncEngine:
    def __init__(self, clips: List[Clip], cache_dir: Optional[str] = None,
                 log: Callable[[str], None] = print,
                 progress: Optional[Callable[[int, int, str], None]] = None,
                 cancel: Optional[Callable[[], bool]] = None):
        self.clips = clips
        self.cache_dir = cache_dir or default_cache_dir()
        self.log = log
        self.progress = progress or (lambda i, n, s: None)
        self.cancel = cancel or (lambda: False)

    def _check(self):
        if self.cancel():
            raise Cancelled()

    def run(self, drift_correct: bool = True, replace_audio: bool = True,
            work_dir: Optional[str] = None) -> None:
        clips = self.clips
        for c in clips:
            c.reset_sync()
        work_dir = work_dir or os.path.join(self.cache_dir, "work")

        # 1) analysis audio — several files at once
        audio: Dict[int, np.ndarray] = {}
        coarse: Dict[int, np.ndarray] = {}
        todo = []
        for i, c in enumerate(clips):
            if not c.has_audio:
                c.status = "No audio – can't sync"
            else:
                todo.append(i)

        def load(i):
            if self.cancel():
                return i, None, None
            x = load_analysis_audio(clips[i], self.cache_dir)
            return i, x, (to_coarse(x) if len(x) >= ANALYSIS_SR * 2 else None)

        done = 0
        with ThreadPoolExecutor(WORKERS) as ex:
            futs = [ex.submit(load, i) for i in todo]
            for fut in as_completed(futs):
                done += 1
                try:
                    i, x, xc = fut.result()
                except Exception as e:  # keep going with the other clips
                    self.log(str(e))
                    continue
                c = clips[i]
                self.progress(done, len(todo), f"Reading audio: {c.name}")
                if x is None:
                    continue
                if xc is None:
                    c.status = "Too short to sync"
                    continue
                audio[i], coarse[i] = x, xc
                c.wave = waveform_envelope(x)
        self._check()
        for i in todo:
            if i not in audio and clips[i].status == "Ready":
                clips[i].status = "Audio error"
        self.log(f"Analysed audio for {len(audio)} of {len(clips)} clips.")

        # 2) greedy placement into islands (pair results are cached on disk)
        pair_cache = self._load_pair_cache()
        unplaced = set(audio)
        cache: Dict[Tuple[int, int], Optional[Match]] = {}
        islands: List[Dict[int, float]] = []
        parents: Dict[int, Optional[int]] = {}
        done_pairs = 0
        lock = threading.Lock()

        def compute(pair):
            i, j = pair
            key = hashlib.sha1(f"v2|{clips[i].file_key}|{clips[j].file_key}".encode()).hexdigest()
            with lock:
                hit = pair_cache.get(key, "miss")
            if hit != "miss":
                return pair, (Match(*hit) if hit else None), False
            if self.cancel():
                return pair, None, False
            m = match_pair(audio[i], audio[j], ac=coarse[i], bc=coarse[j])
            with lock:
                pair_cache[key] = [m.lag, m.z, m.ratio, m.sign] if m else None
            return pair, m, True

        with ThreadPoolExecutor(WORKERS) as ex:
            while unplaced:
                anchor = max(unplaced, key=lambda k: len(audio[k]))
                island = {anchor: 0.0}
                parents[anchor] = None
                unplaced.discard(anchor)
                while unplaced:
                    best = None
                    for j in sorted(unplaced, key=lambda k: -len(audio[k])):
                        pairs = [(i, j) for i in island if clips[i].camera != clips[j].camera
                                 and (i, j) not in cache]
                        if pairs:
                            self._check()
                            self.progress(len(audio) - len(unplaced), len(audio),
                                          f"Matching {clips[j].name}")
                            for pair, m, fresh in ex.map(compute, pairs):
                                cache[pair] = m
                                done_pairs += fresh
                            self._check()
                        for i in island:
                            m = cache.get((i, j))
                            if accepted(m) and (best is None or m.z > best[2].z):
                                best = (i, j, m)
                        if best and strong(best[2]):
                            break
                    if best is None:
                        break
                    i, j, m = best
                    island[j] = island[i] + m.lag
                    parents[j] = i
                    clips[j].partner = clips[i].name
                    clips[j].confidence = m.z
                    clips[j].ratio = m.ratio
                    unplaced.discard(j)
                    self.log(f"Synced {clips[j].name} → {clips[i].name} "
                             f"({m.lag:+.3f}s, score {m.z:.0f})")
                islands.append(island)
        self._save_pair_cache(pair_cache)
        self.log(f"Ran {done_pairs} new comparisons ({len(cache) - done_pairs} reused).")

        # 3) drift
        for island in islands:
            if len(island) > 1:
                self._drift(island, parents, audio, drift_correct, work_dir)

        # 4) layout on one timeline
        islands.sort(key=lambda isl: (-len(isl), -sum(clips[k].duration for k in isl)))
        cursor = 0.0
        singles = []
        for n, island in enumerate(islands):
            if len(island) == 1:
                singles.extend(island)
                continue
            s0 = min(island.values())
            for k, s in island.items():
                clips[k].start = s - s0 + cursor
                clips[k].island = n
                clips[k].synced = True
                clips[k].status = "Synced"
            cursor = max(clips[k].end for k in island) + ISLAND_GAP_S
            if n > 0:
                self.log(f"Group {n + 1}: {len(island)} clips synced together but not to group 1.")
        unsynced = singles + [i for i, c in enumerate(clips) if i not in audio]
        for k in unsynced:
            c = clips[k]
            c.start = cursor
            c.island = -1
            c.synced = False
            if c.status in ("Ready", "Synced"):
                c.status = "No match found"
            cursor += c.duration + 2.0
        main = [k for k in islands[0]] if islands and len(islands[0]) > 1 else []
        anchor_name = ""
        if main:
            a = min(main, key=lambda k: (parents.get(k) is not None, -clips[k].duration))
            anchor_name = clips[a].name
            clips[a].status = "Synced (anchor)"
        self.log(f"Done. {sum(c.synced for c in clips)} synced, "
                 f"{sum(not c.synced for c in clips)} not synced."
                 + (f" Anchor: {anchor_name}" if anchor_name else ""))

        # 5) camera audio replacement
        if replace_audio:
            self.assign_replacements()

    # ------------------------------------------------------------------ drift
    def _drift(self, island, parents, audio, drift_correct, work_dir):
        clips = self.clips

        def dur(k):
            return len(audio[k]) / ANALYSIS_SR

        def overlap(i, j):
            return min(island[i] + dur(i), island[j] + dur(j)) - max(island[i], island[j])

        order = sorted(island, key=lambda k: (clips[k].has_video, -dur(k)))
        for j in order:
            self._check()
            cj = clips[j]
            cands = [(clips[i].has_video, overlap(i, j), i) for i in island
                     if i != j and clips[i].camera != cj.camera and not clips[i].pending_drift
                     and overlap(i, j) >= DRIFT_MIN_SPAN_S]
            if not cands:
                continue
            _, ov, ref = max(cands)
            self.progress(0, 0, f"Measuring drift: {cj.name}")
            fit = measure_drift(audio[ref], audio[j], island[j] - island[ref])
            if fit is None:
                continue
            cj.drift_ppm = fit.ppm
            cj.drift_ref = clips[ref].name
            total_ms = abs(fit.beta - 1) * cj.duration * 1000
            self.log(f"Drift {cj.name} vs {clips[ref].name}: {fit.ppm:+.1f} ppm "
                     f"(≈{total_ms:.0f} ms over the clip, fit ±{fit.resid_ms:.2f} ms)")
            if not (drift_correct and not cj.has_video and clips[ref].has_video
                    and total_ms >= DRIFT_MIN_MS and fit.resid_ms < 3.0):
                continue
            actual = drift_actual_factor(cj, fit.beta)
            cj.pending_drift = fit.beta
            cj.corrected_duration = cj.duration * actual
            old = island[j]
            new = island[ref] + fit.alpha

            def f(t_old):
                return new + actual * (t_old - old)

            # clips placed relative to this recorder follow its corrected clock
            protected = {ref} | self._subtree(ref, parents)
            children = [k for k, p in parents.items() if p == j and k in island and k not in protected]
            for k in children:
                delta = f(island[k]) - island[k]
                for d in {k} | self._subtree(k, parents):
                    if d in island and d not in protected:
                        island[d] += delta
            island[j] = new
            self.log(f"Drift on {cj.name} will be corrected when you export.")

    def _pair_cache_path(self) -> str:
        return os.path.join(self.cache_dir, "pairs_v2.json")

    def _load_pair_cache(self) -> dict:
        try:
            with open(self._pair_cache_path()) as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_pair_cache(self, data: dict) -> None:
        try:
            if len(data) > 20000:          # keep the file small
                data = dict(list(data.items())[-20000:])
            tmp = self._pair_cache_path() + ".tmp"
            with open(tmp, "w") as f:
                json.dump(data, f)
            os.replace(tmp, self._pair_cache_path())
        except Exception:
            pass

    @staticmethod
    def _subtree(root, parents):
        out, stack = set(), [root]
        while stack:
            r = stack.pop()
            for k, p in parents.items():
                if p == r and k not in out:
                    out.add(k)
                    stack.append(k)
        return out

    def assign_replacements(self, min_cover: float = 0.5) -> None:
        clips = self.clips
        recorders = [c for c in clips if c.synced and not c.has_video]
        for c in clips:
            c.replaced_by = ""
            if not (c.synced and c.has_video and c.has_audio):
                continue
            best, best_ov = None, 0.0
            for r in recorders:
                if r.island != c.island:
                    continue
                ov = min(c.end, r.end) - max(c.start, r.start)
                if ov > best_ov:
                    best, best_ov = r, ov
            if best and best_ov >= min_cover * c.duration:
                c.replaced_by = best.name
