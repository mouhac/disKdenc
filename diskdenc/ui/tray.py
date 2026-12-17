"""Icône près de l'horloge : menu, et notifications quand un support est branché."""
from __future__ import annotations

from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from ..device import volume_label
from ..models import Side
from ..texte import human_size, plural
from . import icons
from .common import device_ref, device_title, drive_text
from .controller import Controller


class Tray(QSystemTrayIcon):
    def __init__(self, window, ctl: Controller):
        super().__init__(icons.app_icon(), window)
        self.window, self.ctl = window, ctl
        self._plan_device: str | None = None  # appareil à montrer si on clique la notification
        self._unknown_root = None             # disque inconnu à enregistrer si on clique

        self.menu = QMenu()
        self.menu.addAction("Ouvrir disKdenc", window.bring_to_front)
        self.menu.addAction("Analyser les supports branchés", self._analyze_all)
        self.menu.addSeparator()
        self.menu.addAction("Quitter disKdenc", window.request_quit)
        self.setContextMenu(self.menu)

        self.activated.connect(self._on_activated)
        self.messageClicked.connect(self._on_message_clicked)
        ctl.device_arrived.connect(self._on_device_arrived)
        ctl.sync_finished.connect(self._on_sync_finished)
        ctl.unknown_arrived.connect(self._on_unknown_arrived)
        ctl.reminder_due.connect(self._on_reminder)
        ctl.eject_done.connect(self._on_ejected)
        for sig in (ctl.devices_changed, ctl.sync_state_changed, ctl.config_changed):
            sig.connect(self._update_tooltip)
        ctl.analysis_changed.connect(lambda _id: self._update_tooltip())
        self._update_tooltip()
        self.show()

    def notify(self, title: str, text: str) -> None:
        self.showMessage(title, text, icons.app_icon(), 10000)

    # --- Événements -----------------------------------------------------------------

    def _on_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.window.bring_to_front()

    def _on_message_clicked(self) -> None:
        self.window.bring_to_front()
        if self._unknown_root is not None:
            root, self._unknown_root = self._unknown_root, None
            self.window.add_device(root)
        elif self._plan_device and self._plan_device in self.ctl.analyses:
            self.window.open_plan(self._plan_device)

    def _on_unknown_arrived(self, root) -> None:
        if not self.ctl.setting("notify") or self.window.isActiveWindow():
            return
        name = volume_label(root)
        loc = drive_text(root)
        label_txt = f"{loc} « {name} »" if name and name != loc else loc
        self._plan_device, self._unknown_root = None, root
        self.notify("Nouveau disque détecté",
                    f"{label_txt} n'est pas encore connu de disKdenc. Clique pour l'ajouter.")

    def _on_reminder(self, device_id: str, days: int) -> None:
        device = self.ctl.config.device(device_id)
        if device is None:
            return
        self._plan_device, self._unknown_root = None, None
        self.notify("Pense à ta sauvegarde",
                    f"{device_title(device)} n'a pas été synchronisé depuis {days} jours. "
                    "Branche-le quand tu peux : je m'occupe du reste.")

    def _on_ejected(self, device_id: str, error) -> None:
        device = self.ctl.config.device(device_id)
        ref = device_ref(device).capitalize()
        self._plan_device, self._unknown_root = None, None
        if error:
            self.notify("Éjection impossible", error)
        else:
            self.notify("Tu peux débrancher", f"{ref} a été éjecté en toute sécurité.")

    def _analyze_all(self) -> None:
        for device_id in self.ctl.connected:
            self.ctl.analyze(device_id)

    def _on_device_arrived(self, device_id: str) -> None:
        if not self.ctl.setting("notify") or self.window.isActiveWindow():
            return  # la fenêtre est sous les yeux : pas besoin de notification
        device = self.ctl.config.device(device_id)
        analysis = self.ctl.analyses.get(device_id)
        if device is None or analysis is None:
            return
        self._unknown_root = None
        if not self.ctl.config.pairs_for(device_id):
            self._plan_device = None
            self.notify(f"{device_title(device)} détecté",
                        f"Aucun dossier n'est encore relié à {device_ref(device)}. Clique pour en ajouter.")
        elif analysis.is_empty:
            self._plan_device = None
            if analysis.problems:
                self.notify(f"{device_title(device)} détecté",
                            f"Rien à transférer, mais {plural(len(analysis.problems), 'point')} à vérifier. "
                            "Clique pour voir le détail.")
            else:
                self.notify(f"{device_title(device)} détecté", "Tout est à jour, rien à transférer.")
        else:
            self._plan_device = device_id
            to_dev, size_dev = analysis.copies(Side.DEVICE)
            to_pc, size_pc = analysis.copies(Side.PC)
            changes = to_dev + to_pc + analysis.moves
            text = f"{plural(changes, 'changement')} à synchroniser ({human_size(size_dev + size_pc)})"
            if analysis.questions:
                text += f" et {plural(analysis.questions, 'choix')} à faire"
            self.notify(f"{device_title(device)} détecté", text + ". Clique pour voir le plan.")

    def _on_sync_finished(self, device_id: str, reports: list) -> None:
        if self.window.isActiveWindow():
            return
        done = [r for r in reports if r is not None]
        device = self.ctl.config.device(device_id)
        ref = device_ref(device)
        self._unknown_root = None
        copied = sum(r.copied_to_device + r.copied_to_pc for r in done)
        if any(r.aborted for r in done):
            self.notify("Synchronisation interrompue", f"{ref.capitalize()} n'est plus accessible. "
                        "La synchro reprendra au prochain branchement.")
        elif any(r.cancelled for r in done):
            self.notify("Synchronisation arrêtée",
                        f"Tu l'as arrêtée après {plural(copied, 'fichier')} {'copiés' if copied > 1 else 'copié'}. "
                        "Le reste sera proposé la prochaine fois.")
        elif any(r.errors for r in done) or len(done) < len(reports):
            self.notify("Synchronisation terminée avec des erreurs", "Ouvre disKdenc pour voir le détail.")
        else:
            self.notify("Synchronisation terminée",
                        f"{plural(copied, 'fichier')} {'copiés' if copied > 1 else 'copié'}. "
                        f"Pense à éjecter {ref} avant de le débrancher.")
        self._plan_device = None

    def _update_tooltip(self) -> None:
        ctl = self.ctl
        if ctl.syncing_device_id:
            state = "synchronisation en cours"
        elif ctl.connected:
            names = [ctl.config.device(d).name for d in ctl.connected if ctl.config.device(d)]
            state = ", ".join(names) + (" branché" if len(names) == 1 else " branchés")
        else:
            state = "aucun support branché"
        self.setToolTip(f"disKdenc · {state}")
