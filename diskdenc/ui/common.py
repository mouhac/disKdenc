"""Petites aides partagées par les écrans : dates en français, noms et tournures d'appareils."""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from ..config import Device
from ..models import Mode
from ..texte import kind_forms, plural
from . import theme

DAYS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MONTHS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
          "septembre", "octobre", "novembre", "décembre"]
SHORT_MONTHS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août",
                "sept.", "oct.", "nov.", "déc."]


def long_date(d: datetime) -> str:
    return f"{DAYS[d.weekday()].capitalize()} {d.day} {MONTHS[d.month - 1]}"


def short_date(d: datetime) -> str:
    return f"{d.day} {SHORT_MONTHS[d.month - 1]}"


def relative_date(iso: str | None) -> str:
    """« aujourd'hui », « hier », « il y a 6 jours », « le 12 oct. »."""
    if not iso:
        return "jamais"
    try:
        when = datetime.fromisoformat(iso)
    except ValueError:
        return "inconnue"
    days = (datetime.now().date() - when.date()).days
    if days <= 0:
        return f"aujourd'hui à {when:%H:%M}"
    if days == 1:
        return "hier"
    if days < 14:
        return f"il y a {days} jours"
    return f"le {short_date(when)}"


def mtime_text(mtime_ns: int) -> str:
    when = datetime.fromtimestamp(mtime_ns / 1e9)
    return f"{short_date(when)} à {when:%H:%M}"


def kind_icon(device: Device | None) -> str:
    if device is None:
        return "hdd"
    if device.kind == "card":
        return "card"
    if device.kind == "usb":
        return "usb"
    return "hdd"


def kind_label(device: Device | None) -> str:
    if device is None:
        return "Support externe"
    if device.kind == "card":
        return "Carte mémoire"
    if device.kind == "usb":
        return "Clé USB"
    return "Disque externe"


def kind_colors(device: Device | None) -> tuple[str, str]:
    """(couleur de l'icône, fond de la tuile)."""
    if device is not None and device.kind == "card":
        return theme.ORANGE, theme.ORANGE_SOFT
    if device is not None and device.kind == "usb":
        return theme.GREEN, theme.GREEN_SOFT
    return theme.BLUE, theme.BLUE_SOFT


def device_title(device: Device) -> str:
    """Titre clair sans redondance (ex. « Disque externe Perso », Carte « Photos »)."""
    word = {"card": "Carte", "usb": "Clé USB"}.get(device.kind, "Disque")
    if device.name.casefold().startswith(("disque", "carte", "clé", "cle", "usb", "ssd", "hdd")):
        return f"« {device.name} »"
    return f"{word} « {device.name} »"


def device_ref(device: Device | None) -> str:
    """Référence naturelle avec type + nom (évite les doublons)."""
    if device is None:
        return "le support externe"
    name = device.name
    low = name.casefold()
    if device.kind == "card":
        return f"la carte « {name} »" if not low.startswith("carte") else f"« {name} »"
    if device.kind == "usb":
        return f"la clé USB « {name} »" if not low.startswith(("clé", "cle", "usb")) else f"« {name} »"
    return f"le disque « {name} »" if not low.startswith(("disque", "ssd", "hdd")) else f"« {name} »"


def eject_label(device: Device | None) -> str:
    return kind_forms(device.kind if device else None)["eject"]


def send_label(count: int, device: Device | None) -> str:
    """Phrase simple et naturelle pour les fichiers allant du PC vers le support."""
    forms = kind_forms(device.kind if device else None)
    return f"{plural(count, 'fichier')} à envoyer {forms['on_full']}"


def receive_label(count: int, device: Device | None) -> str:
    """Phrase simple et naturelle pour les fichiers ramenés du support vers le PC."""
    return f"{plural(count, 'fichier')} à récupérer sur ton PC"


def mode_label_for(mode: Mode, device: Device | None = None) -> str:
    """Libellé lisible du sens de synchronisation, adapté au support identifié."""
    forms = kind_forms(device.kind if device else None)
    if mode is Mode.BOTH:
        return f"PC ⇄ {device.name if device else forms['short']} (deux sens)"
    if mode is Mode.PC_TO_DEVICE:
        return f"PC → {forms['short']} seulement"
    return f"{forms['short'].capitalize()} → PC seulement"


def drive_text(root) -> str:
    """« E: » sous Windows, nom du point de montage sous Linux/macOS."""
    if root is None:
        return ""
    text = str(root).rstrip("\\/")
    if not text:
        return "/"
    if len(text) == 2 and text[1] == ":":
        return text
    if os.name == "nt":
        return "…\\" + Path(text).name
    # Sous Linux/macOS : /media/user/MonDisque -> MonDisque
    return Path(text).name or text
