#!/usr/bin/env bash
# Compile le moteur Rust, emballe l'interface PySide6 avec PyInstaller et fabrique le paquet Ubuntu .deb.
# Usage depuis la racine du projet : bash packaging/linux/build-deb.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

if [[ -z "${PYTHON:-}" ]]; then
    if [[ -x "$ROOT/.venv/bin/python" ]]; then
        PYTHON="$ROOT/.venv/bin/python"
    else
        PYTHON="python3"
    fi
fi
VERSION="$("$PYTHON" -c 'import diskdenc; print(diskdenc.__version__)')"
ARCH="$(dpkg --print-architecture)"
PKG_DIR="$ROOT/build/deb-stage"
OUT_DEB="$ROOT/dist/diskdenc_${VERSION}_${ARCH}.deb"

echo "=== disKdenc ${VERSION} (${ARCH}) : construction du paquet Ubuntu .deb ==="

echo "1/4 Compilation du moteur natif Rust (PyO3 + CLI)..."
export PYO3_PYTHON="$(command -v "$PYTHON")"
cargo build --release --manifest-path rust/Cargo.toml -p diskdenc-py -p diskdenc-cli

SO_SRC=""
for candidate in rust/target/release/lib_diskdenc_rust.so rust/target/release/_diskdenc_rust.so; do
    if [[ -f "$candidate" ]]; then
        SO_SRC="$candidate"
        break
    fi
done
if [[ -z "$SO_SRC" ]]; then
    echo "Erreur : bibliothèque Rust PyO3 introuvable dans rust/target/release/" >&2
    exit 1
fi
cp -f "$SO_SRC" diskdenc/_diskdenc_rust.so

echo "2/4 Empaquetage de l'application avec PyInstaller..."
"$PYTHON" -m PyInstaller packaging/disKdenc.spec --noconfirm --log-level WARN --distpath dist --workpath build

echo "3/4 Préparation de l'arborescence Debian..."
rm -rf "$PKG_DIR"
mkdir -p \
    "$PKG_DIR/DEBIAN" \
    "$PKG_DIR/opt/diskdenc" \
    "$PKG_DIR/usr/bin" \
    "$PKG_DIR/usr/share/applications" \
    "$PKG_DIR/usr/share/icons/hicolor"

cp -a dist/diskdenc/. "$PKG_DIR/opt/diskdenc/"
if [[ -f rust/target/release/diskdenc ]]; then
    cp -f rust/target/release/diskdenc "$PKG_DIR/opt/diskdenc/diskdenc-cli"
    chmod 755 "$PKG_DIR/opt/diskdenc/diskdenc-cli"
fi
chmod 755 "$PKG_DIR/opt/diskdenc/diskdenc"

ln -sf /opt/diskdenc/diskdenc "$PKG_DIR/usr/bin/diskdenc"
if [[ -f "$PKG_DIR/opt/diskdenc/diskdenc-cli" ]]; then
    ln -sf /opt/diskdenc/diskdenc-cli "$PKG_DIR/usr/bin/diskdenc-cli"
fi

install -m 644 packaging/linux/diskdenc.desktop "$PKG_DIR/usr/share/applications/diskdenc.desktop"

QT_QPA_PLATFORM=offscreen "$PYTHON" tools/export_logo.py --linux-icons "$PKG_DIR/usr/share/icons/hicolor"

INSTALLED_SIZE="$(du -sk "$PKG_DIR/opt" "$PKG_DIR/usr" | awk '{s+=$1} END {print s}')"

cat > "$PKG_DIR/DEBIAN/control" <<EOF
Package: diskdenc
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: ${ARCH}
Installed-Size: ${INSTALLED_SIZE}
Depends: libc6, libgl1, libegl1, libxkbcommon0, libxkbcommon-x11-0, libdbus-1-3, libxcb-cursor0 | libxcb1, libfontconfig1, udisks2
Maintainer: Mouhamed Cissé <mouha.cisse007@gmail.com>
Homepage: https://github.com/mouhac/disKdenc
Description: Synchronisation simple et sûre de dossiers entre PC et supports externes
 disKdenc synchronise tes dossiers entre ton PC et tes disques externes,
 cartes mémoire ou clés USB. Seules les différences sont transférées et
 rien n'est jamais supprimé sans ta validation (cœur Rust + interface Qt).
EOF

cat > "$PKG_DIR/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
EOF
chmod 755 "$PKG_DIR/DEBIAN/postinst"

cat > "$PKG_DIR/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
EOF
chmod 755 "$PKG_DIR/DEBIAN/postrm"

echo "4/4 Construction du paquet .deb..."
mkdir -p "$ROOT/dist"
dpkg-deb --build --root-owner-group "$PKG_DIR" "$OUT_DEB"
echo "Terminé : $OUT_DEB"
