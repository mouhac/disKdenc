"""Écran « Transfert en cours » : progression, étapes, pause/arrêt, puis le bilan."""
from __future__ import annotations

import time
from collections import deque

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMessageBox, QVBoxLayout, QWidget

from ...config import Device
from ...executor import ExecutionReport
from ...sync import PairSync
from ...texte import fmt_int, human_size, kind_forms, plural
from .. import icons, theme
from ..common import device_ref, device_title, eject_label
from ..controller import Controller
from ..widgets import Bar, Card, ElidedLabel, Ring, ScrollPage, button, clear_layout, icon_tile, label


class StepRow(QFrame):
    def __init__(self, title: str):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(14)
        self.marker = QLabel()
        self.marker.setFixedSize(28, 28)
        self.marker.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.marker, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(6)
        top = QHBoxLayout()
        self.title = label(title, "h3")
        self.count = label("", "small")
        top.addWidget(self.title, 1)
        top.addWidget(self.count)
        col.addLayout(top)
        self.detail = label("En attente", "small", wrap=True)
        col.addWidget(self.detail)
        self.bar = Bar(0, theme.BLUE, theme.TRACK_BLUE)
        self.bar.hide()
        col.addWidget(self.bar)
        lay.addLayout(col, 1)
        self.set_state("pending")

    def set_state(self, state: str, detail: str | None = None) -> None:
        self.setStyleSheet(f"StepRow {{ background: {theme.BLUE_BG if state == 'active' else 'transparent'};"
                           " border-radius: 14px; }")
        if state == "done":
            self.marker.setStyleSheet(f"background: {theme.GREEN}; border-radius: 14px;")
            self.marker.setPixmap(icons.pixmap("check", "#FFFFFF", 16, 2.6))
        elif state == "error":
            self.marker.setStyleSheet(f"background: {theme.RED}; border-radius: 14px;")
            self.marker.setPixmap(icons.pixmap("x", "#FFFFFF", 14, 2.6))
        elif state == "active":
            self.marker.setStyleSheet(f"border: 3px solid {theme.BLUE}; border-radius: 14px;"
                                      f" background: {theme.SURFACE};")
            self.marker.setPixmap(icons.pixmap("arrow_right", theme.BLUE, 14, 2.6))
        else:
            self.marker.setStyleSheet(f"border: 2px solid {theme.DASHED}; border-radius: 14px;")
            self.marker.clear()
        self.bar.setVisible(state == "active")
        if detail is not None:
            self.detail.setText(detail)


class ProgressPage(ScrollPage):
    go_home = Signal()

    def __init__(self, ctl: Controller):
        super().__init__()
        self.ctl = ctl
        self.worker = None
        self.device: Device | None = None
        self.device_id: str | None = None
        self.steps: list[StepRow] = []
        self.samples: deque = deque()
        self.failures: dict[int, str] = {}

        head = QVBoxLayout()
        head.setSpacing(6)
        self.title = label("Synchronisation en cours", "title")
        self.subtitle = label("", "muted", wrap=True)
        head.addWidget(self.title)
        head.addWidget(self.subtitle)
        self.body.addLayout(head)

        main = Card(padding=28, spacing=36, horizontal=True)
        left = QVBoxLayout()
        left.setSpacing(18)
        left.setAlignment(Qt.AlignTop)
        self.ring = Ring()
        left.addWidget(self.ring, 0, Qt.AlignHCenter)
        stats = QHBoxLayout()
        stats.setSpacing(12)
        self.speed = self._stat(stats, "Vitesse")
        self.remaining = self._stat(stats, "Temps restant")
        left.addLayout(stats)
        left.addWidget(label("En ce moment", "eyebrow"), 0, Qt.AlignHCenter)
        self.current = ElidedLabel("")
        self.current.setAlignment(Qt.AlignCenter)
        self.current.setFixedWidth(300)
        left.addWidget(self.current, 0, Qt.AlignHCenter)
        main.lay.addLayout(left, 0)

        right = QVBoxLayout()
        right.setSpacing(6)
        right.addWidget(label("Étapes", "h2"))
        right.addSpacing(6)
        self.steps_box = QVBoxLayout()
        self.steps_box.setSpacing(4)
        right.addLayout(self.steps_box)
        right.addSpacing(10)
        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.pause_btn = button("Pause", "secondary", "pause")
        self.pause_btn.clicked.connect(self._toggle_pause)
        self.stop_btn = button("Arrêter", "danger", "x", theme.RED)
        self.stop_btn.clicked.connect(self._stop)
        actions.addWidget(self.pause_btn)
        actions.addWidget(self.stop_btn)
        actions.addStretch()
        right.addLayout(actions)
        right.addStretch()
        main.lay.addLayout(right, 1)
        self.body.addWidget(main)

        self.result = Card(padding=24, spacing=12)
        self.result_title = label("", "h2")
        self.result_text = label("", "body", wrap=True)
        self.result_errors = label("", "small", wrap=True)
        self.result_errors.setTextInteractionFlags(Qt.TextSelectableByMouse)
        home = button("Retour à l'accueil", "primary")
        home.clicked.connect(self.go_home.emit)
        self.eject_btn = button("Éjecter le disque", "secondary", "eject")
        self.eject_btn.clicked.connect(self._eject)
        for w in (self.result_title, self.result_text, self.result_errors):
            self.result.lay.addWidget(w)
        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        buttons.addWidget(home)
        buttons.addWidget(self.eject_btn)
        buttons.addStretch()
        self.result.lay.addLayout(buttons)
        ctl.eject_done.connect(self._on_ejected)
        self.body.addWidget(self.result)

        note = Card(padding=20, spacing=14, horizontal=True)
        note.lay.addWidget(icon_tile("shield", theme.GREEN_TEXT, theme.GREEN_SOFT, 40, 22, 12), 0, Qt.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(4)
        texts.addWidget(label("Débranchement accidentel ? Pas de panique.", "h3"))
        texts.addWidget(label("Chaque fichier est d'abord copié sous un nom provisoire, puis vérifié. "
                              "Si le support est débranché en cours de route, aucun fichier n'est abîmé et la copie "
                              "reprendra au prochain branchement.", "body", wrap=True))
        note.lay.addLayout(texts, 1)
        self.body.addWidget(note)
        self.body.addStretch()

    def _stat(self, row: QHBoxLayout, title: str) -> QLabel:
        box = QFrame()
        box.setObjectName("softbox")
        box.setMinimumWidth(144)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(2)
        lay.addWidget(label(title, "eyebrow"), 0, Qt.AlignHCenter)
        value = label("—", "big")
        lay.addWidget(value, 0, Qt.AlignHCenter)
        row.addWidget(box, 1)
        return value

    # --- Lancement ------------------------------------------------------------------

    def run(self, device: Device, syncs: list[PairSync]) -> None:
        self.device = device
        self.device_id = device.id
        self.title.setText("Synchronisation en cours")
        self.subtitle.setText(f"{device_title(device)} · Tu peux continuer à utiliser ton PC, "
                              "je te préviens quand c'est fini.")
        self.ring.set_value(0, "Préparation…", theme.BLUE)
        self.speed.setText("—")
        self.remaining.setText("—")
        self.current.set_full_text("")
        self.result.hide()
        self.pause_btn.show()
        self.stop_btn.show()
        self.stop_btn.setEnabled(True)
        self.pause_btn.setText("Pause")
        self.pause_btn.setIcon(icons.icon("pause", theme.INK, 18))
        clear_layout(self.steps_box)
        self.steps = []
        for sync in syncs:
            step = StepRow(f"Paire « {sync.pair.name} »")
            n = len(sync.plan.actions) + sum(1 for d in sync.plan.decisions if d.choice and d.choice.value != "skip")
            step.count.setText(plural(n, "opération") if n else "déjà à jour")
            self.steps.append(step)
            self.steps_box.addWidget(step)
        self.samples.clear()
        self.failures = {}
        self.eject_btn.setText(eject_label(device))
        self.worker = self.ctl.start_sync(device.id, syncs, self._connect)

    def _connect(self, worker) -> None:
        worker.progress.connect(self._on_progress)
        worker.pair_started.connect(self._on_pair_started)
        worker.pair_finished.connect(self._on_pair_done)
        worker.pair_failed.connect(self._on_pair_failed)
        worker.all_done.connect(self._on_all_done)

    def _on_pair_started(self, index: int) -> None:
        if 0 <= index < len(self.steps):
            self.steps[index].set_state("active", "En cours…")

    # --- Suivi ----------------------------------------------------------------------

    def _on_progress(self, done: int, total: int, path, index: int) -> None:
        fraction = done / total if total else (1.0 if path is None else 0.0)
        caption = f"{human_size(done)} sur {human_size(total)}" if total else ("Terminé" if path is None else "En cours…")
        self.ring.set_value(fraction, caption)
        if path:
            self.current.set_full_text(path)
        now = time.monotonic()
        self.samples.append((now, done))
        while len(self.samples) > 2 and now - self.samples[0][0] > 4:
            self.samples.popleft()
        first_t, first_done = self.samples[0]
        if now - first_t > 0.5 and done > first_done:
            speed = (done - first_done) / (now - first_t)
            self.speed.setText(f"{human_size(int(speed))}/s")
            self.remaining.setText(_duration((total - done) / speed))
        worker = self.worker
        if worker is not None and 0 <= index < len(worker.totals) and index < len(self.steps):
            offset = sum(worker.totals[:index])
            pair_total = worker.totals[index]
            self.steps[index].bar.set_fraction((done - offset) / pair_total if pair_total else 1)

    def _on_pair_done(self, index: int, report: ExecutionReport) -> None:
        if not (0 <= index < len(self.steps)):
            return
        forms = kind_forms(self.device.kind if self.device else None)
        parts = [
            f"{fmt_int(report.copied_to_device)} vers {forms['short']}",
            f"{fmt_int(report.copied_to_pc)} vers ton PC",
        ]
        if report.moved:
            parts.append(f"{fmt_int(report.moved)} déplacé(s)")
        if report.trashed:
            parts.append(f"{fmt_int(report.trashed)} en corbeille")
        detail = " · ".join(parts)
        if report.errors:
            detail += f" · {plural(len(report.errors), 'erreur')}"
        state = "error" if report.errors or report.aborted else "done"
        if report.cancelled:
            detail = "Arrêtée · " + detail
        self.steps[index].set_state(state, detail)

    def _on_pair_failed(self, index: int, message: str) -> None:
        self.failures[index] = message
        if 0 <= index < len(self.steps):
            self.steps[index].set_state("error", message)

    def _on_all_done(self, reports: list) -> None:
        self.worker = None
        self.pause_btn.hide()
        self.stop_btn.hide()
        done = [r for r in reports if r is not None]
        errors = [(p, why) for r in done for p, why in r.errors]
        aborted = any(r.aborted for r in done)
        cancelled = any(r.cancelled for r in done) or (reports and reports[-1] is None and not self.failures)
        ref = device_ref(self.device)
        forms = kind_forms(self.device.kind if self.device else None)
        if aborted:
            title, color, ring_caption = "Synchronisation interrompue", theme.AMBER, "Interrompue"
            text = f"{ref.capitalize()} n'est plus accessible. Ce qui a été copié est intact ; le reste sera proposé au prochain branchement."
        elif cancelled:
            title, color, ring_caption = "Synchronisation arrêtée", theme.AMBER, "Arrêtée"
            text = "Tu as arrêté la synchro. Ce qui a déjà été copié est en place ; le reste sera proposé la prochaine fois."
        elif errors or self.failures:
            title, color, ring_caption = "Synchronisation terminée avec des erreurs", theme.AMBER, "Partielle"
            text = "La plupart des fichiers sont à jour. Ceux en erreur seront reproposés la prochaine fois."
        else:
            title, color, ring_caption = "Synchronisation terminée", theme.GREEN, "Terminé"
            text = ("Tout ce que tu as validé est fait. Les questions laissées pour plus tard et les "
                    "lignes décochées seront reproposées la prochaine fois.\n"
                    f"Pense à éjecter {ref} avant de le débrancher.")
        self.title.setText(title)
        self.ring.set_value(1.0 if not (aborted or cancelled) else self.ring.value, ring_caption, color)
        self.remaining.setText("—")
        self.current.set_full_text("")
        total = (f"Envoyés vers {forms['short']} : {fmt_int(sum(r.copied_to_device for r in done))} · "
                 f"récupérés sur ton PC : {fmt_int(sum(r.copied_to_pc for r in done))} · "
                 f"déplacés : {fmt_int(sum(r.moved for r in done))} · "
                 f"mis à la corbeille : {fmt_int(sum(r.trashed for r in done))} · "
                 f"{human_size(sum(r.bytes_copied for r in done))} copiés.")
        self.result_title.setText(title)
        self.result_text.setText(f"{text}\n\n{total}")
        lines = [f"• {p} : {why}" for p, why in errors[:20]]
        lines += [f"• {msg}" for msg in self.failures.values()]
        if len(errors) > 20:
            lines.append(f"… et {len(errors) - 20} autres")
        self.result_errors.setText("\n".join(lines))
        self.result_errors.setVisible(bool(lines))
        self.eject_btn.setEnabled(True)
        self.eject_btn.hide()
        if not aborted:  # une fois la synchro officiellement terminée côté contrôleur
            QTimer.singleShot(0, lambda: self.eject_btn.setVisible(self.ctl.can_eject(self.device_id)))
        self.result.show()

    def _eject(self) -> None:
        self.eject_btn.setEnabled(False)
        self.eject_btn.setText("Éjection en cours…")
        self.ctl.eject(self.device_id)

    def _on_ejected(self, device_id: str, error) -> None:
        if device_id != self.device_id:
            return
        self.eject_btn.setText(eject_label(self.device))
        self.eject_btn.setEnabled(bool(error))  # en cas de refus, on peut réessayer
        if not error:
            self.eject_btn.hide()

    # --- Boutons --------------------------------------------------------------------

    def _toggle_pause(self) -> None:
        if self.worker is None:
            return
        if self.worker.paused:
            self.worker.resume()
            self.pause_btn.setText("Pause")
            self.pause_btn.setIcon(icons.icon("pause", theme.INK, 18))
            self.title.setText("Synchronisation en cours")
        else:
            self.worker.pause()
            self.pause_btn.setText("Reprendre")
            self.pause_btn.setIcon(icons.icon("play", theme.INK, 18))
            self.title.setText("Pause : le fichier en cours se termine, puis tout s'arrête")

    def _stop(self) -> None:
        if self.worker is None:
            return
        answer = QMessageBox.question(self, "Arrêter la synchronisation ?",
                                      "Le fichier en cours sera terminé, puis tout s'arrête.\n"
                                      "Ce qui est déjà copié reste en place.")
        if answer == QMessageBox.Yes and self.worker is not None:
            self.worker.stop()
            self.stop_btn.setEnabled(False)


def _duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"≈ {max(seconds, 1)} s"
    if seconds < 3600:
        return f"≈ {seconds // 60} min {seconds % 60:02d} s"
    return f"≈ {seconds // 3600} h {seconds % 3600 // 60:02d} min"
