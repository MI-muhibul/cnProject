"""Cosmos.so-inspired Light & Dark design tokens, QSS stylesheets, and QPainter avatars."""

from __future__ import annotations

import sys
from datetime import datetime
from functools import lru_cache

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPalette, QPixmap

from shared.design_tokens import (
    AVATAR_SIZES,
    FONT_SIZES,
    PALETTES,
    RADII,
    SPACING,
    TYPE_SCALE,
)

if sys.platform.startswith("win"):
    UI_FONT = "Segoe UI"
elif sys.platform == "darwin":
    UI_FONT = "Helvetica Neue"
else:
    UI_FONT = "DejaVu Sans"


def make_font(size: int = 10, bold: bool = False, italic: bool = False) -> QFont:
    f = QFont(UI_FONT, size)
    f.setBold(bold)
    f.setItalic(italic)
    return f


def initials_for(name: str) -> str:
    clean = name.strip()
    if not clean:
        return "?"
    if clean.startswith("#"):
        return "#"
    parts = clean.split()
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    return clean[:2].upper()


def format_local_msg_time(msg: dict) -> str:
    ts = msg.get("ts")
    if isinstance(ts, (int, float)):
        return datetime.fromtimestamp(ts / 1000.0).strftime("%H:%M")
    return str(msg.get("timestamp", ""))


@lru_cache(maxsize=256)
def create_avatar_pixmap(
    text: str,
    bg_hex: str,
    size: int = AVATAR_SIZES["md"],
    online_dot: bool = False,
    ring_hex: str = PALETTES["light"]["bg_surface"],
    online_hex: str = PALETTES["light"]["online"],
    text_hex: str = PALETTES["light"]["accent_text"],
) -> QPixmap:
    """Draw a high-DPI antialiased circular avatar with initials and optional online dot."""
    dpr = 2
    s = size * dpr
    pm = QPixmap(s, s)
    pm.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

    pad = 2 * dpr if online_dot else 0
    painter.setBrush(QBrush(QColor(bg_hex)))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(QRectF(pad, pad, s - 2 * pad, s - 2 * pad))

    label = text[:2]
    f = QFont(UI_FONT)
    f.setPixelSize(int(s * (0.42 if len(label) == 1 else 0.35)))
    f.setBold(True)
    painter.setFont(f)
    painter.setPen(QColor(text_hex))
    painter.drawText(QRectF(0, 0, s, s), Qt.AlignmentFlag.AlignCenter, label)

    if online_dot:
        dot_r = s * 0.16
        cx = s - dot_r - 1.5 * dpr
        cy = s - dot_r - 1.5 * dpr
        ring_r = dot_r + 2.2 * dpr
        painter.setBrush(QBrush(QColor(ring_hex)))
        painter.drawEllipse(QRectF(cx - ring_r, cy - ring_r, 2 * ring_r, 2 * ring_r))
        painter.setBrush(QBrush(QColor(online_hex)))
        painter.drawEllipse(QRectF(cx - dot_r, cy - dot_r, 2 * dot_r, 2 * dot_r))

    painter.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def build_palette(mode: str = "light") -> QPalette:
    """Build an explicit QPalette so Windows dark theme never bleeds into Light Mode."""
    p = PALETTES[mode]
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(p["bg_app"]))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(p["text_primary"]))
    pal.setColor(QPalette.ColorRole.Base, QColor(p["bg_surface"]))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(p["bg_card"]))
    pal.setColor(QPalette.ColorRole.Text, QColor(p["text_primary"]))
    pal.setColor(QPalette.ColorRole.Button, QColor(p["bg_input"]))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(p["text_primary"]))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(p["accent"]))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(p["accent_text"]))
    return pal


def build_qss(mode: str = "light") -> str:
    """Generate the global Cosmos.so-styled Qt Style Sheet for Light or Dark mode."""
    p = PALETTES[mode]
    r_sm, r_md, r_lg = RADII["sm"], RADII["md"], RADII["lg"]
    s_xs, s_sm, s_md = SPACING["xs"], SPACING["sm"], SPACING["md"]
    t_cap, t_body = TYPE_SCALE["caption"]["size"], TYPE_SCALE["body"]["size"]
    return f"""
    QMainWindow, QWidget#RootApp, QWidget#LoginView, QWidget#ChatFeedContent, QScrollArea#FeedScroll {{
        background-color: {p['bg_app']};
        color: {p['text_primary']};
        font-family: "{UI_FONT}";
    }}
    QWidget#SidebarScrollHost, QWidget#MembersScrollHost, QWidget#BansScrollHost, QWidget#TabPage {{
        background-color: {p['bg_surface']};
        color: {p['text_primary']};
    }}
    QWidget#LoginCard {{
        background-color: {p['bg_surface']};
        border: 1px solid {p['border']};
        border-radius: {r_lg}px;
    }}
    QFrame#Sidebar, QFrame#InfoPanel {{
        background-color: {p['bg_surface']};
        border: none;
    }}
    QFrame#Sidebar {{
        border-right: 1px solid {p['border']};
    }}
    QFrame#InfoPanel {{
        border-left: 1px solid {p['border']};
    }}
    QFrame#ChatHeader, QFrame#ComposerBar {{
        background-color: {p['bg_surface']};
        border: none;
    }}
    QFrame#ChatHeader {{
        border-bottom: 1px solid {p['border']};
    }}
    QFrame#ComposerBar {{
        border-top: 1px solid {p['border']};
    }}
    QFrame#ProfileStrip, QFrame#TelemetryCard, QFrame#AdminCard {{
        background-color: {p['bg_card']};
        border: 1px solid {p['border']};
        border-radius: {r_md}px;
    }}
    QLabel {{
        color: {p['text_primary']};
        background: transparent;
    }}
    QLabel#MutedLabel {{
        color: {p['text_secondary']};
    }}
    QLabel#ErrorLabel {{
        color: {p['danger']};
    }}
    QLabel#SectionLabel {{
        color: {p['text_secondary']};
        font-size: {t_cap}px;
        font-weight: 700;
        letter-spacing: 0.6px;
    }}
    QLineEdit {{
        background-color: {p['bg_input']};
        color: {p['text_primary']};
        border: 1px solid {p['border']};
        border-radius: {r_lg}px;
        padding: {s_sm}px {s_md}px;
        font-size: {t_body}px;
        selection-background-color: {p['accent']};
    }}
    QLineEdit:focus {{
        border: 1px solid {p['text_primary']};
    }}
    QPushButton#PrimaryPill {{
        background-color: {p['btn_primary']};
        color: {p['btn_primary_text']};
        border: none;
        border-radius: {r_lg}px;
        padding: {s_sm}px {s_md}px;
        font-weight: 600;
        font-size: {t_body}px;
    }}
    QPushButton#PrimaryPill:hover {{
        background-color: {p['btn_primary_hover']};
    }}
    QPushButton#PrimaryPill:pressed {{
        background-color: {p['btn_primary_pressed']};
    }}
    QPushButton#PrimaryPill:disabled {{
        opacity: 0.5;
    }}
    QPushButton#SecondaryPill {{
        background-color: {p['bg_input']};
        color: {p['text_primary']};
        border: 1px solid {p['border']};
        border-radius: {r_lg}px;
        padding: {s_xs}px {s_md}px;
        font-weight: 600;
        font-size: {FONT_SIZES['sm']}px;
    }}
    QPushButton#SecondaryPill:hover {{
        background-color: {p['bg_hover']};
    }}
    QPushButton#SecondaryPill:pressed {{
        background-color: {p['bg_active_row']};
    }}
    QPushButton#DangerPill {{
        background-color: {p['danger']};
        color: {p['danger_text']};
        border: none;
        border-radius: {r_md}px;
        padding: {s_xs}px {s_md}px;
        font-weight: 600;
        font-size: {FONT_SIZES['sm']}px;
    }}
    QPushButton#DangerPill:hover {{
        background-color: {p['danger_hover']};
    }}
    QPushButton#DangerPill:pressed {{
        background-color: {p['danger_pressed']};
    }}
    QPushButton#IconBtn {{
        background-color: {p['bg_input']};
        border: 1px solid {p['border']};
        border-radius: {r_lg}px;
    }}
    QPushButton#IconBtn:hover {{
        background-color: {p['bg_hover']};
    }}
    QPushButton#IconBtn:pressed {{
        background-color: {p['bg_active_row']};
    }}
    QPushButton#RttPill {{
        background-color: {p['bg_input']};
        color: {p['online']};
        border: 1px solid {p['border']};
        border-radius: {r_md}px;
        padding: {s_xs}px {s_sm}px;
        font-size: {t_cap}px;
        font-weight: 700;
    }}
    QPushButton#JumpPill {{
        background-color: {p['btn_primary']};
        color: {p['btn_primary_text']};
        border: none;
        border-radius: {r_lg}px;
        padding: {s_xs}px {s_md}px;
        font-size: {FONT_SIZES['sm']}px;
        font-weight: 600;
    }}
    QScrollArea {{
        border: none;
        background-color: {p['bg_surface']};
    }}
    QScrollArea#FeedScroll {{
        background-color: {p['bg_app']};
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 7px;
        margin: 4px 1px;
    }}
    QScrollBar::handle:vertical {{
        background: {p['border']};
        border-radius: 3px;
        min-height: 24px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {p['text_secondary']};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}
    QTabWidget::pane {{
        border: none;
        background: transparent;
    }}
    QTabBar::tab {{
        background: {p['bg_input']};
        color: {p['text_secondary']};
        border-radius: {r_sm}px;
        padding: 6px 12px;
        margin-right: 4px;
        font-size: {FONT_SIZES['sm']}px;
        font-weight: 600;
    }}
    QTabBar::tab:selected {{
        background: {p['btn_primary']};
        color: {p['btn_primary_text']};
    }}
    QPlainTextEdit#FrameLog {{
        background-color: {p['bg_card']};
        color: {p['text_primary']};
        border: 1px solid {p['border']};
        border-radius: {r_md}px;
        padding: {s_sm}px;
        font-family: Consolas, "Courier New", monospace;
        font-size: {t_cap}px;
    }}
    QCheckBox {{
        color: {p['text_primary']};
        spacing: 8px;
        font-size: 12px;
    }}
    """
