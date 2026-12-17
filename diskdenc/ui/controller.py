"""Le chef d'orchestre de l'interface : réglages, appareils branchés, analyses, synchro en cours."""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QTimer, Signal

from ..config import Config, Device, Pair
from ..device import read_identity, update_identity_name, volume_serial, write_identity
from ..eject import can_eject
from ..matcher import Suggestion
from ..models import Mode, Side
from ..scanner import IgnoreRules
from ..state import StateStore
from ..sync import PairSync
from ..texte import plural
from .workers import AnalyzeWorker, DeviceWatcher, EjectWorker, MatchWorker, SyncWorker


@dataclass
class Analysis:
    syncs: list[PairSync]
    errors: list[str]

    def copies(self, side: Side) -> tuple[int, int]:
        """(nombre de fichiers, octets) à copier vers ce côté."""
        actions = [a for s in self.syncs for a in s.plan.actions_to(side) if a.is_copy]
        return len(actions), sum(a.size for a in actions)

    @property
    def moves(self) -> int:
        return sum(1 for s in self.syncs for a in s.plan.actions if not a.is_copy)

    @property
    def questions(self) -> int:
        return sum(len(s.plan.groups) for s in self.syncs)

    @property
    def is_empty(self) -> bool:
        """Rien à transférer ni à décider (voir aussi `problems`)."""
        return all(s.plan.is_empty for s in self.syncs)

    @property
    def problems(self) -> list[str]:
        """Ce que l'utilisateur doit savoir même quand il n'y a rien à copier."""
        found = list(self.errors)
        for s in self.syncs:
            if s.unreadable:
                found.append(f"« {s.pair.name} » : {plural(len(s.unreadable), 'élément')} illisible(s) "
                             f"laissé(s) de côté ({', '.join(s.unreadable[:3])}"
                             f"{'…' if len(s.unreadable) > 3 else ''})")
        return found

    @property
    def ignored(self) -> int:
        return sum(len(s.plan.ignored) for s in self.syncs)

    def pair_changes(self, pair_id: str) -> int | None:
        """Même façon de compter partout : une ligne de copie = 1, une question = 1."""
        for s in self.syncs:
            if s.pair.id == pair_id:
                return len(s.plan.actions) + len(s.plan.groups)
        return None


class Controller(QObject):
    devices_changed = Signal()
    analysis_changed = Signal(str)
    config_changed = Signal()
    history_changed = Signal()
    sync_state_changed = Signal()
    device_arrived = Signal(str)          # appareil tout juste branché, analyse terminée
    sync_finished = Signal(str, object)   # identifiant, comptes-rendus
    unknown_changed = Signal()            # liste des disques inconnus modifiée
    unknown_arrived = Signal(object)      # un disque inconnu vient d'être branché (racine)
    matches_changed = Signal(str)         # suggestions de jumeaux prêtes (ou relancées)
    eject_done = Signal(str, object)      # identifiant, None si éjecté sinon raison
    reminder_due = Signal(str, int)       # identifiant, jours depuis la dernière synchro
    analysis_progress = Signal(str)       # nouvelle étape d'une analyse en cours
    error = Signal(str, str)              # titre, message à montrer à l'utilisateur

    def __init__(self, data_dir: Path, extra_roots: list[Path] | None = None):
        super().__init__()
        self.data_dir = Path(data_dir)
        self.config = Config.load(self.data_dir / "config.json")
        self.db_path = self.data_dir / "etat.db"
        self.store = StateStore(self.db_path)
        self.connected: dict[str, Path] = {}
        self.analyses: dict[str, Analysis] = {}
        self.analyzing: dict[str, AnalyzeWorker] = {}
        self.analysis_steps: dict[str, str] = {}  # étape en cours de chaque analyse (affichage)
        self._reanalyze: set[str] = set()
        self._fresh: set[str] = set()  # branchés depuis peu : à annoncer après l'analyse
        self.current_device_id: str | None = None
        self.sync_worker: SyncWorker | None = None
        self.syncing_device_id: str | None = None
        self.unknown: list[Path] = []
        self.matches: dict[str, list[Suggestion]] = {}
        self.matching: dict[str, MatchWorker] = {}
        self.ejecting: dict[str, EjectWorker] = {}
        self._ejectable: dict[tuple[str, str], bool] = {}
        self._eject_pending: set[str] = set()  # éjection demandée pendant une analyse
        self.watcher = DeviceWatcher(self.config, extra_roots or [])
        self.watcher.changed.connect(self._on_devices)
        self.reminder_timer = QTimer(self)
        self.reminder_timer.setInterval(30 * 60 * 1000)
        self.reminder_timer.timeout.connect(self.check_reminders)

    # --- Cycle de vie -----------------------------------------------------------

    def start(self) -> None:
        self.watcher.start()
        self.reminder_timer.start()
        QTimer.singleShot(60 * 1000, self.check_reminders)

    def shutdown(self) -> None:
        self.watcher.stop()
        self.reminder_timer.stop()
        for worker in [*self.analyzing.values(), *self.matching.values()]:
            worker.requestInterruption()  # l'analyse et la recherche s'arrêtent aussitôt
        if self.sync_worker is not None:
            self.sync_worker.stop()
            self.sync_worker.wait()  # on laisse toujours le fichier en cours se terminer proprement
        for worker in [*self.analyzing.values(), *self.matching.values(), *self.ejecting.values()]:
            worker.wait(15000)
        self.watcher.wait(3000)
        self.store.close()

    # --- Appareils ----------------------------------------------------------------

    @property
    def current_device(self) -> Device | None:
        return self.config.device(self.current_device_id) if self.current_device_id else None

    def is_connected(self, device_id: str) -> bool:
        return device_id in self.connected

    def select_device(self, device_id: str) -> None:
        if device_id in self.connected and device_id != self.current_device_id:
            self.current_device_id = device_id
            self.devices_changed.emit()

    def _on_devices(self, found: dict[str, Path], unknown: list[Path]) -> None:
        self._on_unknown(unknown)
        new = [d for d in found if d not in self.connected]
        self.connected = dict(found)
        self._fresh = {d for d in self._fresh if d in found} | set(new)
        for cache in (self.analyses, self.matches):
            for device_id in list(cache):
                if device_id not in found:
                    del cache[device_id]
        if new:
            self.current_device_id = new[-1]  # le dernier branché passe au premier plan
        elif self.current_device_id not in found:
            self.current_device_id = next(iter(found), None)
        self.devices_changed.emit()
        for device_id in new:
            self.analyze(device_id)

    # --- Disques pas encore enregistrés ---------------------------------------------

    def _on_unknown(self, unknown: list[Path]) -> None:
        ignored = set(self.setting("ignored_drives", []))
        visible = [r for r in unknown if volume_serial(r) not in ignored or not volume_serial(r)]
        arrived = [r for r in visible if r not in self.unknown]
        if visible != self.unknown:
            self.unknown = visible
            self.unknown_changed.emit()
        for root in arrived:
            self.unknown_arrived.emit(root)

    def ignore_drive(self, root: Path) -> None:
        """Ne plus proposer ce disque (ex. : un deuxième disque interne)."""
        serial = volume_serial(root)
        if serial:
            self.set_setting("ignored_drives", [*self.setting("ignored_drives", []), serial])
        self.unknown = [r for r in self.unknown if r != root]
        self.unknown_changed.emit()

    # --- Dossiers jumeaux -------------------------------------------------------------

    def unpaired_folders(self, device_id: str) -> list[str]:
        """Dossiers du premier niveau de l'appareil qui ne sont dans aucune paire."""
        root = self.connected.get(device_id)
        if root is None:
            return []
        paired = [p.device_path.casefold() for p in self.config.pairs_for(device_id)]
        if "" in paired:
            return []  # tout l'appareil est déjà relié
        rules = IgnoreRules(self.config.ignore)
        try:
            names = sorted((e.name for e in os.scandir(root)
                            if e.is_dir(follow_symlinks=False) and not rules.match(e.name) and not e.name.startswith("$")),
                           key=str.casefold)
        except OSError:
            return []
        return [n for n in names
                if not any(p == n.casefold() or p.startswith(n.casefold() + "/") for p in paired)]

    def find_twins(self, device_id: str) -> None:
        if device_id not in self.connected or device_id in self.matching:
            return
        worker = MatchWorker(device_id, self.connected[device_id], self.unpaired_folders(device_id),
                             list(self.config.ignore))
        worker.done.connect(self._on_matches)
        worker.finished.connect(worker.deleteLater)
        self.matching[device_id] = worker
        self.matches.pop(device_id, None)
        worker.start()
        self.matches_changed.emit(device_id)

    def _on_matches(self, device_id: str, suggestions: list[Suggestion]) -> None:
        self.matching.pop(device_id, None)
        if device_id in self.connected:
            self.matches[device_id] = suggestions
        self.matches_changed.emit(device_id)

    def create_pairs(self, device_id: str, items: list[tuple[str, str]],
                     mode: Mode) -> tuple[int, list[str], list[str]]:
        """Crée une paire par (dossier de l'appareil, dossier du PC).

        Renvoie (nombre créé, raisons des refus, dossiers déjà reliés à l'identique) ;
        les plus grands dossiers passent en premier.
        """
        created, refused, already = 0, [], []
        existing = {(os.path.normcase(os.path.abspath(p.pc_path)), p.device_path.casefold())
                    for p in self.config.pairs_for(device_id)}
        for folder, pc_path in sorted(items, key=lambda it: len(Path(it[1]).parts)):
            if (os.path.normcase(os.path.abspath(pc_path)), folder.strip("/").casefold()) in existing:
                already.append(folder)
                continue
            try:
                self.config.add_pair(Path(folder).name, device_id, pc_path, folder, mode)
                created += 1
            except ValueError as exc:
                refused.append(f"{folder} : {exc}")
        if created:
            self._save(device_id)
            self.find_twins(device_id)
        return created, refused, already

    # --- Éjection et rappels ----------------------------------------------------------

    def can_eject(self, device_id: str) -> bool:
        root = self.connected.get(device_id)
        if root is None or device_id == self.syncing_device_id:
            return False
        key = (device_id, str(root))
        if key not in self._ejectable:  # interroge Windows une seule fois par branchement
            try:
                self._ejectable[key] = can_eject(str(root))
            except OSError:
                self._ejectable[key] = False
        return self._ejectable[key]

    def eject(self, device_id: str) -> None:
        root = self.connected.get(device_id)
        if root is None or device_id in self.ejecting or device_id == self.syncing_device_id:
            return
        if device_id in self.analyzing:  # l'analyse lit le disque : on l'interrompt avant d'éjecter
            self._eject_pending.add(device_id)
            self.analyzing[device_id].requestInterruption()
            self.devices_changed.emit()
            return
        worker = EjectWorker(device_id, root)
        worker.done.connect(self._on_ejected)
        worker.finished.connect(worker.deleteLater)
        self.ejecting[device_id] = worker
        worker.start()
        self.devices_changed.emit()

    def _on_ejected(self, device_id: str, error) -> None:
        self.ejecting.pop(device_id, None)
        self.eject_done.emit(device_id, error)
        self.watcher.poke()

    def check_reminders(self) -> None:
        """Rappelle les appareils pas synchronisés depuis longtemps (une fois par jour au plus)."""
        days = int(self.setting("reminder_days", 14))
        if days <= 0:
            return
        reminded = dict(self.setting("reminded", {}))
        today = datetime.now().date().isoformat()
        for device in self.config.devices:
            last = self.store.last_sync(device.id)
            if device.id in self.connected or not last or reminded.get(device.id) == today:
                continue
            age = (datetime.now() - datetime.fromisoformat(last)).days
            if age >= days:
                reminded[device.id] = today
                self.set_setting("reminded", reminded)
                self.reminder_due.emit(device.id, age)

    # --- Analyse ------------------------------------------------------------------

    def analyze(self, device_id: str | None) -> None:
        if not device_id or device_id not in self.connected or device_id == self.syncing_device_id:
            return
        if device_id in self.analyzing:
            self._reanalyze.add(device_id)  # les réglages ont changé pendant l'analyse
            return
        skipped = {p.id: f"« {p.name} » est déjà incluse dans la paire « {other.name} » : "
                         "supprime l'une des deux dans Mes dossiers."
                   for p in self.config.pairs_for(device_id)
                   if (other := self.config.overlapping(p)) is not None}
        worker = AnalyzeWorker(device_id, self.connected[device_id], self.config.pairs_for(device_id),
                               list(self.config.ignore), self.db_path, skipped)
        worker.done.connect(self._on_analysis)
        worker.progress.connect(self._on_analysis_progress)
        worker.finished.connect(worker.deleteLater)
        self.analysis_steps[device_id] = "Je prépare la comparaison…"
        self.analyzing[device_id] = worker
        self.analyses.pop(device_id, None)
        worker.start()
        self.analysis_changed.emit(device_id)

    def _on_analysis_progress(self, device_id: str, text: str) -> None:
        self.analysis_steps[device_id] = text
        self.analysis_progress.emit(device_id)

    def _on_analysis(self, device_id: str, syncs: list[PairSync], errors: list[str]) -> None:
        self.analyzing.pop(device_id, None)
        self.analysis_steps.pop(device_id, None)
        if device_id in self.connected:
            self.analyses[device_id] = Analysis(syncs, errors)
        self.analysis_changed.emit(device_id)
        if device_id in self._fresh and device_id in self.analyses:
            self._fresh.discard(device_id)
            self.device_arrived.emit(device_id)
        if device_id in self._reanalyze:
            self._reanalyze.discard(device_id)
            self.analyze(device_id)
        elif device_id in self._eject_pending:  # l'analyse lisait le disque : on peut éjecter maintenant
            self._eject_pending.discard(device_id)
            self.eject(device_id)

    # --- Synchronisation ----------------------------------------------------------

    def start_sync(self, device_id: str, syncs: list[PairSync],
                   connect: Callable[[SyncWorker], None]) -> SyncWorker | None:
        """Lance la synchro. `connect` branche les signaux de l'écran avant le démarrage.

        Une seule synchro à la fois : renvoie None si une autre est déjà en cours.
        """
        if self.sync_worker is not None:
            self.error.emit("Une synchro est déjà en cours",
                            "Attends qu'elle se termine avant d'en lancer une autre.")
            return None
        worker = SyncWorker(device_id, syncs, self.db_path, self.config.verify,
                            int(self.setting("trash_days", 0)))
        connect(worker)
        worker.all_done.connect(lambda reports: self._on_sync_done(device_id, reports))
        worker.finished.connect(worker.deleteLater)
        self.sync_worker, self.syncing_device_id = worker, device_id
        self.analyses.pop(device_id, None)
        worker.start()
        self.sync_state_changed.emit()
        return worker

    def _on_sync_done(self, device_id: str, reports: list) -> None:
        self.sync_worker, self.syncing_device_id = None, None
        self.history_changed.emit()
        self.sync_state_changed.emit()
        self.sync_finished.emit(device_id, reports)
        self.analyze(device_id)

    def setting(self, key: str, default=True):
        return self.config.settings.get(key, default)

    # --- Réglages -----------------------------------------------------------------

    def _save(self, reanalyze: str | None = None) -> None:
        try:
            self.config.save()
        except OSError as exc:
            self.error.emit("Réglages non enregistrés",
                            f"disKdenc n'a pas pu enregistrer tes réglages ({exc}). "
                            "Ils seront perdus à la fermeture.")
        self.config_changed.emit()
        if reanalyze:
            self.analyze(reanalyze)

    def register_device(self, root: Path, name: str, kind: str) -> Device:
        identity = read_identity(root) or write_identity(root, name, kind)
        device = self.config.add_device(identity["id"], name, kind)
        self._save()
        self.watcher.poke()
        return device

    def rename_device(self, device_id: str, name: str) -> Device:
        device = self.config.rename_device(device_id, name)
        root = self.connected.get(device_id)
        if root is not None:
            update_identity_name(root, device.name)
        self._save()
        return device

    def remove_device(self, device_id: str) -> None:
        if device_id == self.syncing_device_id:
            raise ValueError("Impossible de retirer un appareil pendant sa synchronisation.")
        if device_id in self.analyzing:
            self.analyzing[device_id].requestInterruption()
        removed_pairs = self.config.remove_device(device_id)
        for pair_id in removed_pairs:
            self.store.forget_pair(pair_id)
        self.connected.pop(device_id, None)
        self.analyses.pop(device_id, None)
        self.matches.pop(device_id, None)
        if self.current_device_id == device_id:
            self.current_device_id = next(iter(self.connected), None)
        self._save()
        self.devices_changed.emit()
        self.watcher.poke()

    def add_pair(self, device_id: str, name: str, pc_path: str, device_path: str, mode: Mode) -> Pair:
        pair = self.config.add_pair(name, device_id, pc_path, device_path, mode)
        self._save(device_id)
        return pair

    def update_pair(self, pair: Pair, name: str, mode: Mode, exclude: list[str] | None = None) -> None:
        pair.name, pair.mode = name, Mode(mode)
        if exclude is not None:
            pair.exclude = exclude
        self._save(pair.device_id)

    def remove_pair(self, pair: Pair) -> None:
        self.config.remove_pair(pair.id)
        self.store.forget_pair(pair.id)
        self._save(pair.device_id)

    def set_ignore(self, patterns: list[str]) -> None:
        self.config.ignore = patterns
        self._save()
        for device_id in self.connected:
            self.analyze(device_id)

    def set_setting(self, key: str, value) -> None:
        self.config.settings[key] = value
        self._save()

    def device_root_for(self, pair: Pair) -> Path | None:
        root = self.connected.get(pair.device_id)
        if root is None:
            return None
        return root / pair.device_path if pair.device_path else root
