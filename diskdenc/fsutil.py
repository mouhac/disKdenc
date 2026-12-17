"""Opérations sur les fichiers : chemins longs Windows, copie sûre, corbeille."""
from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import stat
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from ._rust import RUST

IS_WINDOWS = os.name == "nt"
APP_DIR = ".diskdenc"       # dossier caché de disKdenc à la racine de chaque paire / appareil
TRASH_DIR = "corbeille"
TMP_SUFFIX = ".diskdenc-tmp"


def long_path(path: Path | str) -> str:
    """Chemin absolu, préfixé par \\\\?\\ sous Windows pour dépasser la limite de 260 caractères."""
    p = os.path.abspath(str(path))
    if not IS_WINDOWS or p.startswith("\\\\?\\"):
        return p
    if p.startswith("\\\\"):  # partage réseau \\serveur\dossier
        return "\\\\?\\UNC\\" + p[2:]
    return "\\\\?\\" + p


def join(root: Path | str, rel: str) -> str:
    """Chemin système complet d'un chemin relatif « a/b/c.txt »."""
    return os.path.join(long_path(root), rel.replace("/", os.sep))


def make_hidden(path: str) -> None:
    if IS_WINDOWS:
        import ctypes
        with contextlib.suppress(Exception):
            ctypes.windll.kernel32.SetFileAttributesW(path, 0x2)  # FILE_ATTRIBUTE_HIDDEN


def app_dir(root: Path | str) -> str:
    """Dossier caché .diskdenc d'une racine (créé si besoin)."""
    path = join(root, APP_DIR)
    if not os.path.isdir(path):
        os.makedirs(path, exist_ok=True)
        make_hidden(path)
    return path


def _native_file_hash(path: str, chunk: int = 1024 * 1024) -> str:
    if RUST is not None:
        return RUST.file_hash_blake3(path)
    digest = hashlib.blake2b(digest_size=32)
    with open(path, "rb") as f:
        while block := f.read(chunk):
            digest.update(block)
    return digest.hexdigest()


file_hash = _native_file_hash


def clear_readonly(path: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        mode = os.stat(path).st_mode
        if not mode & stat.S_IWRITE:
            os.chmod(path, mode | stat.S_IWRITE)


def safe_copy(
    src: str,
    dst: str,
    verify: bool = True,
    before_replace: Callable[[], None] | None = None,
    *,
    on_chunk: Callable[[int], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    chunk_size: int = 1024 * 1024,
) -> int:
    """Copie src vers dst sans jamais laisser un fichier à moitié écrit.

    Utilise le moteur natif Rust (copie streamée + BLAKE3 SIMD à la volée + fsync)
    sauf si `file_hash` a été remplacé par un mock de test.
    """
    if RUST is not None and file_hash is _native_file_hash:
        return RUST.safe_copy_file(src, dst, verify, before_replace, on_chunk, should_stop)
    parent = os.path.dirname(dst)
    os.makedirs(parent, exist_ok=True)
    tmp = os.path.join(parent, "." + os.path.basename(dst) + TMP_SUFFIX)
    if os.path.exists(tmp):  # reste d'une copie interrompue
        clear_readonly(tmp)
        os.remove(tmp)
    try:
        src_stat = os.stat(src)
        expected_size = src_stat.st_size
        digest = hashlib.blake2b(digest_size=32) if verify else None
        written = 0
        with open(src, "rb") as fsrc, open(tmp, "wb") as fdst:
            while True:
                if should_stop is not None and should_stop():
                    raise InterruptedError("copie arrêtée par l'utilisateur")
                block = fsrc.read(chunk_size)
                if not block:
                    break
                fdst.write(block)
                if digest is not None:
                    digest.update(block)
                n = len(block)
                written += n
                if on_chunk is not None:
                    on_chunk(n)
            fdst.flush()
            with contextlib.suppress(OSError):
                os.fsync(fdst.fileno())
        os.utime(tmp, ns=(src_stat.st_atime_ns, src_stat.st_mtime_ns))
        size = os.path.getsize(src)
        if written != size or os.path.getsize(tmp) != size or size != expected_size:
            raise OSError(f"taille différente après la copie de {src}")
        if verify and file_hash(tmp) != digest.hexdigest():
            raise OSError(f"contenu différent après la copie de {src}")
        if os.path.exists(dst):
            clear_readonly(dst)
            if before_replace is not None:
                before_replace()
        os.replace(tmp, dst)
    except BaseException:
        with contextlib.suppress(OSError):
            clear_readonly(tmp)
            os.remove(tmp)
        raise
    return size


def remove_empty_parents(root: Path | str, rel: str) -> None:
    """Supprime les dossiers devenus vides au-dessus de `rel` (jamais la racine)."""
    parts = rel.split("/")[:-1]
    while parts:
        try:
            os.rmdir(join(root, "/".join(parts)))
        except OSError:
            return
        parts.pop()


def move_file(root: Path | str, src_rel: str, dst_rel: str) -> None:
    """Déplace/renomme un fichier à l'intérieur d'une même racine, sans rien écraser."""
    if RUST is not None:
        RUST.move_file_rel(str(root), src_rel, dst_rel)
        return
    src, dst = join(root, src_rel), join(root, dst_rel)
    if os.path.exists(dst) and os.path.normcase(src) != os.path.normcase(dst):
        raise FileExistsError(f"{dst_rel} existe déjà")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    os.rename(src, dst)
    remove_empty_parents(root, src_rel)


def move_to_trash(root: Path | str, rel: str, stamp: str) -> str:
    """Met un fichier dans la corbeille de la racine : .diskdenc/corbeille/<date>/<chemin>."""
    if RUST is not None:
        return RUST.move_to_trash_rel(str(root), rel, stamp)
    src = join(root, rel)
    clear_readonly(src)
    base_trash = os.path.join(app_dir(root), TRASH_DIR, stamp)
    dst = os.path.join(base_trash, rel.replace("/", os.sep))
    if os.path.exists(dst):
        # Évite d'écraser un fichier déjà mis en corbeille à la même seconde.
        alt_rel = conflict_name(rel, "copie", lambda r: os.path.exists(os.path.join(base_trash, r.replace("/", os.sep))))
        dst = os.path.join(base_trash, alt_rel.replace("/", os.sep))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    os.replace(src, dst)
    remove_empty_parents(root, rel)
    return dst


def open_in_explorer(path: Path | str) -> None:
    """Ouvre un dossier dans le gestionnaire de fichiers du système."""
    import subprocess
    import sys

    target = str(path)
    if not os.path.exists(target):
        raise FileNotFoundError(f"Dossier introuvable : {target}")
    if IS_WINDOWS:
        os.startfile(target)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", target])
    else:
        subprocess.Popen(["xdg-open", target])


def trash_path(root: Path | str) -> str:
    return os.path.join(join(root, APP_DIR), TRASH_DIR)


def trash_usage(root: Path | str) -> tuple[int, int]:
    """(nombre de fichiers, taille totale) dans la corbeille d'une racine."""
    if RUST is not None:
        return RUST.trash_usage_dir(str(root))
    count = size = 0
    for folder, _, names in os.walk(trash_path(root)):
        for name in names:
            with contextlib.suppress(OSError):
                size += os.path.getsize(os.path.join(folder, name))
                count += 1
    return count, size


def empty_trash(root: Path | str) -> None:
    """Vide définitivement la corbeille d'une racine (à n'appeler qu'après confirmation)."""
    if RUST is not None:
        RUST.empty_trash_dir(str(root))
        return
    def unlock(func, path, _exc):
        clear_readonly(path)
        func(path)
    path = trash_path(root)
    if os.path.isdir(path):
        shutil.rmtree(path, onerror=unlock)


def purge_trash(root: Path | str, days: int, now: datetime | None = None) -> int:
    """Efface définitivement les passages en corbeille de plus de `days` jours. Renvoie leur nombre."""
    if RUST is not None:
        now_iso = now.isoformat(timespec="seconds") if now is not None else None
        return RUST.purge_trash_dir(str(root), days, now_iso)
    limit = (now or datetime.now()) - timedelta(days=days)
    path, removed = trash_path(root), 0
    if not os.path.isdir(path):
        return 0
    for name in os.listdir(path):
        try:
            when = datetime.strptime(name, "%Y-%m-%d_%H%M%S")
        except ValueError:
            continue  # pas un dossier créé par disKdenc : on n'y touche pas
        if when < limit:
            shutil.rmtree(os.path.join(path, name), onerror=lambda f, p, _e: (clear_readonly(p), f(p)))
            removed += 1
    return removed


def conflict_name(rel: str, label: str, exists: Callable[[str], bool]) -> str:
    """« dossier/budget.xlsx » -> « dossier/budget (version appareil).xlsx » (numéroté si pris)."""
    folder, _, name = rel.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    if not stem:  # pas d'extension
        stem, dot, ext = name, "", ""
    n = 1
    while True:
        suffix = f" ({label})" if n == 1 else f" ({label} {n})"
        candidate = f"{stem}{suffix}{dot}{ext}"
        candidate = f"{folder}/{candidate}" if folder else candidate
        if not exists(candidate):
            return candidate
        n += 1
