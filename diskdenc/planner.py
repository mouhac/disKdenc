"""Comparaison à trois : le PC, l'appareil, et la mémoire de la dernière synchro.

Le résultat est un Plan : des actions automatiques (copies, déplacements) et des
décisions à faire valider (suppressions, conflits). Rien n'est modifié ici.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Callable

from .models import (
    DECISION_OPTIONS,
    CHOICE_WRITES,
    ACTION_WRITES,
    Action,
    ActionGroup,
    ActionKind,
    BaseRecord,
    Decision,
    DecisionGroup,
    DecisionKind,
    FileEntry,
    Mode,
    Plan,
    Reason,
    Side,
    path_key,
)


class _Builder:
    """Construit le plan en respectant le sens de la paire (deux sens ou un seul)."""

    def __init__(self, mode: Mode):
        self.plan = Plan()
        self.forbidden = Mode(mode).forbidden_side

    def copy(self, kind: ActionKind, entry: FileEntry, reason: Reason,
             pc: FileEntry | None = None, dev: FileEntry | None = None) -> None:
        if ACTION_WRITES[kind] is self.forbidden:
            if reason is Reason.MODIFIED:
                # Le côté « cible » a été modifié : on demande au lieu d'ignorer.
                self.decision(DecisionKind.CONFLICT, entry.path, pc, dev)
            else:
                self.plan.ignored.append(entry.path)
            return
        expected = dev if kind is ActionKind.COPY_TO_DEVICE else pc  # ce qui sera remplacé
        self.plan.actions.append(Action(kind, entry.path, entry.size, reason, expected=expected))

    def move(self, kind: ActionKind, new: FileEntry, current: FileEntry) -> None:
        self.plan.actions.append(
            Action(kind, new.path, new.size, Reason.MOVED, current.path, expected=current)
        )

    def decision(self, kind: DecisionKind, path: str, pc: FileEntry | None,
                 dev: FileEntry | None, modified: bool = False) -> None:
        options = [c for c in DECISION_OPTIONS[kind] if self.forbidden not in CHOICE_WRITES[c]]
        self.plan.decisions.append(Decision(kind, path, options, pc, dev, modified))


def build_plan(
    pc: dict[str, FileEntry],
    dev: dict[str, FileEntry],
    base: dict[str, BaseRecord],
    mode: Mode = Mode.BOTH,
    *,
    same_move_content: Callable[[Side, str, str], bool] | None = None,
) -> Plan:
    b = _Builder(mode)
    new_pc: list[FileEntry] = []                      # apparus sur le PC
    new_dev: list[FileEntry] = []                     # apparus sur l'appareil
    gone_pc: list[tuple[BaseRecord, FileEntry]] = []  # disparus du PC, intacts sur l'appareil
    gone_dev: list[tuple[BaseRecord, FileEntry]] = []  # disparus de l'appareil, intacts sur le PC

    for key in sorted(set(pc) | set(dev) | set(base)):
        p, d, rec = pc.get(key), dev.get(key), base.get(key)

        if rec is None:  # jamais synchronisé
            if p and d:
                if not p.same_as(d):
                    b.decision(DecisionKind.CONFLICT, p.path, p, d)
            elif p:
                new_pc.append(p)
            elif d:
                new_dev.append(d)
            continue

        if p is None and d is None:
            continue  # supprimé des deux côtés : rien à faire
        if p is None:
            if d.same_as(rec.dev):
                gone_pc.append((rec, d))
            else:
                b.decision(DecisionKind.DELETED_ON_PC, d.path, None, d, modified=True)
            continue
        if d is None:
            if p.same_as(rec.pc):
                gone_dev.append((rec, p))
            else:
                b.decision(DecisionKind.DELETED_ON_DEVICE, p.path, p, None, modified=True)
            continue

        pc_changed = not p.same_as(rec.pc)
        dev_changed = not d.same_as(rec.dev)
        if pc_changed and dev_changed:
            if not p.same_as(d):
                b.decision(DecisionKind.CONFLICT, p.path, p, d)
        elif pc_changed:
            b.copy(ActionKind.COPY_TO_DEVICE, p, Reason.MODIFIED, p, d)
        elif dev_changed:
            b.copy(ActionKind.COPY_TO_PC, d, Reason.MODIFIED, p, d)

    # Un fichier « apparu » identique à un fichier « disparu » du même côté : c'est un déplacement.
    if b.forbidden is not Side.DEVICE:
        _match_moves(b, new_pc, gone_pc, ActionKind.MOVE_ON_DEVICE, use_pc=True,
                     same_move_content=same_move_content)
    if b.forbidden is not Side.PC:
        _match_moves(b, new_dev, gone_dev, ActionKind.MOVE_ON_PC, use_pc=False,
                     same_move_content=same_move_content)

    for entry in new_pc:
        b.copy(ActionKind.COPY_TO_DEVICE, entry, Reason.NEW)
    for entry in new_dev:
        b.copy(ActionKind.COPY_TO_PC, entry, Reason.NEW)
    for _, p in gone_dev:
        b.decision(DecisionKind.DELETED_ON_DEVICE, p.path, p, None)
    for _, d in gone_pc:
        b.decision(DecisionKind.DELETED_ON_PC, d.path, None, d)

    plan = b.plan
    plan.actions.sort(key=lambda a: path_key(a.path))
    plan.decisions.sort(key=lambda d: path_key(d.path))
    plan.groups = group_decisions(plan.decisions, pc, dev)
    plan.action_groups = group_actions(plan.actions, pc, dev)
    return plan


def _match_moves(
    b: _Builder,
    new: list[FileEntry],
    gone: list[tuple[BaseRecord, FileEntry]],
    kind: ActionKind,
    use_pc: bool,
    same_move_content: Callable[[Side, str, str], bool] | None = None,
) -> None:
    """Associe les fichiers apparus et disparus de même taille et même date (si l'association est unique).

    Quand `same_move_content(src_side, new_rel, other_old_rel)` est fourni, vérifie aussi
    que le contenu est réellement identique avant de conclure à un déplacement.
    """
    def old(rec: BaseRecord) -> FileEntry:
        return rec.pc if use_pc else rec.dev

    new_by_size: dict[int, list[int]] = defaultdict(list)
    for i, entry in enumerate(new):
        if entry.size > 0:
            new_by_size[entry.size].append(i)
    gone_by_size: dict[int, list[int]] = defaultdict(list)
    for j, (rec, _) in enumerate(gone):
        gone_by_size[old(rec).size].append(j)

    src_side = Side.PC if use_pc else Side.DEVICE
    used_new, used_gone = set(), set()
    for size, new_ids in new_by_size.items():
        for i in new_ids:
            candidates = [j for j in gone_by_size.get(size, []) if new[i].same_as(old(gone[j][0]))]
            if len(candidates) != 1:
                continue
            j = candidates[0]
            rivals = [k for k in new_ids if new[k].same_as(old(gone[j][0]))]
            if len(rivals) != 1:
                continue
            if same_move_content is not None and not same_move_content(src_side, new[i].path, gone[j][1].path):
                continue
            used_new.add(i)
            used_gone.add(j)
            b.move(kind, new[i], gone[j][1])

    new[:] = [e for i, e in enumerate(new) if i not in used_new]
    gone[:] = [g for j, g in enumerate(gone) if j not in used_gone]


def _ancestors(path: str) -> list[str]:
    parts = path.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


def _present_dirs(entries: dict[str, FileEntry]) -> set[str]:
    dirs: set[str] = set()
    for entry in entries.values():
        dirs.update(path_key(a) for a in _ancestors(entry.path))
    return dirs


def group_actions(actions: list[Action], pc: dict[str, FileEntry],
                  dev: dict[str, FileEntry]) -> list[ActionGroup]:
    """Regroupe les copies par dossier entièrement nouveau, sinon par dossier parent."""
    present = {Side.PC: _present_dirs(pc), Side.DEVICE: _present_dirs(dev)}
    groups: dict[tuple, ActionGroup] = {}
    for action in actions:
        side = action.writes_to
        parent = action.path.rpartition("/")[0]
        new_folder = None
        if action.is_copy:
            new_folder = next((a for a in _ancestors(action.path)
                               if path_key(a) not in present[side]), None)
        key = (side, action.is_copy,
               "nouveau:" + path_key(new_folder) if new_folder else "parent:" + path_key(parent))
        if key in groups:
            groups[key].actions.append(action)
        else:
            groups[key] = ActionGroup(side, [action], new_folder, parent)
    return list(groups.values())


def group_decisions(decisions: list[Decision], pc: dict[str, FileEntry],
                    dev: dict[str, FileEntry]) -> list[DecisionGroup]:
    """Regroupe les suppressions par dossier entièrement disparu, pour ne poser qu'une question."""
    present = {Side.PC: _present_dirs(pc), Side.DEVICE: _present_dirs(dev)}
    groups: dict[tuple, DecisionGroup] = {}
    for dec in decisions:
        folder = None
        if dec.kind is not DecisionKind.CONFLICT and not dec.modified:
            missing = Side.DEVICE if dec.kind is DecisionKind.DELETED_ON_DEVICE else Side.PC
            folder = next((a for a in _ancestors(dec.path) if path_key(a) not in present[missing]), None)
        key = (dec.kind, path_key(folder) if folder else "fichier:" + path_key(dec.path))
        if key in groups:
            groups[key].decisions.append(dec)
        else:
            groups[key] = DecisionGroup(dec.kind, folder, [dec])
    return list(groups.values())
