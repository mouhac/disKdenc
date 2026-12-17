"""Travaux en arrière-plan : l'interface ne se fige jamais pendant une analyse ou une copie."""
from __future__ import annotations

import threading
import time
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from ..config import Config, Pair
from ..device import find_connected, find_unknown
from ..eject import eject
from ..matcher import find_matches
from ..executor import NotEnoughSpace, required_space
from ..state import StateStore
from ..sync import PairSync, SyncError, apply, prepare


class DeviceWatcher(QThread):
    """Regarde toutes les 2 secondes quels appareils connus sont branchés."""

    changed = Signal(object, object)  # {identifiant: racine} des appareils connus, [racines inconnues]

    def __init__(self, config: Config, extra_roots: list[Path], interval: float = 2.0):
        super().__init__()
        self.config, self.extra_roots, self.interval = config, extra_roots, interval
        self._wake = threading.Event()

    def poke(self) -> None:
        """Vérifie tout de suite (ex. : après l'enregistrement d'un appareil)."""
        self._wake.set()

    def stop(self) -> None:
        self.requestInterruption()
        self._wake.set()

    def run(self) -> None:
        last = None
        while not self.isInterruptionRequested():
            try:
                found = {k: str(v) for k, v in find_connected(self.config, self.extra_roots).items()}
                unknown = [str(r) for r in find_unknown(self.config)]
            except Exception:  # un lecteur capricieux ne doit pas arrêter la surveillance
                found, unknown = last or ({}, [])
            if (found, unknown) != last:
                last = (found, unknown)
                self.changed.emit({k: Path(v) for k, v in found.items()}, [Path(r) for r in unknown])
            self._wake.wait(self.interval)
            self._wake.clear()


class AnalyzeWorker(QThread):
    """Compare chaque paire d'un appareil (aucun fichier n'est modifié)."""

    done = Signal(str, object, object)  # identifiant, liste de PairSync, liste d'erreurs
    progress = Signal(str, str)         # identifiant, texte de l'étape en cours

    def __init__(self, device_id: str, root: Path, pairs: list[Pair], ignore: list[str], db_path: Path,
                 skipped: dict[str, str] | None = None):
        super().__init__()
        self.device_id, self.root, self.pairs, self.ignore, self.db_path = device_id, root, pairs, ignore, db_path
        self.skipped = skipped or {}  # paires à ne pas analyser (identifiant -> raison)

    def _report(self, text: str) -> None:
        if self.isInterruptionRequested():
            raise InterruptedError("analyse interrompue (fermeture de disKdenc)")
        self.progress.emit(self.device_id, text)

    def run(self) -> None:
        syncs, errors = [], []
        try:
            store = StateStore(self.db_path)
        except Exception as exc:  # mémoire illisible : on le dit au lieu de rester bloqué
            self.done.emit(self.device_id, [], [f"Impossible d'ouvrir la mémoire de disKdenc : {exc}"])
            return
        try:
            for index, pair in enumerate(self.pairs, 1):
                if pair.id in self.skipped:
                    errors.append(self.skipped[pair.id])
                    continue
                head = f"Paire {index} sur {len(self.pairs)} (« {pair.name} ») · "
                try:
                    self._report(head + "je commence…")
                    syncs.append(prepare(pair, self.root, store, self.ignore,
                                         lambda text, h=head: self._report(h + text),
                                         should_stop=self.isInterruptionRequested))
                except InterruptedError:
                    break
                except (SyncError, OSError) as exc:
                    errors.append(f"« {pair.name} » : {exc}")
                except Exception as exc:  # toute autre erreur est signalée, jamais avalée en silence
                    errors.append(f"« {pair.name} » : erreur inattendue ({type(exc).__name__} : {exc})")
        finally:
            store.close()
            self.done.emit(self.device_id, syncs, errors)


class SyncWorker(QThread):
    """Applique les plans validés, paire après paire, avec pause et arrêt."""

    progress = Signal(object, object, object, int)  # octets faits, octets total, fichier, n° de paire
    pair_started = Signal(int)
    pair_finished = Signal(int, object)              # n° de paire, ExecutionReport
    pair_failed = Signal(int, str)
    all_done = Signal(object)                         # liste des comptes-rendus (None si échec)

    def __init__(self, device_id: str, syncs: list[PairSync], db_path: Path, verify: bool,
                 trash_days: int = 0):
        super().__init__()
        self.device_id, self.syncs, self.db_path, self.verify = device_id, syncs, db_path, verify
        self.trash_days = trash_days
        self.totals = [sum(required_space(s.plan).values()) for s in syncs]
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._last_emit = 0.0

    @property
    def paused(self) -> bool:
        return self._pause.is_set()

    def pause(self) -> None:
        self._pause.set()

    def resume(self) -> None:
        self._pause.clear()

    def stop(self) -> None:
        self._stop.set()
        self._pause.clear()

    def _should_stop(self) -> bool:
        while self._pause.is_set() and not self._stop.is_set():
            time.sleep(0.1)
        return self._stop.is_set()

    def run(self) -> None:
        reports = []
        grand_total = sum(self.totals)
        offset = 0
        try:
            store = StateStore(self.db_path)
        except Exception as exc:
            for index in range(len(self.syncs)):
                self.pair_failed.emit(index, f"Impossible d'ouvrir la mémoire de disKdenc : {exc}")
            self.all_done.emit([None] * len(self.syncs))
            return
        try:
            for index, sync in enumerate(self.syncs):
                if self._stop.is_set():
                    reports.append(None)
                    continue
                self.pair_started.emit(index)

                def progress(done, _total, path, index=index, offset=offset):
                    now = time.monotonic()
                    if path is None or now - self._last_emit > 0.05:
                        self._last_emit = now
                        self.progress.emit(offset + done, grand_total, path, index)

                try:
                    report = apply(sync, store, self.device_id, verify=self.verify, progress=progress,
                                   should_stop=self._should_stop, trash_days=self.trash_days)
                except (NotEnoughSpace, ValueError, OSError) as exc:
                    self.pair_failed.emit(index, str(exc))
                    reports.append(None)
                except Exception as exc:  # jamais de blocage silencieux
                    self.pair_failed.emit(index, f"Erreur inattendue ({type(exc).__name__} : {exc})")
                    reports.append(None)
                else:
                    self.pair_finished.emit(index, report)
                    reports.append(report)
                offset += self.totals[index]
        finally:
            store.close()
            reports += [None] * (len(self.syncs) - len(reports))
            self.all_done.emit(reports)


class MatchWorker(QThread):
    """Cherche sur le PC le jumeau de chaque dossier de l'appareil (lecture seule)."""

    done = Signal(str, object)  # identifiant, liste de Suggestion

    def __init__(self, device_id: str, root: Path, folders: list[str], ignore: list[str]):
        super().__init__()
        self.device_id, self.root, self.folders, self.ignore = device_id, root, folders, ignore

    def run(self) -> None:
        try:
            suggestions = find_matches(self.root, self.folders, ignore=self.ignore,
                                       should_stop=self.isInterruptionRequested)
        except Exception:  # une recherche ratée ne doit pas bloquer l'écran
            suggestions = []
        self.done.emit(self.device_id, suggestions)


class EjectWorker(QThread):
    """Demande à Windows de retirer le disque en toute sécurité."""

    done = Signal(str, object)  # identifiant, None si c'est fait sinon la raison du refus

    def __init__(self, device_id: str, root: Path):
        super().__init__()
        self.device_id, self.root = device_id, root

    def run(self) -> None:
        try:
            error = eject(str(self.root))
        except Exception as exc:
            error = f"Windows n'a pas pu éjecter le disque ({exc})."
        self.done.emit(self.device_id, error)
