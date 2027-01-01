"""Configuration : les appareils connus et les paires de dossiers (fichier JSON)."""
from __future__ import annotations

import json
import os
import shutil
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .models import Mode
from .scanner import DEFAULT_IGNORES


_DEVICE_FIELDS = {"id", "name", "kind"}
_PAIR_FIELDS = {"id", "name", "device_id", "pc_path", "device_path", "mode", "exclude"}


def _norm(path: str, sep: str) -> str:
    if sep == os.sep:  # chemin du PC
        return os.path.normcase(os.path.abspath(path)).rstrip(sep)
    return path.casefold().strip(sep)  # chemin relatif sur l'appareil ("" = racine)


def _nested(a: str, b: str, sep: str) -> bool:
    """Vrai si deux chemins sont identiques, ou si l'un est à l'intérieur de l'autre."""
    a, b = _norm(a, sep), _norm(b, sep)
    if not a or not b:  # racine de l'appareil : contient tout
        return True
    return a == b or a.startswith(b + sep) or b.startswith(a + sep)


def default_data_dir() -> Path:
    """%APPDATA%\\disKdenc sous Windows, ~/.config/diskdenc ailleurs."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "disKdenc"
    return Path.home() / ".config" / "diskdenc"


@dataclass
class Device:
    id: str
    name: str
    kind: str = "disk"  # "disk" ou "card"


@dataclass
class Pair:
    id: str
    name: str
    device_id: str
    pc_path: str      # chemin absolu sur le PC
    device_path: str  # chemin relatif à la racine de l'appareil (la lettre de lecteur peut changer)
    mode: Mode = Mode.BOTH
    exclude: list[str] = field(default_factory=list)  # sous-dossiers jamais synchronisés ("a/b")

    def __post_init__(self) -> None:
        # Les listes déroulantes Qt rendent « both » (du texte) au lieu de Mode.BOTH : on convertit.
        self.mode = Mode(self.mode)


@dataclass
class Config:
    path: Path
    devices: list[Device] = field(default_factory=list)
    pairs: list[Pair] = field(default_factory=list)
    ignore: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORES))
    settings: dict = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path | str) -> Config:
        path = Path(path)
        if not path.exists():
            return cls(path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("Format JSON inattendu")
        except (OSError, ValueError):
            # Sauvegarde le fichier corrompu pour ne jamais bloquer le démarrage.
            try:
                shutil.copy2(path, path.with_suffix(".corrompu.json"))
            except OSError:
                pass
            return cls(path)
        devices = []
        for d in data.get("devices", []):
            if isinstance(d, dict) and "id" in d and "name" in d:
                devices.append(Device(**{k: v for k, v in d.items() if k in _DEVICE_FIELDS}))
        pairs = []
        for p in data.get("pairs", []):
            if isinstance(p, dict) and {"id", "name", "device_id", "pc_path", "device_path"} <= p.keys():
                clean = {k: v for k, v in p.items() if k in _PAIR_FIELDS}
                try:
                    clean["mode"] = Mode(clean.get("mode", "both"))
                except ValueError:
                    clean["mode"] = Mode.BOTH
                pairs.append(Pair(**clean))
        ignore = data.get("ignore", list(DEFAULT_IGNORES))
        if not isinstance(ignore, list):
            ignore = list(DEFAULT_IGNORES)
        settings = data.get("settings", {})
        if not isinstance(settings, dict):
            settings = {}
        config = cls(path, devices, pairs, ignore, settings)
        # Ajoute une seule fois les nouvelles règles par défaut aux réglages existants.
        if not config.settings.get("ignore_v2") or not config.settings.get("ignore_v3"):
            config.ignore += [p for p in DEFAULT_IGNORES if p not in config.ignore]
            config.settings["ignore_v2"] = True
            config.settings["ignore_v3"] = True
        return config

    @property
    def verify(self) -> bool:
        """Relire chaque fichier copié pour vérifier qu'il est identique."""
        return self.settings.get("verify", True)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "devices": [asdict(d) for d in self.devices],
            "pairs": [{**asdict(p), "mode": p.mode.value} for p in self.pairs],
            "ignore": self.ignore,
            "settings": self.settings,
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def find_device(self, name_or_id: str) -> Device | None:
        wanted = name_or_id.casefold()
        return next((d for d in self.devices if d.id == name_or_id or d.name.casefold() == wanted), None)

    def add_device(self, device_id: str, name: str, kind: str) -> Device:
        device = next((d for d in self.devices if d.id == device_id), None)
        if device is None:
            if self.find_device(name):
                raise ValueError(f"Un appareil s'appelle déjà « {name} ».")
            device = Device(device_id, name, kind)
            self.devices.append(device)
        else:
            device.name, device.kind = name, kind
        return device

    def add_pair(self, name: str, device_id: str, pc_path: str, device_path: str,
                 mode: Mode = Mode.BOTH) -> Pair:
        device_path = device_path.replace("\\", "/").strip("/")
        for p in self.pairs_for(device_id):
            # Deux paires qui se chevauchent copieraient les mêmes fichiers deux fois, à deux endroits.
            if _nested(p.pc_path, pc_path, os.sep):
                raise ValueError(f"« {Path(pc_path).name} » chevauche la paire « {p.name} » "
                                 f"({p.pc_path}) : ses fichiers seraient synchronisés deux fois.")
            if _nested(p.device_path, device_path, "/"):
                raise ValueError(f"Le dossier « {device_path or 'racine'} » de l'appareil chevauche "
                                 f"la paire « {p.name} ».")
        pair = Pair(uuid.uuid4().hex[:12], name, device_id, pc_path, device_path, mode)
        self.pairs.append(pair)
        return pair

    def overlapping(self, pair: Pair) -> Pair | None:
        """La paire du même appareil qui contient déjà celle-ci, s'il y en a une.

        Sert pour les réglages anciens créés avant la vérification : la paire la plus
        « intérieure » est mise de côté, la plus grande est gardée.
        """
        siblings = self.pairs_for(pair.device_id)
        for other in siblings:
            if other.id == pair.id:
                continue
            for mine, theirs, sep in ((pair.pc_path, other.pc_path, os.sep),
                                      (pair.device_path, other.device_path, "/")):
                a, b = _norm(mine, sep), _norm(theirs, sep)
                inside = b == "" or a.startswith(b + sep)
                same = a == b and siblings.index(other) < siblings.index(pair)
                if inside or same:
                    return other
        return None

    def rename_device(self, device_id: str, name: str) -> Device:
        name = name.strip()
        if not name:
            raise ValueError("Le nom de l'appareil ne peut pas être vide.")
        device = self.device(device_id)
        if device is None:
            raise ValueError("Appareil introuvable.")
        conflict = self.find_device(name)
        if conflict is not None and conflict.id != device_id:
            raise ValueError(f"Un appareil s'appelle déjà « {name} ».")
        device.name = name
        return device

    def remove_device(self, device_id: str) -> list[str]:
        """Supprime un appareil et ses paires. Renvoie les identifiants des paires supprimées."""
        removed_pairs = [p.id for p in self.pairs if p.device_id == device_id]
        self.pairs = [p for p in self.pairs if p.device_id != device_id]
        self.devices = [d for d in self.devices if d.id != device_id]
        return removed_pairs

    def remove_pair(self, pair_id: str) -> None:
        self.pairs = [p for p in self.pairs if p.id != pair_id]

    def device(self, device_id: str) -> Device | None:
        return next((d for d in self.devices if d.id == device_id), None)

    def pairs_for(self, device_id: str) -> list[Pair]:
        return [p for p in self.pairs if p.device_id == device_id]
