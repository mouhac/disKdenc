"""Textes affichés à l'utilisateur (partagés par la ligne de commande et l'interface)."""
from __future__ import annotations

from .models import Choice, DecisionKind, Mode, Reason

# Articles et noms naturels selon le type d'appareil identifié.
_KIND_FORMS: dict[str, dict[str, str]] = {
    "disk": {
        "noun": "disque externe",
        "short": "le disque",
        "the": "le disque externe",
        "of": "du disque",
        "of_full": "du disque externe",
        "on": "sur le disque",
        "on_full": "sur le disque externe",
        "from": "du disque",
        "eject": "Éjecter le disque",
    },
    "card": {
        "noun": "carte mémoire",
        "short": "la carte",
        "the": "la carte mémoire",
        "of": "de la carte",
        "of_full": "de la carte mémoire",
        "on": "sur la carte",
        "on_full": "sur la carte mémoire",
        "from": "de la carte",
        "eject": "Éjecter la carte mémoire",
    },
    "usb": {
        "noun": "clé USB",
        "short": "la clé USB",
        "the": "la clé USB",
        "of": "de la clé USB",
        "of_full": "de la clé USB",
        "on": "sur la clé USB",
        "on_full": "sur la clé USB",
        "from": "de la clé USB",
        "eject": "Éjecter la clé USB",
    },
}

_DEFAULT_FORMS = {
    "noun": "support externe",
    "short": "l'appareil",
    "the": "l'appareil",
    "of": "de l'appareil",
    "of_full": "de l'appareil",
    "on": "sur l'appareil",
    "on_full": "sur l'appareil",
    "from": "de l'appareil",
    "eject": "Éjecter le disque",
}


def kind_forms(kind: str | None) -> dict[str, str]:
    """Renvoie les tournures grammaticales adaptées au type d'appareil (« disk », « card », « usb »)."""
    return _KIND_FORMS.get(kind or "", _DEFAULT_FORMS)


DECISION_TITLES = {
    DecisionKind.DELETED_ON_DEVICE: "Supprimé de l'appareil, toujours sur le PC",
    DecisionKind.DELETED_ON_PC: "Supprimé du PC, toujours sur l'appareil",
    DecisionKind.CONFLICT: "Deux versions différentes",
}

MODIFIED_NOTES = {
    DecisionKind.DELETED_ON_DEVICE: "Attention : il a été modifié sur le PC depuis la dernière synchro.",
    DecisionKind.DELETED_ON_PC: "Attention : il a été modifié sur l'appareil depuis la dernière synchro.",
}


def modified_note(kind: DecisionKind, device_kind: str | None = None) -> str:
    if kind is DecisionKind.DELETED_ON_DEVICE:
        return "Attention : il a été modifié sur ton PC depuis la dernière synchro."
    forms = kind_forms(device_kind)
    return f"Attention : il a été modifié {forms['on_full']} depuis la dernière synchro."


_CHOICE_LABELS = {
    (DecisionKind.DELETED_ON_DEVICE, Choice.COPY_TO_DEVICE): "Le recopier sur l'appareil",
    (DecisionKind.DELETED_ON_DEVICE, Choice.DELETE_ON_PC): "Le retirer aussi du PC (va dans la corbeille)",
    (DecisionKind.DELETED_ON_PC, Choice.DELETE_ON_DEVICE): "Le retirer de l'appareil (va dans la corbeille)",
    (DecisionKind.DELETED_ON_PC, Choice.COPY_TO_PC): "Le remettre sur le PC",
    (DecisionKind.CONFLICT, Choice.COPY_TO_DEVICE): "Garder la version du PC",
    (DecisionKind.CONFLICT, Choice.COPY_TO_PC): "Garder la version de l'appareil",
    (DecisionKind.CONFLICT, Choice.KEEP_BOTH): "Garder les deux",
}

REASON_LABELS = {Reason.NEW: "nouveau", Reason.MODIFIED: "modifié", Reason.MOVED: "déplacé"}

MODE_LABELS = {
    Mode.BOTH: "dans les deux sens",
    Mode.PC_TO_DEVICE: "du PC vers l'appareil seulement",
    Mode.DEVICE_TO_PC: "de l'appareil vers le PC seulement",
}


def choice_label(kind: DecisionKind, choice: Choice, device_kind: str | None = None) -> str:
    if choice is Choice.SKIP:
        return "Ne rien faire cette fois"
    if device_kind is None:
        return _CHOICE_LABELS[(kind, choice)]
    f = kind_forms(device_kind)
    return {
        (DecisionKind.DELETED_ON_DEVICE, Choice.COPY_TO_DEVICE): f"Recopier {f['on']}",
        (DecisionKind.DELETED_ON_DEVICE, Choice.DELETE_ON_PC): "Retirer aussi du PC (corbeille)",
        (DecisionKind.DELETED_ON_PC, Choice.DELETE_ON_DEVICE): f"Retirer {f['from']} (corbeille)",
        (DecisionKind.DELETED_ON_PC, Choice.COPY_TO_PC): "Remettre sur le PC",
        (DecisionKind.CONFLICT, Choice.COPY_TO_DEVICE): "Garder la version du PC",
        (DecisionKind.CONFLICT, Choice.COPY_TO_PC): f"Garder celle {f['of']}",
        (DecisionKind.CONFLICT, Choice.KEEP_BOTH): "Garder les deux",
    }[(kind, choice)]


def fmt_int(n: int) -> str:
    """137134 -> « 137\u00a0134 » (espace insécable entre milliers)."""
    return f"{n:,}".replace(",", "\u00a0")


def human_size(n: int) -> str:
    """1536 -> « 1,5 Ko » (unités de 1024 octets, comme le gestionnaire de fichiers)."""
    size = float(n)
    for unit in ("octets", "Ko", "Mo", "Go"):
        if size < 1024:
            return f"{fmt_int(n)} octets" if unit == "octets" else f"{size:.1f} {unit}".replace(".", ",")
        size /= 1024
    return f"{size:.1f} To".replace(".", ",")


def plural(n: int, word: str) -> str:
    return f"{fmt_int(n)} {word}{'s' if n > 1 else ''}"
