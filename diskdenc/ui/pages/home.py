"""Écran d'accueil : le support branché, ce qui va bouger (avec schéma clair), et la liste des supports."""
from __future__ import annotations

import shutil
from datetime import datetime

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtSvgWidgets import QSvgWidget
from PySide6.QtWidgets import QFrame, QHBoxLayout, QProgressBar, QSizePolicy, QVBoxLayout, QWidget

from ...device import volume_label
from ...models import Side
from ...texte import human_size, kind_forms, plural
from .. import icons, theme
from ..common import (device_ref, device_title, drive_text, eject_label, kind_colors, kind_icon,
                      kind_label, long_date, receive_label, relative_date, send_label)
from ..controller import Controller
from ..widgets import (Bar, Card, ClickableFrame, ElidedLabel, FlowWidget, ScrollPage, badge, button,
                       clear_layout, dot, icon_tile, label)


class StatRow(QFrame):
    """Ligne de résumé lisible d'un coup d'œil : sens (ex. PC → Disque), action claire et volume."""

    def __init__(self, icon_name: str, color: str, bg: str, direction: str, text: str,
                 value: str, value_color: str):
        super().__init__()
        self.setStyleSheet(f"QFrame {{ background: {bg}; border-radius: 14px; }}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 16, 10)
        lay.setSpacing(12)
        lay.addWidget(icon_tile(icon_name, "#FFFFFF", color, 36, 18, 10, 2.0), 0, Qt.AlignVCenter)

        col = QVBoxLayout()
        col.setSpacing(1)
        if direction:
            dir_lab = label(direction)
            dir_lab.setStyleSheet(f"font-size: 11px; font-weight: 800; color: {value_color};")
            col.addWidget(dir_lab)
        text_label = label(text, wrap=True)
        text_label.setStyleSheet("font-size: 14px; font-weight: 700;")
        col.addWidget(text_label)
        lay.addLayout(col, 1)

        value_label = label(value)
        value_label.setStyleSheet(f"font-size: 14px; font-weight: 800; color: {value_color};")
        lay.addWidget(value_label, 0, Qt.AlignVCenter)


class HomePage(ScrollPage):
    open_plan = Signal(str)
    show_progress = Signal()
    add_device = Signal()
    add_drive = Signal(object)  # racine d'un disque inconnu à enregistrer
    add_pair = Signal(str)
    show_contents = Signal()

    def __init__(self, ctl: Controller):
        super().__init__()
        self.ctl = ctl
        self._action = None

        head = QHBoxLayout()
        head.setSpacing(16)
        titles = QVBoxLayout()
        titles.setSpacing(4)
        self.date_label = label("", "muted")
        self.greeting = label("", "title")
        titles.addWidget(self.date_label)
        titles.addWidget(self.greeting)
        head.addLayout(titles, 1)
        self.refresh_btn = button("Analyser à nouveau", "secondary", "refresh")
        self.refresh_btn.clicked.connect(lambda: self.ctl.analyze(self.ctl.current_device_id))
        head.addWidget(self.refresh_btn, 0, Qt.AlignVCenter)
        self.body.addLayout(head)

        self.banners = QVBoxLayout()
        self.banners.setSpacing(12)
        self.body.addLayout(self.banners)

        hero = Card(padding=26, spacing=28, horizontal=True)
        art = QFrame()
        art.setObjectName("art")
        art.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        art_lay = QVBoxLayout(art)
        art_lay.setContentsMargins(16, 18, 16, 14)
        self.illustration = QSvgWidget()
        self.illustration.setFixedSize(360, 177)
        art_lay.addWidget(self.illustration, 0, Qt.AlignCenter)
        hero.lay.addWidget(art, 0)

        right = QVBoxLayout()
        right.setSpacing(14)
        self.badge_row = QHBoxLayout()
        self.badge_row.setSpacing(8)
        right.addLayout(self.badge_row)
        self.hero_title = label("", "hero", wrap=True)
        self.hero_text = label("", "muted", wrap=True)
        right.addWidget(self.hero_title)
        right.addWidget(self.hero_text)
        self.stats = QVBoxLayout()
        self.stats.setSpacing(8)
        right.addLayout(self.stats)
        self.busy = QProgressBar()
        self.busy.setRange(0, 0)
        self.busy.setTextVisible(False)
        right.addWidget(self.busy)

        action_row = QHBoxLayout()
        action_row.setContentsMargins(0, 4, 0, 0)
        self.primary = button("", "primary", "arrow_right", "#FFFFFF")
        self.primary.setMinimumHeight(46)
        self.primary.clicked.connect(lambda: self._action and self._action())
        action_row.addWidget(self.primary, 0, Qt.AlignLeft)
        action_row.addStretch()
        right.addLayout(action_row)
        right.addStretch()
        hero.lay.addLayout(right, 1)
        self.body.addWidget(hero)

        self.body.addWidget(label("Mes supports", "h2"))
        self.devices_holder = QVBoxLayout()
        self.devices_holder.setContentsMargins(0, 0, 0, 0)
        self.body.addLayout(self.devices_holder)
        self.body.addStretch()

        for sig in (ctl.devices_changed, ctl.config_changed, ctl.sync_state_changed, ctl.history_changed,
                    ctl.unknown_changed):
            sig.connect(self.refresh)
        ctl.analysis_changed.connect(lambda _id: self.refresh())
        ctl.eject_done.connect(lambda *_: self.refresh())
        ctl.analysis_progress.connect(self._on_progress)
        self.refresh()

    def _on_progress(self, device_id: str) -> None:
        """Met à jour seulement le texte de l'étape, sans tout reconstruire."""
        if device_id == self.ctl.current_device_id and device_id in self.ctl.analysis_steps:
            self.hero_text.setText(self.ctl.analysis_steps[device_id])

    # --- Mise à jour --------------------------------------------------------------

    def refresh(self) -> None:
        now = datetime.now()
        self.date_label.setText(long_date(now))
        hello = "Bonsoir" if now.hour >= 18 else "Bonjour"
        ctl, cfg = self.ctl, self.ctl.config
        device = ctl.current_device
        self.refresh_btn.setVisible(device is not None and ctl.syncing_device_id != device.id)
        self.refresh_btn.setEnabled(device is not None and device.id not in ctl.analyzing)

        if not cfg.devices:
            self.greeting.setText(f"{hello}, bienvenue !")
            self._hero(
                [badge("Premier lancement", theme.BLUE_DARK, theme.BLUE_SOFT)],
                "Présente ton disque ou ta carte à disKdenc",
                "Branche ton disque externe, ta carte mémoire ou ta clé USB, puis enregistre-le. "
                "Il sera reconnu tout seul les fois suivantes, même sur un autre port.",
                connected=False,
                action=("Ajouter un support", "plus", self.add_device.emit),
            )
        elif device is None:
            self.greeting.setText(f"{hello}, branche un support")
            self._hero(
                [badge("Aucun support branché", theme.NEUTRAL_TEXT, theme.NEUTRAL_SOFT)],
                "Branche ton disque, ta carte ou ta clé USB",
                "Je le reconnaîtrai automatiquement et je te montrerai clairement ce qui a changé "
                "entre ton PC et lui.",
                connected=False,
            )
        else:
            self._device_hero(hello, device)
        self._rebuild_banners()
        self._rebuild_devices()

    def _rebuild_banners(self) -> None:
        """Un bandeau par disque branché que disKdenc ne connaît pas encore."""
        clear_layout(self.banners)
        for root in self.ctl.unknown:
            card = Card(padding=18, spacing=16, horizontal=True)
            card.setProperty("selected", True)
            card.lay.addWidget(icon_tile("hdd", theme.BLUE, theme.BLUE_SOFT, 46, 24), 0, Qt.AlignVCenter)
            col = QVBoxLayout()
            col.setSpacing(3)
            name = volume_label(root)
            loc = drive_text(root)
            title = f"Nouveau support détecté : {loc}" + (f" « {name} »" if name and name != loc else "")
            col.addWidget(label(title, "h3"))
            col.addWidget(label("Veux-tu l'ajouter à disKdenc ? Il sera ensuite reconnu tout seul "
                                "à chaque branchement.", "body", wrap=True))
            card.lay.addLayout(col, 1)
            ignore = button("Ignorer", "secondary")
            ignore.setToolTip("Ne plus me proposer ce support")
            ignore.clicked.connect(lambda _=False, r=root: self.ctl.ignore_drive(r))
            add = button("L'ajouter", "primary", "plus", "#FFFFFF")
            add.clicked.connect(lambda _=False, r=root: self.add_drive.emit(r))
            card.lay.addWidget(ignore, 0, Qt.AlignVCenter)
            card.lay.addWidget(add, 0, Qt.AlignVCenter)
            self.banners.addWidget(card)

    def _device_hero(self, hello: str, device) -> None:
        ctl = self.ctl
        title = device_title(device)
        ref = device_ref(device)
        fg, bg = kind_colors(device)
        badges = [
            badge(f"Branché · {drive_text(ctl.connected[device.id])}", theme.GREEN_TEXT, theme.GREEN_SOFT),
            badge(kind_label(device), fg, bg),
        ]
        last = relative_date(ctl.store.last_sync(device.id))
        if ctl.syncing_device_id == device.id:
            self.greeting.setText(f"{hello}, synchro en cours")
            self._hero(
                [badge("Synchronisation en cours", theme.BLUE_DARK, theme.BLUE_SOFT), badge(kind_label(device), fg, bg)],
                title,
                "Tu peux continuer à utiliser ton PC pendant le transfert.",
                busy=True,
                kind=device.kind,
                device_name=device.name,
                action=("Voir la progression", "arrow_right", self.show_progress.emit),
            )
        elif not ctl.config.pairs_for(device.id):
            self.greeting.setText(f"{hello}, encore une étape")
            self._hero(
                badges,
                title,
                f"Aucun dossier n'est encore relié à {ref}. Je peux chercher sur ton PC "
                f"les dossiers qui existent déjà {kind_forms(device.kind)['on_full']} pour les relier en un clic.",
                kind=device.kind,
                device_name=device.name,
                action=("Trouver les dossiers jumeaux", "folder", self.show_contents.emit),
            )
        elif device.id in ctl.analyzing or device.id not in ctl.analyses:
            self.greeting.setText(f"{hello}, je compare…")
            step = ctl.analysis_steps.get(device.id, f"Je compare ton PC avec {ref}…")
            self._hero(badges, title, step, busy=True, kind=device.kind, device_name=device.name)
        else:
            analysis = ctl.analyses[device.id]
            errors = "\n".join(f"⚠ {p}" for p in analysis.problems)
            if analysis.ignored:
                errors += (("\n" if errors else "") + f"{plural(analysis.ignored, 'fichier')} laissé(s) "
                           "de côté à cause du sens choisi pour la paire.")
            if analysis.errors and not analysis.syncs:
                self.greeting.setText(f"{hello}, un souci est survenu")
                self._hero(
                    [badge("Analyse impossible", theme.RED, theme.RED_SOFT)],
                    title,
                    "Je n'ai pas pu comparer les dossiers :\n" + "\n".join(analysis.errors),
                    kind=device.kind,
                    device_name=device.name,
                    action=("Réessayer", "refresh", lambda: ctl.analyze(device.id)),
                )
                return
            if analysis.is_empty:
                busy_eject = device.id in ctl.ejecting or device.id in ctl._eject_pending
                eject = ((eject_label(device), "eject", lambda: ctl.eject(device.id))
                         if ctl.can_eject(device.id) and not busy_eject else None)
                if analysis.problems:
                    self.greeting.setText(f"{hello}, à vérifier")
                    self._hero(
                        [badge("À vérifier", theme.AMBER_TEXT, theme.AMBER_SOFT), badge(kind_label(device), fg, bg)],
                        title,
                        "Rien à transférer pour le reste, mais :\n" + errors,
                        kind=device.kind,
                        device_name=device.name,
                        to_device=False,
                        to_pc=False,
                        action=eject,
                    )
                    return
                self.greeting.setText(f"{hello}, tout est à jour")
                text = f"Dernière synchro : {last}. Ton PC et {ref} sont parfaitement identiques."
                if busy_eject:
                    text += "\n\nÉjection en cours…"
                self._hero(
                    badges,
                    title,
                    text + ("\n\n" + errors if errors else ""),
                    kind=device.kind,
                    device_name=device.name,
                    to_device=False,
                    to_pc=False,
                    action=eject,
                )
                return

            self.greeting.setText(f"{hello}, des changements t'attendent")
            rows = []
            n_dev, size_dev = analysis.copies(Side.DEVICE)
            if n_dev:
                rows.append(StatRow(
                    "arrow_right", theme.BLUE, theme.BLUE_BG,
                    f"TON PC  →  {device.name.upper()}",
                    send_label(n_dev, device),
                    human_size(size_dev),
                    theme.BLUE_DARK,
                ))
            n_pc, size_pc = analysis.copies(Side.PC)
            if n_pc:
                rows.append(StatRow(
                    "arrow_left", theme.ORANGE, theme.ORANGE_BG,
                    f"{device.name.upper()}  →  TON PC",
                    receive_label(n_pc, device),
                    human_size(size_pc),
                    theme.ORANGE_DARK,
                ))
            if analysis.moves:
                moved = "déplacés ou renommés" if analysis.moves > 1 else "déplacé ou renommé"
                rows.append(StatRow(
                    "move", theme.FAINT if theme.IS_DARK else theme.TEXT2, theme.SOFT,
                    "RANGEMENT AUTOMATIQUE",
                    f"{plural(analysis.moves, 'fichier')} {moved}",
                    "sans recopie",
                    theme.MUTED,
                ))
            if analysis.questions:
                rows.append(StatRow(
                    "alert", theme.AMBER, theme.AMBER_ROW,
                    "TON AVIS EST DEMANDÉ",
                    f"{plural(analysis.questions, 'choix')} à faire avant de lancer",
                    "suppressions, conflits",
                    theme.AMBER_ROW_TEXT,
                ))
            text = f"Dernière synchro : {last}. Voici ce qui change entre ton PC et {ref} :"
            self._hero(
                badges,
                title,
                text + ("\n\n" + errors if errors else ""),
                kind=device.kind,
                device_name=device.name,
                to_device=bool(n_dev),
                to_pc=bool(n_pc),
                stats=rows,
                action=("Voir le détail et synchroniser", "arrow_right", lambda: self.open_plan.emit(device.id)),
            )

    def _hero(
        self,
        badges: list,
        title: str,
        text: str,
        *,
        connected: bool = True,
        busy: bool = False,
        kind: str | None = None,
        device_name: str = "",
        to_device: bool | None = None,
        to_pc: bool | None = None,
        stats: list | None = None,
        action: tuple | None = None,
    ) -> None:
        clear_layout(self.badge_row)
        for b in badges:
            self.badge_row.addWidget(b)
        self.badge_row.addStretch()
        self.hero_title.setText(title)
        self.hero_text.setText(text)
        clear_layout(self.stats)
        for row in stats or []:
            self.stats.addWidget(row)
        self.busy.setVisible(busy)
        self.illustration.load(
            icons.illustration(
                connected,
                kind=kind,
                device_name=device_name,
                to_device=to_device,
                to_pc=to_pc,
            )
        )
        if action:
            act_text, act_icon, act_fn = action
            self.primary.setText(act_text)
            self.primary.setIcon(icons.icon(act_icon, "#FFFFFF", 18))
            self.primary.setIconSize(QSize(18, 18))
            self._action = act_fn
        else:
            self._action = None
        self.primary.setVisible(action is not None)

    # --- Cartes des supports -------------------------------------------------------

    def _rebuild_devices(self) -> None:
        clear_layout(self.devices_holder)
        flow_box = FlowWidget(18, 18)
        self.devices_holder.addWidget(flow_box)
        for device in self.ctl.config.devices:
            flow_box.addWidget(self._device_card(device))

        add = QFrame()
        add.setObjectName("dashed")
        add.setFixedSize(320, 214)
        lay = QVBoxLayout(add)
        lay.setContentsMargins(20, 20, 20, 18)
        lay.setSpacing(12)
        lay.addWidget(icon_tile("plus", theme.BLUE, theme.SURFACE, 44, 22, 12, 2.0))
        lay.addWidget(label("Branche un nouveau disque, une carte mémoire ou une clé USB pour l'ajouter.",
                            "body", wrap=True))
        lay.addStretch()
        btn = button("Ajouter un support", "soft", "plus", theme.BLUE_DARK, 16)
        btn.clicked.connect(self.add_device.emit)
        lay.addWidget(btn, 0, Qt.AlignLeft)
        flow_box.addWidget(add)

    def _device_card(self, device) -> QWidget:
        ctl = self.ctl
        root = ctl.connected.get(device.id)
        card = ClickableFrame()
        card.setProperty("card", True)
        card.setProperty("selected", device.id == ctl.current_device_id and root is not None)
        card.setFixedSize(320, 214)
        if root is not None:
            card.setCursor(Qt.PointingHandCursor)
            card.clicked.connect(lambda: ctl.select_device(device.id))
        lay = QVBoxLayout(card)
        lay.setContentsMargins(18, 18, 18, 16)
        lay.setSpacing(14)

        top = QHBoxLayout()
        top.setSpacing(10)
        fg, bg = kind_colors(device)
        top.addWidget(icon_tile(kind_icon(device), fg, bg, 44, 20, 12), 0, Qt.AlignVCenter)
        names = QVBoxLayout()
        names.setSpacing(2)
        name_lab = ElidedLabel(device.name, "h3")
        names.addWidget(name_lab)
        sub = kind_label(device) + (f" · {drive_text(root)}" if root else "")
        names.addWidget(ElidedLabel(sub, "small"))
        top.addLayout(names, 1)
        top.addWidget(
            badge("Branché", theme.GREEN_TEXT, theme.GREEN_SOFT) if root
            else badge("Absent", theme.NEUTRAL_TEXT, theme.NEUTRAL_SOFT),
            0, Qt.AlignTop,
        )
        lay.addLayout(top)

        usage = None
        if root is not None:
            try:
                usage = shutil.disk_usage(root)
            except OSError:
                pass
        space = QVBoxLayout()
        space.setSpacing(8)
        row = QHBoxLayout()
        if usage:
            used = label(f"{human_size(usage.used)} utilisés")
            used.setStyleSheet("font-size: 13px; font-weight: 700;")
            row.addWidget(used)
            row.addStretch()
            row.addWidget(label(f"sur {human_size(usage.total)}", "small"))
            space.addLayout(row)
            space.addWidget(Bar(usage.used / usage.total if usage.total else 0, fg))
        else:
            row.addWidget(label("Espace visible une fois branché", "small"))
            space.addLayout(row)
            space.addWidget(Bar(0, fg))
        lay.addLayout(space)
        lay.addStretch()

        meta = QHBoxLayout()
        meta.addWidget(label(plural(len(ctl.config.pairs_for(device.id)), "paire"), "small"))
        meta.addStretch()
        meta.addWidget(label(f"Synchro : {relative_date(ctl.store.last_sync(device.id))}", "small"))
        lay.addLayout(meta)
        return card


def sidebar_device_row(name: str, connected: bool, root, *, selected: bool = False, on_click=None) -> QWidget:
    row = ClickableFrame() if on_click else QFrame()
    if on_click:
        row.setObjectName("sidebarRow")
        row.setCursor(Qt.PointingHandCursor)
        row.clicked.connect(on_click)
    if selected:
        row.setStyleSheet(f"QFrame {{ background: {theme.SURFACE}; border-radius: 10px; }}")
    lay = QHBoxLayout(row)
    lay.setContentsMargins(8, 6, 8, 6)
    lay.setSpacing(8)
    lay.addWidget(dot(theme.GREEN if connected else theme.FAINT), 0, Qt.AlignVCenter)
    name_label = ElidedLabel(name, None)
    name_label.setStyleSheet(f"font-weight: 600; font-size: 13px; color: {theme.INK if connected else theme.TEXT2};")
    lay.addWidget(name_label, 1)
    state = label(drive_text(root) if connected else "absent")
    state.setStyleSheet(f"font-size: 11px; font-weight: 700; color: {theme.GREEN_TEXT if connected else theme.MUTED};")
    lay.addWidget(state, 0, Qt.AlignVCenter)
    return row
