"""Couleurs et feuille de style de l'interface (Windows & Linux Ubuntu)."""
from __future__ import annotations

import contextlib
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication, QWidget

# Deux palettes : les écrans lisent theme.BLUE, theme.SURFACE… au moment où ils se construisent,
# et apply_theme() choisit la palette avant que la fenêtre soit créée.
LIGHT = {
    "BG": "#EEF1F6", "SURFACE": "#FFFFFF", "SOFT": "#F4F6FA", "BORDER": "#E3E7EF",
    "INK": "#0F172A", "TEXT2": "#334155", "MUTED": "#5B6475", "FAINT": "#94A3B8",
    "BLUE": "#2563EB", "BLUE_DARK": "#1D4ED8", "BLUE_SOFT": "#EAF1FF", "BLUE_SOFT_HOVER": "#DCE7FF",
    "BLUE_BG": "#F4F7FD",
    "ORANGE": "#C2410C", "ORANGE_DARK": "#9A3412", "ORANGE_SOFT": "#FFF1E6", "ORANGE_BG": "#FFF5EE",
    "AMBER": "#B45309", "AMBER_TEXT": "#7A4100", "AMBER_SOFT": "#FDEBC8", "AMBER_BG": "#FFFCF3",
    "AMBER_ROW": "#FFF8E6", "AMBER_ROW_TEXT": "#8A4B00", "DECISION_BORDER": "#F0DFB8",
    "GREEN": "#16A34A", "GREEN_TEXT": "#166534", "GREEN_SOFT": "#E7F6EC",
    "RED": "#B91C1C", "RED_SOFT": "#FDECEC", "RED_SOFT_HOVER": "#FAD9D9",
    "NEUTRAL_TEXT": "#475569", "NEUTRAL_SOFT": "#EEF1F6", "TILE": "#F1F5F9",
    "TRACK": "#E8ECF3", "TRACK_BLUE": "#DCE5F7", "CONTROL": "#D5DBE5", "CONTROL_HOVER": "#A9B4C6",
    "DASHED": "#CBD3E0", "SEGMENTS": "#E2E7EF", "ART_BG": "#F3F6FC", "FOOTER_BG": "#0F172A",
    "BTN_DISABLED_BG": "#CBD5E1", "BTN_DISABLED_FG": "#64748B",
}
DARK = {
    "BG": "#0D1424", "SURFACE": "#152036", "SOFT": "#1B2842", "BORDER": "#26344F",
    "INK": "#E8EDF6", "TEXT2": "#C3CCDB", "MUTED": "#9AA6BA", "FAINT": "#66738A",
    "BLUE": "#2563EB", "BLUE_DARK": "#9DBBFF", "BLUE_SOFT": "#1C2E55", "BLUE_SOFT_HOVER": "#243A69",
    "BLUE_BG": "#18264A",
    "ORANGE": "#EA580C", "ORANGE_DARK": "#FDBA74", "ORANGE_SOFT": "#3B2418", "ORANGE_BG": "#2D1E17",
    "AMBER": "#D97706", "AMBER_TEXT": "#FCD34D", "AMBER_SOFT": "#3D2F12", "AMBER_BG": "#211B10",
    "AMBER_ROW": "#2A2112", "AMBER_ROW_TEXT": "#FCD34D", "DECISION_BORDER": "#4A3A1A",
    "GREEN": "#22C55E", "GREEN_TEXT": "#86EFAC", "GREEN_SOFT": "#14301F",
    "RED": "#F87171", "RED_SOFT": "#3A1B1E", "RED_SOFT_HOVER": "#4A2226",
    "NEUTRAL_TEXT": "#C3CCDB", "NEUTRAL_SOFT": "#1F2B44", "TILE": "#1F2B44",
    "TRACK": "#26344F", "TRACK_BLUE": "#253A63", "CONTROL": "#34425F", "CONTROL_HOVER": "#4C5D80",
    "DASHED": "#3A4865", "SEGMENTS": "#1B2842", "ART_BG": "#182540", "FOOTER_BG": "#080D18",
    "BTN_DISABLED_BG": "#26344F", "BTN_DISABLED_FG": "#66738A",
}
IS_DARK = False
globals().update(LIGHT)

MONO = '"Cascadia Mono", "Ubuntu Mono", "JetBrains Mono", "Consolas", "DejaVu Sans Mono", monospace'

_QSS = """
QWidget { font-family: "@FONT"; font-size: 14px; color: @INK; }
QMainWindow, QDialog, QWidget#page { background: @BG; }
QScrollArea { border: none; background: @BG; }
QWidget#sidebar { background: @SURFACE; border-right: 1px solid @BORDER; }
QLabel { background: transparent; }
QToolTip { background: @FOOTER_BG; color: white; border: none; padding: 6px 10px; border-radius: 6px; }
QMenu { background: @SURFACE; border: 1px solid @BORDER; border-radius: 10px; padding: 6px; }
QMenu::item { padding: 8px 22px 8px 14px; border-radius: 6px; }
QMenu::item:selected { background: @BLUE_SOFT; color: @INK; }
QMenu::separator { height: 1px; background: @BORDER; margin: 6px 8px; }

QFrame[card="true"] { background: @SURFACE; border: 1px solid @BORDER; border-radius: 20px; }
QFrame[card="true"][selected="true"] { border: 2px solid @BLUE; }
QFrame#dashed { border: 2px dashed @DASHED; border-radius: 20px; background: transparent; }
QFrame#art { background: @ART_BG; border-radius: 18px; }
QFrame#softbox { background: @SOFT; border-radius: 14px; }
QFrame#decision { background: @AMBER_BG; border: 1px solid @DECISION_BORDER; border-radius: 16px; }
QFrame#row { border-top: 1px solid @BORDER; }
QFrame#segments { background: @SEGMENTS; border-radius: 14px; }
QFrame#footer { background: @FOOTER_BG; border-radius: 20px; }
QFrame#sidebarRow { border-radius: 10px; }
QFrame#sidebarRow:hover { background: @SURFACE; }
QLabel#footerMain { color: white; font-size: 15px; font-weight: 700; }
QLabel#footerSub { color: #CBD5E1; font-size: 13px; }
QLabel#footerWarn { color: #FCD34D; font-size: 13px; font-weight: 700; }

QLabel[role="title"] { font-size: 28px; font-weight: 800; }
QLabel[role="hero"] { font-size: 24px; font-weight: 800; }
QLabel[role="h2"] { font-size: 18px; font-weight: 800; }
QLabel[role="h3"] { font-size: 15px; font-weight: 700; }
QLabel[role="muted"] { color: @MUTED; font-size: 14px; }
QLabel[role="small"] { color: @MUTED; font-size: 13px; }
QLabel[role="body"] { color: @NEUTRAL_TEXT; font-size: 14px; }
QLabel[role="eyebrow"] { color: @MUTED; font-size: 11px; font-weight: 800; letter-spacing: 0.5px; }
QLabel[role="mono"] { font-family: @MONO; font-size: 13px; }
QLabel[role="big"] { font-size: 18px; font-weight: 800; }

QPushButton { border: none; border-radius: 12px; padding: 0 18px; min-height: 42px;
              font-weight: 600; background: transparent; }
QPushButton[variant="primary"] { background: @BLUE; color: white; font-weight: 700; }
QPushButton[variant="primary"]:hover { background: @BLUE_DARK; }
QPushButton[variant="primary"]:disabled { background: @BTN_DISABLED_BG; color: @BTN_DISABLED_FG; }
QPushButton[variant="secondary"] { background: @SURFACE; border: 1px solid @CONTROL; font-weight: 700; }
QPushButton[variant="secondary"]:hover { background: @SOFT; border-color: @CONTROL_HOVER; }
QPushButton[variant="secondary"]:disabled { color: @FAINT; border-color: @BORDER; }
QPushButton[variant="soft"] { background: @BLUE_SOFT; color: @BLUE_DARK; font-weight: 700; }
QPushButton[variant="soft"]:hover { background: @BLUE_SOFT_HOVER; }
QPushButton[variant="danger"] { background: @RED_SOFT; color: @RED; font-weight: 700; }
QPushButton[variant="danger"]:hover { background: @RED_SOFT_HOVER; }
QPushButton[variant="link"] { color: @BLUE; font-weight: 700; padding: 0 2px; min-height: 30px; text-align: left; }
QPushButton[variant="link"]:hover { color: @BLUE_DARK; text-decoration: underline; }
QPushButton[variant="folderlink"] { color: @INK; font-weight: 600; padding: 0 4px; min-height: 32px; text-align: left; }
QPushButton[variant="folderlink"]:hover { color: @BLUE; text-decoration: underline; }
QPushButton[variant="dangerlink"] { color: @RED; font-weight: 700; padding: 0 10px; min-height: 34px; border-radius: 10px; }
QPushButton[variant="dangerlink"]:hover { background: @RED_SOFT; }
QPushButton[variant="choice"] { background: @SURFACE; border: 2px solid @CONTROL; min-height: 38px;
                                padding: 0 14px; font-size: 13px; font-weight: 600; }
QPushButton[variant="choice"]:hover { border-color: @CONTROL_HOVER; background: @SOFT; }
QPushButton[variant="choice"]:checked { background: @BLUE; border-color: @BLUE; color: white; font-weight: 700; }
QPushButton[variant="small"] { background: @SURFACE; border: 1px solid @CONTROL; min-height: 34px;
                               padding: 0 12px; font-size: 13px; font-weight: 600; border-radius: 10px; }
QPushButton[variant="small"]:hover { border-color: @CONTROL_HOVER; background: @SOFT; }
QPushButton[variant="small"]:disabled { color: @FAINT; border-color: @BORDER; }
QPushButton[variant="nav"] { text-align: left; padding: 0 14px; color: @TEXT2; font-size: 15px; min-height: 44px; }
QPushButton[variant="nav"]:hover { background: @SOFT; }
QPushButton[variant="nav"]:checked { background: @BLUE_SOFT; color: @BLUE_DARK; font-weight: 700; }
QPushButton[variant="segment"] { color: @TEXT2; border-radius: 10px; padding: 0 18px; min-height: 36px; font-weight: 700; }
QPushButton[variant="segment"]:hover { color: @INK; }
QPushButton[variant="segment"]:checked { background: @SURFACE; color: @INK; }
QPushButton[variant="footer"] { border: 1px solid #475569; color: white; font-weight: 700; }
QPushButton[variant="footer"]:hover { background: #1E293B; }
QFrame#footer QPushButton[variant="primary"]:disabled { background: #1E293B; color: #64748B; }
QPushButton[variant="icon"] { background: @SURFACE; border: 1px solid @BORDER; padding: 0; border-radius: 10px;
                              min-width: 40px; max-width: 40px; min-height: 40px; max-height: 40px; }
QPushButton[variant="icon"]:hover { background: @SOFT; border-color: @CONTROL_HOVER; }
QPushButton[variant="chip"] { background: @TILE; border-radius: 10px; min-height: 34px; padding: 0 12px;
                              font-family: @MONO; font-size: 13px; font-weight: 400; }
QPushButton[variant="chip"]:hover { background: @RED_SOFT; color: @RED; }
QPushButton[variant="dashed"] { border: 1px dashed @CONTROL_HOVER; border-radius: 10px; min-height: 34px;
                                padding: 0 14px; color: @BLUE_DARK; font-size: 13px; font-weight: 700; }
QPushButton[variant="dashed"]:hover { background: @BLUE_SOFT; }

QLineEdit, QComboBox { background: @SURFACE; border: 1px solid @CONTROL; border-radius: 10px;
                       padding: 0 12px; min-height: 40px; }
QLineEdit:focus, QComboBox:focus { border: 2px solid @BLUE; }
QLineEdit:read-only { background: @SOFT; color: @MUTED; }
QComboBox::drop-down { border: none; width: 34px; }
QComboBox::down-arrow { image: url(@CHEVRON); width: 14px; height: 14px; }
QComboBox QAbstractItemView { background: @SURFACE; border: 1px solid @BORDER; selection-background-color: @BLUE_SOFT;
                              selection-color: @INK; outline: none; padding: 4px; }
QListWidget { background: @SURFACE; border: 1px solid @CONTROL; border-radius: 12px; padding: 4px; outline: none; }
QListWidget::item { border-radius: 8px; padding: 8px; }
QListWidget::item:selected { background: @BLUE_SOFT; color: @INK; }
QCheckBox { spacing: 10px; }
QCheckBox::indicator { width: 18px; height: 18px; border: 2px solid @CONTROL_HOVER; border-radius: 6px;
                       background: @SURFACE; }
QCheckBox::indicator:hover { border-color: @BLUE; }
QCheckBox::indicator:checked { background: @BLUE; border-color: @BLUE; image: url(@CHECK); }
QCheckBox::indicator:disabled { background: @SOFT; border-color: @CONTROL; }
QRadioButton { spacing: 8px; }

QProgressBar { background: @TRACK; border: none; border-radius: 3px; max-height: 6px; min-height: 6px; }
QProgressBar::chunk { background: @BLUE; border-radius: 3px; }

QScrollBar:vertical { background: transparent; width: 12px; margin: 4px 2px; }
QScrollBar::handle:vertical { background: @DASHED; border-radius: 4px; min-height: 40px; }
QScrollBar::handle:vertical:hover { background: @CONTROL_HOVER; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { height: 0; }
"""


def _image(name: str, color: str, stroke: float, cache_dir: Path | None = None) -> str:
    """Icône enregistrée en PNG pour la feuille de style (avec une version @2x haute densité)."""
    from . import icons

    folder = cache_dir if cache_dir is not None else (Path(tempfile.gettempdir()) / "diskdenc")
    folder.mkdir(parents=True, exist_ok=True)
    tag = f"{name}_{color.lstrip('#').lower()}"
    for scale, suffix in ((1, ""), (2, "@2x")):
        target = folder / f"{tag}{suffix}.png"
        pixmap = QPixmap(14 * scale, 14 * scale)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        QSvgRenderer(QByteArray(icons.svg(name, color, stroke).encode())).render(painter)
        painter.end()
        pixmap.save(str(target))
    return (folder / f"{tag}.png").as_posix()


def _pick_font() -> str:
    families = set(QFontDatabase.families())
    for family in ("Segoe UI Variable Text", "Segoe UI", "Ubuntu", "Inter", "Cantarell", "Noto Sans", "DejaVu Sans"):
        if family in families:
            return family
    return QApplication.font().family()


def wants_dark(mode: str) -> bool:
    """mode : "auto" (comme le système), "light" ou "dark"."""
    if mode in ("light", "dark"):
        return mode == "dark"
    return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark


def apply_title_bar(window: QWidget) -> None:
    """Barre de titre Windows sombre ou claire, assortie au thème."""
    if sys.platform != "win32":
        return
    import ctypes

    value = ctypes.c_int(1 if IS_DARK else 0)
    with contextlib.suppress(Exception):  # DWMWA_USE_IMMERSIVE_DARK_MODE = 20 (Windows 10 20H1+)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(int(window.winId()), 20, ctypes.byref(value),
                                                   ctypes.sizeof(value))


def apply_theme(app: QApplication, mode: str = "auto", cache_dir: Path | None = None) -> None:
    """À appeler avant de créer la fenêtre : les écrans lisent les couleurs en se construisant."""
    global IS_DARK
    IS_DARK = wants_dark(mode)
    globals().update(DARK if IS_DARK else LIGHT)
    app.setStyle("Fusion")
    family = _pick_font()
    app.setFont(QFont(family, 10))

    palette = QPalette()
    palette.setColor(QPalette.Window, QColor(BG))
    palette.setColor(QPalette.Base, QColor(SURFACE))
    palette.setColor(QPalette.AlternateBase, QColor(SOFT))
    palette.setColor(QPalette.Text, QColor(INK))
    palette.setColor(QPalette.WindowText, QColor(INK))
    palette.setColor(QPalette.ButtonText, QColor(INK))
    palette.setColor(QPalette.Button, QColor(SURFACE))
    palette.setColor(QPalette.Highlight, QColor(BLUE))
    palette.setColor(QPalette.HighlightedText, QColor("white"))
    palette.setColor(QPalette.PlaceholderText, QColor(FAINT))
    app.setPalette(palette)

    qss = (_QSS.replace("@FONT", family).replace("@MONO", MONO)
           .replace("@CHECK", _image("check", "#FFFFFF", 3.2, cache_dir))
           .replace("@CHEVRON", _image("chevron_down", TEXT2, 2.2, cache_dir)))
    for name, value in sorted(LIGHT.items(), key=lambda kv: -len(kv[0])):
        qss = qss.replace("@" + name, globals()[name])
    app.setStyleSheet(qss)
