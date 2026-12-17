"""Écran « Mes dossiers » : les paires de chaque support et les fichiers toujours ignorés."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QButtonGroup, QFrame, QHBoxLayout, QInputDialog, QMessageBox,
                               QVBoxLayout, QWidget)

from ...config import Pair
from ...models import Mode
from ...scanner import INTERNAL
from ...texte import kind_forms, plural
from .. import icons, theme
from ..common import device_ref, drive_text, kind_colors, kind_icon, mode_label_for, relative_date
from ..controller import Controller
from ..widgets import (Card, ElidedLabel, FlowWidget, ScrollPage, badge, button, clear_layout,
                       icon_tile, label)


class FoldersPage(ScrollPage):
    add_pair = Signal(str)
    edit_pair = Signal(object)
    add_device = Signal()

    def __init__(self, ctl: Controller):
        super().__init__()
        self.ctl = ctl
        self.selected: str | None = None

        head = QHBoxLayout()
        head.setSpacing(16)
        titles = QVBoxLayout()
        titles.setSpacing(6)
        titles.addWidget(label("Mes dossiers", "title"))
        titles.addWidget(label("Chaque paire relie un dossier de ton PC à son dossier jumeau sur ton support.",
                               "muted", wrap=True))
        head.addLayout(titles, 1)
        self.add_btn = button("Ajouter une paire", "primary", "plus", "#FFFFFF")
        self.add_btn.clicked.connect(lambda: self.selected and self.add_pair.emit(self.selected))
        head.addWidget(self.add_btn, 0, Qt.AlignVCenter)
        self.body.addLayout(head)

        self.selector_row = QHBoxLayout()
        self.selector_row.setSpacing(10)
        self.body.addLayout(self.selector_row)

        self.info_bar = QFrame()
        self.info_bar.setObjectName("softbox")
        info_row = QHBoxLayout(self.info_bar)
        info_row.setContentsMargins(16, 10, 14, 10)
        info_row.setSpacing(10)
        self.info = label("", "small", wrap=True)
        info_row.addWidget(self.info, 1, Qt.AlignVCenter)
        self.rename_dev_btn = button("Renommer", "small", "pencil", theme.TEXT2, 14)
        self.rename_dev_btn.clicked.connect(self._rename_device)
        self.remove_dev_btn = button("Retirer le support", "dangerlink")
        self.remove_dev_btn.setToolTip("Retire ce support de disKdenc (aucun fichier n'est supprimé)")
        self.remove_dev_btn.clicked.connect(self._remove_device)
        info_row.addWidget(self.rename_dev_btn, 0, Qt.AlignVCenter)
        info_row.addWidget(self.remove_dev_btn, 0, Qt.AlignVCenter)
        self.body.addWidget(self.info_bar)

        self.pairs_box = QVBoxLayout()
        self.pairs_box.setSpacing(12)
        self.body.addLayout(self.pairs_box)

        ignore = Card(padding=24, spacing=12)
        ignore.lay.addWidget(label("Toujours ignorés", "h2"))
        ignore.lay.addWidget(label("Ces fichiers ne sont jamais copiés, dans aucun sens. "
                                   "Clique sur une règle pour la retirer. * remplace n'importe quel texte.",
                                   "small", wrap=True))
        self.chips_holder = QVBoxLayout()
        self.chips_holder.setContentsMargins(0, 0, 0, 0)
        ignore.lay.addLayout(self.chips_holder)
        self.body.addWidget(ignore)
        self.body.addStretch()

        for sig in (ctl.config_changed, ctl.devices_changed, ctl.history_changed):
            sig.connect(self.refresh)
        ctl.analysis_changed.connect(lambda _id: self.refresh())
        self.refresh()

    def refresh(self) -> None:
        cfg = self.ctl.config
        if self.selected not in {d.id for d in cfg.devices}:
            self.selected = self.ctl.current_device_id or (cfg.devices[0].id if cfg.devices else None)
        self._build_selector()
        self._build_pairs()
        self._build_chips()

    def _build_selector(self) -> None:
        clear_layout(self.selector_row)
        if self.ctl.config.devices:
            segments = QFrame()
            segments.setObjectName("segments")
            lay = QHBoxLayout(segments)
            lay.setContentsMargins(4, 4, 4, 4)
            lay.setSpacing(4)
            group = QButtonGroup(segments)
            for device in self.ctl.config.devices:
                btn = button(device.name, "segment")
                btn.setCheckable(True)
                btn.setChecked(device.id == self.selected)
                btn.clicked.connect(lambda _=False, d=device.id: self._select(d))
                group.addButton(btn)
                lay.addWidget(btn)
            self.selector_row.addWidget(segments, 0, Qt.AlignVCenter)
        add = button("Ajouter un support", "soft", "plus", theme.BLUE_DARK, 16)
        add.clicked.connect(self.add_device.emit)
        self.selector_row.addWidget(add, 0, Qt.AlignVCenter)
        self.selector_row.addStretch()

    def _select(self, device_id: str) -> None:
        self.selected = device_id
        self.refresh()

    def _rename_device(self) -> None:
        device = self.ctl.config.device(self.selected) if self.selected else None
        if device is None:
            return
        text, ok = QInputDialog.getText(self, "Renommer le support", "Nouveau nom :", text=device.name)
        if ok and text.strip() and text.strip() != device.name:
            try:
                self.ctl.rename_device(device.id, text.strip())
            except ValueError as exc:
                QMessageBox.warning(self, "Renommage impossible", str(exc))

    def _remove_device(self) -> None:
        device = self.ctl.config.device(self.selected) if self.selected else None
        if device is None:
            return
        pairs_count = len(self.ctl.config.pairs_for(device.id))
        extra = f" et ses {plural(pairs_count, 'paire')}" if pairs_count else ""
        answer = QMessageBox.question(
            self, "Retirer le support ?",
            f"Retirer « {device.name} »{extra} de disKdenc ?\n"
            f"Aucun fichier n'est supprimé, ni sur ton PC ni sur {device_ref(device)}.",
        )
        if answer == QMessageBox.Yes:
            try:
                self.ctl.remove_device(device.id)
            except ValueError as exc:
                QMessageBox.warning(self, "Suppression impossible", str(exc))

    def _build_pairs(self) -> None:
        clear_layout(self.pairs_box)
        ctl = self.ctl
        device = ctl.config.device(self.selected) if self.selected else None
        self.add_btn.setEnabled(device is not None)
        self.rename_dev_btn.setVisible(device is not None)
        self.remove_dev_btn.setVisible(device is not None)
        if device is None:
            self.info.setText("Aucun support enregistré pour l'instant.")
            return
        root = ctl.connected.get(device.id)
        pairs = ctl.config.pairs_for(device.id)
        state = f"Branché ({drive_text(root)})" if root else "Non branché"
        self.info.setText(f"{state} · {plural(len(pairs), 'paire')} · dernière synchro "
                          f"{relative_date(ctl.store.last_sync(device.id))}")
        if not pairs:
            empty = Card(padding=28, spacing=10)
            empty.lay.addWidget(label(f"Aucune paire pour {device_ref(device)}", "h3"))
            empty.lay.addWidget(label(f"Clique sur « Ajouter une paire » pour relier un dossier de ton PC "
                                      f"à un dossier sur {device_ref(device)}.", "body", wrap=True))
            self.pairs_box.addWidget(empty)
        for pair in pairs:
            self.pairs_box.addWidget(self._pair_row(device, pair))

    def _pair_row(self, device, pair: Pair) -> QWidget:
        card = Card(padding=18, spacing=16, horizontal=True)
        card.lay.addLayout(self._side("laptop", theme.BLUE, theme.BLUE_SOFT, "Sur ton PC", pair.pc_path), 1)

        middle = QVBoxLayout()
        middle.setSpacing(4)
        middle.setAlignment(Qt.AlignCenter)
        pic = label()
        pic.setAlignment(Qt.AlignCenter)
        pic.setPixmap(icons.pixmap({Mode.BOTH: "swap", Mode.PC_TO_DEVICE: "arrow_right",
                                    Mode.DEVICE_TO_PC: "arrow_left"}[pair.mode], theme.BLUE, 24, 2.0))
        middle.addWidget(pic, 0, Qt.AlignHCenter)
        mode = label(mode_label_for(pair.mode, device), "small")
        mode.setAlignment(Qt.AlignCenter)
        mode.setWordWrap(True)
        mode.setFixedWidth(160)
        middle.addWidget(mode, 0, Qt.AlignHCenter)
        card.lay.addLayout(middle)

        fg, bg = kind_colors(device)
        forms = kind_forms(device.kind)
        target = pair.device_path.replace("/", os.sep) if pair.device_path else f"Racine {forms['of_full']}"
        card.lay.addLayout(self._side(kind_icon(device), fg, bg, f"Sur {device.name}", target), 1)

        analysis = self.ctl.analyses.get(device.id)
        changes = analysis.pair_changes(pair.id) if analysis else None
        overlap = self.ctl.config.overlapping(pair)
        if overlap is not None:
            warn = badge(f"Déjà dans « {overlap.name} »", theme.RED, theme.RED_SOFT)
            warn.setToolTip("Cette paire est incluse dans une autre : elle est mise de côté. "
                            "Supprime l'une des deux avec le crayon.")
            card.lay.addWidget(warn, 0, Qt.AlignVCenter)
        elif changes is None:
            pass
        elif changes:
            card.lay.addWidget(badge(plural(changes, "changement"), theme.AMBER_TEXT, theme.AMBER_SOFT),
                               0, Qt.AlignVCenter)
        else:
            card.lay.addWidget(badge("À jour", theme.GREEN_TEXT, theme.GREEN_SOFT), 0, Qt.AlignVCenter)
        edit = button("", "icon", "pencil", theme.TEXT2, 16)
        edit.setToolTip(f"Modifier la paire « {pair.name} »")
        edit.setAccessibleName(f"Modifier la paire {pair.name}")
        edit.clicked.connect(lambda: self.edit_pair.emit(pair))
        card.lay.addWidget(edit, 0, Qt.AlignVCenter)
        return card

    def _side(self, icon_name, fg, bg, title, path) -> QHBoxLayout:
        lay = QHBoxLayout()
        lay.setSpacing(12)
        lay.addWidget(icon_tile(icon_name, fg, bg, 42, 20, 12), 0, Qt.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(label(title, "eyebrow"))
        col.addWidget(ElidedLabel(path))
        lay.addLayout(col, 1)
        return lay

    def _build_chips(self) -> None:
        clear_layout(self.chips_holder)
        box = FlowWidget(8, 8)
        self.chips_holder.addWidget(box)
        for pattern in self.ctl.config.ignore:
            if pattern in INTERNAL:
                continue  # règles internes de disKdenc : toujours appliquées, pas modifiables
            chip = button(f"{pattern}  ×", "chip")
            chip.setToolTip("Cliquer pour retirer cette règle")
            chip.clicked.connect(lambda _=False, p=pattern: self._remove_rule(p))
            box.addWidget(chip)
        add = button("+ Ajouter une règle", "dashed")
        add.clicked.connect(self._add_rule)
        box.addWidget(add)

    def _remove_rule(self, pattern: str) -> None:
        self.ctl.set_ignore([p for p in self.ctl.config.ignore if p != pattern])

    def _add_rule(self) -> None:
        text, ok = QInputDialog.getText(self, "Ajouter une règle",
                                        "Nom de fichier ou de dossier à ignorer (ex. *.bak, node_modules) :")
        text = text.strip()
        if ok and text and text not in self.ctl.config.ignore:
            self.ctl.set_ignore([*self.ctl.config.ignore, text])
