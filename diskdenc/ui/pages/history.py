"""Écran « Historique » : les synchros passées et les corbeilles."""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QMessageBox, QVBoxLayout, QWidget

from ...fsutil import APP_DIR, TRASH_DIR, empty_trash, open_in_explorer, trash_usage
from ...texte import fmt_int, human_size, kind_forms, plural
from .. import theme
from ..common import kind_icon, short_date
from ..controller import Controller
from ..widgets import Card, ScrollPage, badge, button, clear_layout, icon_tile, label


def _duration(started: str, finished: str) -> str:
    try:
        seconds = max(0, int((datetime.fromisoformat(finished) - datetime.fromisoformat(started)).total_seconds()))
    except ValueError:
        return "—"
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min {seconds % 60:02d} s"
    return f"{seconds // 3600} h {seconds % 3600 // 60:02d} min"


class HistoryPage(ScrollPage):
    def __init__(self, ctl: Controller):
        super().__init__()
        self.ctl = ctl
        head = QVBoxLayout()
        head.setSpacing(6)
        head.addWidget(label("Historique", "title"))
        head.addWidget(label("Tout ce que disKdenc a transféré, support par support.", "muted"))
        self.body.addLayout(head)
        self.trash_box = QVBoxLayout()
        self.trash_box.setSpacing(12)
        self.body.addLayout(self.trash_box)
        self.body.addWidget(label("Synchronisations", "h2"))
        self.entries = QVBoxLayout()
        self.entries.setSpacing(12)
        self.body.addLayout(self.entries)
        self.body.addStretch()
        for sig in (ctl.history_changed, ctl.devices_changed, ctl.config_changed):
            sig.connect(self.refresh)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        if not self.isVisible():
            return
        self._build_trash()
        self._build_entries()

    # --- Corbeilles -----------------------------------------------------------------

    def _trash_roots(self) -> list[tuple[str, Path]]:
        roots: list[tuple[str, Path]] = []
        seen: set[str] = set()
        for pair in self.ctl.config.pairs:
            pc_path = Path(pair.pc_path)
            pc_key = os.path.normcase(os.path.abspath(str(pc_path)))
            if pc_key not in seen:
                seen.add(pc_key)
                roots.append((f"« {pair.name} » · sur ton PC", pc_path))
            device_root = self.ctl.device_root_for(pair)
            if device_root is not None:
                dev_key = os.path.normcase(os.path.abspath(str(device_root)))
                if dev_key not in seen:
                    seen.add(dev_key)
                    device = self.ctl.config.device(pair.device_id)
                    dev_name = device.name if device is not None else "support supprimé"
                    roots.append((f"« {pair.name} » · sur {dev_name}", device_root))
        return roots

    def _build_trash(self) -> None:
        clear_layout(self.trash_box)
        rows = [(title, root, *trash_usage(root)) for title, root in self._trash_roots()]
        rows = [r for r in rows if r[2]]
        card = Card(padding=22, spacing=12)
        top = QHBoxLayout()
        top.setSpacing(14)
        top.addWidget(icon_tile("trash", theme.TEXT2, theme.TILE, 44, 20, 12), 0, Qt.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(3)
        col.addWidget(label("Corbeilles de disKdenc", "h3"))
        col.addWidget(label("Ce qui a été retiré ou remplacé pendant une synchro est gardé ici en sécurité."
                            if rows else "Les corbeilles sont vides.", "small", wrap=True))
        top.addLayout(col, 1)
        card.lay.addLayout(top)
        for title, root, count, size in rows:
            line = QFrame()
            line.setObjectName("row")
            row = QHBoxLayout(line)
            row.setContentsMargins(4, 10, 4, 6)
            row.setSpacing(10)
            row.addWidget(label(title, "h3"), 1, Qt.AlignVCenter)
            row.addWidget(label(f"{plural(count, 'fichier')} · {human_size(size)}", "small"), 0, Qt.AlignVCenter)
            open_btn = button("Ouvrir", "small", "open", theme.TEXT2, 14)
            open_btn.clicked.connect(lambda _=False, r=root: self._open_trash(r / APP_DIR / TRASH_DIR))
            empty_btn = button("Vider", "danger")
            empty_btn.setMinimumHeight(34)
            empty_btn.clicked.connect(lambda _=False, t=title, r=root, c=count: self._empty(t, r, c))
            row.addWidget(open_btn, 0, Qt.AlignVCenter)
            row.addWidget(empty_btn, 0, Qt.AlignVCenter)
            card.lay.addWidget(line)
        self.trash_box.addWidget(card)

    def _open_trash(self, path: Path) -> None:
        try:
            open_in_explorer(path)
        except OSError as exc:
            QMessageBox.warning(self, "Ouverture impossible", str(exc))

    def _empty(self, title: str, root: Path, count: int) -> None:
        answer = QMessageBox.warning(
            self, "Vider la corbeille ?",
            f"Les {plural(count, 'fichier')} de la corbeille {title} seront effacés définitivement.\n"
            "Cette action ne peut pas être annulée.",
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
        if answer == QMessageBox.Yes:
            try:
                empty_trash(root)
            except OSError as exc:
                QMessageBox.warning(self, "Impossible de vider la corbeille", str(exc))
            self.refresh()

    # --- Synchros -------------------------------------------------------------------

    def _build_entries(self) -> None:
        clear_layout(self.entries)
        cfg = self.ctl.config
        pairs = {p.id: p.name for p in cfg.pairs}
        rows = self.ctl.store.history(60)
        if not rows:
            self.entries.addWidget(label("Aucune synchronisation pour l'instant.", "muted"))
        for row in rows:
            try:
                started = datetime.fromisoformat(row["started_at"])
            except ValueError:
                continue
            device = cfg.device(row["device_id"])
            forms = kind_forms(device.kind if device else None)
            card = Card(padding=18, spacing=16, horizontal=True)

            when_box = QWidget()
            when_box.setFixedWidth(78)
            when = QVBoxLayout(when_box)
            when.setContentsMargins(0, 0, 0, 0)
            when.setSpacing(2)
            when.addWidget(label(short_date(started), "h3"))
            when.addWidget(label(f"{started:%H:%M}", "small"))
            card.lay.addWidget(when_box, 0, Qt.AlignVCenter)

            card.lay.addWidget(icon_tile(kind_icon(device), theme.TEXT2, theme.TILE, 42, 20, 12),
                               0, Qt.AlignVCenter)
            text = QVBoxLayout()
            text.setSpacing(3)
            text.addWidget(label(f"{device.name if device else 'Support supprimé'} · "
                                 f"{pairs.get(row['pair_id'], 'paire supprimée')}", "h3"))
            parts = [
                f"{fmt_int(row['to_device'])} vers {forms['short']}",
                f"{fmt_int(row['to_pc'])} vers ton PC",
            ]
            if row["moved"]:
                parts.append(f"{fmt_int(row['moved'])} déplacé(s)")
            if row["trashed"]:
                parts.append(f"{fmt_int(row['trashed'])} en corbeille")
            if row["errors"]:
                parts.append(plural(row["errors"], "erreur"))
            parts.append(human_size(row["bytes_copied"]) + " copiés")
            text.addWidget(label(" · ".join(parts), "body", wrap=True))
            card.lay.addLayout(text, 1)
            card.lay.addWidget(label(_duration(row["started_at"], row["finished_at"]), "small"),
                               0, Qt.AlignVCenter)
            fg, bg = ((theme.GREEN_TEXT, theme.GREEN_SOFT) if row["status"] == "réussie"
                      else (theme.AMBER_TEXT, theme.AMBER_SOFT))
            card.lay.addWidget(badge(row["status"].capitalize(), fg, bg), 0, Qt.AlignVCenter)
            self.entries.addWidget(card)
