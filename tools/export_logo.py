"""Génère les icônes de disKdenc (Windows .ico et tailles Linux PNG) à partir de assets/logo.png.

Usage :
    .venv\\Scripts\\python tools\\export_logo.py
    python3 tools/export_logo.py --linux-icons build/deb/usr/share/icons/hicolor
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QGuiApplication, QImage

ROOT = Path(__file__).resolve().parent.parent
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
LINUX_SIZES = (16, 24, 32, 48, 64, 128, 256, 512)


def png_bytes(image: QImage) -> bytes:
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(buffer.data())


def write_ico(source: QImage, path: Path) -> None:
    """Fichier .ico contenant une image PNG par taille (format accepté depuis Windows Vista)."""
    images = [
        png_bytes(source.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        for size in ICO_SIZES
    ]
    header = (0).to_bytes(2, "little") + (1).to_bytes(2, "little") + len(images).to_bytes(2, "little")
    entries, offset = b"", 6 + 16 * len(images)
    for size, data in zip(ICO_SIZES, images):
        dim = 0 if size == 256 else size  # 0 signifie 256
        entries += (
            bytes([dim, dim, 0, 0])
            + (1).to_bytes(2, "little")
            + (32).to_bytes(2, "little")
            + len(data).to_bytes(4, "little")
            + offset.to_bytes(4, "little")
        )
        offset += len(data)
    path.write_bytes(header + entries + b"".join(images))


def export_linux_icons(source: QImage, hicolor_dir: Path) -> None:
    """Exporte les icônes PNG dans la hiérarchie freedesktop hicolor."""
    for size in LINUX_SIZES:
        target_dir = hicolor_dir / f"{size}x{size}" / "apps"
        target_dir.mkdir(parents=True, exist_ok=True)
        scaled = source.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        scaled.save(str(target_dir / "diskdenc.png"), "PNG")


def main() -> int:
    parser = argparse.ArgumentParser(description="Exporte les icônes de disKdenc depuis assets/logo.png")
    parser.add_argument("--linux-icons", type=Path, help="Dossier hicolor cible pour les icônes Linux")
    args = parser.parse_args()

    _app = QGuiApplication(sys.argv[:1])
    assets = ROOT / "assets"
    logo_path = assets / "logo.png"
    source = QImage(str(logo_path))
    if source.isNull():
        print(f"Erreur : impossible de charger {logo_path}", file=sys.stderr)
        return 1

    write_ico(source, assets / "diskdenc.ico")
    if args.linux_icons:
        export_linux_icons(source, args.linux_icons)
    print("Icônes exportées depuis", logo_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
