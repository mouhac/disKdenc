"""Préparer puis appliquer la synchronisation d'une paire de dossiers."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable

from .config import Pair
from .executor import ExecutionReport, ProgressFn, execute
from .fsutil import file_hash, join, long_path, purge_trash
from .models import BaseRecord, DecisionKind, FileEntry, Plan, Reason, Side, path_key
from .planner import build_plan
from .scanner import ScanResult, scan
from .state import StateStore


class SyncError(Exception):
    """Un problème qui empêche de synchroniser une paire en toute sécurité."""


@dataclass
class PairSync:
    pair: Pair
    pc_root: Path
    dev_root: Path
    plan: Plan
    ignore: list[str]
    unreadable: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)  # clés laissées de côté (exclues ou illisibles)


def _under(key: str, prefixes: list[str]) -> bool:
    return any(key == p or key.startswith(p + "/") for p in prefixes)


def _without(entries: dict, blocked: list[str]) -> dict:
    if not blocked:
        return entries
    return {k: v for k, v in entries.items() if not _under(k, blocked)}


def _ensure_root(root: Path, has_history: bool, label: str, *, read_only: bool = False) -> bool:
    """Vérifie la racine. Renvoie True si le dossier existe, False s'il manque en mode lecture seule."""
    if os.path.isdir(long_path(root)):
        return True
    if has_history:
        # Ce dossier a déjà été synchronisé : son absence n'est pas normale.
        # Surtout ne pas en conclure que tous ses fichiers ont été supprimés.
        raise SyncError(f"{label} est introuvable : {root}. Rien n'a été modifié.")
    if read_only:
        return False
    os.makedirs(long_path(root), exist_ok=True)
    return True


def _same_content(pc_root: Path, dev_root: Path, pc_rel: str, dev_rel: str) -> bool:
    try:
        return file_hash(join(pc_root, pc_rel)) == file_hash(join(dev_root, dev_rel))
    except OSError:
        return False


def prepare(pair: Pair, device_root: Path | str, store: StateStore, ignore: Iterable[str],
            progress: Callable[[str], None] | None = None,
            *,
            should_stop: Callable[[], bool] | None = None,
            read_only: bool = False) -> PairSync:
    """Compare les deux côtés et renvoie le plan.

    En mode `read_only=True`, ne crée aucun dossier et ne modifie pas `etat.db`.
    `progress(texte)` décrit l'étape en cours (pour l'affichage).
    """
    def say(text: str) -> None:
        if progress is not None:
            progress(text)
    ignore = list(ignore)
    pc_root = Path(pair.pc_path)
    dev_root = Path(device_root) / pair.device_path if pair.device_path else Path(device_root)
    base = store.load_base(pair.id)
    pc_exists = _ensure_root(pc_root, bool(base), "Le dossier du PC", read_only=read_only)
    dev_exists = _ensure_root(dev_root, bool(base), "Le dossier de l'appareil", read_only=read_only)

    say("Je parcours le dossier du PC…")
    pc_scan = (scan(pc_root, ignore,
                    lambda n: say(f"Je parcours le dossier du PC : {n:,} fichiers".replace(",", " ")),
                    exclude=pair.exclude, should_stop=should_stop)
               if pc_exists else ScanResult())
    say("Je parcours l'appareil…")
    dev_scan = (scan(dev_root, ignore,
                     lambda n: say(f"Je parcours l'appareil : {n:,} fichiers".replace(",", " ")),
                     exclude=pair.exclude, should_stop=should_stop)
                if dev_exists else ScanResult())
    unreadable = pc_scan.unreadable + dev_scan.unreadable
    # Dossiers illisibles et sous-dossiers exclus par l'utilisateur : laissés complètement de côté.
    blocked = [path_key(p) for p in unreadable] + [path_key(e.strip("/")) for e in pair.exclude if e.strip("/")]
    pc_files, dev_files = _without(pc_scan.files, blocked), _without(dev_scan.files, blocked)
    base = _without(base, blocked)

    def same_move_content(src_side: Side, new_rel: str, other_old_rel: str) -> bool:
        if should_stop is not None and should_stop():
            raise InterruptedError("analyse interrompue")
        if src_side is Side.PC:
            return _same_content(pc_root, dev_root, new_rel, other_old_rel)
        return _same_content(pc_root, dev_root, other_old_rel, new_rel)

    plan = build_plan(pc_files, dev_files, base, pair.mode, same_move_content=same_move_content)

    # 1) Conflits de même taille (ex. copie manuelle préalable) ;
    # 2) Décalage exact d'1 h typique de FAT32 au changement d'heure (DST).
    # Dans les deux cas, si le contenu est identique, rien n'est à recopier.
    to_check: list[tuple[FileEntry, FileEntry]] = [
        (d.pc, d.dev)
        for d in plan.decisions
        if d.kind is DecisionKind.CONFLICT and d.pc is not None and d.dev is not None and d.pc.size == d.dev.size
    ]
    for a in plan.actions:
        if a.is_copy and a.reason is Reason.MODIFIED:
            k = path_key(a.path)
            p, d = pc_files.get(k), dev_files.get(k)
            if p is not None and d is not None and p.is_dst_shifted(d):
                to_check.append((p, d))

    identical: dict[str, BaseRecord] = {}
    for i, (p, d) in enumerate(to_check, 1):
        if should_stop is not None and should_stop():
            raise InterruptedError("analyse interrompue")
        if i % 200 == 0:
            say(f"Je compare le contenu des fichiers : {i} sur {len(to_check)}")
        if _same_content(pc_root, dev_root, p.path, d.path):
            identical[path_key(p.path)] = BaseRecord(p, d)
    if identical:
        if not read_only:
            store.save_base(pair.id, {**store.load_base(pair.id), **identical})
        base = {**base, **identical}
        plan = build_plan(pc_files, dev_files, base, pair.mode, same_move_content=same_move_content)
    return PairSync(pair, pc_root, dev_root, plan, ignore, unreadable, blocked)


def next_base(pc: dict[str, FileEntry], dev: dict[str, FileEntry],
              old: dict[str, BaseRecord], blocked: list[str]) -> dict[str, BaseRecord]:
    """Nouvel état mémorisé : les fichiers identiques des deux côtés.

    Un fichier encore en attente (choix « ne rien faire », erreur) garde son ancien état,
    pour que la même question soit reposée la prochaine fois.
    """
    new: dict[str, BaseRecord] = {}
    for key in set(pc) | set(dev) | set(old):
        if _under(key, blocked):
            if key in old:
                new[key] = old[key]
            continue
        p, d = pc.get(key), dev.get(key)
        if p and d and p.same_as(d):
            new[key] = BaseRecord(p, d)
        elif key in old and (p or d):
            new[key] = old[key]
    return new


def apply(sync: PairSync, store: StateStore, device_id: str, *, verify: bool = True,
          progress: ProgressFn | None = None, should_stop: Callable[[], bool] | None = None,
          trash_days: int = 0) -> ExecutionReport:
    """Exécute le plan validé, mémorise le nouvel état et l'inscrit dans l'historique.

    `trash_days` > 0 : vide ensuite ce qui est dans les corbeilles depuis plus longtemps.
    """
    started = datetime.now()
    report = execute(sync.plan, sync.pc_root, sync.dev_root, verify=verify,
                     progress=progress, should_stop=should_stop)
    try:
        pc_scan = scan(sync.pc_root, sync.ignore, exclude=sync.pair.exclude)
        dev_scan = scan(sync.dev_root, sync.ignore, exclude=sync.pair.exclude)
    except OSError:
        pass  # appareil débranché : on garde l'ancien état, la synchro reprendra la prochaine fois
    else:
        blocked = sync.blocked + [path_key(p) for p in pc_scan.unreadable + dev_scan.unreadable]
        store.save_base(sync.pair.id, next_base(pc_scan.files, dev_scan.files,
                                                store.load_base(sync.pair.id), blocked))
    if trash_days > 0:
        for root in (sync.pc_root, sync.dev_root):
            try:
                purge_trash(root, trash_days)
            except OSError:
                pass
    store.add_history(sync.pair.id, device_id, started, datetime.now(), report)
    return report
