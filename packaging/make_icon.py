"""Render the DZync app icon (1024 px PNG) with Qt. Run: python3 packaging/make_icon.py"""
import os, sys
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QLinearGradient, QPainter, QPen, QRadialGradient

app = QGuiApplication(sys.argv)
S = 1024
img = QImage(S, S, QImage.Format_ARGB32)
img.fill(Qt.transparent)
p = QPainter(img)
p.setRenderHint(QPainter.Antialiasing)
body = QRectF(100, 100, 824, 824)          # macOS icon grid
for i in range(14):                         # soft shadow
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(0, 0, 0, 6))
    p.drawRoundedRect(body.adjusted(-i * 0.6, i * 1.4, i * 0.6, i * 1.8), 186, 186)
g = QLinearGradient(body.topLeft(), body.bottomRight())
g.setColorAt(0, QColor("#2A9BFF"))
g.setColorAt(0.55, QColor("#0A6CFF"))
g.setColorAt(1, QColor("#5E5CE6"))
p.setBrush(g)
p.drawRoundedRect(body, 186, 186)
shine = QRadialGradient(QPointF(330, 200), 620)
shine.setColorAt(0, QColor(255, 255, 255, 70))
shine.setColorAt(1, QColor(255, 255, 255, 0))
p.setBrush(shine)
p.drawRoundedRect(body, 186, 186)
heights = [0.30, 0.62, 1.0, 0.52, 0.80, 0.36, 0.58, 0.26]
n = len(heights)
x0, gap = 262, 500 / (n - 1)
for row, (yc, amp, alpha) in enumerate(((322, 100, 140), (512, 170, 255), (702, 100, 140))):
    p.setPen(QPen(QColor(255, 255, 255, alpha), 46 if row == 1 else 38, Qt.SolidLine, Qt.RoundCap))
    for i, h in enumerate(heights):
        hh = amp * h
        x = x0 + i * gap
        p.drawLine(QPointF(x, yc - hh / 2), QPointF(x, yc + hh / 2))
p.end()
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "icon.png")
img.save(out)
print(out)
