"""DZync – desktop window (PySide6) with Apple-style light and dark themes."""
from __future__ import annotations

import os
import subprocess
import sys
import traceback
from typing import Callable, List

import numpy as np

from PySide6.QtCore import (Property, QEasingCurve, QObject, QPointF, QPropertyAnimation, QTimer, QUrl,
                            QRectF, QSettings, QSize, Qt, QThread, Signal)
from PySide6.QtGui import (QAction, QColor, QDesktopServices, QFont, QGuiApplication, QIcon, QLinearGradient,
                           QPainter, QPainterPath, QPen, QPixmap, QPolygonF)
from PySide6.QtWidgets import (QAbstractButton, QAbstractItemView, QApplication, QButtonGroup,
                               QComboBox, QFileDialog, QFrame, QGraphicsDropShadowEffect,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QDialog, QDoubleSpinBox, QGridLayout,
                               QSizePolicy, QStackedWidget, QStyledItemDelegate, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from . import theme
from .player import TimelinePlayer
from . import autoedit
from . import __version__, updater
from .core import render_pending_drift
from .core import Cancelled, Clip, SyncEngine, collect_media, guess_cameras, probe
from .export import (STANDARD_RATES, export_csv, export_premiere_xml, pick_sequence_rate,
                     render_replaced_audio, seconds_to_tc)

APP_NAME = "DZync"


# =========================================================================== worker
class Worker(QObject):
    log = Signal(str)
    progress = Signal(int, int, str)
    done = Signal(bool, str, object)

    def __init__(self, fn: Callable, *args):
        super().__init__()
        self.fn, self.args = fn, args
        self.cancelled = False

    def run(self):
        try:
            self.done.emit(True, "", self.fn(self, *self.args))
        except Cancelled:
            self.done.emit(False, "Cancelled.", None)
        except Exception as e:
            self.log.emit(traceback.format_exc())
            self.done.emit(False, str(e), None)


# =========================================================================== widgets
def card(shadow: bool = True) -> QFrame:
    f = QFrame()
    f.setObjectName("Card")
    f._wants_shadow = shadow
    return f


def label(text: str, name: str) -> QLabel:
    lb = QLabel(text)
    lb.setObjectName(name)
    return lb


def separator() -> QFrame:
    s = QFrame()
    s.setObjectName("Separator")
    return s


class Toggle(QAbstractButton):
    """iOS / macOS style switch."""

    def __init__(self, checked: bool = False):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.PointingHandCursor)
        self._pos = 1.0 if checked else 0.0
        self._anim = QPropertyAnimation(self, b"knob", self)
        self._anim.setDuration(160)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self.toggled.connect(self._animate)

    def sizeHint(self):
        return QSize(40, 24)

    def _animate(self, on: bool):
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()

    def _get(self):
        return self._pos

    def _set(self, v):
        self._pos = v
        self.update()

    knob = Property(float, _get, _set)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(0, 0, 40, 24).translated((self.width() - 40) / 2, (self.height() - 24) / 2)
        off, on = theme.c("trackOff"), theme.c("green")
        mix = QColor(int(off.red() + (on.red() - off.red()) * self._pos),
                     int(off.green() + (on.green() - off.green()) * self._pos),
                     int(off.blue() + (on.blue() - off.blue()) * self._pos))
        if not self.isEnabled():
            mix.setAlpha(110)
        p.setPen(Qt.NoPen)
        p.setBrush(mix)
        p.drawRoundedRect(r, 12, 12)
        x = r.left() + 2 + self._pos * 16
        p.setBrush(QColor(0, 0, 0, 35))
        p.drawEllipse(QRectF(x, r.top() + 2.6, 20, 20))
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QRectF(x, r.top() + 2, 20, 20))


class Segmented(QFrame):
    changed = Signal(str)

    def __init__(self, options: List[str], current: str):
        super().__init__()
        self.setObjectName("Segmented")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        for o in options:
            b = QPushButton(o)
            b.setObjectName("Seg")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setChecked(o == current)
            self.group.addButton(b)
            lay.addWidget(b)
            b.clicked.connect(lambda _=False, o=o: self.changed.emit(o))


def asset_path(name: str) -> str:
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "assets", name)


class Logo(QWidget):
    """App mark: the DZync icon (falls back to a drawn mark if the file is missing)."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(44, 44)
        self.pix = QPixmap(asset_path("icon.png"))
        if not self.pix.isNull():   # drop the transparent margin of the macOS icon grid
            s = self.pix.width()
            m = int(s * 100 / 1024)
            self.pix = self.pix.copy(m, m, s - 2 * m, s - 2 * m)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        if not self.pix.isNull():
            p.drawPixmap(self.rect(), self.pix)
            return
        r = QRectF(1, 1, 38, 38)
        g = QLinearGradient(r.topLeft(), r.bottomRight())
        g.setColorAt(0, QColor("#0A84FF"))
        g.setColorAt(1, QColor("#5E5CE6"))
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawRoundedRect(r, 10, 10)
        p.setPen(QPen(QColor(255, 255, 255, 235), 2.2, Qt.SolidLine, Qt.RoundCap))
        heights = [5, 11, 17, 9, 14, 6]
        for row, y in enumerate((13, 20, 27)):
            for i, h in enumerate(heights):
                hh = h * (0.45 if row != 1 else 0.6)
                x = 10 + i * 4
                p.drawLine(QPointF(x, y - hh / 2), QPointF(x, y + hh / 2))


class DropZone(QWidget):
    clicked = Signal()

    def __init__(self):
        super().__init__()
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(220)

    def mouseReleaseEvent(self, e):
        self.clicked.emit()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(16, 12, -16, -16)
        pen = QPen(theme.c("fieldBorder"), 1.5, Qt.DashLine)
        pen.setDashPattern([4, 4])
        p.setPen(pen)
        p.setBrush(theme.c("card2"))
        p.drawRoundedRect(r, 12, 12)
        cx, cy = r.center().x(), r.center().y() - 26
        p.setPen(Qt.NoPen)
        acc = theme.c("accent")
        soft = QColor(acc)
        soft.setAlpha(28)
        p.setBrush(soft)
        p.drawEllipse(QPointF(cx, cy), 28, 28)
        p.setPen(QPen(acc, 2.4, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(cx, cy - 10), QPointF(cx, cy + 10))
        p.drawLine(QPointF(cx - 10, cy), QPointF(cx + 10, cy))
        f = QFont(self.font())
        f.setPixelSize(15)
        f.setWeight(QFont.DemiBold)
        p.setFont(f)
        p.setPen(theme.c("text"))
        p.drawText(QRectF(r.left(), cy + 38, r.width(), 22), Qt.AlignCenter,
                   "Drop camera and audio files here")
        f.setPixelSize(12)
        f.setWeight(QFont.Normal)
        p.setFont(f)
        p.setPen(theme.c("secondary"))
        p.drawText(QRectF(r.left(), cy + 62, r.width(), 20), Qt.AlignCenter,
                   "Folders work too. Use one folder per camera for automatic grouping.")


class StatusDelegate(QStyledItemDelegate):
    """Draws the Status column as a coloured pill."""

    def paint(self, p, opt, idx):
        super().paint(p, opt, idx)
        text = idx.data() or ""
        if not text:
            return
        key = idx.data(Qt.UserRole) or "secondary"
        col = theme.c(key)
        bg = QColor(col)
        bg.setAlpha(34)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        f = QFont(opt.font)
        f.setPixelSize(11)
        f.setWeight(QFont.DemiBold)
        p.setFont(f)
        w = p.fontMetrics().horizontalAdvance(text) + 22
        r = QRectF(opt.rect.left() + 8, opt.rect.center().y() - 10, w, 20)
        p.setPen(Qt.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(r, 10, 10)
        p.setBrush(col)
        p.drawEllipse(QPointF(r.left() + 9, r.center().y()), 3, 3)
        p.setPen(col)
        p.drawText(r.adjusted(15, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, text)
        p.restore()

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.text = ""



CAM_COLORS = ["#0A84FF", "#FF9F0A", "#BF5AF2", "#30D158", "#FF375F", "#64D2FF", "#FFD60A", "#AC8E68"]


def cam_color(cams: List[str], cam: str) -> QColor:
    return QColor(CAM_COLORS[cams.index(cam) % len(CAM_COLORS)] if cam in cams else "#8A8F98")


class TimelineView(QWidget):
    """One lane per camera / recorder; each clip drawn with its real audio waveform.

    Cmd/Ctrl + scroll (or the zoom buttons) zooms in time so you can check that
    waveform peaks line up across cameras and recorders."""

    LABEL_W, TOP, ROW_H, RIGHT = 118, 30, 50, 16
    seek = Signal(float)
    muteToggled = Signal(str)

    def __init__(self):
        super().__init__()
        self.clips: List[Clip] = []
        self.zoom = 1.0
        self.scroll = None          # set by the window (QScrollArea)
        self.playhead = None        # seconds, or None before syncing
        self.cuts = []              # Auto Edit result
        self.video_cams: List[str] = []
        self.muted = set()
        self._scrubbing = False
        self.setMinimumHeight(150)
        self.setCursor(Qt.IBeamCursor)

    EDIT_H = 34

    def _top(self) -> int:
        return self.TOP + (self.EDIT_H if self.cuts else 0)

    def set_cuts(self, cuts, video_cams):
        self.cuts = cuts or []
        self.video_cams = video_cams
        self.relayout()

    def _cams(self):
        cams = []
        for c in sorted(self._placed(), key=lambda c: (not c.has_video, c.camera)):
            if c.camera not in cams:
                cams.append(c.camera)
        return cams

    def mousePressEvent(self, e):
        if not self._placed():
            return
        x, y = e.position().x(), e.position().y()
        view = self.visibleRegion().boundingRect()
        if x < view.left() + self.LABEL_W:
            row = int((y - self._top()) // self.ROW_H)
            cams = self._cams()
            if 0 <= row < len(cams) and y >= self._top():
                self.muteToggled.emit(cams[row])
            return
        self._scrubbing = True
        self.seek.emit(max(0.0, (x - self.LABEL_W) / self._sx()))

    def mouseMoveEvent(self, e):
        if self._scrubbing:
            self.seek.emit(max(0.0, (e.position().x() - self.LABEL_W) / self._sx()))

    def mouseReleaseEvent(self, e):
        self._scrubbing = False

    def set_playhead(self, t):
        self.playhead = t
        self.update()

    def ensure_visible(self, t: float):
        if not self.scroll or self.zoom <= 1.0:
            return
        bar = self.scroll.horizontalScrollBar()
        x = self.LABEL_W + t * self._sx()
        vw = self._view_w()
        if x > bar.value() + vw - 40 or x < bar.value() + self.LABEL_W:
            bar.setValue(int(x - self.LABEL_W - 40))

    # ---------------------------------------------------------------- geometry
    def _placed(self):
        return [c for c in self.clips if c.start is not None]

    def _end(self) -> float:
        p = self._placed()
        return max((c.end for c in p), default=1.0) or 1.0

    def _view_w(self) -> int:
        return self.scroll.viewport().width() if self.scroll else self.width()

    def _sx(self) -> float:
        base = max(10, self._view_w() - self.LABEL_W - self.RIGHT)
        return base * self.zoom / self._end()

    def relayout(self):
        rows = len({c.camera for c in self._placed()})
        self.setMinimumHeight(max(150, self._top() + rows * self.ROW_H + 8))
        self.setMinimumWidth(int(self._view_w() * self.zoom))
        self.update()

    def set_clips(self, clips: List[Clip]):
        self.clips = clips
        self.relayout()

    def set_zoom(self, z: float, anchor_x: float = None):
        z = max(1.0, min(400.0, z))
        if not self.scroll:
            self.zoom = z
            self.relayout()
            return
        bar = self.scroll.horizontalScrollBar()
        if anchor_x is None:
            anchor_x = bar.value() + self._view_w() / 2
        t = (anchor_x - self.LABEL_W) / self._sx()
        offset = anchor_x - bar.value()
        self.zoom = z
        self.relayout()
        bar.setRange(0, max(0, self.minimumWidth() - self._view_w()))
        bar.setValue(int(self.LABEL_W + t * self._sx() - offset))

    def wheelEvent(self, e):
        if e.modifiers() & (Qt.ControlModifier | Qt.MetaModifier):
            step = 1.25 if e.angleDelta().y() > 0 else 0.8
            self.set_zoom(self.zoom * step, e.position().x())
            e.accept()
        else:
            e.ignore()

    # ---------------------------------------------------------------- painting
    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        placed = self._placed()
        f = QFont(self.font())
        f.setPixelSize(12)
        p.setFont(f)
        vis = ev.rect()
        if not placed:
            p.setPen(theme.c("tertiary"))
            p.drawText(self.visibleRegion().boundingRect(), Qt.AlignCenter,
                       "Your synced timeline will appear here")
            return
        cams = self._cams()
        L, top, rh = self.LABEL_W, self._top(), self.ROW_H
        end = self._end()
        sx = self._sx()
        view = self.visibleRegion().boundingRect()
        # ruler: pick a step that leaves ~90 px between ticks
        steps = [0.04, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600]
        step = next((st for st in steps if st * sx >= 90), 7200)
        f.setPixelSize(10)
        p.setFont(f)
        grid = QColor(theme.c("separator"))
        t = max(0.0, (view.left() - L) / sx // step * step)
        while t <= end + 1e-6:
            x = L + t * sx
            if x > view.right() + 2:
                break
            p.setPen(QPen(grid, 1))
            p.drawLine(QPointF(x, top - 6), QPointF(x, top + len(cams) * rh))
            p.setPen(theme.c("tertiary"))
            if step >= 1:
                txt = seconds_to_tc(t, 1)[:-3]
            else:
                txt = f"{seconds_to_tc(t, 1)[:-3]}.{int(round((t % 1) * 100)):02d}"
            p.drawText(QRectF(x + 4, 6, 90, 14), Qt.AlignLeft | Qt.AlignVCenter, txt)
            t += step
        for r, cam in enumerate(cams):
            y = top + r * rh
            p.setPen(Qt.NoPen)
            p.setBrush(theme.c("lane"))
            p.drawRoundedRect(QRectF(L, y + 3, max(0, end * sx), rh - 6), 7, 7)
            f.setPixelSize(11)
            f.setWeight(QFont.DemiBold)
            p.setFont(f)
            for c in placed:
                if c.camera != cam:
                    continue
                rect = QRectF(L + c.start * sx, y + 5, max(3, c.media_duration * sx), rh - 10)
                if rect.right() < view.left() or rect.left() > view.right():
                    continue
                col = theme.c("greenBar" if c.has_video else "audioBar") if c.synced else theme.c("red")
                path = QPainterPath()
                path.addRoundedRect(rect, 6, 6)
                g = QLinearGradient(rect.topLeft(), rect.bottomLeft())
                g.setColorAt(0, col.lighter(108))
                g.setColorAt(1, col.darker(108))
                p.fillPath(path, g)
                p.save()
                p.setClipPath(path)
                self._draw_wave(p, c, rect, view)
                p.restore()
                if rect.width() > 60:
                    tag = QRectF(rect.left() + 6, rect.top() + 3, 0, 14)
                    name = p.fontMetrics().elidedText(c.name, Qt.ElideRight, int(min(rect.width(), 260)) - 16)
                    tag.setWidth(p.fontMetrics().horizontalAdvance(name) + 10)
                    left = max(tag.left(), view.left() + L + 4)
                    if left + tag.width() < rect.right() - 2:
                        tag.moveLeft(left)
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(0, 0, 0, 70))
                    p.drawRoundedRect(tag, 4, 4)
                    p.setPen(QColor(255, 255, 255, 245))
                    p.drawText(tag, Qt.AlignCenter, name)
        # auto edit row
        if self.cuts:
            ey = self.TOP + 2
            f.setPixelSize(10)
            f.setWeight(QFont.DemiBold)
            p.setFont(f)
            for k in self.cuts:
                x0, x1 = L + k.start * sx, L + k.end * sx
                if x1 < view.left() or x0 > view.right():
                    continue
                r = QRectF(x0 + 0.5, ey, max(1.0, x1 - x0 - 1), self.EDIT_H - 10)
                col = cam_color(self.video_cams, k.camera)
                p.setPen(Qt.NoPen)
                p.setBrush(col)
                p.drawRoundedRect(r, 4, 4)
                if r.width() > 34:
                    p.setPen(QColor(255, 255, 255, 240))
                    p.drawText(r.adjusted(5, 0, -3, 0), Qt.AlignVCenter | Qt.AlignLeft,
                               p.fontMetrics().elidedText(k.camera, Qt.ElideRight, int(r.width()) - 8))
        # playhead
        if self.playhead is not None:
            px = L + self.playhead * sx
            acc = theme.c("accent")
            p.setPen(QPen(acc, 2))
            ptop = self.TOP
            p.drawLine(QPointF(px, ptop - 8), QPointF(px, top + len(cams) * rh))
            p.setPen(Qt.NoPen)
            p.setBrush(acc)
            p.drawPolygon(QPolygonF([QPointF(px - 6, ptop - 14), QPointF(px + 6, ptop - 14),
                                     QPointF(px, ptop - 6)]))
        # sticky lane labels on the left edge of the visible area
        lx = view.left()
        p.setPen(Qt.NoPen)
        p.setBrush(theme.c("card"))
        p.drawRect(QRectF(lx, top - 2, L - 6, len(cams) * rh + 4))
        if self.cuts:
            p.drawRect(QRectF(lx, self.TOP - 2, L - 6, self.EDIT_H))
            f.setPixelSize(12)
            f.setWeight(QFont.DemiBold)
            p.setFont(f)
            p.setPen(theme.c("accent"))
            p.drawText(QRectF(lx + 8, self.TOP, L - 14, self.EDIT_H - 8), Qt.AlignVCenter | Qt.AlignLeft,
                       "✂  Edit")
        f.setPixelSize(12)
        f.setWeight(QFont.Medium)
        p.setFont(f)
        p.setPen(theme.c("secondary"))
        for r, cam in enumerate(cams):
            y = top + r * rh
            muted = cam in self.muted
            col = theme.c("tertiary") if muted else theme.c("secondary")
            self._speaker(p, QPointF(lx + 8, y + rh / 2), col, muted)
            p.setPen(col)
            p.drawText(QRectF(lx + 24, y, L - 30, rh), Qt.AlignVCenter | Qt.AlignLeft,
                       p.fontMetrics().elidedText(cam, Qt.ElideRight, L - 32))

    @staticmethod
    def _speaker(p: QPainter, c: QPointF, col: QColor, muted: bool):
        p.save()
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        x, y = c.x(), c.y()
        p.drawPolygon(QPolygonF([QPointF(x - 5, y - 2.5), QPointF(x - 2, y - 2.5), QPointF(x + 2, y - 6),
                                 QPointF(x + 2, y + 6), QPointF(x - 2, y + 2.5), QPointF(x - 5, y + 2.5)]))
        p.setPen(QPen(col, 1.4, Qt.SolidLine, Qt.RoundCap))
        p.setBrush(Qt.NoBrush)
        if muted:
            p.drawLine(QPointF(x + 5, y - 3), QPointF(x + 10, y + 3))
            p.drawLine(QPointF(x + 10, y - 3), QPointF(x + 5, y + 3))
        else:
            p.drawArc(QRectF(x - 1, y - 4, 8, 8), -60 * 16, 120 * 16)
            p.drawArc(QRectF(x - 2, y - 7, 14, 14), -60 * 16, 120 * 16)
        p.restore()

    def _draw_wave(self, p: QPainter, c: Clip, rect: QRectF, view):
        w = c.wave
        if w is None or len(w) < 2:
            return
        x0 = int(max(rect.left(), view.left()))
        x1 = int(min(rect.right(), view.right() + 1))
        if x1 - x0 < 2:
            return
        n = len(w)
        per_px = n / rect.width()
        cols = np.arange(x0, x1 + 1, dtype=np.float64)
        edges = np.clip(((cols - rect.left()) * per_px).astype(np.int64), 0, n - 1)
        amps = np.maximum.reduceat(w, edges[:-1]) if per_px > 1 else w[edges[:-1]]
        cy = rect.center().y()
        half = rect.height() / 2 - 3
        top_pts = [QPointF(x0 + i, cy - a * half) for i, a in enumerate(amps)]
        bot_pts = [QPointF(x0 + i, cy + a * half) for i, a in reversed(list(enumerate(amps)))]
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 205))
        p.drawPolygon(QPolygonF(top_pts + bot_pts))
        p.setPen(QPen(QColor(255, 255, 255, 90), 1))
        p.drawLine(QPointF(x0, cy), QPointF(x1, cy))


class PreviewView(QWidget):
    """Multicam monitor: one tile per camera showing the frame under the playhead."""

    def __init__(self):
        super().__init__()
        self.cams: List[str] = []
        self.frames = {}
        self.setMinimumHeight(220)

    def set_cameras(self, cams: List[str]):
        self.cams = cams
        self.frames = {c: (None, "") for c in cams}
        self.update()

    def set_live(self, cam):
        if cam != getattr(self, "live", None):
            self.live = cam
            self.update()

    def set_frames(self, frames: dict):
        for cam, v in frames.items():
            if cam not in self.frames or v[0] is not None or not v[1]:
                self.frames[cam] = v
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        r = QRectF(self.rect()).adjusted(2, 4, -2, -4)
        f = QFont(self.font())
        if not self.cams:
            f.setPixelSize(13)
            p.setFont(f)
            p.setPen(theme.c("tertiary"))
            p.drawText(r, Qt.AlignCenter, "Sync your clips, then press Play to preview every camera here")
            return
        n = len(self.cams)
        cols = 1 if n == 1 else 2 if n <= 4 else 3
        rows = (n + cols - 1) // cols
        gap = 10
        tw = (r.width() - gap * (cols - 1)) / cols
        th = (r.height() - gap * (rows - 1)) / rows
        tw, th = min(tw, th * 16 / 9), min(th, tw * 9 / 16)
        total_w = tw * cols + gap * (cols - 1)
        x0 = r.left() + (r.width() - total_w) / 2
        for i, cam in enumerate(self.cams):
            tile = QRectF(x0 + (i % cols) * (tw + gap), r.top() + (i // cols) * (th + gap), tw, th)
            path = QPainterPath()
            path.addRoundedRect(tile, 10, 10)
            p.fillPath(path, QColor("#000000"))
            img, name = self.frames.get(cam, (None, ""))
            p.save()
            p.setClipPath(path)
            if img is not None and not img.isNull():
                s = min(tile.width() / img.width(), tile.height() / img.height())
                w, h = img.width() * s, img.height() * s
                p.drawImage(QRectF(tile.center().x() - w / 2, tile.center().y() - h / 2, w, h), img)
            else:
                f.setPixelSize(12)
                p.setFont(f)
                p.setPen(QColor(255, 255, 255, 110))
                p.drawText(tile, Qt.AlignCenter, "No clip at this point" if not name else "Loading…")
            p.restore()
            f.setPixelSize(11)
            f.setWeight(QFont.DemiBold)
            p.setFont(f)
            text = cam + (f"  ·  {name}" if name else "")
            text = p.fontMetrics().elidedText(text, Qt.ElideRight, int(tile.width()) - 30)
            pill = QRectF(tile.left() + 8, tile.bottom() - 28, p.fontMetrics().horizontalAdvance(text) + 16, 20)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 150))
            p.drawRoundedRect(pill, 6, 6)
            p.setPen(QColor(255, 255, 255, 235))
            p.drawText(pill, Qt.AlignCenter, text)
            if getattr(self, "live", None) == cam:
                p.setPen(QPen(QColor("#FF453A"), 3))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(tile.adjusted(1.5, 1.5, -1.5, -1.5), 9, 9)
                badge = QRectF(tile.right() - 52, tile.top() + 8, 44, 18)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#FF453A"))
                p.drawRoundedRect(badge, 5, 5)
                p.setPen(QColor("#FFFFFF"))
                p.drawText(badge, Qt.AlignCenter, "LIVE")


class AutoEditDialog(QDialog):
    """Pick each speaker's mic and the camera that shows them, plus a wide shot."""

    def __init__(self, parent, sources, cams, settings, has_edit=False):
        super().__init__(parent)
        self.setWindowTitle("Auto Multicam Edit")
        self.setObjectName("Root")
        self.setMinimumWidth(560)
        self.removed = False
        self.sources, self.cams, self.settings = sources, cams, settings
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(10)
        lay.addWidget(label("Auto Multicam Edit", "CardTitle"))
        cap = label("DZync cuts to whoever is talking. Turn on each speaker's mic and choose the camera "
                    "that shows them. Mics can be recorder tracks or channels.", "Caption")
        cap.setWordWrap(True)
        lay.addWidget(cap)

        card_ = QFrame()
        card_.setObjectName("Card")
        grid = QGridLayout(card_)
        grid.setContentsMargins(16, 12, 16, 12)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)
        grid.addWidget(label("Use", "Caption"), 0, 0)
        grid.addWidget(label("Speaker mic", "Caption"), 0, 1)
        grid.addWidget(label("Camera on this speaker", "Caption"), 0, 2)
        has_rec = any(s.is_recorder for s in sources)
        wide_guess = next((c for c in cams if "wide" in c.lower()), None)
        close_cams = [c for c in cams if c != wide_guess]
        saved = settings.value("autoedit/map", {}) or {}
        self.rows = []
        n_on = 0
        for r, src in enumerate(sources, 1):
            on = src.is_recorder if has_rec else True
            tg = Toggle(on)
            combo = QComboBox()
            combo.addItems(["—"] + cams)
            guess = saved.get(src.label) if isinstance(saved, dict) else None
            if guess not in cams:
                guess = close_cams[n_on % len(close_cams)] if (on and close_cams) else None
            if guess:
                combo.setCurrentText(guess)
            n_on += on
            name = label(src.label + ("" if src.is_recorder else "  (camera audio)"), "RowTitle")
            grid.addWidget(tg, r, 0)
            grid.addWidget(name, r, 1)
            grid.addWidget(combo, r, 2)
            self.rows.append((src, tg, combo))
        lay.addWidget(card_)

        opts = QFrame()
        opts.setObjectName("Card")
        og = QGridLayout(opts)
        og.setContentsMargins(16, 12, 16, 12)
        og.setHorizontalSpacing(14)
        og.addWidget(label("Wide shot", "RowTitle"), 0, 0)
        self.cmb_wide = QComboBox()
        self.cmb_wide.addItems(["None"] + cams)
        saved_wide = settings.value("autoedit/wide", "")
        self.cmb_wide.setCurrentText(saved_wide if saved_wide in cams else (wide_guess or "None"))
        og.addWidget(self.cmb_wide, 0, 1)
        og.addWidget(label("Used when two or more people talk at once", "Caption"), 0, 2)
        og.addWidget(label("Shortest shot", "RowTitle"), 1, 0)
        self.spin_min = QDoubleSpinBox()
        self.spin_min.setRange(0.5, 10.0)
        self.spin_min.setSingleStep(0.5)
        self.spin_min.setSuffix(" s")
        self.spin_min.setValue(float(settings.value("autoedit/min", 2.0)))
        og.addWidget(self.spin_min, 1, 1)
        og.addWidget(label("No cut stays on screen shorter than this", "Caption"), 1, 2)
        lay.addWidget(opts)

        btns = QHBoxLayout()
        if has_edit:
            rm = QPushButton("Remove Edit")
            rm.setObjectName("Link")
            rm.clicked.connect(self._remove)
            btns.addWidget(rm)
        btns.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("Create Edit")
        ok.setObjectName("Primary")
        ok.setDefault(True)
        ok.clicked.connect(self._accept)
        btns.addWidget(cancel)
        btns.addWidget(ok)
        lay.addLayout(btns)

    def _remove(self):
        self.removed = True
        self.reject()

    def result_values(self):
        mapping = {src.label: combo.currentText() for src, tg, combo in self.rows
                   if tg.isChecked() and combo.currentText() in self.cams}
        wide = self.cmb_wide.currentText() if self.cmb_wide.currentText() in self.cams else None
        return mapping, wide, float(self.spin_min.value())

    def _accept(self):
        mapping, wide, mn = self.result_values()
        if not mapping:
            QMessageBox.information(self, "Auto Multicam Edit",
                                    "Turn on at least one speaker mic and choose its camera.")
            return
        self.settings.setValue("autoedit/map", {src.label: combo.currentText() for src, tg, combo in self.rows})
        self.settings.setValue("autoedit/wide", wide or "")
        self.settings.setValue("autoedit/min", mn)
        self.accept()


# =========================================================================== window
COLS = ["File", "Camera", "Type", "Duration", "FPS", "Status", "Timeline start", "Score", "Drift"]


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1320, 840)
        self.setMinimumSize(1080, 700)
        self.setAcceptDrops(True)
        self.settings = QSettings("DZync", "DZync")
        self.clips: List[Clip] = []
        self.thread = None
        self.worker = None
        self._on_done = None
        self.synced = False
        self._building = False
        self.cards: List[QFrame] = []

        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(24, 18, 24, 20)
        outer.setSpacing(16)

        # ---------------- header
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(Logo())
        titles = QVBoxLayout()
        titles.setSpacing(0)
        titles.addWidget(label("DZync", "AppTitle"))
        titles.addWidget(label(f"Audio-based multicam sync for Premiere Pro  ·  v{__version__}", "AppSubtitle"))
        head.addLayout(titles)
        head.addStretch(1)
        self.btn_update = QPushButton("")
        self.btn_update.setObjectName("UpdatePill")
        self.btn_update.setCursor(Qt.PointingHandCursor)
        self.btn_update.setVisible(False)
        self.btn_update.clicked.connect(lambda: self._offer_update(self._latest))
        head.addWidget(self.btn_update)
        self.btn_check = QPushButton("Check for Updates")
        self.btn_check.setObjectName("Link")
        self.btn_check.setCursor(Qt.PointingHandCursor)
        self.btn_check.setToolTip(f"You have DZync {__version__}")
        self.btn_check.clicked.connect(lambda: self.check_updates(silent=False))
        head.addWidget(self.btn_check)
        head.addSpacing(10)
        self.mode = self.settings.value("appearance", "System")
        self.seg = Segmented(["System", "Light", "Dark"], self.mode)
        self.seg.changed.connect(self._set_mode)
        head.addWidget(label("Appearance", "Caption"))
        head.addWidget(self.seg)
        outer.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(16)
        outer.addLayout(body, 1)

        # ---------------- left column
        left = QVBoxLayout()
        left.setSpacing(16)
        body.addLayout(left, 1)

        media = self._card()
        ml = QVBoxLayout(media)
        ml.setContentsMargins(18, 16, 18, 12)
        ml.setSpacing(10)
        mh = QHBoxLayout()
        tl = QVBoxLayout()
        tl.setSpacing(1)
        tl.addWidget(label("Media", "CardTitle"))
        self.lbl_count = label("No clips yet", "Caption")
        tl.addWidget(self.lbl_count)
        mh.addLayout(tl)
        mh.addSpacing(14)
        self.view_seg = Segmented(["Clips", "Preview"], "Clips")
        self.view_seg.changed.connect(self._show_view)
        mh.addWidget(self.view_seg, 0, Qt.AlignVCenter)
        mh.addStretch(1)
        self.btn_files = QPushButton("＋  Add Files")
        self.btn_folder = QPushButton("Add Folder")
        self.btn_guess = QPushButton("Auto-detect")
        self.btn_guess.setToolTip("Group clips into cameras automatically")
        self.btn_remove = QPushButton("Remove")
        self.btn_clear = QPushButton("Clear")
        for b in (self.btn_files, self.btn_folder, self.btn_guess, self.btn_remove, self.btn_clear):
            b.setCursor(Qt.PointingHandCursor)
            mh.addWidget(b)
        ml.addLayout(mh)

        self.stack = QStackedWidget()
        self.drop = DropZone()
        self.drop.clicked.connect(self._add_files)
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setShowGrid(False)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for i in range(1, len(COLS)):
            self.table.horizontalHeader().setSectionResizeMode(i, QHeaderView.ResizeToContents)
        self.table.setItemDelegateForColumn(5, StatusDelegate(self.table))
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Fixed)
        self.table.setColumnWidth(5, 172)
        self.table.itemChanged.connect(self._item_changed)
        self.preview = PreviewView()
        self.stack.addWidget(self.drop)
        self.stack.addWidget(self.table)
        self.stack.addWidget(self.preview)
        ml.addWidget(self.stack, 1)
        left.addWidget(media, 3)

        tlc = self._card()
        tll = QVBoxLayout(tlc)
        tll.setContentsMargins(18, 16, 18, 14)
        tll.setSpacing(8)
        th = QHBoxLayout()
        th.addWidget(label("Timeline", "CardTitle"))
        th.addSpacing(14)
        self.btn_home = QPushButton("⏮")
        self.btn_play = QPushButton("")
        self.btn_play.setIcon(self._transport_icon("play"))
        self.btn_play.setIconSize(QSize(16, 16))
        self.btn_home.setObjectName("Transport")
        self.btn_play.setObjectName("Play")
        self.btn_home.setToolTip("Go to start")
        self.btn_play.setToolTip("Play / pause (space)")
        for b in (self.btn_home, self.btn_play):
            b.setCursor(Qt.PointingHandCursor)
            th.addWidget(b)
        self.lbl_time = label("00:00:00:00", "Timecode")
        th.addWidget(self.lbl_time)
        th.addSpacing(14)
        self.btn_auto = QPushButton("✂  Auto Edit")
        self.btn_auto.setObjectName("AutoEdit")
        self.btn_auto.setCursor(Qt.PointingHandCursor)
        self.btn_auto.setToolTip("Cut between cameras automatically based on who is talking")
        self.btn_auto.setEnabled(False)
        th.addWidget(self.btn_auto)
        th.addSpacing(10)
        self.btn_zout = QPushButton("−")
        self.btn_fit = QPushButton("Fit")
        self.btn_zin = QPushButton("+")
        for b, tip in ((self.btn_zout, "Zoom out"), (self.btn_fit, "Show the whole timeline"),
                       (self.btn_zin, "Zoom in (or ⌘ + scroll)")):
            b.setObjectName("Zoom")
            b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor)
            th.addWidget(b)
        th.addStretch(1)
        self.legend = QHBoxLayout()
        self.legend.setSpacing(14)
        self._legend_labels = []
        for key, text in (("greenBar", "Video synced"), ("audioBar", "Audio synced"), ("red", "Not synced")):
            lb = label("", "Legend")
            lb._key, lb._text = key, text
            self._legend_labels.append(lb)
            self.legend.addWidget(lb)
        th.addLayout(self.legend)
        tll.addLayout(th)
        self.timeline = TimelineView()
        self.tl_scroll = QScrollArea()
        self.tl_scroll.setObjectName("TimelineScroll")
        self.tl_scroll.setWidgetResizable(True)
        self.tl_scroll.setFrameShape(QFrame.NoFrame)
        self.tl_scroll.setWidget(self.timeline)
        self.timeline.scroll = self.tl_scroll
        tll.addWidget(self.tl_scroll, 1)
        self.btn_zin.clicked.connect(lambda: self.timeline.set_zoom(self.timeline.zoom * 1.6))
        self.btn_zout.clicked.connect(lambda: self.timeline.set_zoom(self.timeline.zoom / 1.6))
        self.btn_fit.clicked.connect(lambda: self.timeline.set_zoom(1.0))

        # player
        self.player = TimelinePlayer(self)
        self.player.position.connect(self._on_position)
        self.player.frames.connect(self.preview.set_frames)
        self.player.state.connect(self._on_play_state)
        self.player.message.connect(self.log)
        self.timeline.seek.connect(self.player.seek)
        self.timeline.muteToggled.connect(self._toggle_mute)
        self.btn_play.clicked.connect(self._play_pause)
        self.btn_auto.clicked.connect(self._auto_edit_dialog)
        self.auto_edit = None
        self.btn_home.clicked.connect(lambda: self.player.seek(0.0))
        self._set_transport_enabled(False)
        left.addWidget(tlc, 2)

        # ---------------- right column (inspector)
        right = QVBoxLayout()
        right.setSpacing(16)
        side = QWidget()
        side.setFixedWidth(360)
        side.setLayout(right)
        right.setContentsMargins(0, 0, 0, 0)
        body.addWidget(side)

        sc = self._card()
        sl = QVBoxLayout(sc)
        sl.setContentsMargins(18, 16, 18, 10)
        sl.setSpacing(0)
        sl.addWidget(label("Sync Options", "CardTitle"))
        sl.addSpacing(8)
        self.tg_drift = Toggle(True)
        self.tg_replace = Toggle(True)
        self.tg_render = Toggle(False)
        rows = [
            (self.tg_drift, "Correct drift", "Re-time long recorder files that slowly slip"),
            (self.tg_replace, "Replace camera audio", "Use recorder audio, mute camera audio"),
            (self.tg_render, "Render new clips", "Write .mov files with recorder audio embedded"),
        ]
        for n, (tg, t, cap) in enumerate(rows):
            if n:
                sl.addWidget(separator())
            row = QHBoxLayout()
            row.setContentsMargins(0, 10, 0, 10)
            txt = QVBoxLayout()
            txt.setSpacing(2)
            txt.addWidget(label(t, "RowTitle"))
            cl = label(cap, "Caption")
            cl.setWordWrap(True)
            txt.addWidget(cl)
            row.addLayout(txt, 1)
            row.addWidget(tg, 0, Qt.AlignVCenter)
            sl.addLayout(row)
        self.tg_replace.toggled.connect(self.tg_render.setEnabled)
        right.addWidget(sc)

        qc = self._card()
        ql = QVBoxLayout(qc)
        ql.setContentsMargins(18, 16, 18, 16)
        ql.setSpacing(6)
        ql.addWidget(label("Sequence", "CardTitle"))
        ql.addSpacing(4)
        ql.addWidget(label("Frame rate", "Caption"))
        self.cmb_fps = QComboBox()
        self.cmb_fps.addItems(["Auto"] + [f"{r[0]} fps" for r in STANDARD_RATES])
        self.cmb_fps.setCursor(Qt.PointingHandCursor)
        ql.addWidget(self.cmb_fps)
        ql.addSpacing(4)
        ql.addWidget(label("Name", "Caption"))
        self.txt_name = QLineEdit("Synced Multicam")
        ql.addWidget(self.txt_name)
        ql.addSpacing(4)
        oh = QHBoxLayout()
        oh.addWidget(label("Output folder", "Caption"))
        oh.addStretch(1)
        btn_out = QPushButton("Choose…")
        btn_out.setObjectName("Link")
        btn_out.setCursor(Qt.PointingHandCursor)
        btn_out.clicked.connect(self._choose_out)
        oh.addWidget(btn_out)
        ql.addLayout(oh)
        self.txt_out = QLineEdit(self.settings.value("output", os.path.expanduser("~/Desktop/DZync")))
        ql.addWidget(self.txt_out)
        right.addWidget(qc)

        ac = self._card()
        al = QVBoxLayout(ac)
        al.setContentsMargins(18, 16, 18, 16)
        al.setSpacing(8)
        al.addWidget(label("Activity", "CardTitle"))
        self.logbox = QPlainTextEdit()
        self.logbox.setObjectName("Log")
        self.logbox.setReadOnly(True)
        self.logbox.setPlaceholderText("Sync results and messages show up here.")
        al.addWidget(self.logbox, 1)
        right.addWidget(ac, 1)

        # actions
        act = QVBoxLayout()
        act.setSpacing(8)
        srow = QHBoxLayout()
        self.lbl_status = label("Ready", "StatusText")
        srow.addWidget(self.lbl_status, 1)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setObjectName("Link")
        self.btn_cancel.setVisible(False)
        srow.addWidget(self.btn_cancel)
        act.addLayout(srow)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        act.addWidget(self.progress)
        brow = QHBoxLayout()
        brow.setSpacing(10)
        self.btn_sync = QPushButton("Sync")
        self.btn_sync.setObjectName("Secondary")
        self.btn_export = QPushButton("Export to Premiere")
        self.btn_export.setObjectName("Primary")
        self.btn_export.setEnabled(False)
        for b in (self.btn_sync, self.btn_export):
            b.setCursor(Qt.PointingHandCursor)
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        brow.addWidget(self.btn_sync, 2)
        brow.addWidget(self.btn_export, 3)
        act.addLayout(brow)
        right.addLayout(act)

        self.btn_files.clicked.connect(self._add_files)
        self.btn_folder.clicked.connect(self._add_folder)
        self.btn_remove.clicked.connect(self._remove)
        self.btn_clear.clicked.connect(self._clear)
        self.btn_guess.clicked.connect(self._guess)
        self.btn_sync.clicked.connect(self._sync)
        self.btn_export.clicked.connect(self._export)
        self.btn_cancel.clicked.connect(self._cancel)

        self._latest = None
        upd_act = QAction("Check for Updates…", self)
        upd_act.setMenuRole(QAction.ApplicationSpecificRole)
        upd_act.triggered.connect(lambda: self.check_updates(silent=False))
        self.menuBar().addMenu("Help").addAction(upd_act)
        QTimer.singleShot(2500, lambda: self.check_updates(silent=True))

        quit_act = QAction("Quit", self)
        quit_act.setShortcut("Ctrl+Q")
        quit_act.triggered.connect(self.close)
        self.addAction(quit_act)

        hints = QGuiApplication.styleHints()
        if hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(lambda *_: self.mode == "System" and self.apply_theme())
        self.apply_theme()
        self._refresh()

    # ------------------------------------------------------------- theme
    def _card(self) -> QFrame:
        f = card()
        self.cards.append(f)
        return f

    @staticmethod
    def system_is_dark() -> bool:
        hints = QGuiApplication.styleHints()
        try:
            return hints.colorScheme() == Qt.ColorScheme.Dark
        except AttributeError:
            return False

    def _set_mode(self, mode: str):
        self.mode = mode
        for b in self.seg.group.buttons():
            b.setChecked(b.text() == mode)
        self.settings.setValue("appearance", mode)
        self.apply_theme()

    def apply_theme(self):
        dark = self.mode == "Dark" or (self.mode == "System" and self.system_is_dark())
        t = theme.DARK if dark else theme.LIGHT
        theme.set_current(t)
        app = QApplication.instance()
        hints = QGuiApplication.styleHints()
        if self.mode != "System" and hasattr(hints, "setColorScheme"):
            hints.setColorScheme(Qt.ColorScheme.Dark if dark else Qt.ColorScheme.Light)
        elif self.mode == "System" and hasattr(hints, "unsetColorScheme"):
            hints.unsetColorScheme()
        app.setPalette(theme.build_palette(t))
        app.setStyleSheet(theme.stylesheet(t))
        for f in self.cards:
            if t["shadow"]:
                eff = QGraphicsDropShadowEffect(f)
                eff.setBlurRadius(28)
                eff.setOffset(0, 4)
                eff.setColor(QColor(0, 0, 0, t["shadow"]))
                f.setGraphicsEffect(eff)
            else:
                f.setGraphicsEffect(None)
        for lb in self._legend_labels:
            lb.setText(f'<span style="color:{t[lb._key]}; font-size:14px;">●</span>&nbsp;{lb._text}')
        self._refresh() if self.clips else None
        for w in self.findChildren(QWidget):
            w.update()

    # ------------------------------------------------------------- helpers
    def log(self, s: str):
        self.logbox.appendPlainText(s)

    def _busy(self, busy: bool):
        if busy:
            self.player.stop()
            self._set_transport_enabled(False)
        else:
            self._set_transport_enabled(any(c.start is not None for c in self.clips))
        for w in (self.btn_files, self.btn_folder, self.btn_remove, self.btn_clear,
                  self.btn_guess, self.btn_sync, self.table, self.drop):
            w.setEnabled(not busy)
        self.btn_export.setEnabled(not busy and self.synced)
        self.btn_cancel.setVisible(busy)
        if not busy:
            self.progress.setRange(0, 1)
            self.progress.setValue(0)

    def _start(self, fn, on_done, *args, quiet: bool = False):
        if self.thread:
            QMessageBox.information(self, APP_NAME, "Please wait for the current task to finish.")
            return
        self._quiet = quiet
        if not quiet:
            self._busy(True)
        self.thread = QThread()
        self.worker = Worker(fn, *args)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.log.connect(self.log)
        self.worker.progress.connect(self._on_progress)
        self._on_done = on_done
        self.worker.done.connect(self._finish)
        self.thread.start()

    def _finish(self, ok, msg, res):
        on_done = self._on_done
        self.thread.quit()
        self.thread.wait()
        self.thread = None
        self.worker = None
        quiet = getattr(self, "_quiet", False)
        if not ok and msg and quiet:
            on_done(ok, res)
            return
        if not ok and msg:
            self.log(msg)
            self.lbl_status.setText(msg if msg == "Cancelled." else "Something went wrong")
            if msg != "Cancelled.":
                QMessageBox.warning(self, APP_NAME, msg)
        on_done(ok, res)
        if not quiet:
            self._busy(False)

    def _on_progress(self, i, n, text):
        if n <= 0:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, n)
            self.progress.setValue(i)
        self.lbl_status.setText(self.lbl_status.fontMetrics().elidedText(text, Qt.ElideMiddle, 290))

    def _cancel(self):
        if self.worker:
            self.worker.cancelled = True
            self.lbl_status.setText("Cancelling…")

    def _fps_choice(self) -> str:
        return self.cmb_fps.currentText().replace(" fps", "")

    # ------------------------------------------------------------- files
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.add_paths([u.toLocalFile() for u in e.mimeData().urls()])

    def _add_files(self):
        if self.thread:
            return
        files, _ = QFileDialog.getOpenFileNames(self, "Add camera and audio files")
        if files:
            self.add_paths(files)

    def _add_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Add a folder (all media inside is added)")
        if d:
            self.add_paths([d])

    def _choose_out(self):
        d = QFileDialog.getExistingDirectory(self, "Output folder", self.txt_out.text())
        if d:
            self.txt_out.setText(d)

    def add_paths(self, paths):
        if self.thread:
            return
        known = {c.path for c in self.clips}
        files = [f for f in collect_media(paths) if f not in known]
        if not files:
            self.log("No new media files found.")
            return

        def job(w, files):
            out = []
            for i, f in enumerate(files):
                if w.cancelled:
                    raise Cancelled()
                w.progress.emit(i, len(files), f"Reading {os.path.basename(f)}")
                try:
                    out.append(probe(f))
                except Exception as e:
                    w.log.emit(str(e))
            return out

        def done(ok, new):
            if new:
                self.clips.extend(new)
                guess_cameras(self.clips)
                self.synced = False
                self.log(f"Added {len(new)} files.")
                self.lbl_status.setText(f"Added {len(new)} files. Check cameras, then click Sync.")
            self._refresh()

        self._start(job, done, files)

    def _remove(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        self.player.stop()
        for r in rows:
            del self.clips[r]
        self.synced = False
        self._load_player()
        self._refresh()

    def _clear(self):
        self.player.stop()
        self.clips = []
        self._load_player()
        self.synced = False
        self.lbl_status.setText("Ready")
        self._refresh()

    def _guess(self):
        guess_cameras(self.clips)
        self._refresh()

    def _item_changed(self, item: QTableWidgetItem):
        if self._building or item.column() != 1:
            return
        r = item.row()
        if 0 <= r < len(self.clips):
            self.clips[r].camera = item.text().strip() or self.clips[r].camera
            self.synced = False
            self.btn_export.setEnabled(False)
            self.timeline.set_clips(self.clips)

    def _refresh(self):
        self._building = True
        if self.stack.currentWidget() is not self.preview:
            self.stack.setCurrentIndex(1 if self.clips else 0)
        self.table.setRowCount(len(self.clips))
        fps = pick_sequence_rate(self.clips, self._fps_choice())[1] if self.clips else 25
        for r, c in enumerate(self.clips):
            if c.synced:
                status_key = "green"
            elif c.start is not None:
                status_key = "red"
            else:
                status_key = "secondary"
            drift = ""
            if c.drift_ppm is not None:
                drift = f"{c.drift_ppm:+.1f} ppm" if abs(c.drift_ppm) >= 0.05 else "0 ppm"
                if c.corrected_path:
                    drift += "  ✓ fixed"
            vals = [c.name, c.camera, c.kind, seconds_to_tc(c.duration, fps),
                    f"{c.fps:.3f}".rstrip("0").rstrip(".") if c.has_video else "—",
                    c.status,
                    seconds_to_tc(c.start, fps) if c.start is not None and c.synced else "—",
                    f"{c.confidence:.0f}" if c.confidence else "—", drift or "—"]
            for col, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if col != 1:
                    it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                else:
                    it.setToolTip("Double-click to rename or regroup")
                if col == 0:
                    it.setToolTip(c.path)
                    f = it.font()
                    f.setWeight(QFont.Medium)
                    it.setFont(f)
                if col in (2, 3, 4, 6, 7, 8):
                    it.setForeground(theme.c("secondary"))
                if col == 5:
                    it.setData(Qt.UserRole, status_key)
                self.table.setItem(r, col, it)
        self._building = False
        n = len(self.clips)
        cams = len({c.camera for c in self.clips})
        if n:
            synced = sum(c.synced for c in self.clips)
            extra = f" · {synced} synced" if any(c.start is not None for c in self.clips) else ""
            self.lbl_count.setText(f"{n} clip{'s' * (n != 1)} · {cams} camera{'s' * (cams != 1)}{extra}")
        else:
            self.lbl_count.setText("No clips yet")
        self.timeline.set_clips(self.clips)
        self.btn_export.setEnabled(self.synced and not self.thread)

    # ------------------------------------------------------------- sync / export
    def _sync(self):
        if len(self.clips) < 2:
            QMessageBox.information(self, APP_NAME, "Add at least two clips to sync.")
            return
        if len({c.camera for c in self.clips}) < 2:
            QMessageBox.information(self, APP_NAME, "All clips are on the same camera. Give each "
                                    "camera or recorder its own name in the Camera column.")
            return
        out = self.txt_out.text().strip()
        self.settings.setValue("output", out)
        drift, replace = self.tg_drift.isChecked(), self.tg_replace.isChecked()
        self.log("— Syncing —")

        def job(w, clips, out, drift, replace):
            eng = SyncEngine(clips, log=w.log.emit,
                             progress=lambda i, n, s: w.progress.emit(i, n, s),
                             cancel=lambda: w.cancelled)
            eng.run(drift_correct=drift, replace_audio=replace,
                    work_dir=os.path.join(out, "Drift Corrected Audio"))

        def done(ok, _):
            self.synced = ok and any(c.synced for c in self.clips)
            self._load_player()
            if ok:
                s = sum(c.synced for c in self.clips)
                self.lbl_status.setText(f"Synced {s} of {len(self.clips)} clips. Ready to export.")
            self._refresh()

        self._start(job, done, self.clips, out, drift, replace)

    def _export(self):
        out = self.txt_out.text().strip()
        self.settings.setValue("output", out)
        name = self.txt_name.text().strip() or "Synced Multicam"
        safe = "".join(ch for ch in name if ch.isalnum() or ch in " ._-").strip() or "Synced Multicam"
        rate = self._fps_choice()
        replace = self.tg_replace.isChecked()
        render = self.tg_render.isChecked() and replace
        auto = self.auto_edit

        def job(w, clips):
            os.makedirs(out, exist_ok=True)
            render_pending_drift(clips, os.path.join(out, "Drift Corrected Audio"),
                                 progress=lambda i, n, s: w.progress.emit(i, n, s), log=w.log.emit)
            xml = export_premiere_xml(clips, os.path.join(out, f"{safe}.xml"), name, rate, replace)
            if auto:
                ax = export_premiere_xml(clips, os.path.join(out, f"{safe} - Auto Edit.xml"),
                                         f"{name} - Auto Edit", rate, replace, cuts=auto.cuts)
                w.log.emit(f"Saved {ax}")
            rep = export_csv(clips, os.path.join(out, f"{safe} - offsets.csv"), rate)
            w.log.emit(f"Saved {xml}")
            w.log.emit(f"Saved {rep}")
            if render:
                render_replaced_audio(clips, os.path.join(out, "Clips With Recorder Audio"),
                                      progress=lambda i, n, s: w.progress.emit(i, n, s),
                                      cancel=lambda: w.cancelled, log=w.log.emit)
            return xml

        def done(ok, xml):
            if ok and xml:
                self.lbl_status.setText("Exported. Import the .xml in Premiere Pro.")
                box = QMessageBox(self)
                box.setWindowTitle(APP_NAME)
                box.setText("Export finished")
                box.setInformativeText("In Premiere Pro, choose File → Import… and pick the .xml file."
                                       + ("\n\nThe “Auto Edit” .xml has the cuts: every camera stays on its own "
                                          "track and only the live angle is switched on." if auto else ""))
                show = box.addButton("Show in Finder", QMessageBox.AcceptRole)
                box.addButton(QMessageBox.Ok)
                box.exec()
                if box.clickedButton() == show:
                    if sys.platform == "darwin":
                        subprocess.run(["open", "-R", xml])
                    else:
                        subprocess.run(["xdg-open", os.path.dirname(xml)])

        self._start(job, done, self.clips)

    # ------------------------------------------------------------- updates
    def check_updates(self, silent: bool = True):
        if self.thread:
            if not silent:
                QMessageBox.information(self, APP_NAME, "Please wait for the current task to finish.")
            return
        self.btn_check.setEnabled(False)
        self.btn_check.setText("Checking…")

        def job(w):
            return updater.fetch_latest()

        def done(ok, info):
            self.btn_check.setEnabled(True)
            self.btn_check.setText("Check for Updates")
            if not ok or not info:
                if not silent:
                    QMessageBox.warning(self, APP_NAME, "Couldn't check for updates. "
                                        "Check your internet connection and try again.")
                return
            self._latest = info
            if updater.is_newer(info["version"]):
                self.btn_update.setText(f"Update to {info['version']}")
                self.btn_update.setVisible(True)
                self.log(f"DZync {info['version']} is available (you have {__version__}).")
                if not silent:
                    self._offer_update(info)
            else:
                self.btn_update.setVisible(False)
                if not silent:
                    QMessageBox.information(self, APP_NAME, f"You're up to date.\n\nDZync {__version__} "
                                            "is the latest version.")

        self._start(job, done, quiet=True)

    def _offer_update(self, info):
        if not info:
            return
        notes = info.get("notes", "").strip()
        notes = notes[:600] + ("…" if len(notes) > 600 else "")
        box = QMessageBox(self)
        box.setWindowTitle(APP_NAME)
        box.setText(f"DZync {info['version']} is available")
        box.setInformativeText(f"You have version {__version__}.\n\n" + (notes or ""))
        can_install = bool(info.get("url")) and updater.can_self_install()
        install = box.addButton("Install Update" if can_install else "Download Update", QMessageBox.AcceptRole)
        box.addButton("Later", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not install:
            return
        if not info.get("url") or not updater.installed_app_path():
            QDesktopServices.openUrl(QUrl(info.get("page") or updater.RELEASES_PAGE))
            return
        self._download_update(info, can_install)

    def _download_update(self, info, can_install: bool):
        self.player.stop()

        def job(w):
            return updater.download(info, lambda i, n, t: w.progress.emit(i, n, t), lambda: w.cancelled)

        def done(ok, dmg):
            if not ok or not dmg:
                return
            if not can_install:
                updater.open_dmg(dmg)
                QMessageBox.information(self, APP_NAME, "The update is downloaded and opened.\n\n"
                                        "Quit DZync, then drag the new DZync into your Applications folder.")
                return
            r = QMessageBox.question(self, APP_NAME, f"DZync {info['version']} is ready.\n\n"
                                     "DZync will close, install the update and open again.",
                                     QMessageBox.Ok | QMessageBox.Cancel, QMessageBox.Ok)
            if r != QMessageBox.Ok:
                return
            try:
                updater.start_install(dmg)
            except Exception as e:
                QMessageBox.warning(self, APP_NAME, str(e))
                updater.open_dmg(dmg)
                return
            self.close()
            QApplication.instance().quit()

        self.lbl_status.setText("Downloading update…")
        self._start(job, done)

    # ------------------------------------------------------------- auto edit
    def _set_auto_edit(self, res):
        self.auto_edit = res
        cams = autoedit.video_cameras(self.clips)
        self.timeline.set_cuts(res.cuts if res else [], cams)
        self.btn_auto.setText(f"✂  Auto Edit · {res.cut_count} cuts" if res else "✂  Auto Edit")
        self.preview.set_live(None)

    def _auto_edit_dialog(self):
        cams = autoedit.video_cameras(self.clips)
        sources = autoedit.find_mic_sources(self.clips)
        if not cams or not sources:
            QMessageBox.information(self, APP_NAME, "Sync your clips first. Auto Edit needs synced cameras "
                                    "and at least one mic.")
            return
        dlg = AutoEditDialog(self, sources, cams, self.settings, has_edit=self.auto_edit is not None)
        r = dlg.exec()
        if dlg.removed:
            self._set_auto_edit(None)
            self.log("Auto edit removed.")
            return
        if r != QDialog.Accepted:
            return
        mapping, wide, min_shot = dlg.result_values()

        def job(w):
            return autoedit.build_edit(self.clips, mapping, wide, min_shot,
                                       progress=lambda i, n, t: w.progress.emit(i, n, t))

        def done(ok, res):
            if ok and res:
                self._set_auto_edit(res)
                self.log(f"Auto edit: {res.cut_count} cuts across {len({k.camera for k in res.cuts})} cameras.")
                self.lbl_status.setText(f"Auto edit ready: {res.cut_count} cuts. Press ▶ to watch it.")

        self.lbl_status.setText("Creating auto edit…")
        self._start(job, done)

    # ------------------------------------------------------------- playback
    def _show_view(self, name: str):
        for b in self.view_seg.group.buttons():
            b.setChecked(b.text() == name)
        for b in (self.btn_files, self.btn_folder, self.btn_guess, self.btn_remove, self.btn_clear):
            b.setVisible(name != "Preview")
        if name == "Preview":
            self.stack.setCurrentWidget(self.preview)
        else:
            self.stack.setCurrentIndex(1 if self.clips else 0)

    def _set_transport_enabled(self, on: bool):
        for b in (self.btn_play, self.btn_home):
            b.setEnabled(on)

    def _load_player(self):
        self._set_auto_edit(None)
        self.btn_auto.setEnabled(any(c.synced and c.has_video for c in self.clips))
        self.player.set_clips(self.clips)
        cams = []
        for c in sorted([c for c in self.clips if c.start is not None and c.has_video],
                        key=lambda c: c.camera):
            if c.camera not in cams:
                cams.append(c.camera)
        self.preview.set_cameras(cams)
        self.timeline.muted &= {c.camera for c in self.clips}
        self.player.set_muted(self.timeline.muted)
        ok = any(c.start is not None for c in self.clips)
        self._set_transport_enabled(ok)
        self.timeline.set_playhead(0.0 if ok else None)
        self._on_position(0.0)
        if ok:
            self.player.seek(0.0)

    def _play_pause(self):
        if not self.btn_play.isEnabled():
            return
        if not self.player.playing:
            self._show_view("Preview")
        self.player.toggle()

    @staticmethod
    def _transport_icon(kind: str) -> QIcon:
        pm = QPixmap(48, 48)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#FFFFFF"))
        if kind == "play":
            p.drawPolygon(QPolygonF([QPointF(17, 12), QPointF(37, 24), QPointF(17, 36)]))
        else:
            p.drawRoundedRect(QRectF(14, 12, 7, 24), 2, 2)
            p.drawRoundedRect(QRectF(27, 12, 7, 24), 2, 2)
        p.end()
        return QIcon(pm)

    def _on_play_state(self, playing: bool):
        self.btn_play.setIcon(self._transport_icon("pause" if playing else "play"))

    def _on_position(self, t: float):
        fps = pick_sequence_rate(self.clips, self._fps_choice())[1] if self.clips else 25
        self.lbl_time.setText(seconds_to_tc(t, fps))
        self.timeline.set_playhead(t)
        self.preview.set_live(autoedit.camera_at(self.auto_edit.cuts, t) if self.auto_edit else None)
        if self.player.playing:
            self.timeline.ensure_visible(t)

    def _toggle_mute(self, cam: str):
        if cam in self.timeline.muted:
            self.timeline.muted.discard(cam)
        else:
            self.timeline.muted.add(cam)
        self.player.set_muted(self.timeline.muted)
        self.timeline.update()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Space:
            self._play_pause()
            e.accept()
            return
        super().keyPressEvent(e)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.timeline.relayout()

    def closeEvent(self, e):
        self.player.stop()
        if self.worker:
            self.worker.cancelled = True
        if self.thread:
            self.thread.quit()
            self.thread.wait(3000)
        e.accept()


def main():
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    if os.path.exists(asset_path("icon.png")):
        app.setWindowIcon(QIcon(asset_path("icon.png")))
    w = MainWindow()
    w.show()
    for p in sys.argv[1:]:
        if os.path.exists(p):
            w.add_paths([p])
            break
    sys.exit(app.exec())
