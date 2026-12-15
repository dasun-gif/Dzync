"""DZync visual theme: Apple-style light and dark palettes + Qt stylesheet."""
from __future__ import annotations

import os
import tempfile

from PySide6.QtGui import QColor, QPalette

LIGHT = {
    "name": "light",
    "window": "#F5F5F7", "card": "#FFFFFF", "card2": "#FAFAFC", "field": "#FFFFFF",
    "fieldBorder": "#D2D2D7", "separator": "#E8E8ED", "text": "#1D1D1F",
    "secondary": "#6E6E73", "tertiary": "#A1A1A6", "accent": "#0071E3",
    "accentHover": "#0077ED", "accentText": "#FFFFFF", "green": "#28A745",
    "greenBar": "#34C759", "red": "#FF3B30", "orange": "#FF9500", "purple": "#AF52DE",
    "audioBar": "#5E5CE6", "ghost": "#E8E8ED", "ghostHover": "#DCDCE1",
    "secondaryBtn": "#1D1D1F", "secondaryBtnText": "#FFFFFF", "trackOff": "#E3E3E8",
    "lane": "#F5F5F7", "selection": "rgba(0,113,227,0.12)", "shadow": 22,
}

DARK = {
    "name": "dark",
    "window": "#161617", "card": "#1F1F21", "card2": "#252527", "field": "#2A2A2D",
    "fieldBorder": "#3A3A3D", "separator": "#2E2E31", "text": "#F5F5F7",
    "secondary": "#A1A1A6", "tertiary": "#6E6E73", "accent": "#0A84FF",
    "accentHover": "#2A95FF", "accentText": "#FFFFFF", "green": "#30D158",
    "greenBar": "#30D158", "red": "#FF453A", "orange": "#FF9F0A", "purple": "#BF5AF2",
    "audioBar": "#7D7AFF", "ghost": "#2C2C2E", "ghostHover": "#3A3A3C",
    "secondaryBtn": "#F5F5F7", "secondaryBtnText": "#1D1D1F", "trackOff": "#3A3A3C",
    "lane": "#1A1A1C", "selection": "rgba(10,132,255,0.22)", "shadow": 0,
}

CURRENT = dict(LIGHT)


def set_current(t: dict) -> None:
    CURRENT.clear()
    CURRENT.update(t)


def c(key: str) -> QColor:
    return QColor(CURRENT[key])


def build_palette(t: dict) -> QPalette:
    p = QPalette()
    p.setColor(QPalette.Window, QColor(t["window"]))
    p.setColor(QPalette.WindowText, QColor(t["text"]))
    p.setColor(QPalette.Base, QColor(t["card"]))
    p.setColor(QPalette.AlternateBase, QColor(t["card2"]))
    p.setColor(QPalette.Text, QColor(t["text"]))
    p.setColor(QPalette.Button, QColor(t["ghost"]))
    p.setColor(QPalette.ButtonText, QColor(t["text"]))
    p.setColor(QPalette.Highlight, QColor(t["accent"]))
    p.setColor(QPalette.HighlightedText, QColor("#FFFFFF"))
    p.setColor(QPalette.ToolTipBase, QColor(t["card"]))
    p.setColor(QPalette.ToolTipText, QColor(t["text"]))
    p.setColor(QPalette.PlaceholderText, QColor(t["tertiary"]))
    p.setColor(QPalette.Disabled, QPalette.Text, QColor(t["tertiary"]))
    p.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(t["tertiary"]))
    return p


def _chevron(color: str, name: str) -> str:
    d = os.path.join(tempfile.gettempdir(), "dzync_ui")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, f"chevron_{name}.svg")
    with open(path, "w") as f:
        f.write(f'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="14" viewBox="0 0 10 14">'
                f'<path d="M2 5 L5 2 L8 5 M2 9 L5 12 L8 9" fill="none" stroke="{color}" '
                f'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>')
    return path.replace("\\", "/")


def stylesheet(t: dict) -> str:
    chev = _chevron(t["secondary"], t["name"])
    return f"""
* {{ font-size: 13px; color: {t['text']}; }}
QMainWindow, QWidget#Root {{ background: {t['window']}; }}
QToolTip {{ background: {t['card']}; color: {t['text']}; border: 1px solid {t['separator']};
            border-radius: 6px; padding: 4px 8px; }}

QFrame#Card {{ background: {t['card']}; border: 1px solid {t['separator']}; border-radius: 14px; }}
QLabel#AppTitle {{ font-size: 22px; font-weight: 700; letter-spacing: -0.3px; }}
QLabel#AppSubtitle {{ color: {t['secondary']}; font-size: 12px; }}
QLabel#CardTitle {{ font-size: 15px; font-weight: 600; }}
QLabel#Caption {{ color: {t['secondary']}; font-size: 12px; }}
QLabel#RowTitle {{ font-size: 13px; font-weight: 500; }}
QLabel#StatusText {{ color: {t['secondary']}; font-size: 12px; }}
QLabel#Legend {{ color: {t['secondary']}; font-size: 11px; }}
QFrame#Separator {{ background: {t['separator']}; max-height: 1px; min-height: 1px; border: none; }}

QPushButton {{ border: none; border-radius: 8px; padding: 6px 14px; font-weight: 500;
               background: {t['ghost']}; color: {t['text']}; }}
QPushButton:hover {{ background: {t['ghostHover']}; }}
QPushButton:disabled {{ color: {t['tertiary']}; }}
QPushButton#Primary {{ background: {t['accent']}; color: {t['accentText']}; font-weight: 600;
                       padding: 10px 18px; border-radius: 10px; font-size: 14px; }}
QPushButton#Primary:hover {{ background: {t['accentHover']}; }}
QPushButton#Primary:disabled {{ background: {t['ghost']}; color: {t['tertiary']}; }}
QPushButton#Secondary {{ background: {t['secondaryBtn']}; color: {t['secondaryBtnText']}; font-weight: 600;
                         padding: 10px 18px; border-radius: 10px; font-size: 14px; }}
QPushButton#Secondary:disabled {{ background: {t['ghost']}; color: {t['tertiary']}; }}
QPushButton#Link {{ background: transparent; color: {t['accent']}; padding: 4px 6px; }}
QPushButton#Link:hover {{ background: transparent; text-decoration: underline; }}
QPushButton#Link:disabled {{ color: {t['tertiary']}; }}

QPushButton#Play {{ background: {t['accent']}; color: white; border-radius: 15px; min-width: 30px;
                    max-width: 30px; min-height: 30px; max-height: 30px; padding: 0; font-size: 12px; }}
QPushButton#Play:hover {{ background: {t['accentHover']}; }}
QPushButton#Play:disabled {{ background: {t['ghost']}; color: {t['tertiary']}; }}
QPushButton#Transport {{ background: transparent; padding: 2px 6px; font-size: 13px; color: {t['secondary']}; }}
QPushButton#Transport:hover {{ color: {t['text']}; background: {t['ghost']}; }}
QLabel#Timecode {{ font-family: "SF Mono", Menlo, monospace; font-size: 13px; font-weight: 600;
                   color: {t['text']}; padding-left: 6px; }}
QPushButton#UpdatePill {{ background: {t['green']}; color: white; border-radius: 12px; padding: 4px 12px;
                          font-size: 12px; font-weight: 600; }}
QPushButton#UpdatePill:hover {{ background: {t['greenBar']}; }}
QPushButton#AutoEdit {{ background: {t['ghost']}; color: {t['accent']}; border-radius: 8px; padding: 4px 12px;
                        font-weight: 600; }}
QPushButton#AutoEdit:hover {{ background: {t['ghostHover']}; }}
QPushButton#AutoEdit:disabled {{ color: {t['tertiary']}; }}
QDialog#Root {{ background: {t['window']}; }}
QDoubleSpinBox {{ background: {t['field']}; border: 1px solid {t['fieldBorder']}; border-radius: 8px;
                  padding: 5px 8px; }}
QPushButton#Zoom {{ padding: 2px 10px; border-radius: 6px; font-size: 13px; min-width: 18px; }}
QScrollArea#TimelineScroll, QScrollArea#TimelineScroll > QWidget > QWidget {{ background: transparent; }}
QFrame#Segmented {{ background: {t['ghost']}; border-radius: 9px; }}
QPushButton#Seg {{ background: transparent; border-radius: 7px; padding: 4px 14px;
                   color: {t['secondary']}; font-size: 12px; font-weight: 500; }}
QPushButton#Seg:hover {{ color: {t['text']}; }}
QPushButton#Seg:checked {{ background: {t['card'] if t['name'] == 'light' else '#5A5A5E'};
                           color: {t['text']}; }}

QLineEdit, QComboBox {{ background: {t['field']}; border: 1px solid {t['fieldBorder']};
                        border-radius: 8px; padding: 6px 10px; min-height: 18px;
                        selection-background-color: {t['accent']}; }}
QLineEdit:focus, QComboBox:focus {{ border: 2px solid {t['accent']}; padding: 5px 9px; }}
QComboBox::drop-down {{ border: none; width: 26px; }}
QComboBox::down-arrow {{ image: url({chev}); width: 10px; height: 14px; }}
QComboBox QAbstractItemView {{ background: {t['card']}; border: 1px solid {t['separator']};
                               border-radius: 8px; padding: 4px; outline: none;
                               selection-background-color: {t['accent']}; selection-color: white; }}

QTableWidget {{ background: transparent; border: none; gridline-color: transparent;
                selection-background-color: {t['selection']}; selection-color: {t['text']};
                outline: none; }}
QTableWidget::item {{ border-bottom: 1px solid {t['separator']}; padding: 0 8px; }}
QTableWidget::item:selected {{ background: {t['selection']}; color: {t['text']}; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{ background: transparent; color: {t['secondary']}; border: none;
                        border-bottom: 1px solid {t['separator']}; padding: 6px 8px;
                        font-size: 11px; font-weight: 600; text-transform: uppercase; }}
QTableCornerButton::section {{ background: transparent; border: none; }}

QPlainTextEdit#Log {{ background: {t['card2']}; border: 1px solid {t['separator']}; border-radius: 10px;
                      padding: 6px; color: {t['secondary']}; font-family: "SF Mono", Menlo, monospace;
                      font-size: 11px; }}

QProgressBar {{ background: {t['ghost']}; border: none; border-radius: 2px; max-height: 4px;
                min-height: 4px; text-align: center; color: transparent; }}
QProgressBar::chunk {{ background: {t['accent']}; border-radius: 2px; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {t['tertiary']}; border-radius: 3px; min-height: 30px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {t['tertiary']}; border-radius: 3px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QSplitter::handle {{ background: transparent; }}
"""
