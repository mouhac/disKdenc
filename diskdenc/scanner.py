"""Parcours d'un dossier : la liste de ses fichiers avec taille et date de modification."""
from __future__ import annotations

import fnmatch
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from ._rust import RUST
from .fsutil import long_path
from .models import FileEntry, path_key

DEFAULT_IGNORES = (
    "Thumbs.db",
    "desktop.ini",
    ".DS_Store",
    "~$*",                        # fichiers verrouillés temporaires de Word/Excel
    "*.tmp",
    "$RECYCLE.BIN",
    "System Volume Information",
    ".Trash-*",
    ".diskdenc",                  # nos propres données (identité, corbeille)
    "*.diskdenc-tmp",             # nos copies en cours
    "node_modules",               # dossiers techniques recréés automatiquement par les logiciels
    "__pycache__",
    ".venv",
    "build",                      # dossiers de compilation / cache (Flutter, Android, Rust, Web…)
    "target",
    "dist",
    ".gradle",
    ".dart_tool",
    ".next",
    ".nuxt",
    ".svelte-kit",
    ".cache",
    ".turbo",
    ".parcel-cache",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".expo",
    ".angular",
)

_REPARSE_POINT = 0x400  # jonctions et liens Windows (ex. « Mes documents\Ma musique »)


INTERNAL = (".diskdenc", "*.diskdenc-tmp")  # toujours ignorés, même si on les retire des réglages


class IgnoreRules:
    def __init__(self, patterns: Iterable[str]):
        seen: set[str] = set()
        self.name_patterns: list[str] = []
        self.path_patterns: list[str] = []
        for raw in (*INTERNAL, *patterns):
            p = raw.replace("\\", "/").strip().casefold()
            if not p or p in seen:
                continue
            seen.add(p)
            if "/" in p:
                self.path_patterns.append(p.strip("/"))
            else:
                self.name_patterns.append(p)
        self.patterns = self.name_patterns + self.path_patterns

    def match(self, name: str, rel: str | None = None) -> bool:
        folded = name.casefold()
        if any(fnmatch.fnmatchcase(folded, p) for p in self.name_patterns):
            return True
        if rel is not None and self.path_patterns:
            rel_folded = rel.casefold()
            return any(fnmatch.fnmatchcase(rel_folded, p) for p in self.path_patterns)
        return False


@dataclass
class ScanResult:
    files: dict[str, FileEntry] = field(default_factory=dict)
    unreadable: list[str] = field(default_factory=list)  # chemins relatifs illisibles


def scan(root: Path | str, ignore: Iterable[str] = DEFAULT_IGNORES,
         progress: Callable[[int], None] | None = None,
         exclude: Iterable[str] = (),
         should_stop: Callable[[], bool] | None = None) -> ScanResult:
    """Liste tous les fichiers sous `root` (moteur natif Rust si disponible).

    Les dossiers illisibles sont notés à part : leurs fichiers ne doivent surtout pas
    être pris pour des fichiers supprimés. `exclude` saute directement les sous-dossiers
    exclus sans les parcourir. `progress(n)` est appelé tous les 2 000 fichiers.
    """
    if RUST is not None:
        files_list, unreadable = RUST.scan_dir(
            str(root),
            list(ignore),
            list(exclude),
            progress,
            should_stop,
        )
        return ScanResult(
            files={k: FileEntry(p, sz, mt) for k, p, sz, mt in files_list},
            unreadable=unreadable,
        )
    rules = IgnoreRules(ignore)
    excluded = {path_key(e.replace("\\", "/").strip("/")) for e in exclude if e.strip("/")}
    base = long_path(root)
    if not os.path.isdir(base):
        raise FileNotFoundError(f"Dossier introuvable : {root}")
    result = ScanResult()
    stack = [""]
    checked = 0
    while stack:
        if should_stop is not None and should_stop():
            raise InterruptedError("analyse interrompue")
        rel_dir = stack.pop()
        abs_dir = os.path.join(base, rel_dir.replace("/", os.sep)) if rel_dir else base
        try:
            with os.scandir(abs_dir) as it:
                entries = list(it)
        except OSError:
            if not rel_dir:
                raise PermissionError(f"Impossible de lire le dossier : {root}")
            result.unreadable.append(rel_dir)
            continue
        for entry in entries:
            checked += 1
            if should_stop is not None and checked % 256 == 0 and should_stop():
                raise InterruptedError("analyse interrompue")
            rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
            if rules.match(entry.name, rel):
                continue
            key = path_key(rel)
            if excluded and key in excluded:
                continue
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                result.unreadable.append(rel)
                continue
            if stat.S_ISLNK(st.st_mode):
                continue
            if stat.S_ISDIR(st.st_mode):
                if getattr(st, "st_file_attributes", 0) & _REPARSE_POINT:
                    continue  # raccourci système vers un autre dossier : jamais suivi
                stack.append(rel)
            elif stat.S_ISREG(st.st_mode):
                result.files[key] = FileEntry(rel, st.st_size, st.st_mtime_ns)
                if progress is not None and len(result.files) % 2000 == 0:
                    progress(len(result.files))
    return result
