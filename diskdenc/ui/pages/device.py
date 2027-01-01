"""Écran « Contenu du disque » : les dossiers jumeaux trouvés sur le PC, et l'exploration du support."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout,
                               QLabel, QMessageBox, QProgressBar, QVBoxLayout, QWidget)

from ...fsutil import open_in_explorer
from ...matcher import Suggestion
from ...models import Mode
from ...scanner import IgnoreRules
from ...texte import human_size, kind_forms, plural
from .. import icons, theme
from ..common import device_ref, device_title, drive_text, mode_label_for
from ..controller import Controller
from ..dialogs import MODES
from ..widgets import Card, ElidedLabel, ScrollPage, badge, button, clear_layout, label

MAX_ROWS = 300


class DevicePage(ScrollPage):
    link_folder = Signal(str, str)  # identifiant d'appareil, dossier de l'appareil à relier
    pairs_created = Signal()

    def __init__(self, ctl: Controller):
        super().__init__()
        self.ctl = ctl
        self.device_id: str | None = None
        self.rel = ""                             # dossier exploré, relatif à la racine
        self.targets: dict[str, str | None] = {}  # dossier du support -> dossier du PC choisi
        self.checked: set[str] = set()
        self.selected_mode: Mode = Mode.PC_TO_DEVICE
        self._creating = False  # évite qu'un double-clic crée deux fois les mêmes paires
        self._create_btn = None

        head = QVBoxLayout()
        head.setSpacing(6)
        head.addWidget(label("Contenu du disque", "title"))
        head.addWidget(label("Explore ce qui se trouve sur ton support externe et relie en un clic les dossiers "
                             "qui ont déjà un jumeau sur ton PC.", "muted", wrap=True))
        self.body.addLayout(head)
        self.selector = QHBoxLayout()
        self.body.addLayout(self.selector)
        self.twins_box = QVBoxLayout()
        self.body.addLayout(self.twins_box)
        self.browser_box = QVBoxLayout()
        self.body.addLayout(self.browser_box)
        self.body.addStretch()

        for sig in (ctl.devices_changed, ctl.config_changed):
            sig.connect(self.refresh)
        ctl.matches_changed.connect(lambda _id: self.refresh())

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    # --- Mise à jour --------------------------------------------------------------

    def refresh(self) -> None:
        if not self.isVisible():
            return
        ctl = self.ctl
        if self.device_id not in ctl.connected:
            self.device_id = ctl.current_device_id if ctl.current_device_id in ctl.connected else \
                next(iter(ctl.connected), None)
            self.rel = ""
            self.targets, self.checked = {}, set()
        if self.device_id and self.device_id not in ctl.matches and self.device_id not in ctl.matching:
            ctl.find_twins(self.device_id)
        self._build_selector()
        self._build_twins()
        self._build_browser()

    def _build_selector(self) -> None:
        clear_layout(self.selector)
        connected = [d for d in self.ctl.config.devices if d.id in self.ctl.connected]
        if len(connected) < 2:
            return
        segments = QFrame()
        segments.setObjectName("segments")
        lay = QHBoxLayout(segments)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(4)
        group = QButtonGroup(segments)
        for device in connected:
            btn = button(device.name, "segment")
            btn.setCheckable(True)
            btn.setChecked(device.id == self.device_id)
            btn.clicked.connect(lambda _=False, d=device.id: self._select(d))
            group.addButton(btn)
            lay.addWidget(btn)
        self.selector.addWidget(segments)
        self.selector.addStretch()

    def _select(self, device_id: str) -> None:
        self.device_id, self.rel = device_id, ""
        self.targets, self.checked = {}, set()
        self.refresh()

    # --- Dossiers jumeaux -----------------------------------------------------------

    def _build_twins(self) -> None:
        clear_layout(self.twins_box)
        self._create_btn = None
        ctl = self.ctl
        if self.device_id is None:
            empty = Card(padding=28, spacing=10)
            empty.lay.addWidget(label("Aucun support branché", "h3"))
            empty.lay.addWidget(label("Branche ton disque externe, ta carte mémoire ou ta clé USB pour voir son contenu.",
                                      "body", wrap=True))
            self.twins_box.addWidget(empty)
            return
        device = ctl.config.device(self.device_id)
        forms = kind_forms(device.kind if device else None)
        card = Card(padding=24, spacing=12)
        head = QHBoxLayout()
        head.setSpacing(12)
        titles = QVBoxLayout()
        titles.setSpacing(3)
        titles.addWidget(label("Dossiers jumeaux", "h2"))
        titles.addWidget(label(f"Les dossiers présents {forms['on_full']} qui existent aussi sur ton PC. "
                               "Coche ceux que tu veux relier.", "small", wrap=True))
        head.addLayout(titles, 1)
        again = button("Chercher à nouveau", "secondary", "refresh")
        again.setEnabled(self.device_id not in ctl.matching)
        again.clicked.connect(lambda: ctl.find_twins(self.device_id))
        head.addWidget(again, 0, Qt.AlignVCenter)
        card.lay.addLayout(head)

        if self.device_id in ctl.matching:
            busy = QProgressBar()
            busy.setRange(0, 0)
            busy.setTextVisible(False)
            card.lay.addWidget(busy)
            card.lay.addWidget(label("Je cherche les jumeaux sur ton PC (Bureau, Documents, Images…).", "body"))
            self.twins_box.addWidget(card)
            return
        suggestions = ctl.matches.get(self.device_id, [])
        if not suggestions:
            card.lay.addWidget(label(f"Tous les dossiers de {device_ref(device)} sont déjà reliés à ton PC.", "body"))
            self.twins_box.addWidget(card)
            return
        for s in suggestions:
            if s.device_folder not in self.targets:
                self.targets[s.device_folder] = s.pc_path
                if s.confident:
                    self.checked.add(s.device_folder)
        for s in sorted(suggestions, key=lambda s: (self.targets[s.device_folder] is None, -s.score)):
            card.lay.addWidget(self._twin_row(s, forms))

        footer = QHBoxLayout()
        footer.setSpacing(10)
        footer.addWidget(label("Sens :", "small"), 0, Qt.AlignVCenter)
        self.mode_box = QComboBox()
        for mode in MODES:
            self.mode_box.addItem(mode_label_for(mode, device), mode)
        self.mode_box.setCurrentIndex(MODES.index(self.selected_mode))
        self.mode_box.currentIndexChanged.connect(self._on_mode_changed)
        footer.addWidget(self.mode_box, 0, Qt.AlignVCenter)
        footer.addStretch()
        self._create_btn = button("", "primary", "plus", "#FFFFFF")
        self._create_btn.clicked.connect(self._create)
        self._update_create_button()
        footer.addWidget(self._create_btn, 0, Qt.AlignVCenter)
        card.lay.addSpacing(6)
        card.lay.addLayout(footer)
        self.twins_box.addWidget(card)

    def _on_mode_changed(self, _index: int) -> None:
        data = self.mode_box.currentData()
        if data is not None:
            self.selected_mode = Mode(data)

    def _update_create_button(self) -> None:
        if self._create_btn is None:
            return
        count = sum(1 for f in self.checked if self.targets.get(f))
        self._create_btn.setText(f"Relier {plural(count, 'dossier')}")
        self._create_btn.setEnabled(count > 0 and not self._creating)

    def _twin_row(self, s: Suggestion, forms: dict[str, str]) -> QWidget:
        row = QFrame()
        row.setObjectName("row")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(4, 11, 4, 11)
        lay.setSpacing(12)
        target = self.targets[s.device_folder]
        check = QCheckBox()
        check.setChecked(s.device_folder in self.checked and target is not None)
        check.setEnabled(target is not None)
        check.toggled.connect(lambda on, f=s.device_folder: self._toggle(f, on))
        lay.addWidget(check, 0, Qt.AlignVCenter)
        pic = QLabel()
        pic.setPixmap(icons.pixmap("folder", theme.ORANGE, 20))
        lay.addWidget(pic, 0, Qt.AlignVCenter)
        name = ElidedLabel(s.device_folder, "h3")
        name.setFixedWidth(200)
        lay.addWidget(name, 0, Qt.AlignVCenter)
        arrow = QLabel()
        arrow.setPixmap(icons.pixmap("swap", theme.BLUE, 18, 2.0))
        lay.addWidget(arrow, 0, Qt.AlignVCenter)
        if target:
            lay.addWidget(ElidedLabel(target), 1)
            if target != s.pc_path:
                lay.addWidget(badge("Choisi par toi", theme.BLUE_DARK, theme.BLUE_SOFT), 0, Qt.AlignVCenter)
            elif s.device_files == 0:
                lay.addWidget(badge(f"Vide {forms['on']}", theme.NEUTRAL_TEXT, theme.NEUTRAL_SOFT), 0, Qt.AlignVCenter)
            elif s.score >= 0.3:
                lay.addWidget(badge(f"{int(s.score * 100)} % en commun", theme.GREEN_TEXT, theme.GREEN_SOFT),
                              0, Qt.AlignVCenter)
            else:
                lay.addWidget(badge("Même nom", theme.AMBER_TEXT, theme.AMBER_SOFT), 0, Qt.AlignVCenter)
            row.setToolTip(f"{s.reason} · {s.common} fichier(s) sur {s.device_files} déjà sur le PC"
                           if target == s.pc_path else "")
        else:
            lay.addWidget(label("Aucun jumeau trouvé sur ton PC", "small"), 1)
        pick = button("Changer…" if target else "Choisir…", "small")
        pick.clicked.connect(lambda _=False, f=s.device_folder: self._pick(f))
        lay.addWidget(pick, 0, Qt.AlignVCenter)
        return row

    def _toggle(self, folder: str, on: bool) -> None:
        (self.checked.add if on else self.checked.discard)(folder)
        self._update_create_button()

    def _pick(self, folder: str) -> None:
        start = self.targets.get(folder) or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, f"Dossier du PC pour « {folder} »", start)
        if chosen:
            self.targets[folder] = os.path.normpath(chosen)
            self.checked.add(folder)
            self._build_twins()

    def _create(self) -> None:
        if self._creating or not self.device_id:
            return
        self._creating = True
        self._update_create_button()
        mode = self.selected_mode
        items = [(f, self.targets[f]) for f in sorted(self.checked) if self.targets.get(f)]
        for folder, _ in items:  # vidé tout de suite : l'écran se redessine pendant la création
            self.checked.discard(folder)
            self.targets.pop(folder, None)
        try:
            created, refused, already = self.ctl.create_pairs(self.device_id, items, mode)
        finally:
            self._creating = False
            self._update_create_button()
        lines = []
        if created:
            lines.append(f"{plural(created, 'paire')} de dossiers créée(s). Je compare maintenant les deux "
                         "côtés : retrouve le résultat sur l'Accueil. Rien ne sera copié sans ta validation.")
        if already:
            lines.append("Déjà relié(s), rien à faire : " + ", ".join(already) + ".")
        if refused:
            lines.append("Non relié(s), car déjà inclus dans une autre paire :\n"
                         + "\n".join(f"• {r}" for r in refused))
        if lines:
            if refused and not created:
                QMessageBox.warning(self, "Aucune paire créée", "\n\n".join(lines))
            else:
                QMessageBox.information(self, "Paires de dossiers", "\n\n".join(lines))
        if created or already:
            self.pairs_created.emit()

    # --- Exploration du support -----------------------------------------------------

    def _build_browser(self) -> None:
        clear_layout(self.browser_box)
        root = self.ctl.connected.get(self.device_id) if self.device_id else None
        if root is None:
            return
        device = self.ctl.config.device(self.device_id)
        folder = Path(root) / self.rel if self.rel else Path(root)
        card = Card(padding=24, spacing=4)
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(label(f"Parcourir {device_title(device) if device else drive_text(root)}", "h2"), 1)
        open_btn = button("Ouvrir le dossier", "secondary", "open")
        open_btn.clicked.connect(lambda _=False, f=folder: self._open_folder(f))
        head.addWidget(open_btn, 0, Qt.AlignVCenter)
        card.lay.addLayout(head)

        crumbs = QHBoxLayout()
        crumbs.setSpacing(4)
        parts = [p for p in self.rel.split("/") if p]
        for i, name in enumerate([drive_text(root)] + parts):
            if i:
                crumbs.addWidget(label("›", "small"), 0, Qt.AlignVCenter)
            crumb = button(name, "link")
            crumb.clicked.connect(lambda _=False, r="/".join(parts[:i]): self._browse(r))
            crumbs.addWidget(crumb, 0, Qt.AlignVCenter)
        crumbs.addStretch()
        card.lay.addLayout(crumbs)
        card.lay.addSpacing(6)

        rules = IgnoreRules(self.ctl.config.ignore)
        folders, files, size = [], 0, 0
        try:
            for entry in os.scandir(folder):
                if rules.match(entry.name) or entry.name.startswith("$"):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    folders.append(entry.name)
                elif entry.is_file(follow_symlinks=False):
                    files += 1
                    try:
                        size += entry.stat().st_size
                    except OSError:
                        pass
        except OSError as exc:
            card.lay.addWidget(label(f"Impossible de lire ce dossier : {exc}", "body", wrap=True))
            self.browser_box.addWidget(card)
            return
        folders.sort(key=str.casefold)
        for name in folders[:MAX_ROWS]:
            card.lay.addWidget(self._folder_row(name))
        if len(folders) > MAX_ROWS:
            card.lay.addWidget(label(f"… et {len(folders) - MAX_ROWS} autres dossiers", "small"))
        summary = f"{plural(files, 'fichier')} ici ({human_size(size)})" if files else "Aucun fichier ici"
        if not folders and not files:
            summary = "Ce dossier est vide."
        card.lay.addSpacing(8)
        card.lay.addWidget(label(summary, "small"))
        self.browser_box.addWidget(card)

    def _status(self, rel: str) -> tuple[str, str, str, bool]:
        """(texte, couleur, fond, peut être relié) pour un dossier du support."""
        key = rel.casefold()
        pairs = self.ctl.config.pairs_for(self.device_id)
        for pair in pairs:
            path = pair.device_path.casefold()
            if path == key:
                return f"Relié à « {pair.name} »", theme.GREEN_TEXT, theme.GREEN_SOFT, False
            if path == "" or key.startswith(path + "/"):
                return f"Inclus dans « {pair.name} »", theme.NEUTRAL_TEXT, theme.NEUTRAL_SOFT, False
        inside = [p for p in pairs if p.device_path.casefold().startswith(key + "/")]
        if inside:  # relier ce dossier ferait doublon avec les paires qu'il contient
            return (f"Contient {plural(len(inside), 'paire')}", theme.GREEN_TEXT, theme.GREEN_SOFT, False)
        if any(s.device_folder.casefold() == key and s.pc_path for s in self.ctl.matches.get(self.device_id, [])):
            return "Jumeau trouvé", theme.BLUE_DARK, theme.BLUE_SOFT, True
        return "Pas relié", theme.NEUTRAL_TEXT, theme.NEUTRAL_SOFT, True

    def _folder_row(self, name: str) -> QWidget:
        rel = f"{self.rel}/{name}" if self.rel else name
        row = QFrame()
        row.setObjectName("row")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(4, 8, 4, 8)
        lay.setSpacing(12)
        pic = QLabel()
        pic.setPixmap(icons.pixmap("folder", theme.ORANGE, 20))
        lay.addWidget(pic, 0, Qt.AlignVCenter)
        open_btn = button(name, "folderlink")
        open_btn.setToolTip("Ouvrir ce dossier")
        open_btn.clicked.connect(lambda: self._browse(rel))
        lay.addWidget(open_btn, 0, Qt.AlignVCenter)
        lay.addStretch()
        text, fg, bg, can_link = self._status(rel)
        lay.addWidget(badge(text, fg, bg), 0, Qt.AlignVCenter)
        if can_link:
            link = button("Relier…", "small")
            link.clicked.connect(lambda: self.link_folder.emit(self.device_id, rel))
            lay.addWidget(link, 0, Qt.AlignVCenter)
        return row

    def _open_folder(self, folder: Path) -> None:
        try:
            open_in_explorer(folder)
        except OSError as exc:
            QMessageBox.warning(self, "Ouverture impossible", str(exc))

    def _browse(self, rel: str) -> None:
        self.rel = rel
        self._build_browser()
        self.verticalScrollBar().setValue(0)
