"""Trouver, pour chaque dossier d'un appareil, son jumeau probable sur le PC.

On cherche un dossier du même nom (en ignorant majuscules, accents, tirets…) dans les dossiers
habituels de l'utilisateur, en comprenant aussi les équivalences (Bureau = Desktop…).
Chaque candidat reçoit une note : la part des fichiers de l'appareil déjà présents à l'identique.
"""
from __future__ import annotations

import os
import re
import stat
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from ._rust import RUST
from .fsutil import long_path
from .scanner import DEFAULT_IGNORES, IgnoreRules, _REPARSE_POINT

SAMPLE_LIMIT = 3000   # fichiers examinés au plus de chaque côté pour la note
SEARCH_DEPTH = 3      # profondeur de recherche sous chaque dossier du PC

# Noms français des dossiers Windows -> nom du dossier sur le disque
ALIASES = {"bureau": "desktop", "images": "pictures", "telechargements": "downloads",
           "musique": "music", "videos": "videos", "mes documents": "documents"}
SKIP_DIRS = {"appdata", "application data", "node_modules", ".git", "$recycle.bin"}


def normalize(name: str) -> str:
    """« Sen-Makka_Travels » et « sen makka travels » donnent la même chose."""
    if RUST is not None:
        return RUST.normalize_name(name)
    text = unicodedata.normalize("NFKD", name.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[\s_\-.]+", " ", text).strip()


def default_pc_roots() -> list[Path]:
    home = Path.home()
    names = [
        "Desktop", "Documents", "Pictures", "Downloads", "Music", "Videos",
        "Bureau", "Images", "Téléchargements", "Musique", "Vidéos",
    ]
    roots = [home / n for n in names]
    # Sous Linux/Ubuntu, lit ~/.config/user-dirs.dirs pour les dossiers personnalisés/localisés
    user_dirs = home / ".config" / "user-dirs.dirs"
    if user_dirs.is_file():
        try:
            for line in user_dirs.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if line.startswith("XDG_") and "=" in line:
                    raw = line.split("=", 1)[1].strip().strip('"').replace("$HOME", str(home))
                    roots.append(Path(raw))
        except OSError:
            pass
    for onedrive in sorted(home.glob("OneDrive*")):
        roots += [onedrive / n for n in names] + [onedrive]
    roots.append(home)
    seen, result = set(), []
    for root in roots:
        key = os.path.normcase(str(root))
        if root.is_dir() and key not in seen:
            seen.add(key)
            result.append(root)
    return result


@dataclass
class Suggestion:
    device_folder: str          # chemin relatif sur l'appareil
    pc_path: str | None         # jumeau proposé sur le PC, ou None
    score: float = 0.0          # part des fichiers de l'appareil déjà présents à l'identique
    common: int = 0
    device_files: int = 0
    reason: str = ""

    @property
    def confident(self) -> bool:
        return self.pc_path is not None and self.device_files > 0 and self.score >= 0.3


def _is_hidden_or_link(entry: os.DirEntry) -> bool:
    try:
        st = entry.stat(follow_symlinks=False)
    except OSError:
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return stat.S_ISLNK(st.st_mode) or bool(attrs & 0x400) or bool(attrs & 0x2)  # lien, jonction, caché


def index_pc_folders(roots: Iterable[Path], depth: int = SEARCH_DEPTH,
                     should_stop: Callable[[], bool] | None = None) -> dict[str, list[Path]]:
    """{nom normalisé: [dossiers du PC portant ce nom]}."""
    index: dict[str, list[Path]] = defaultdict(list)
    seen = set()
    for root in roots:
        stack = [(Path(root), 0)]
        while stack:
            if should_stop is not None and should_stop():
                return index
            folder, level = stack.pop()
            try:
                entries = list(os.scandir(long_path(folder)))
            except OSError:
                continue
            for entry in entries:
                if not entry.is_dir(follow_symlinks=False) or entry.name.startswith((".", "$")):
                    continue
                if entry.name.casefold() in SKIP_DIRS or _is_hidden_or_link(entry):
                    continue
                child = folder / entry.name
                key = os.path.normcase(str(child))
                if key in seen:
                    continue
                seen.add(key)
                index[normalize(entry.name)].append(child)
                if level + 1 < depth:
                    stack.append((child, level + 1))
    return index


def sample(root: Path, rules: IgnoreRules, limit: int = SAMPLE_LIMIT,
           should_stop: Callable[[], bool] | None = None) -> dict[str, int]:
    """{chemin relatif en minuscules: taille} pour au plus `limit` fichiers (ignore jonctions/liens)."""
    found: dict[str, int] = {}
    base = long_path(root)
    stack = [""]
    while stack:
        if should_stop is not None and should_stop():
            return found
        rel_dir = stack.pop()
        abs_dir = os.path.join(base, rel_dir.replace("/", os.sep)) if rel_dir else base
        try:
            with os.scandir(abs_dir) as it:
                entries = list(it)
        except OSError:
            continue
        for entry in entries:
            rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
            if rules.match(entry.name, rel):
                continue
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode):
                continue
            if stat.S_ISDIR(st.st_mode):
                if getattr(st, "st_file_attributes", 0) & _REPARSE_POINT:
                    continue
                stack.append(rel)
            elif stat.S_ISREG(st.st_mode):
                found[os.path.normcase(rel)] = st.st_size
                if len(found) >= limit:
                    return found
    return found


def _score(device_dir: Path, pc_dir: Path, rules: IgnoreRules,
           should_stop: Callable[[], bool] | None = None) -> tuple[float, int, int]:
    dev = sample(device_dir, rules, should_stop=should_stop)
    if should_stop is not None and should_stop():
        return 0.0, 0, len(dev)
    pc = sample(pc_dir, rules, should_stop=should_stop)
    common = sum(1 for path, size in dev.items() if pc.get(path) == size)
    # Même fichier rangé ailleurs dans le dossier : intersection de multi-ensembles (nom, taille).
    dev_names = Counter((os.path.basename(p), s) for p, s in dev.items())
    pc_names = Counter((os.path.basename(p), s) for p, s in pc.items())
    loose = sum((dev_names & pc_names).values())
    common = max(common, loose)
    return (common / len(dev) if dev else 0.0), common, len(dev)


def find_matches(device_root: Path, folders: Iterable[str], pc_roots: list[Path] | None = None,
                 ignore: Iterable[str] = DEFAULT_IGNORES,
                 should_stop: Callable[[], bool] | None = None) -> list[Suggestion]:
    if RUST is not None:
        rows = RUST.find_twin_matches(
            str(device_root),
            list(folders),
            [str(p) for p in pc_roots] if pc_roots is not None else None,
            list(ignore),
            should_stop,
        )
        return [Suggestion(*row) for row in rows]
    rules = IgnoreRules(ignore)
    pc_roots = default_pc_roots() if pc_roots is None else pc_roots
    index = index_pc_folders(pc_roots, should_stop=should_stop)
    specials: dict[str, list[Path]] = defaultdict(list)
    for r in pc_roots:
        specials[normalize(r.name)].append(r)
    results = []
    for folder in folders:
        if should_stop is not None and should_stop():
            break
        name = normalize(Path(folder).name)
        candidates = {os.path.normcase(str(p)): (p, "même nom") for p in index.get(name, [])}
        alias = ALIASES.get(name, name)
        for special in specials.get(alias, []):
            candidates.setdefault(
                os.path.normcase(str(special)),
                (special, f"« {Path(folder).name} » = {special.name}"),
            )
        best = Suggestion(folder, None)
        for path, reason in list(candidates.values())[:6]:
            if should_stop is not None and should_stop():
                break
            score, common, count = _score(Path(device_root) / folder, path, rules, should_stop=should_stop)
            if best.pc_path is None or (score, common) > (best.score, best.common):
                best = Suggestion(folder, str(path), score, common, count, reason)
        results.append(best)
    return results
