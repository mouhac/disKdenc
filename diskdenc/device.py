"""Reconnaître un support externe (disque, carte, clé USB) sur Windows et Linux Ubuntu.

Chaque support porte un petit fichier caché .diskdenc/identite.json avec un identifiant unique.
"""
from __future__ import annotations

import json
import os
import re
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Iterable

from ._rust import RUST
from .fsutil import APP_DIR, IS_WINDOWS, app_dir

if TYPE_CHECKING:
    from .config import Config

IDENTITY_FILE = "identite.json"
IS_LINUX = sys.platform.startswith("linux")

_LINUX_VIRTUAL_FS = {
    "proc", "sysfs", "tmpfs", "devtmpfs", "devpts", "cgroup", "cgroup2", "pstore",
    "securityfs", "debugfs", "tracefs", "configfs", "fusectl", "hugetlbfs", "mqueue",
    "autofs", "squashfs", "overlay", "ramfs", "rpc_pipefs", "binfmt_misc", "efivarfs",
    "fuse.portal", "fuse.gvfsd-fuse", "nsfs",
}
_LINUX_MOUNT_PREFIXES = ("/media/", "/run/media/", "/mnt/")


def read_identity(root: Path | str) -> dict | None:
    try:
        data = json.loads((Path(root) / APP_DIR / IDENTITY_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("id") else None


def write_identity(root: Path | str, name: str, kind: str) -> dict:
    data = {
        "id": uuid.uuid4().hex,
        "nom": name,
        "type": kind,
        "cree_le": datetime.now().isoformat(timespec="seconds"),
    }
    with open(os.path.join(app_dir(root), IDENTITY_FILE), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return data


def update_identity_name(root: Path | str, name: str) -> None:
    """Met à jour le nom enregistré dans .diskdenc/identite.json s'il existe."""
    data = read_identity(root)
    if data is None:
        return
    data["nom"] = name
    try:
        with open(os.path.join(app_dir(root), IDENTITY_FILE), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def _unescape_mount_path(raw: str) -> str:
    """Décode les échappements octaux de /proc/mounts (ex. \\040 -> espace)."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), raw)


def _linux_mounts() -> list[tuple[str, str, str]]:
    """Renvoie [(device, mount_point, fs_type)] depuis /proc/mounts."""
    mounts: list[tuple[str, str, str]] = []
    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 3:
                    dev = _unescape_mount_path(parts[0])
                    mp = _unescape_mount_path(parts[1])
                    fstype = parts[2]
                    mounts.append((dev, mp, fstype))
    except OSError:
        pass
    return mounts


def _linux_device_for_mount(root: Path | str) -> str | None:
    target = os.path.normpath(str(root))
    for dev, mp, _fs in _linux_mounts():
        if os.path.normpath(mp) == target:
            return dev
    return None


def _linux_by_dir_lookup(by_dir: str, device_path: str) -> str:
    """Cherche le nom du lien symbolique dans /dev/disk/by-label ou by-uuid pointant sur `device_path`."""
    try:
        real_dev = os.path.realpath(device_path)
    except OSError:
        return ""
    folder = Path(by_dir)
    if not folder.is_dir():
        return ""
    try:
        for entry in folder.iterdir():
            try:
                if os.path.realpath(str(entry)) == real_dev:
                    return entry.name.replace("\\x20", " ")
            except OSError:
                continue
    except OSError:
        pass
    return ""


def _linux_drive_roots() -> list[Path]:
    """Points de montage réels sous /media, /run/media et /mnt (jamais le dossier parent /media/<user>)."""
    roots: list[Path] = []
    seen: set[str] = set()
    for dev, mp, fstype in _linux_mounts():
        if fstype in _LINUX_VIRTUAL_FS:
            continue
        if not mp.startswith(_LINUX_MOUNT_PREFIXES):
            continue
        if not dev.startswith("/dev/") and not fstype.startswith("fuse"):
            continue
        norm = os.path.normpath(mp)
        if norm not in seen and Path(norm).is_dir():
            seen.add(norm)
            roots.append(Path(norm))
    return roots


def list_drive_roots() -> list[Path]:
    if RUST is not None:
        return [Path(p) for p in RUST.list_drive_roots_native()]
    if IS_WINDOWS:
        return _windows_drives()
    if IS_LINUX:
        return _linux_drive_roots()
    roots: list[Path] = []
    volumes = Path("/Volumes")
    if volumes.is_dir():
        for child in volumes.iterdir():
            if child.is_dir() and not child.is_symlink():
                roots.append(child)
    return roots


def _windows_drives() -> list[Path]:
    import ctypes
    import string

    kernel32 = ctypes.windll.kernel32
    # Évite la fenêtre « Veuillez insérer un disque » sur un lecteur de carte vide.
    kernel32.SetErrorMode(0x0001 | 0x8000)
    mask = kernel32.GetLogicalDrives()
    roots = []
    for i, letter in enumerate(string.ascii_uppercase):
        if mask >> i & 1:
            root = f"{letter}:\\"
            if kernel32.GetDriveTypeW(root) in (2, 3, 4):  # amovible, fixe, réseau
                roots.append(Path(root))
    return roots


def volume_label(root: Path | str) -> str:
    """Nom du lecteur tel qu'affiché par le gestionnaire de fichiers (ex. « Disque Perso »), ou ""."""
    if RUST is not None:
        return RUST.volume_label_native(str(root))
    if IS_WINDOWS:
        import ctypes

        buffer = ctypes.create_unicode_buffer(261)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(str(root), buffer, len(buffer),
                                                          None, None, None, None, 0)
        return buffer.value if ok else ""
    if IS_LINUX:
        dev = _linux_device_for_mount(root)
        if dev:
            lbl = _linux_by_dir_lookup("/dev/disk/by-label", dev)
            if lbl:
                return lbl
        return Path(root).name
    return Path(root).name


def volume_serial(root: Path | str) -> str:
    """Identifiant du volume (numéro de série Windows ou UUID de partition Linux), ou ""."""
    if RUST is not None:
        return RUST.volume_serial_native(str(root))
    if IS_WINDOWS:
        import ctypes

        serial = ctypes.c_uint32(0)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(str(root), None, 0, ctypes.byref(serial),
                                                          None, None, None, 0)
        return f"{serial.value:08X}" if ok else ""
    if IS_LINUX:
        dev = _linux_device_for_mount(root)
        if dev:
            uid = _linux_by_dir_lookup("/dev/disk/by-uuid", dev)
            if uid:
                return uid
        return ""
    return ""


def find_unknown(config: Config) -> list[Path]:
    """Disques, cartes et clés USB branchés que disKdenc ne connaît pas encore."""
    known = {d.id for d in list(config.devices)}
    if IS_WINDOWS:
        import ctypes

        system = os.environ.get("SystemDrive", "C:").upper()
        unknown = []
        for root in list_drive_roots():
            if str(root).upper().startswith(system) or ctypes.windll.kernel32.GetDriveTypeW(str(root)) not in (2, 3):
                continue
            identity = read_identity(root)
            if identity and identity["id"] in known:
                continue
            try:
                if not any(True for _ in os.scandir(root)) and not volume_serial(root):
                    continue  # lecteur de carte vide
            except OSError:
                continue
            unknown.append(root)
        return unknown
    if IS_LINUX:
        unknown = []
        for root in list_drive_roots():
            identity = read_identity(root)
            if identity and identity["id"] in known:
                continue
            try:
                os.scandir(root).close()
            except OSError:
                continue
            unknown.append(root)
        return unknown
    return []


def find_connected(config: Config, extra_roots: Iterable[Path] = ()) -> dict[str, Path]:
    """{identifiant d'appareil: racine} pour chaque appareil connu actuellement branché.

    `extra_roots` : emplacements supplémentaires à examiner (dossiers d'essai).
    """
    known = {d.id for d in list(config.devices)}
    found: dict[str, Path] = {}
    for root in [*list_drive_roots(), *extra_roots]:
        identity = read_identity(root)
        if identity and identity["id"] in known:
            found.setdefault(identity["id"], root)
    return found
