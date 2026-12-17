"""Icônes (tracés au trait), logo officiel et illustrations SVG adaptées à chaque appareil."""
from __future__ import annotations

import html
import sys
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QGuiApplication, QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

PATHS = {
    "home": '<path d="M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6h-6v6H4a1 1 0 0 1-1-1z"/>',
    "folder": '<path d="M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2.5h8.5A1.5 1.5 0 0 1 21 9v9.5a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 18.5z"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "sliders": '<path d="M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1"/><circle cx="15" cy="6" r="2"/>'
               '<circle cx="9" cy="12" r="2"/><circle cx="17" cy="18" r="2"/>',
    "hdd": '<rect x="3" y="13" width="18" height="7" rx="2"/><path d="M5.5 13 8 4h8l2.5 9"/><circle cx="17" cy="16.5" r="1"/>',
    "card": '<path d="M6 3h9l4 4v13a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z"/><path d="M9 3v4M12 3v4"/>',
    "usb": '<rect x="7" y="9" width="10" height="12" rx="2"/><path d="M9 9V4h6v5"/><path d="M11 6.5h2"/>',
    "laptop": '<rect x="4" y="5" width="16" height="11" rx="1.5"/><path d="M2 19h20"/>',
    "arrow_right": '<path d="M5 12h14M13 6l6 6-6 6"/>',
    "arrow_left": '<path d="M19 12H5M11 6l-6 6 6 6"/>',
    "swap": '<path d="M4 8h14M14 4l4 4-4 4M20 16H6M10 12l-4 4 4 4"/>',
    "alert": '<path d="M12 4 2.5 20h19z"/><path d="M12 10v4M12 17h.01"/>',
    "refresh": '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 5v6h-6"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "check": '<path d="M5 12.5 10 17l9-10"/>',
    "file": '<path d="M7 3h7l5 5v12a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z"/><path d="M14 3v5h5"/>',
    "move": '<path d="M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2.5h8.5A1.5 1.5 0 0 1 21 9v9.5a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 18.5z"/>'
            '<path d="M9 14h6M13 12l2 2-2 2"/>',
    "chevron_down": '<path d="M6 9l6 6 6-6"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4'
           'M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    "pause": '<path d="M9 5v14M15 5v14"/>',
    "play": '<path d="M7 5v14l11-7z"/>',
    "x": '<path d="M6 6l12 12M18 6 6 18"/>',
    "trash": '<path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/>',
    "pencil": '<path d="M4 20h4L19 9l-4-4L4 16z"/>',
    "shield": '<path d="M12 3 4 6v6c0 4.5 3.4 8 8 9 4.6-1 8-4.5 8-9V6z"/><path d="M9 12l2 2 4-4"/>',
    "open": '<path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
    "eject": '<path d="M5 14 12 6l7 8z"/><path d="M5 18h14"/>',
}


def svg(name: str, color: str, stroke: float = 1.8, fill: str = "none") -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="{fill}" stroke="{color}" '
            f'stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round">{PATHS[name]}</svg>')


def render(svg_text: str, width: int, height: int) -> QPixmap:
    screen = QGuiApplication.primaryScreen()
    dpr = screen.devicePixelRatio() if screen else 1.0
    pixmap = QPixmap(int(width * dpr), int(height * dpr))
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    QSvgRenderer(QByteArray(svg_text.encode())).render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(dpr)
    return pixmap


@lru_cache(maxsize=512)
def pixmap(name: str, color: str, size: int = 20, stroke: float = 1.8, fill: str = "none") -> QPixmap:
    return render(svg(name, color, stroke, fill), size, size)


def icon(name: str, color: str, size: int = 20, stroke: float = 1.8) -> QIcon:
    return QIcon(pixmap(name, color, size, stroke))


# Repli vectoriel assorti au nouveau logo émeraude si assets/logo.png est introuvable.
APP_LOGO = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<defs><linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0%" stop-color="#044732"/><stop offset="100%" stop-color="#059669"/>'
    '</linearGradient></defs>'
    '<rect width="64" height="64" rx="15" fill="url(#bg)"/>'
    '<path d="M25 27a15 15 0 1 1 25 11" fill="none" stroke="#ECFDF5" stroke-width="4.5" stroke-linecap="round"/>'
    '<path d="M46 27l5 5-6 3z" fill="#ECFDF5"/>'
    '<path d="M39 17v8l5 3" fill="none" stroke="#ECFDF5" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"/>'
    '<path d="M12 43l5-14a2 2 0 0 1 2-1.4h16a2 2 0 0 1 2 1.4l5 14v5a3 3 0 0 1-3 3H15a3 3 0 0 1-3-3z" fill="#ECFDF5"/>'
    '<circle cx="27" cy="34.5" r="4" fill="#065F46"/>'
    '<rect x="12" y="42.5" width="30" height="2" fill="#065F46"/>'
    '<circle cx="36" cy="47.5" r="2" fill="#10B981"/>'
    '</svg>'
)


def _logo_asset_path() -> Path | None:
    """Cherche assets/logo.png (en mode installé PyInstaller, depuis les sources, ou sous Linux)."""
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "assets" / "logo.png")
        candidates.append(Path(sys.executable).resolve().parent / "assets" / "logo.png")
    candidates.append(Path(__file__).resolve().parents[2] / "assets" / "logo.png")
    candidates.append(Path("/opt/diskdenc/assets/logo.png"))
    candidates.append(Path("/usr/share/icons/hicolor/512x512/apps/diskdenc.png"))
    for path in candidates:
        if path.is_file():
            return path
    return None


@lru_cache(maxsize=1)
def _logo_source_image() -> QImage | None:
    path = _logo_asset_path()
    if path is None:
        return None
    img = QImage(str(path))
    return None if img.isNull() else img


@lru_cache(maxsize=32)
def app_logo_pixmap(size: int = 40) -> QPixmap:
    """Pixmap haute densité du logo officiel de disKdenc."""
    source = _logo_source_image()
    if source is None:
        return render(APP_LOGO, size, size)
    screen = QGuiApplication.primaryScreen()
    dpr = screen.devicePixelRatio() if screen else 1.0
    px = max(1, int(round(size * dpr)))
    scaled = source.scaled(px, px, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    pm = QPixmap.fromImage(scaled)
    pm.setDevicePixelRatio(dpr)
    return pm


def app_icon() -> QIcon:
    source = _logo_source_image()
    result = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        if source is not None:
            scaled = source.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            result.addPixmap(QPixmap.fromImage(scaled))
        else:
            result.addPixmap(render(APP_LOGO, size, size))
    return result


# --- Illustrations SVG de l'accueil (adaptées au type d'appareil identifié) ---

_ART_DISK = """
<rect x="336" y="42" width="96" height="128" rx="16" fill="#334155"/>
<rect x="348" y="54" width="72" height="86" rx="10" fill="#1E293B"/>
<circle cx="384" cy="97" r="27" fill="#475569"/>
<circle cx="384" cy="97" r="8" fill="#94A3B8"/>
<path d="M384 97l18 18" stroke="#CBD5E1" stroke-width="3" stroke-linecap="round"/>
<circle cx="416" cy="156" r="4.5" fill="@LED"/>
<rect x="352" y="153" width="34" height="5" rx="2.5" fill="#475569"/>
"""

_ART_CARD = """
<path d="M346 46h56l26 26v94a10 10 0 0 1-10 10h-72a10 10 0 0 1-10-10V56a10 10 0 0 1 10-10z" fill="@CARD"/>
<path d="M356 48v22M368 48v22M380 48v22M392 48v22" stroke="#FFEDD5" stroke-width="5" stroke-linecap="round"/>
<rect x="348" y="96" width="68" height="62" rx="8" fill="#FFF7ED"/>
<rect x="358" y="110" width="44" height="7" rx="3.5" fill="#FDBA74"/>
<rect x="358" y="124" width="32" height="7" rx="3.5" fill="#FED7AA"/>
<circle cx="404" cy="144" r="4.5" fill="@LED"/>
"""

_ART_USB = """
<rect x="364" y="42" width="40" height="34" rx="5" fill="#CBD5E1"/>
<rect x="372" y="51" width="9" height="12" rx="2" fill="#475569"/>
<rect x="387" y="51" width="9" height="12" rx="2" fill="#475569"/>
<rect x="350" y="72" width="68" height="100" rx="16" fill="#0F766E"/>
<rect x="360" y="84" width="48" height="58" rx="10" fill="#134E4A"/>
<path d="M384 98v28M376 108l8-10 8 10" fill="none" stroke="#99F6E4" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"/>
<circle cx="384" cy="158" r="4.5" fill="@LED"/>
"""

_ART_GENERIC = """
<rect x="330" y="46" width="92" height="122" rx="16" fill="#334155"/>
<rect x="342" y="58" width="68" height="82" rx="10" fill="#1E293B"/>
<circle cx="376" cy="99" r="25" fill="#475569"/>
<circle cx="376" cy="99" r="7" fill="#94A3B8"/>
<circle cx="406" cy="154" r="4" fill="@LED"/>
<path d="M408 118h22l10 10v38a4 4 0 0 1-4 4h-28a4 4 0 0 1-4-4v-44a4 4 0 0 1 4-4z" fill="@CARD"/>
<path d="M413 120v9M419 120v9M425 120v9" stroke="#FFEDD5" stroke-width="2.5" stroke-linecap="round"/>
<rect x="410" y="142" width="24" height="16" rx="3" fill="#FFEDD5"/>
"""

_ILLUSTRATION = """
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 460 226">
<circle cx="105" cy="96" r="82" fill="@HALO_PC"/>
<circle cx="384" cy="104" r="76" fill="@HALO_DEV"/>
<ellipse cx="105" cy="176" rx="96" ry="7" fill="@SHADOW"/>
<ellipse cx="384" cy="180" rx="60" ry="6.5" fill="@SHADOW"/>
<rect x="22" y="34" width="166" height="110" rx="10" fill="#1E293B"/>
<rect x="30" y="42" width="150" height="94" rx="4" fill="#DBEAFE"/>
<path d="M46 62a4 4 0 0 1 4-4h12l5 5h17a4 4 0 0 1 4 4v19a4 4 0 0 1-4 4H50a4 4 0 0 1-4-4z" fill="#2563EB"/>
<path d="M96 62a4 4 0 0 1 4-4h12l5 5h17a4 4 0 0 1 4 4v19a4 4 0 0 1-4 4h-34a4 4 0 0 1-4-4z" fill="#60A5FA"/>
<path d="M146 62a4 4 0 0 1 4-4h8l4 4v28h-12a4 4 0 0 1-4-4z" fill="#93C5FD"/>
<rect x="46" y="102" width="72" height="7" rx="3.5" fill="#93C5FD"/>
<rect x="46" y="115" width="46" height="7" rx="3.5" fill="#BFDBFE"/>
<path d="M16 144H194L208 160Q209 165 204 165H6Q1 165 2 160Z" fill="#CBD5E1"/>
<path d="M86 144h38v3a3 3 0 0 1-3 3H89a3 3 0 0 1-3-3z" fill="#94A3B8"/>

<rect x="214" y="68" width="100" height="68" rx="34" fill="@PILL_BG"/>
<g opacity="@OP_RIGHT">
<path d="M232 90H292" stroke="#2563EB" stroke-width="4" stroke-linecap="round" stroke-dasharray="2 9"/>
<path d="M286 82l10 8-10 8" fill="none" stroke="#2563EB" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>
</g>
<g opacity="@OP_LEFT">
<path d="M296 114H236" stroke="#EA580C" stroke-width="4" stroke-linecap="round" stroke-dasharray="2 9"/>
<path d="M242 106l-10 8 10 8" fill="none" stroke="#EA580C" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>
</g>

@DEVICE_ART

<text x="105" y="206" text-anchor="middle" font-family="Segoe UI, Ubuntu, Inter, sans-serif" font-size="14" font-weight="700" fill="@CAPTION">Ton PC</text>
<text x="384" y="206" text-anchor="middle" font-family="Segoe UI, Ubuntu, Inter, sans-serif" font-size="14" font-weight="700" fill="@CAPTION">@DEV_CAPTION</text>
</svg>
"""


def _short_caption(text: str, limit: int = 20) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def illustration(
    connected: bool,
    *,
    kind: str | None = None,
    device_name: str = "",
    to_device: bool | None = None,
    to_pc: bool | None = None,
) -> bytes:
    """Illustration SVG adaptée au type d'appareil identifié et au sens des transferts."""
    from . import theme

    if kind == "card":
        art = _ART_CARD
        default_caption = "Carte mémoire"
        halo_dev = "#3A2A22" if theme.IS_DARK else "#FFEEDF"
    elif kind == "usb":
        art = _ART_USB
        default_caption = "Clé USB"
        halo_dev = "#143834" if theme.IS_DARK else "#CCFBF1"
    elif kind == "disk":
        art = _ART_DISK
        default_caption = "Disque externe"
        halo_dev = "#1E3360" if theme.IS_DARK else "#E0F2FE"
    else:
        art = _ART_GENERIC
        default_caption = "Disque / carte" if connected else "En attente…"
        halo_dev = "#3A2A22" if theme.IS_DARK else "#FFEEDF"

    if not connected:
        op_right = op_left = "0.22"
    elif to_device is None and to_pc is None:
        op_right = op_left = "1"
    else:
        op_right = "1" if to_device else "0.22"
        op_left = "1" if to_pc else "0.22"

    caption = html.escape(_short_caption(device_name or default_caption))
    text = (
        _ILLUSTRATION.replace("@DEVICE_ART", art)
        .replace("@LED", "#22C55E" if connected else "#64748B")
        .replace("@OP_RIGHT", op_right)
        .replace("@OP_LEFT", op_left)
        .replace("@CARD", "#EA580C" if connected else "#F3B78F")
        .replace("@HALO_PC", "#1E3360" if theme.IS_DARK else "#E3ECFF")
        .replace("@HALO_DEV", halo_dev)
        .replace("@SHADOW", "#22314D" if theme.IS_DARK else "#D5DDEA")
        .replace("@PILL_BG", "#22314D" if theme.IS_DARK else "#FFFFFF")
        .replace("@CAPTION", "#C3CCDB" if theme.IS_DARK else "#334155")
        .replace("@DEV_CAPTION", caption)
    )
    return text.encode("utf-8")
