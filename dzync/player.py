"""DZync timeline player: mixed audio from every lane plus a live video tile per camera.

Each clip under the playhead gets its own ffmpeg decoder (audio and/or small video
frames) running in a background thread. Audio is mixed in small blocks and pushed to
the sound card through QAudioSink; the playhead clock is derived from how much audio
the sound card has actually consumed, so picture and sound stay locked together.
Without an audio device (or QtMultimedia) the player falls back to a wall clock.
"""
from __future__ import annotations

import queue
import subprocess
import threading
import time
from typing import Dict, List, Optional, Set

import numpy as np
from PySide6.QtCore import QElapsedTimer, QObject, QTimer, Signal
from PySide6.QtGui import QImage

from .core import Clip, ffmpeg

try:  # QtMultimedia is optional: without it, playback is silent but still works
    from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices
    HAVE_AUDIO = True
except Exception:  # pragma: no cover
    HAVE_AUDIO = False

SR = 48000
CH = 2
VIDEO_FPS = 15
VIDEO_H = 270
LOOKAHEAD = 1.5      # start decoders this many seconds before a clip begins


class _Decoder(threading.Thread):
    """Runs one ffmpeg process and pushes fixed-size blocks into a bounded queue."""

    def __init__(self, cmd: List[str], block_bytes: int, maxsize: int):
        super().__init__(daemon=True)
        self.cmd = cmd
        self.block_bytes = block_bytes
        self.q: "queue.Queue[Optional[bytes]]" = queue.Queue(maxsize=maxsize)
        self.stop_flag = threading.Event()
        self.proc: Optional[subprocess.Popen] = None

    def run(self):
        try:
            self.proc = subprocess.Popen(self.cmd, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        except Exception:
            self.q.put(None)
            return
        out = self.proc.stdout
        while not self.stop_flag.is_set():
            data = out.read(self.block_bytes)
            if not data:
                break
            while not self.stop_flag.is_set():
                try:
                    self.q.put(data, timeout=0.1)
                    break
                except queue.Full:
                    continue
        try:
            self.q.put_nowait(None)
        except queue.Full:
            pass
        self.close()

    def close(self):
        self.stop_flag.set()
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.kill()
            except Exception:
                pass


class AudioStream:
    """Clip audio as 48 kHz stereo float32, addressable by clip-relative frame index."""

    BLOCK = 2048

    def __init__(self, clip: Clip, offset: float):
        self.clip = clip
        self.pos = int(round(offset * SR))          # clip frame of the next buffered sample
        self.buf = np.zeros((0, CH), np.float32)
        self.eof = False
        cmd = [ffmpeg(), "-nostdin", "-v", "error", "-ss", f"{max(0.0, offset):.4f}",
               "-i", clip.media_path, "-map", "0:a:0", "-vn", "-ac", str(CH), "-ar", str(SR),
               "-f", "s16le", "-"]
        self.dec = _Decoder(cmd, self.BLOCK * CH * 2, maxsize=64)
        self.dec.start()

    def _pull(self) -> bool:
        try:
            data = self.dec.q.get_nowait()
        except queue.Empty:
            return False
        if data is None:
            self.eof = True
            return False
        a = np.frombuffer(data, np.int16).astype(np.float32) / 32768.0
        a = a[: len(a) // CH * CH].reshape(-1, CH)
        self.buf = a if len(self.buf) == 0 else np.concatenate([self.buf, a])
        return True

    def read_at(self, k: int, n: int) -> np.ndarray:
        """Frames [k, k+n) of the clip; silence where the decoder hasn't caught up."""
        out = np.zeros((n, CH), np.float32)
        while len(self.buf) < (k - self.pos) + n and not self.eof and self._pull():
            pass
        if k > self.pos:                       # drop anything we're already past
            drop = min(k - self.pos, len(self.buf))
            self.buf = self.buf[drop:]
            self.pos += drop
            if k > self.pos:                   # decoder is behind: skip ahead when data arrives
                return out
        start = self.pos - k                   # > 0 only if the stream starts later than asked
        if start >= n:
            return out
        take = min(n - start, len(self.buf))
        if take > 0:
            out[start:start + take] = self.buf[:take]
            self.buf = self.buf[take:]
            self.pos += take
        return out

    def close(self):
        self.dec.close()


class VideoStream:
    """Small RGB frames of one clip at VIDEO_FPS, addressable by clip time."""

    def __init__(self, clip: Clip, offset: float):
        self.clip = clip
        self.offset = max(0.0, offset)
        h = VIDEO_H
        w = int(round(clip.width * h / max(1, clip.height) / 2)) * 2 if clip.width else 480
        self.w, self.h = max(2, w), h
        self.k = 0                     # index of the next frame to read
        self.frame: Optional[QImage] = None
        self.eof = False
        cmd = [ffmpeg(), "-nostdin", "-v", "error", "-ss", f"{self.offset:.4f}", "-i", clip.path,
               "-map", "0:v:0", "-an", "-vf", f"fps={VIDEO_FPS},scale={self.w}:{self.h}",
               "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        self.dec = _Decoder(cmd, self.w * self.h * 3, maxsize=VIDEO_FPS)
        self.dec.start()

    def frame_at(self, t_clip: float) -> Optional[QImage]:
        while not self.eof and self.offset + self.k / VIDEO_FPS <= t_clip + 0.5 / VIDEO_FPS:
            try:
                data = self.dec.q.get_nowait()
            except queue.Empty:
                break
            if data is None:
                self.eof = True
                break
            self.k += 1
            img = QImage(data, self.w, self.h, self.w * 3, QImage.Format_RGB888)
            self.frame = img.copy()
        return self.frame

    def close(self):
        self.dec.close()


class TimelinePlayer(QObject):
    position = Signal(float)              # playhead seconds
    frames = Signal(object)               # {camera: (QImage|None, clip name|"")}
    state = Signal(bool)                  # playing?
    message = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.clips: List[Clip] = []
        self.muted: Set[str] = set()
        self.playing = False
        self.t0 = 0.0
        self.pos = 0.0
        self.astreams: Dict[int, AudioStream] = {}
        self.vstreams: Dict[int, VideoStream] = {}
        self.sink = None
        self.dev = None
        self.written = 0
        self.clock = QElapsedTimer()
        self.timer = QTimer(self)
        self.timer.setInterval(15)
        self.timer.timeout.connect(self._tick)

    # ------------------------------------------------------------ public api
    def set_clips(self, clips: List[Clip]):
        self.stop()
        self.clips = [c for c in clips if c.start is not None]

    @property
    def end(self) -> float:
        return max((c.end for c in self.clips), default=0.0)

    def toggle(self):
        self.pause() if self.playing else self.play()

    def play(self, at: Optional[float] = None):
        if not self.clips:
            return
        if at is not None:
            self.pos = at
        if self.pos >= self.end - 0.05:
            self.pos = 0.0
        self._close_streams()
        self.t0 = self.pos
        self.written = 0
        self.playing = True
        self._schedule(self.pos)
        self._open_sink()
        self.clock.start()
        QTimer.singleShot(200, self._begin)   # let decoders spin up
        self.state.emit(True)

    def _begin(self):
        if not self.playing:
            return
        self.clock.restart()
        self.timer.start()

    def pause(self):
        if not self.playing:
            return
        self.pos = self._now()
        self.playing = False
        self.timer.stop()
        self._close_sink()
        self._close_streams()
        self.state.emit(False)
        self.position.emit(self.pos)

    def stop(self):
        self.pause()

    def seek(self, t: float):
        t = max(0.0, min(t, self.end))
        if self.playing:
            self.play(at=t)
        else:
            self.pos = t
            self.position.emit(t)
            self._still_frames(t)

    def set_muted(self, muted: Set[str]):
        self.muted = set(muted)

    # ------------------------------------------------------------ internals
    def _open_sink(self):
        self.sink = self.dev = None
        if not HAVE_AUDIO:
            return
        try:
            out = QMediaDevices.defaultAudioOutput()
            if out.isNull():
                self.message.emit("No sound output found – playing picture only.")
                return
            fmt = QAudioFormat()
            fmt.setSampleRate(SR)
            fmt.setChannelCount(CH)
            fmt.setSampleFormat(QAudioFormat.Int16)
            self.sink = QAudioSink(out, fmt, self)
            self.sink.setBufferSize(int(SR * CH * 2 * 0.25))
            self.dev = self.sink.start()
        except Exception as e:  # pragma: no cover
            self.sink = self.dev = None
            self.message.emit(f"Audio unavailable: {e}")

    def _close_sink(self):
        if self.sink is not None:
            try:
                self.sink.stop()
            except Exception:
                pass
        self.sink = self.dev = None

    def _close_streams(self):
        for s in list(self.astreams.values()) + list(self.vstreams.values()):
            s.close()
        self.astreams.clear()
        self.vstreams.clear()

    def _now(self) -> float:
        if not self.playing:
            return self.pos
        if self.sink is not None and self.dev is not None:
            queued = max(0, self.sink.bufferSize() - self.sink.bytesFree()) // (CH * 2)
            return self.t0 + max(0, self.written - queued) / SR
        return self.t0 + self.clock.elapsed() / 1000.0

    def _schedule(self, t: float):
        """Start decoders for clips under or just ahead of the playhead; close finished ones."""
        for i, c in enumerate(self.clips):
            active = c.start - LOOKAHEAD <= t < c.end
            if c.has_audio:
                if active and i not in self.astreams:
                    self.astreams[i] = AudioStream(c, max(0.0, t - c.start))
                elif not active and i in self.astreams:
                    self.astreams.pop(i).close()
            if c.has_video:
                if active and i not in self.vstreams:
                    self.vstreams[i] = VideoStream(c, max(0.0, t - c.start))
                elif not active and i in self.vstreams:
                    self.vstreams.pop(i).close()

    def mix(self, frame0: int, n: int) -> np.ndarray:
        """Mix all audible clips for timeline frames [frame0, frame0+n)."""
        out = np.zeros((n, CH), np.float32)
        voices = 0
        for i, s in self.astreams.items():
            c = s.clip
            cs = int(round(c.start * SR))
            k = frame0 - cs
            if k + n <= 0 or k >= int(c.media_duration * SR):
                continue
            block = s.read_at(max(0, k), n - max(0, -k))
            if c.camera in self.muted:
                continue
            out[max(0, -k):] += block
            voices += 1
        if voices > 1:
            out *= 1.0 / np.sqrt(voices)
        return out

    def _tick(self):
        if not self.playing:
            return
        if self.dev is not None:
            free = self.sink.bytesFree() // (CH * 2)
            if free > 256:
                frame0 = int(round(self.t0 * SR)) + self.written
                self._schedule(frame0 / SR)
                pcm = np.clip(self.mix(frame0, free) * 32767, -32768, 32767).astype(np.int16)
                self.dev.write(pcm.tobytes())
                self.written += free
        else:
            now = self._now()
            frame0 = int(round(self.t0 * SR)) + self.written
            target = int(round(now * SR))
            if target > frame0:          # keep decoders draining even without a sound card
                self._schedule(now)
                self.mix(frame0, target - frame0)
                self.written += target - frame0
        now = self._now()
        self._schedule(now)
        self.pos = now
        self.position.emit(now)
        self.frames.emit(self._frames(now))
        if now >= self.end:
            self.pause()
            self.pos = self.end

    def _frames(self, t: float) -> dict:
        out = {}
        for c in self.clips:
            if c.has_video:
                out.setdefault(c.camera, (None, ""))
        for i, s in self.vstreams.items():
            c = s.clip
            if c.start <= t < c.end:
                out[c.camera] = (s.frame_at(t - c.start), c.name)
        return out

    def _still_frames(self, t: float):
        """Grab one frame per camera at time t (used when seeking while paused)."""
        def work():
            res = {}
            for c in self.clips:
                if not c.has_video:
                    continue
                res.setdefault(c.camera, (None, ""))
                if c.start <= t < c.end:
                    img = grab_frame(c, t - c.start)
                    res[c.camera] = (img, c.name)
            self.frames.emit(res)
        threading.Thread(target=work, daemon=True).start()


def grab_frame(c: Clip, t: float) -> Optional[QImage]:
    h = VIDEO_H
    w = int(round(c.width * h / max(1, c.height) / 2)) * 2 if c.width else 480
    try:
        p = subprocess.run([ffmpeg(), "-nostdin", "-v", "error", "-ss", f"{max(0.0, t):.4f}",
                            "-i", c.path, "-map", "0:v:0", "-frames:v", "1", "-vf", f"scale={w}:{h}",
                            "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, timeout=10)
    except Exception:
        return None
    if len(p.stdout) < w * h * 3:
        return None
    return QImage(p.stdout[: w * h * 3], w, h, w * 3, QImage.Format_RGB888).copy()
