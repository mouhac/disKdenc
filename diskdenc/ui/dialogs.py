"""Fenêtres d'ajout et de modification : support externe, paire de dossiers, exclusions."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QRadioButton,
                               QVBoxLayout, QWidget)

from ..config import Device, Pair
from ..device import list_drive_roots, read_identity, volume_label
from ..models import Mode
from ..texte import MODE_LABELS, kind_forms
from . import theme
from .common import device_ref, drive_text, mode_label_for
from .controller import Controller
from .widgets import button, label

MODES = [Mode.PC_TO_DEVICE, Mode.BOTH, Mode.DEVICE_TO_PC]
MODE_TEXTS = {
    Mode.PC_TO_DEVICE: "Du PC vers le support seulement (sauvegarde, par défaut)",
    Mode.BOTH: "Dans les deux sens",
    Mode.DEVICE_TO_PC: "Du support vers le PC seulement (restauration, import…)",
}

_LINUX_SYSTEM_PATHS = {"/", "/boot", "/boot/efi", "/etc", "/home", "/root", "/usr", "/var", "/opt", "/tmp"}


def _is_system_root(root: str) -> bool:
    if os.name == "nt":
        system = os.environ.get("SystemDrive", "C:").upper()
        return root.rstrip("\\/").upper() == system
    cleaned = os.path.normpath(root)
    return cleaned in _LINUX_SYSTEM_PATHS


class _Dialog(QDialog):
    def __init__(self, parent: QWidget, title: str, subtitle: str):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(560)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(28, 24, 28, 24)
        self.lay.setSpacing(14)
        self.lay.addWidget(label(title, "h2"))
        self.lay.addWidget(label(subtitle, "body", wrap=True))
        self.lay.addSpacing(4)

    def field(self, title: str, widget: QWidget, hint: str | None = None,
              actions: list[QWidget] | None = None) -> None:
        """Un champ : titre (avec ses petits boutons à droite), contenu, puis aide."""
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(label(title, "h3"), 0, Qt.AlignVCenter)
        head.addStretch()
        for action in actions or []:
            head.addWidget(action, 0, Qt.AlignVCenter)
        self.lay.addLayout(head)
        self.lay.addWidget(widget)
        if hint:
            self.lay.addWidget(label(hint, "small", wrap=True))

    def buttons(self, ok_text: str, extra: QWidget | None = None) -> None:
        self.lay.addSpacing(6)
        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {theme.BORDER};")
        self.lay.addWidget(line)
        self.lay.addSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(10)
        if extra is not None:
            row.addWidget(extra, 0, Qt.AlignVCenter)
        row.addStretch()
        cancel = button("Annuler", "secondary")
        cancel.clicked.connect(self.reject)
        ok = button(ok_text, "primary")
        ok.setDefault(True)
        ok.clicked.connect(self.validate)
        row.addWidget(cancel)
        row.addWidget(ok)
        self.lay.addLayout(row)

    def validate(self) -> None:
        self.accept()

    def error(self, text: str) -> None:
        QMessageBox.warning(self, "Vérifie ta saisie", text)


def _browse_row(edit: QLineEdit, on_click) -> QWidget:
    row = QWidget()
    lay = QHBoxLayout(row)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(8)
    lay.addWidget(edit, 1)
    btn = button("Parcourir…", "secondary")
    btn.clicked.connect(on_click)
    lay.addWidget(btn)
    return row


class AddDeviceDialog(_Dialog):
    def __init__(self, parent: QWidget, ctl: Controller, preselect: Path | None = None):
        super().__init__(parent, "Ajouter un support externe",
                         "Choisis ton disque externe, ta carte mémoire ou ta clé USB. disKdenc y dépose un "
                         "petit fichier caché pour le reconnaître automatiquement à chaque branchement.")
        self.ctl = ctl
        self.root: str | None = None
        self._preselect = preselect

        self.drives = QListWidget()
        self.drives.setMinimumHeight(170)
        self.drives.itemClicked.connect(self._picked)
        self.drives.currentItemChanged.connect(lambda cur, _prev: cur and self._picked(cur))

        actions = []
        refresh_btn = button("Actualiser", "small", "refresh", theme.TEXT2, 14)
        refresh_btn.clicked.connect(self._populate_drives)
        actions.append(refresh_btn)
        if os.name != "nt":
            browse_btn = button("Autre dossier…", "small", "folder", theme.TEXT2, 14)
            browse_btn.setToolTip("Choisir un point de montage personnalisé")
            browse_btn.clicked.connect(self._browse_custom_mount)
            actions.append(browse_btn)

        self.field("Emplacement", self.drives, actions=actions)

        self.name = QLineEdit()
        self.name.setPlaceholderText("ex. Disque Perso, Carte Photos, Clé Cours")
        self.field("Nom", self.name)

        kinds = QWidget()
        k = QHBoxLayout(kinds)
        k.setContentsMargins(0, 0, 0, 0)
        k.setSpacing(18)
        self.disk = QRadioButton("Disque externe")
        self.card = QRadioButton("Carte mémoire")
        self.usb = QRadioButton("Clé USB")
        self.disk.setChecked(True)
        group = QButtonGroup(self)
        for rb in (self.disk, self.card, self.usb):
            group.addButton(rb)
            k.addWidget(rb)
        k.addStretch()
        self.field("Type de support", kinds)
        self.buttons("Enregistrer le support")

        self._populate_drives()
        if preselect is not None:
            self._select_root(preselect)

    def _populate_drives(self) -> None:
        self.drives.clear()
        roots = list_drive_roots()
        if not roots:
            empty = QListWidgetItem("Aucun disque ou carte détecté. Branche ton support puis clique sur Actualiser.")
            empty.setFlags(Qt.NoItemFlags)
            self.drives.addItem(empty)
            return
        for root in roots:
            identity = read_identity(root)
            known = identity and self.ctl.config.device(identity["id"])
            lbl = volume_label(root)
            loc = str(root)
            text = f"{loc}   {lbl}".rstrip() if lbl and lbl != drive_text(root) else loc
            is_sys = _is_system_root(str(root))
            if is_sys:
                text += "   (disque du système)"
            if known:
                text += f"   déjà enregistré : « {known.name} »"
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, str(root))
            if known or is_sys:
                item.setFlags(item.flags() & ~Qt.ItemIsEnabled)
            self.drives.addItem(item)

    def _select_root(self, target: Path) -> None:
        target_str = str(target)
        for i in range(self.drives.count()):
            item = self.drives.item(i)
            if item.data(Qt.UserRole) == target_str and (item.flags() & Qt.ItemIsEnabled):
                self.drives.setCurrentItem(item)
                self.root = target_str
                break
        if not self.name.text().strip():
            self.name.setText(volume_label(target) or drive_text(target))
        self.name.setFocus()

    def _browse_custom_mount(self) -> None:
        start = "/media" if Path("/media").is_dir() else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Point de montage du disque ou de la carte", start)
        if not chosen:
            return
        path = Path(chosen)
        if _is_system_root(str(path)):
            return self.error("Choisis le dossier du disque externe ou de la carte, pas un dossier système.")
        item = QListWidgetItem(str(path))
        item.setData(Qt.UserRole, str(path))
        self.drives.addItem(item)
        self.drives.setCurrentItem(item)
        self.root = str(path)
        if not self.name.text().strip():
            self.name.setText(volume_label(path) or path.name)

    def _picked(self, item: QListWidgetItem) -> None:
        if not (item.flags() & Qt.ItemIsEnabled):
            return
        root = item.data(Qt.UserRole)
        if not root:
            return
        self.root = root
        if not self.name.text().strip():
            self.name.setText(volume_label(root) or drive_text(root))

    def _selected_kind(self) -> str:
        if self.card.isChecked():
            return "card"
        if self.usb.isChecked():
            return "usb"
        return "disk"

    def validate(self) -> None:
        name = self.name.text().strip()
        if not self.root:
            return self.error("Choisis l'emplacement du support dans la liste.")
        if not name:
            return self.error("Donne un nom à ce support.")
        if _is_system_root(self.root):
            return self.error("C'est le disque de ton ordinateur : choisis un disque externe, une carte ou une clé USB.")
        try:
            self.ctl.register_device(Path(self.root), name, self._selected_kind())
        except (OSError, ValueError) as exc:
            return self.error(str(exc))
        self.accept()


class PairDialog(_Dialog):
    """Création (pair=None) ou modification d'une paire de dossiers."""

    def __init__(self, parent: QWidget, ctl: Controller, device: Device, pair: Pair | None = None,
                 target: str | None = None):
        title = "Modifier la paire" if pair else "Ajouter une paire de dossiers"
        forms = kind_forms(device.kind)
        super().__init__(parent, title,
                         f"Relie un dossier de ton PC à son jumeau sur {device_ref(device)}. "
                         "Les sous-dossiers sont inclus.")
        self.ctl, self.device, self.pair = ctl, device, pair
        self.removed = False
        self.root = ctl.connected.get(device.id)
        self.exclude = list(pair.exclude) if pair else []

        self.pc = QLineEdit(pair.pc_path if pair else "")
        self.pc.setPlaceholderText("ex. C:\\Users\\moi\\Documents" if os.name == "nt" else "ex. /home/moi/Documents")
        self.pc.setReadOnly(pair is not None)
        self.field("Dossier sur ton PC", self.pc if pair else _browse_row(self.pc, self._browse_pc))

        self.target = QLineEdit(pair.device_path if pair else "")
        self.target.setReadOnly(pair is not None)
        self.target.setPlaceholderText("ex. Sauvegarde/Documents")
        hint = None if pair else (
            f"Chemin à l'intérieur {forms['of_full']}. Il est créé automatiquement s'il n'existe pas."
            if self.root else f"{device_ref(device).capitalize()} n'est pas branché : tape le chemin à la main."
        )
        self.field(f"Dossier sur {device_ref(device)}",
                   self.target if pair or not self.root else _browse_row(self.target, self._browse_target), hint)

        self.name = QLineEdit(pair.name if pair else "")
        self.name.setPlaceholderText("ex. Documents")
        self.field("Nom de la paire", self.name)

        self.mode = QComboBox()
        for mode in MODES:
            self.mode.addItem(mode_label_for(mode, device), mode)
        if pair:
            self.mode.setCurrentIndex(MODES.index(pair.mode))
        self.field("Sens de synchronisation", self.mode)

        if target is not None:  # bouton « Relier… » de l'écran Contenu du disque
            self.target.setText(target)
            self.name.setText(Path(target).name)

        if pair:
            self.excluded = QListWidget()
            self.excluded.setFixedHeight(96)
            self._fill_excluded()
            add = button("Ajouter…", "small", "plus", theme.TEXT2, 14)
            add.clicked.connect(self._add_excluded)
            self.remove_btn = button("Retirer", "small")
            self.remove_btn.clicked.connect(self._remove_excluded)
            self.remove_btn.setEnabled(bool(self.exclude))
            self.field("Sous-dossiers ignorés", self.excluded,
                       "Ils restent en place sur le PC, disKdenc ne les copie simplement jamais.",
                       actions=[add, self.remove_btn])

        extra = None
        if pair:
            extra = button("Supprimer la paire", "dangerlink")
            extra.setToolTip("Aucun fichier n'est supprimé, ni sur le PC ni sur le support")
            extra.clicked.connect(self._remove)
        self.buttons("Enregistrer" if pair else "Créer la paire", extra)

    def _fill_excluded(self) -> None:
        self.excluded.clear()
        for rel in self.exclude:
            self.excluded.addItem(rel)
        if not self.exclude:
            item = QListWidgetItem("Aucun : tout le dossier est synchronisé")
            item.setFlags(Qt.NoItemFlags)
            self.excluded.addItem(item)
        if hasattr(self, "remove_btn"):
            self.remove_btn.setEnabled(bool(self.exclude))

    def _add_excluded(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Sous-dossier à exclure", self.pair.pc_path)
        if not folder:
            return
        try:
            rel = Path(folder).resolve().relative_to(Path(self.pair.pc_path).resolve()).as_posix()
        except ValueError:
            return self.error("Choisis un sous-dossier du dossier du PC de cette paire.")
        if rel in (".", "") or rel in self.exclude:
            return
        self.exclude.append(rel)
        self._fill_excluded()

    def _remove_excluded(self) -> None:
        item = self.excluded.currentItem()
        if item and item.text() in self.exclude:
            self.exclude.remove(item.text())
            self._fill_excluded()

    def _browse_pc(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Dossier sur ton PC", self.pc.text() or str(Path.home()))
        if folder:
            self.pc.setText(os.path.normpath(folder))
            name = Path(folder).name
            if not self.name.text():
                self.name.setText(name)
            if not self.target.text():
                self.target.setText(name)

    def _browse_target(self) -> None:
        start = str(self.root / self.target.text()) if self.target.text() else str(self.root)
        folder = QFileDialog.getExistingDirectory(self, f"Dossier sur {device_ref(self.device)}", start)
        if not folder:
            return
        try:
            rel = Path(folder).resolve().relative_to(Path(self.root).resolve())
        except ValueError:
            return self.error(f"Choisis un dossier à l'intérieur de {device_ref(self.device)} ({self.root}).")
        self.target.setText(rel.as_posix() if str(rel) != "." else "")

    def validate(self) -> None:
        name = self.name.text().strip()
        mode = Mode(self.mode.currentData())  # Qt rend du texte (« both ») : on le reconvertit
        if self.pair:
            if not name:
                return self.error("Donne un nom à la paire.")
            self.ctl.update_pair(self.pair, name, mode, self.exclude)
            return self.accept()
        pc = os.path.expanduser(self.pc.text().strip())
        target = self.target.text().strip().replace("\\", "/").strip("/")
        if not pc or not Path(pc).is_dir():
            return self.error("Choisis un dossier du PC qui existe.")
        if self.root is not None:
            try:
                Path(pc).resolve().relative_to(Path(self.root).resolve())
                return self.error(f"Le dossier du PC ne peut pas être sur {device_ref(self.device)} lui-même.")
            except ValueError:
                pass
        if ".." in target.split("/") or ":" in target:
            return self.error(f"Le dossier doit être un chemin relatif à l'intérieur de {device_ref(self.device)}.")
        try:
            self.ctl.add_pair(self.device.id, name or Path(pc).name, os.path.normpath(pc), target, mode)
        except ValueError as exc:
            return self.error(str(exc))
        self.accept()

    def _remove(self) -> None:
        answer = QMessageBox.question(
            self, "Supprimer la paire ?",
            f"La paire « {self.pair.name} » ne sera plus synchronisée.\n"
            f"Aucun fichier n'est supprimé, ni sur ton PC ni sur {device_ref(self.device)}.")
        if answer == QMessageBox.Yes:
            self.ctl.remove_pair(self.pair)
            self.removed = True
            self.accept()


def mode_text(mode: Mode, device: Device | None = None) -> str:
    if device is not None:
        return mode_label_for(mode, device)
    text = MODE_LABELS[mode]
    return text[0].upper() + text[1:]
