"""Structures de données du moteur de synchronisation.

Vocabulaire :
- « PC » : le dossier sur l'ordinateur ;
- « appareil » (DEVICE) : le dossier jumeau sur le disque externe ou la carte mémoire ;
- « base » : ce que les deux côtés contenaient à la fin de la dernière synchro réussie.
  C'est elle qui permet de distinguer « nouveau sur le PC » de « supprimé de l'appareil ».
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import Enum

# Tolérance sur la date de modification : les disques en FAT32/exFAT
# n'enregistrent l'heure qu'à 2 secondes près.
MTIME_TOLERANCE_NS = 2_000_000_000
# Décalage d'une heure sur FAT32 lors du passage heure d'été / heure d'hiver.
DST_SHIFT_NS = 3600 * 1_000_000_000


def path_key(rel: str) -> str:
    """Clé de comparaison d'un chemin relatif. Windows ne distingue pas majuscules et minuscules."""
    # lower() et non casefold() : NTFS distingue « Straße » et « Strasse ».
    return rel.lower() if os.name == "nt" else rel


class Side(str, Enum):
    PC = "pc"
    DEVICE = "device"


class Mode(str, Enum):
    BOTH = "both"
    PC_TO_DEVICE = "pc_to_device"
    DEVICE_TO_PC = "device_to_pc"

    @property
    def forbidden_side(self) -> Side | None:
        """Le côté sur lequel ce mode n'a jamais le droit d'écrire."""
        if self is Mode.PC_TO_DEVICE:
            return Side.PC
        if self is Mode.DEVICE_TO_PC:
            return Side.DEVICE
        return None


@dataclass(frozen=True)
class FileEntry:
    path: str  # chemin relatif à la racine de la paire, séparateur « / »
    size: int
    mtime_ns: int

    def same_as(self, other: FileEntry | None) -> bool:
        """Même taille et même date de modification (à la tolérance près)."""
        return (
            other is not None
            and self.size == other.size
            and abs(self.mtime_ns - other.mtime_ns) <= MTIME_TOLERANCE_NS
        )

    def is_dst_shifted(self, other: FileEntry | None) -> bool:
        """Même taille et décalage exact d'une heure (typique de FAT32 au changement d'heure)."""
        return (
            other is not None
            and self.size == other.size
            and abs(abs(self.mtime_ns - other.mtime_ns) - DST_SHIFT_NS) <= MTIME_TOLERANCE_NS
        )


@dataclass(frozen=True)
class BaseRecord:
    """Un fichier tel qu'il était des deux côtés après la dernière synchro."""
    pc: FileEntry
    dev: FileEntry


# --- Actions automatiques (aucune ne supprime quoi que ce soit) ---------------

class ActionKind(str, Enum):
    COPY_TO_DEVICE = "copy_to_device"
    COPY_TO_PC = "copy_to_pc"
    MOVE_ON_DEVICE = "move_on_device"  # le fichier a été déplacé/renommé sur le PC
    MOVE_ON_PC = "move_on_pc"          # le fichier a été déplacé/renommé sur l'appareil


ACTION_WRITES = {
    ActionKind.COPY_TO_DEVICE: Side.DEVICE,
    ActionKind.COPY_TO_PC: Side.PC,
    ActionKind.MOVE_ON_DEVICE: Side.DEVICE,
    ActionKind.MOVE_ON_PC: Side.PC,
}


class Reason(str, Enum):
    NEW = "new"
    MODIFIED = "modified"
    MOVED = "moved"


@dataclass
class Action:
    kind: ActionKind
    path: str                       # chemin de destination
    size: int = 0
    reason: Reason = Reason.NEW
    source_path: str | None = None  # pour un déplacement : chemin actuel sur le côté à modifier
    expected: FileEntry | None = None  # état de la destination vu à l'analyse (None : elle n'existait pas)

    @property
    def writes_to(self) -> Side:
        return ACTION_WRITES[self.kind]

    @property
    def is_copy(self) -> bool:
        return self.kind in (ActionKind.COPY_TO_DEVICE, ActionKind.COPY_TO_PC)


# --- Décisions : tout ce qui touche à une suppression ou à un conflit ---------

class DecisionKind(str, Enum):
    DELETED_ON_DEVICE = "deleted_on_device"  # absent de l'appareil, toujours sur le PC
    DELETED_ON_PC = "deleted_on_pc"          # absent du PC, toujours sur l'appareil
    CONFLICT = "conflict"                    # deux versions différentes


class Choice(str, Enum):
    COPY_TO_DEVICE = "copy_to_device"      # recopier / garder la version du PC
    COPY_TO_PC = "copy_to_pc"              # remettre / garder la version de l'appareil
    DELETE_ON_PC = "delete_on_pc"          # vers la corbeille du PC
    DELETE_ON_DEVICE = "delete_on_device"  # vers la corbeille de l'appareil
    KEEP_BOTH = "keep_both"
    SKIP = "skip"                          # ne rien faire cette fois (redemandé la prochaine fois)


CHOICE_WRITES: dict[Choice, frozenset[Side]] = {
    Choice.COPY_TO_DEVICE: frozenset({Side.DEVICE}),
    Choice.COPY_TO_PC: frozenset({Side.PC}),
    Choice.DELETE_ON_PC: frozenset({Side.PC}),
    Choice.DELETE_ON_DEVICE: frozenset({Side.DEVICE}),
    Choice.KEEP_BOTH: frozenset({Side.PC, Side.DEVICE}),
    Choice.SKIP: frozenset(),
}

DECISION_OPTIONS: dict[DecisionKind, list[Choice]] = {
    DecisionKind.DELETED_ON_DEVICE: [Choice.COPY_TO_DEVICE, Choice.DELETE_ON_PC, Choice.SKIP],
    DecisionKind.DELETED_ON_PC: [Choice.DELETE_ON_DEVICE, Choice.COPY_TO_PC, Choice.SKIP],
    DecisionKind.CONFLICT: [Choice.COPY_TO_DEVICE, Choice.COPY_TO_PC, Choice.KEEP_BOTH, Choice.SKIP],
}


@dataclass
class Decision:
    kind: DecisionKind
    path: str
    options: list[Choice]
    pc: FileEntry | None = None
    dev: FileEntry | None = None
    modified: bool = False  # supprimé d'un côté mais modifié de l'autre depuis la dernière synchro
    choice: Choice | None = None

    def choose(self, choice: Choice) -> None:
        if choice not in self.options:
            raise ValueError(f"Choix impossible pour {self.path} : {choice.value}")
        self.choice = choice


@dataclass
class DecisionGroup:
    """Plusieurs décisions présentées comme une seule (ex. : un dossier entier supprimé)."""
    kind: DecisionKind
    folder: str | None  # dossier concerné, ou None pour un fichier isolé
    decisions: list[Decision]

    @property
    def label_path(self) -> str:
        return self.folder + "/" if self.folder else self.decisions[0].path

    @property
    def options(self) -> list[Choice]:
        return self.decisions[0].options

    @property
    def modified(self) -> bool:
        return any(d.modified for d in self.decisions)

    @property
    def choice(self) -> Choice | None:
        choices = {d.choice for d in self.decisions}
        return choices.pop() if len(choices) == 1 else None

    def choose(self, choice: Choice) -> None:
        for decision in self.decisions:
            decision.choose(choice)


@dataclass
class ActionGroup:
    """Des actions présentées comme une seule ligne (ex. : un dossier entièrement nouveau)."""
    side: Side                      # côté qui reçoit
    actions: list[Action]
    new_folder: str | None = None   # dossier qui n'existe pas encore sur ce côté
    parent: str = ""                # sinon : le dossier qui contient les fichiers ("" = racine)

    @property
    def is_move(self) -> bool:
        return not self.actions[0].is_copy

    @property
    def size(self) -> int:
        return sum(a.size for a in self.actions if a.is_copy)

    @property
    def label_path(self) -> str:
        if self.new_folder:
            return self.new_folder + "/"
        if len(self.actions) == 1:
            return self.actions[0].path
        return self.parent + "/" if self.parent else "Racine du dossier"


@dataclass
class Plan:
    actions: list[Action] = field(default_factory=list)
    decisions: list[Decision] = field(default_factory=list)
    groups: list[DecisionGroup] = field(default_factory=list)
    action_groups: list[ActionGroup] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)  # fichiers laissés de côté à cause du sens choisi

    @property
    def is_empty(self) -> bool:
        return not self.actions and not self.decisions

    @property
    def pending(self) -> list[Decision]:
        return [d for d in self.decisions if d.choice is None]

    def actions_to(self, side: Side) -> list[Action]:
        return [a for a in self.actions if a.writes_to is side]
