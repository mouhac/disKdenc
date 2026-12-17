"""Écran « Paramètres »."""
from __future__ import annotations

import os
import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QMessageBox, QVBoxLayout, QWidget

from ... import __version__, autostart
from ..._rust import backend_info
from ...fsutil import open_in_explorer
from .. import icons, theme
from ..controller import Controller
from ..widgets import Card, ScrollPage, button, icon_tile, label

OS_LABEL = "Windows" if os.name == "nt" else ("Ubuntu / Linux" if sys.platform.startswith("linux") else "le système")
THEMES = [("auto", f"Automatique (comme {OS_LABEL})"), ("light", "Clair"), ("dark", "Sombre")]
REMINDERS = [(0, "Jamais"), (7, "7 jours"), (14, "14 jours"), (30, "30 jours")]
TRASH = [(0, "Jamais (tout garder)"), (30, "Après 30 jours"), (90, "Après 90 jours")]


class SettingsPage(ScrollPage):
    def __init__(self, ctl: Controller, restart):
        super().__init__()
        self.ctl = ctl
        head = QVBoxLayout()
        head.setSpacing(6)
        head.addWidget(label("Paramètres", "title"))
        head.addWidget(label("Peu de réglages : disKdenc est fait pour marcher tout seul.", "muted"))
        self.body.addLayout(head)

        self.verify = QCheckBox("Relire chaque fichier copié pour vérifier qu'il est identique")
        self.verify.setChecked(ctl.config.verify)
        self.verify.toggled.connect(lambda on: ctl.set_setting("verify", on))
        self._section("shield", theme.GREEN_TEXT, theme.GREEN_SOFT, "Sécurité",
                      "Recommandé. Si tu décoches, les grosses synchros vont plus vite, mais une copie "
                      "abîmée (disque fatigué, câble défaillant) pourrait passer inaperçue.", self.verify)

        self.startup = QCheckBox(f"Lancer disKdenc à l'ouverture de ta session ({OS_LABEL})")
        self.startup.setChecked(autostart.is_enabled())
        self.startup.setEnabled(autostart.SUPPORTED)
        self.startup.toggled.connect(self._toggle_startup)
        stay = QCheckBox("Quand je ferme la fenêtre, rester actif en arrière-plan")
        stay.setChecked(ctl.setting("close_to_tray"))
        stay.toggled.connect(lambda on: ctl.set_setting("close_to_tray", on))
        notify = QCheckBox("Me prévenir quand je branche un disque ou une carte")
        notify.setChecked(ctl.setting("notify"))
        notify.toggled.connect(lambda on: ctl.set_setting("notify", on))
        boxes = QWidget()
        b = QVBoxLayout(boxes)
        b.setContentsMargins(0, 0, 0, 0)
        b.setSpacing(10)
        for box in (self.startup, stay, notify):
            b.addWidget(box)
        self._section("clock", theme.BLUE, theme.BLUE_SOFT, "Démarrage et arrière-plan",
                      "disKdenc peut se lancer discrètement à l'ouverture de ta session. "
                      "Dès que tu branches un disque, une carte mémoire ou une clé USB, il compare les dossiers "
                      "et t'envoie une notification. Rien n'est copié sans ta validation.", boxes)

        upkeep = QWidget()
        grid = QGridLayout(upkeep)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(10)
        for row_idx, (title, key, choices, default) in enumerate((
            ("Rappel si un support n'est pas synchronisé depuis :", "reminder_days", REMINDERS, 14),
            ("Vider la corbeille de disKdenc :", "trash_days", TRASH, 0),
        )):
            grid.addWidget(label(title, "body"), row_idx, 0, Qt.AlignVCenter)
            box = QComboBox()
            box.setMinimumWidth(210)
            for value, text in choices:
                box.addItem(text, value)
            values = [v for v, _ in choices]
            current = int(ctl.setting(key, default))
            box.setCurrentIndex(values.index(current) if current in values else 0)
            box.currentIndexChanged.connect(lambda _i, b=box, k=key: ctl.set_setting(k, b.currentData()))
            grid.addWidget(box, row_idx, 1, Qt.AlignVCenter)
        grid.setColumnStretch(2, 1)
        self._section("trash", theme.TEXT2, theme.TILE, "Rappels et corbeille",
                      "disKdenc peut te rappeler de brancher un disque oublié. La corbeille garde "
                      "ce qui a été retiré ou remplacé ; tu peux la faire vider automatiquement.", upkeep)

        looks = QWidget()
        lk = QHBoxLayout(looks)
        lk.setContentsMargins(0, 0, 0, 0)
        lk.setSpacing(10)
        self.theme_box = QComboBox()
        for value, text in THEMES:
            self.theme_box.addItem(text, value)
        theme_values = [v for v, _ in THEMES]
        current_theme = ctl.setting("theme", "auto")
        self.theme_box.setCurrentIndex(theme_values.index(current_theme) if current_theme in theme_values else 0)
        self.theme_box.setMinimumWidth(280)
        self.theme_box.currentIndexChanged.connect(self._theme_changed)
        lk.addWidget(self.theme_box, 0, Qt.AlignVCenter)
        self.restart = restart
        self.restart_btn = button("Redémarrer pour appliquer", "soft", "refresh", theme.BLUE_DARK)
        self.restart_btn.clicked.connect(restart)
        self.restart_btn.hide()
        lk.addWidget(self.restart_btn, 0, Qt.AlignVCenter)
        self._section("sun", theme.AMBER, theme.AMBER_SOFT, "Apparence",
                      f"Clair, sombre, ou automatique : disKdenc suit alors le réglage de {OS_LABEL}.", looks)

        open_btn = button("Ouvrir le dossier", "secondary", "open")
        open_btn.clicked.connect(self._open_data_dir)
        self._section("folder", theme.TEXT2, theme.TILE, "Données de disKdenc",
                      f"Réglages et mémoire des synchros : {ctl.data_dir}", open_btn)

        self._section(None, None, None, f"disKdenc {__version__}",
                      "Logiciel libre de synchronisation entre ton PC, tes disques externes, tes cartes mémoire "
                      f"et tes clés USB (Windows & Linux Ubuntu). Rien n'est jamais supprimé sans ton accord.\n"
                      f"Moteur : {backend_info()}.", None)
        self.body.addStretch()

    def _open_data_dir(self) -> None:
        try:
            open_in_explorer(self.ctl.data_dir)
        except OSError as exc:
            QMessageBox.warning(self, "Ouverture impossible", str(exc))

    def _theme_changed(self) -> None:
        value = self.theme_box.currentData()
        self.ctl.set_setting("theme", value)
        needs_restart = theme.wants_dark(value) != theme.IS_DARK
        self.restart_btn.setVisible(needs_restart)
        if needs_restart:  # l'apparence s'applique au démarrage : on propose de relancer tout de suite
            answer = QMessageBox.question(
                self, "Changer l'apparence",
                "disKdenc va redémarrer pour appliquer la nouvelle apparence (quelques secondes).\n"
                "Redémarrer maintenant ?")
            if answer == QMessageBox.Yes:
                self.restart()

    def _toggle_startup(self, on: bool) -> None:
        try:
            autostart.enable() if on else autostart.disable()
        except OSError as exc:
            QMessageBox.warning(self, "Lancement automatique", f"Impossible de modifier le démarrage : {exc}")
        self.startup.blockSignals(True)
        self.startup.setChecked(autostart.is_enabled())
        self.startup.blockSignals(False)

    def _section(self, icon_name, fg, bg, title, text, widget) -> None:
        card = Card(padding=22, spacing=16, horizontal=True)
        if icon_name is None:  # carte « À propos » : le nouveau logo officiel
            logo = label()
            logo.setPixmap(icons.app_logo_pixmap(48))
            logo.setFixedSize(48, 48)
            card.lay.addWidget(logo, 0, Qt.AlignTop)
        else:
            card.lay.addWidget(icon_tile(icon_name, fg, bg, 44, 22, 12), 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(6)
        col.addWidget(label(title, "h3"))
        col.addWidget(label(text, "body", wrap=True))
        if widget is not None:
            col.addSpacing(4)
            row = QHBoxLayout()
            row.addWidget(widget)
            row.addStretch()
            col.addLayout(row)
        card.lay.addLayout(col, 1)
        self.body.addWidget(card)
