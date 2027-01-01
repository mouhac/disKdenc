"""Application d'un plan validé : déplacements, copies, puis décisions.

Règles de sécurité :
- rien n'est effacé : ce qui est retiré va dans la corbeille .diskdenc/corbeille ;
- une version écrasée lors d'un conflit va aussi dans la corbeille ;
- chaque copie est écrite sous un nom provisoire puis vérifiée avant d'être mise en place ;
- si l'appareil est débranché en cours de route, on s'arrête proprement.
"""
from __future__ import annotations

import errno
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import fsutil
from ._rust import RUST
from .fsutil import TMP_SUFFIX, conflict_name, join, long_path, move_file, move_to_trash, safe_copy
from .models import Action, ActionKind, Choice, FileEntry, Plan, Side, path_key

SPACE_MARGIN = 50 * 1024 * 1024  # on garde toujours 50 Mo de marge


class ChangedSinceAnalysis(OSError):
    def __str__(self) -> str:
        return "modifié entre-temps : rien n'a été écrasé, il sera reproposé à la prochaine analyse"


class NotEnoughSpace(Exception):
    def __init__(self, side: Side, needed: int, free: int):
        self.side, self.needed, self.free = side, needed, free
        where = "l'appareil" if side is Side.DEVICE else "le PC"
        super().__init__(
            f"Pas assez de place sur {where} : il faut {needed // 2**20} Mo, il reste {free // 2**20} Mo.")


@dataclass
class ExecutionReport:
    copied_to_device: int = 0
    copied_to_pc: int = 0
    moved: int = 0
    trashed: int = 0
    bytes_copied: int = 0
    errors: list[tuple[str, str]] = field(default_factory=list)
    cancelled: bool = False  # arrêté par l'utilisateur
    aborted: bool = False    # appareil ou dossier devenu inaccessible

    @property
    def status(self) -> str:
        if self.aborted:
            return "interrompue"
        if self.cancelled:
            return "arrêtée"
        return "partielle" if self.errors else "réussie"


ProgressFn = Callable[[int, int, "str | None"], None]  # (octets faits, octets total, fichier en cours)


def required_space(plan: Plan) -> dict[Side, int]:
    need = {Side.PC: 0, Side.DEVICE: 0}
    for action in plan.actions:
        if action.is_copy:
            need[action.writes_to] += action.size
    for dec in plan.decisions:
        if dec.choice in (Choice.COPY_TO_DEVICE, Choice.KEEP_BOTH):
            need[Side.DEVICE] += dec.pc.size
        if dec.choice in (Choice.COPY_TO_PC, Choice.KEEP_BOTH):
            need[Side.PC] += dec.dev.size
    return need


def check_space(plan: Plan, roots: dict[Side, Path]) -> None:
    for side, needed in required_space(plan).items():
        if needed:
            free = shutil.disk_usage(long_path(roots[side])).free
            if needed + SPACE_MARGIN > free:
                raise NotEnoughSpace(side, needed, free)


def _explain(exc: OSError) -> str:
    if isinstance(exc, PermissionError):
        return "fichier ouvert dans un autre logiciel ou protégé"
    if isinstance(exc, FileNotFoundError):
        return "fichier introuvable (modifié ou déplacé entre-temps ?)"
    if isinstance(exc, FileExistsError):
        return "un fichier du même nom existe déjà"
    if exc.errno == errno.ENOSPC:
        return "plus de place disponible"
    return str(exc)


class _Ops:
    """Les opérations élémentaires, qui tiennent le compte-rendu à jour."""

    def __init__(self, roots: dict[Side, Path], stamp: str, verify: bool, report: ExecutionReport,
                 should_stop: Callable[[], bool] | None = None):
        self.roots, self.stamp, self.verify, self.report = roots, stamp, verify, report
        self.should_stop = should_stop
        self.on_chunk: Callable[[int], None] | None = None

    def copy(self, src_side: Side, src_rel: str, dst_side: Side, dst_rel: str,
             expected: FileEntry | None = None, check: bool = True) -> None:
        """Copie un fichier. La version remplacée, s'il y en a une, part toujours à la corbeille.

        Avec `check`, on vérifie d'abord que la destination est encore celle vue à l'analyse
        (`expected`, ou absente) : si quelqu'un l'a modifiée entre-temps, on n'y touche pas.
        """
        if check:
            self._ensure_unchanged(dst_side, dst_rel, expected)
        size = safe_copy(
            join(self.roots[src_side], src_rel),
            join(self.roots[dst_side], dst_rel),
            self.verify,
            lambda: self.trash(dst_side, dst_rel),
            on_chunk=self.on_chunk,
            should_stop=self.should_stop,
        )
        self.report.bytes_copied += size
        if dst_side is Side.DEVICE:
            self.report.copied_to_device += 1
        else:
            self.report.copied_to_pc += 1

    def _ensure_unchanged(self, side: Side, rel: str, expected: FileEntry | None) -> None:
        try:
            st = os.stat(join(self.roots[side], rel))
            current = FileEntry(rel, st.st_size, st.st_mtime_ns)
        except FileNotFoundError:
            current = None
        same = current is None if expected is None else (current is not None and current.same_as(expected))
        if not same:
            raise ChangedSinceAnalysis()

    def move(self, side: Side, src_rel: str, dst_rel: str, expected: FileEntry | None = None,
             *, count: bool = True) -> None:
        if expected is not None:
            self._ensure_unchanged(side, src_rel, expected)
        move_file(self.roots[side], src_rel, dst_rel)
        if count:
            self.report.moved += 1

    def trash(self, side: Side, rel: str) -> None:
        move_to_trash(self.roots[side], rel, self.stamp)
        self.report.trashed += 1

    def keep_both(self, pc_rel: str, dev_rel: str) -> None:
        """La version de l'appareil est renommée, puis chaque côté reçoit les deux versions."""
        def taken(rel: str) -> bool:
            return any(os.path.exists(join(root, rel)) for root in self.roots.values())
        alt = conflict_name(dev_rel, "version appareil", taken)
        self.move(Side.DEVICE, dev_rel, alt)
        self.copy(Side.DEVICE, alt, Side.PC, alt, check=False)
        self.copy(Side.PC, pc_rel, Side.DEVICE, pc_rel, check=False)


def _order_moves(moves: list[Action], side: Side, ops: _Ops) -> list[tuple[str, int, Callable[[], None]]]:
    """Ordonne les déplacements d'un côté (tri topologique + nom provisoire en cas de cycle A <-> B)."""
    remaining = {path_key(a.source_path): a for a in moves if a.source_path}
    steps: list[tuple[str, int, Callable[[], None]]] = []
    temp_counter = 0

    while remaining:
        # Un déplacement peut s'exécuter dès que sa destination n'est pas la source d'un autre.
        ready = [k for k, a in remaining.items() if path_key(a.path) not in remaining]
        if ready:
            for k in sorted(ready):
                a = remaining.pop(k)
                steps.append((a.path, 0, lambda a=a, s=side: ops.move(s, a.source_path, a.path, a.expected)))
            continue
        # Cycle (ex. a -> b et b -> a) : on sort un élément via un chemin provisoire.
        k = sorted(remaining)[0]
        a = remaining.pop(k)
        temp_counter += 1
        tmp_rel = f"{a.source_path}.move-{temp_counter}{TMP_SUFFIX}"
        steps.append((a.path, 0, lambda src=a.source_path, tmp=tmp_rel, exp=a.expected, s=side:
                      ops.move(s, src, tmp, exp, count=False)))
        remaining[path_key(tmp_rel)] = Action(a.kind, a.path, a.size, a.reason, tmp_rel, expected=None)
    return steps


def _steps(plan: Plan, ops: _Ops) -> list[tuple[str, int, Callable[[], None]]]:
    """Liste ordonnée des étapes : (fichier, taille, fonction à exécuter)."""
    steps: list[tuple[str, int, Callable[[], None]]] = []
    # Les déplacements d'abord, dans un ordre qui évite les collisions (a->b, b->c ou a<->b).
    dev_moves = [a for a in plan.actions if a.kind is ActionKind.MOVE_ON_DEVICE]
    pc_moves = [a for a in plan.actions if a.kind is ActionKind.MOVE_ON_PC]
    steps.extend(_order_moves(dev_moves, Side.DEVICE, ops))
    steps.extend(_order_moves(pc_moves, Side.PC, ops))
    for a in plan.actions:
        if a.kind is ActionKind.COPY_TO_DEVICE:
            steps.append((a.path, a.size, lambda a=a: ops.copy(Side.PC, a.path, Side.DEVICE, a.path, a.expected)))
        elif a.kind is ActionKind.COPY_TO_PC:
            steps.append((a.path, a.size, lambda a=a: ops.copy(Side.DEVICE, a.path, Side.PC, a.path, a.expected)))
    for d in plan.decisions:
        if d.choice is Choice.COPY_TO_DEVICE:
            dst = d.dev.path if d.dev else d.pc.path
            steps.append((d.path, d.pc.size, lambda d=d, dst=dst:
                          ops.copy(Side.PC, d.pc.path, Side.DEVICE, dst, d.dev)))
        elif d.choice is Choice.COPY_TO_PC:
            dst = d.pc.path if d.pc else d.dev.path
            steps.append((d.path, d.dev.size, lambda d=d, dst=dst:
                          ops.copy(Side.DEVICE, d.dev.path, Side.PC, dst, d.pc)))
        elif d.choice is Choice.DELETE_ON_PC:
            steps.append((d.path, 0, lambda d=d: ops.trash(Side.PC, d.pc.path)))
        elif d.choice is Choice.DELETE_ON_DEVICE:
            steps.append((d.path, 0, lambda d=d: ops.trash(Side.DEVICE, d.dev.path)))
        elif d.choice is Choice.KEEP_BOTH:
            steps.append((d.path, d.pc.size + d.dev.size,
                          lambda d=d: ops.keep_both(d.pc.path, d.dev.path)))
    return steps


def execute(
    plan: Plan,
    pc_root: Path,
    dev_root: Path,
    *,
    verify: bool = True,
    progress: ProgressFn | None = None,
    should_stop: Callable[[], bool] | None = None,
    stamp: str | None = None,
) -> ExecutionReport:
    if plan.pending:
        raise ValueError(f"{len(plan.pending)} décision(s) attendent encore ta réponse.")
    roots = {Side.PC: Path(pc_root), Side.DEVICE: Path(dev_root)}
    check_space(plan, roots)

    report = ExecutionReport()
    stamp_str = stamp or datetime.now().strftime("%Y-%m-%d_%H%M%S")
    ops = _Ops(roots, stamp_str, verify, report, should_stop)

    # Voie rapide parallèle en Rust (quand le moteur natif est actif et non mocké en test).
    if RUST is not None and fsutil.file_hash is fsutil._native_file_hash:
        dev_moves = [a for a in plan.actions if a.kind is ActionKind.MOVE_ON_DEVICE]
        pc_moves = [a for a in plan.actions if a.kind is ActionKind.MOVE_ON_PC]
        pre_steps = _order_moves(dev_moves, Side.DEVICE, ops) + _order_moves(pc_moves, Side.PC, ops)

        copy_jobs: list[tuple[bool, str, bool, str, int | None, int | None, int, bool]] = []
        post_steps: list[tuple[str, int, Callable[[], None]]] = []

        for a in plan.actions:
            if a.kind is ActionKind.COPY_TO_DEVICE:
                exp = a.expected
                copy_jobs.append((True, a.path, False, a.path,
                                  exp.size if exp else None, exp.mtime_ns if exp else None, a.size, True))
            elif a.kind is ActionKind.COPY_TO_PC:
                exp = a.expected
                copy_jobs.append((False, a.path, True, a.path,
                                  exp.size if exp else None, exp.mtime_ns if exp else None, a.size, True))

        for d in plan.decisions:
            if d.choice is Choice.COPY_TO_DEVICE:
                dst = d.dev.path if d.dev else d.pc.path
                exp = d.dev
                copy_jobs.append((True, d.pc.path, False, dst,
                                  exp.size if exp else None, exp.mtime_ns if exp else None, d.pc.size, True))
            elif d.choice is Choice.COPY_TO_PC:
                dst = d.pc.path if d.pc else d.dev.path
                exp = d.pc
                copy_jobs.append((False, d.dev.path, True, dst,
                                  exp.size if exp else None, exp.mtime_ns if exp else None, d.dev.size, True))
            elif d.choice is Choice.DELETE_ON_PC:
                post_steps.append((d.path, 0, lambda d=d: ops.trash(Side.PC, d.pc.path)))
            elif d.choice is Choice.DELETE_ON_DEVICE:
                post_steps.append((d.path, 0, lambda d=d: ops.trash(Side.DEVICE, d.dev.path)))
            elif d.choice is Choice.KEEP_BOTH:
                post_steps.append((d.path, d.pc.size + d.dev.size,
                                   lambda d=d: ops.keep_both(d.pc.path, d.dev.path)))

        total = sum(j[6] for j in copy_jobs) + sum(sz for _, sz, _ in post_steps)
        done = 0

        # 1) Déplacements ordonnés (rapides, libèrent les chemins)
        for path, _sz, run in pre_steps:
            if should_stop is not None and should_stop():
                report.cancelled = True
                break
            if progress is not None:
                progress(done, total, path)
            try:
                run()
            except OSError as exc:
                report.errors.append((path, _explain(exc)))
                if not all(os.path.isdir(long_path(root)) for root in roots.values()):
                    report.aborted = True
                    break

        # 2) Toutes les copies indépendantes exécutées en parallèle en Rust (hors GIL)
        if copy_jobs and not report.cancelled and not report.aborted:
            c_dev, c_pc, c_trash, c_bytes, c_errs, c_cancel, c_abort = RUST.copy_batch_parallel(
                copy_jobs,
                str(roots[Side.PC]),
                str(roots[Side.DEVICE]),
                verify,
                stamp_str,
                done,
                total,
                progress,
                should_stop,
            )
            report.copied_to_device += c_dev
            report.copied_to_pc += c_pc
            report.trashed += c_trash
            report.bytes_copied += c_bytes
            report.errors.extend(c_errs)
            report.cancelled = report.cancelled or c_cancel
            report.aborted = report.aborted or c_abort
            done += sum(j[6] for j in copy_jobs)

        # 3) Corbeilles et KEEP_BOTH
        if not report.cancelled and not report.aborted:
            for path, size, run in post_steps:
                if should_stop is not None and should_stop():
                    report.cancelled = True
                    break
                in_step = 0
                if progress is not None:
                    progress(min(done, total), total, path)

                    def on_chunk(delta: int, _path: str = path, _done: int = done) -> None:
                        nonlocal in_step
                        in_step += delta
                        progress(min(_done + in_step, total), total, _path)

                    ops.on_chunk = on_chunk
                else:
                    ops.on_chunk = None
                try:
                    run()
                except InterruptedError:
                    report.cancelled = True
                    break
                except OSError as exc:
                    report.errors.append((path, _explain(exc)))
                    if not all(os.path.isdir(long_path(root)) for root in roots.values()):
                        report.aborted = True
                        break
                done += size

        if progress is not None:
            progress(min(done, total), total, None)
        return report

    steps = _steps(plan, ops)
    total = sum(size for _, size, _ in steps)
    done = 0
    for path, size, run in steps:
        if should_stop is not None and should_stop():
            report.cancelled = True
            break
        in_step = 0
        if progress is not None:
            progress(done, total, path)

            def on_chunk(delta: int, _path: str = path, _done: int = done) -> None:
                nonlocal in_step
                in_step += delta
                progress(min(_done + in_step, total), total, _path)

            ops.on_chunk = on_chunk
        else:
            ops.on_chunk = None
        try:
            run()
        except InterruptedError:
            report.cancelled = True
            break
        except OSError as exc:
            report.errors.append((path, _explain(exc)))
            if not all(os.path.isdir(long_path(root)) for root in roots.values()):
                report.aborted = True  # disque débranché : inutile de continuer
                break
        done += size
    if progress is not None:
        progress(done, total, None)
    return report
