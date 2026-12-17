"""Écran « Plan de synchronisation » : tout ce qui va changer, et les choix à trancher."""
from __future__ import annotations

import os
import shutil
from dataclasses import replace

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QFrame, QHBoxLayout, QLabel, QVBoxLayout,
                               QWidget)

from ...executor import SPACE_MARGIN
from ...fsutil import long_path
from ...models import ActionGroup, Choice, DecisionGroup, DecisionKind, Reason, Side
from ...sync import PairSync
from ...texte import choice_label, human_size, kind_forms, modified_note, plural
from .. import icons, theme
from ..common import device_ref, device_title, kind_label, mtime_text
from ..controller import Analysis, Controller
from ..widgets import (Card, ElidedLabel, FlowWidget, ScrollPage, badge, button, clear_layout,
                       icon_tile, label)

MAX_ROWS = 300       # lignes de copies affichées par rubrique
MAX_QUESTIONS = 150  # questions affichées (les autres se règlent avec « pour tout »)


def _kind_badge(kind: DecisionKind, device_kind: str | None) -> str:
    forms = kind_forms(device_kind)
    return {
        DecisionKind.DELETED_ON_DEVICE: f"Absent {forms['of_full']}",
        DecisionKind.DELETED_ON_PC: "Absent de ton PC",
        DecisionKind.CONFLICT: "Deux versions différentes",
    }[kind]


def _bulk_title(kind: DecisionKind, device_kind: str | None, count: int) -> str:
    forms = kind_forms(device_kind)
    base = {
        DecisionKind.DELETED_ON_DEVICE: f"Appliquer à tous les éléments absents {forms['of_full']}",
        DecisionKind.DELETED_ON_PC: "Appliquer à tous les éléments absents de ton PC",
        DecisionKind.CONFLICT: "Appliquer à tous les fichiers en deux versions",
    }[kind]
    return f"{base} ({count}) :"


def _tag(group: ActionGroup) -> str:
    if group.is_move:
        return "Déplacé"
    if group.new_folder:
        return "Nouveau dossier"
    reasons = {a.reason for a in group.actions}
    many = len(group.actions) > 1
    if reasons == {Reason.NEW}:
        return "Nouveaux" if many else "Nouveau"
    if reasons == {Reason.MODIFIED}:
        return "Modifiés" if many else "Modifié"
    return "Nouveaux et modifiés"


def _decision_text(group: DecisionGroup, device_kind: str | None) -> str:
    decisions = group.decisions
    forms = kind_forms(device_kind)
    if group.kind is DecisionKind.CONFLICT:
        d = decisions[0]
        return (f"Sur ton PC : modifié le {mtime_text(d.pc.mtime_ns)} ({human_size(d.pc.size)}) · "
                f"{forms['on_full'].capitalize()} : modifié le {mtime_text(d.dev.mtime_ns)} ({human_size(d.dev.size)}).")
    on_pc = group.kind is DecisionKind.DELETED_ON_DEVICE
    size = sum((d.pc if on_pc else d.dev).size for d in decisions)
    what = "Ce dossier" if group.folder else "Ce fichier"
    if on_pc:
        text = f"{what} n'est plus {forms['on_full']}, mais il est toujours sur ton PC"
    else:
        text = f"{what} n'est plus sur ton PC, mais il est toujours {forms['on_full']}"
    text += f" ({plural(len(decisions), 'fichier')} · {human_size(size)})." if group.folder else "."
    if group.modified:
        text += " " + modified_note(group.kind, device_kind)
    return text


def _volume_key(path) -> str:
    """Identifie le volume/partition d'un dossier (fonctionne sur Windows et Linux)."""
    try:
        return str(os.stat(long_path(path)).st_dev)
    except OSError:
        drive = os.path.splitdrive(os.path.abspath(str(path)))[0].upper()
        return drive or str(path)


class Tile(Card):
    def __init__(self, icon_name: str, color: str, title: str):
        super().__init__(padding=18, spacing=14, horizontal=True)
        self.lay.addWidget(icon_tile(icon_name, "#FFFFFF", color, 42, 20, 12, 2.0), 0, Qt.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(label(title, "small"))
        self.value = label("", "big")
        col.addWidget(self.value)
        self.lay.addLayout(col, 1)


class PlanPage(QWidget):
    back = Signal()
    start = Signal(str, object)  # identifiant d'appareil, liste de PairSync

    def __init__(self, ctl: Controller):
        super().__init__()
        self.ctl = ctl
        self.device_id: str | None = None
        self.syncs: list[PairSync] = []
        self.excluded: set[int] = set()
        self.choice_widgets: list[tuple[DecisionGroup, dict, QLabel]] = []
        self._show_all_questions = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.scroll = ScrollPage()
        outer.addWidget(self.scroll, 1)

        wrap = QWidget()
        wrap.setObjectName("page")
        wrap_lay = QVBoxLayout(wrap)
        wrap_lay.setContentsMargins(36, 8, 36, 20)
        footer = QFrame()
        footer.setObjectName("footer")
        f = QHBoxLayout(footer)
        f.setContentsMargins(22, 14, 18, 14)
        f.setSpacing(12)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.total_label = QLabel()
        self.total_label.setObjectName("footerMain")
        self.space_label = QLabel()
        self.space_label.setObjectName("footerSub")
        texts.addWidget(self.total_label)
        texts.addWidget(self.space_label)
        f.addLayout(texts, 1)
        self.pending_label = QLabel()
        self.pending_label.setObjectName("footerWarn")
        f.addWidget(self.pending_label, 0, Qt.AlignVCenter)
        cancel = button("Annuler", "footer")
        cancel.clicked.connect(self.back.emit)
        f.addWidget(cancel, 0, Qt.AlignVCenter)
        self.sync_btn = button("Lancer la synchronisation", "primary", "arrow_right", "#FFFFFF")
        self.sync_btn.clicked.connect(self._start)
        f.addWidget(self.sync_btn, 0, Qt.AlignVCenter)
        wrap_lay.addWidget(footer)
        outer.addWidget(wrap)

        ctl.devices_changed.connect(self._check_device)
        ctl.sync_state_changed.connect(lambda: self.syncs and self._update())

    # --- Construction ---------------------------------------------------------------

    def load(self, device_id: str, analysis: Analysis) -> None:
        self.device_id = device_id
        self.syncs = analysis.syncs
        self.excluded = set()
        self.choice_widgets = []
        self._show_all_questions = False
        self._build()
        self._update()
        self.scroll.verticalScrollBar().setValue(0)

    def _build(self) -> None:
        body = self.scroll.body
        clear_layout(body)
        device = self.ctl.config.device(self.device_id)
        dev_kind = device.kind if device else None
        forms = kind_forms(dev_kind)
        ref = device_ref(device)
        short_dev = kind_label(device)
        show_pair = len(self.syncs) > 1

        head = QVBoxLayout()
        head.setSpacing(6)
        back = button("Retour à l'accueil", "link", "arrow_left", theme.BLUE, 16)
        back.clicked.connect(self.back.emit)
        head.addWidget(back, 0, Qt.AlignLeft)
        head.addWidget(label("Plan de synchronisation", "title"))
        head.addWidget(label(
            f"{device_title(device) if device else 'Support'} · Rien ne bouge tant que tu n'as pas cliqué "
            "sur « Lancer la synchronisation ».", "muted", wrap=True))
        body.addLayout(head)

        tiles = QHBoxLayout()
        tiles.setSpacing(14)
        self.tile_dev = Tile("arrow_right", theme.BLUE, f"PC → {short_dev}")
        self.tile_pc = Tile("arrow_left", theme.ORANGE, f"{short_dev} → PC")
        self.tile_q = Tile("alert", theme.AMBER, "Choix à faire")
        for tile in (self.tile_dev, self.tile_pc, self.tile_q):
            tiles.addWidget(tile, 1)
        body.addLayout(tiles)

        for side, title, subtitle, color, soft, tag_fg in (
            (Side.DEVICE, f"Envoyer de ton PC vers {ref}",
             "Fichiers ajoutés ou modifiés sur ton ordinateur",
             theme.BLUE, theme.BLUE_SOFT, theme.BLUE_DARK),
            (Side.PC, f"Récupérer depuis {ref} vers ton PC",
             f"Fichiers ajoutés ou modifiés {forms['on_full']}",
             theme.ORANGE, theme.ORANGE_SOFT, theme.ORANGE_DARK),
        ):
            groups = [(s, g) for s in self.syncs for g in s.plan.action_groups if g.side is side]
            if groups:
                body.addWidget(self._actions_section(groups, title, subtitle, color, soft, tag_fg, show_pair))

        decisions = [(s, g) for s in self.syncs for g in s.plan.groups]
        if decisions:
            body.addWidget(self._decisions_section(decisions, show_pair, dev_kind))

        ignored = sum(len(s.plan.ignored) for s in self.syncs)
        if ignored:
            body.addWidget(label(
                f"{plural(ignored, 'fichier')} laissé(s) de côté à cause du sens choisi pour la paire "
                f"(ex. « PC → {forms['short']} seulement »).", "small", wrap=True))
        for s in self.syncs:
            if s.unreadable:
                shown = ", ".join(s.unreadable[:5]) + ("…" if len(s.unreadable) > 5 else "")
                body.addWidget(label(f"⚠ « {s.pair.name} » : {plural(len(s.unreadable), 'élément')} illisible(s), "
                                     f"laissé(s) de côté et non sauvegardé(s) : {shown}", "small", wrap=True))
        body.addStretch()

    def _actions_section(self, groups, title, subtitle, color, soft, tag_fg, show_pair) -> QWidget:
        card = Card(padding=24, spacing=0)
        head = QVBoxLayout()
        head.setSpacing(3)
        head.addWidget(label(title, "h2", wrap=True))
        head.addWidget(label(subtitle, "small", wrap=True))
        card.lay.addLayout(head)
        card.lay.addSpacing(12)
        for sync, group in groups[:MAX_ROWS]:
            card.lay.addWidget(self._action_row(sync, group, color, soft, tag_fg, show_pair))
        if len(groups) > MAX_ROWS:
            card.lay.addSpacing(8)
            card.lay.addWidget(label(f"… et {len(groups) - MAX_ROWS} autres lignes, incluses dans la synchro.",
                                     "small"))
        return card

    def _action_row(self, sync, group: ActionGroup, color, soft, tag_fg, show_pair) -> QWidget:
        row = QFrame()
        row.setObjectName("row")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(4, 11, 4, 11)
        lay.setSpacing(12)
        check = QCheckBox()
        check.setChecked(id(group) not in self.excluded)
        check.setToolTip("Décoche pour laisser ces fichiers de côté cette fois-ci")
        check.toggled.connect(lambda on, g=group: self._toggle(g, on))
        lay.addWidget(check, 0, Qt.AlignVCenter)
        many = group.new_folder or len(group.actions) > 1
        name = "move" if group.is_move else ("folder" if many else "file")
        pic = QLabel()
        pic.setPixmap(icons.pixmap(name, color if many or group.is_move else theme.NEUTRAL_TEXT, 20))
        lay.addWidget(pic, 0, Qt.AlignVCenter)
        path = ElidedLabel(group.label_path)
        files = "\n".join(a.path for a in group.actions[:25])
        if len(group.actions) > 25:
            files += f"\n… et {len(group.actions) - 25} autres"
        path.setToolTip(files)
        lay.addWidget(path, 1)
        if show_pair:
            lay.addWidget(label(sync.pair.name, "small"), 0, Qt.AlignVCenter)
        lay.addWidget(badge(_tag(group), tag_fg, soft), 0, Qt.AlignVCenter)
        n = len(group.actions)
        detail = (f"{plural(n, 'fichier')} · sans recopie" if group.is_move
                  else f"{plural(n, 'fichier')} · {human_size(group.size)}")
        lay.addWidget(label(detail, "small"), 0, Qt.AlignVCenter)
        return row

    def _decisions_section(self, items, show_pair, device_kind: str | None) -> QWidget:
        card = Card(padding=24, spacing=14)
        head = QVBoxLayout()
        head.setSpacing(3)
        head.addWidget(label("À toi de décider", "h2"))
        head.addWidget(label("disKdenc ne supprime ni n'écrase jamais sans ton accord : choisis quoi faire.",
                             "small", wrap=True))
        card.lay.addLayout(head)

        visible = items if self._show_all_questions else items[:MAX_QUESTIONS]
        hidden = [] if self._show_all_questions else items[MAX_QUESTIONS:]
        hidden_kinds = {g.kind for _, g in hidden}
        kinds = [
            k for k in DecisionKind
            if sum(1 for _, g in items if g.kind is k) > 1 or k in hidden_kinds
        ]
        for kind in kinds:
            card.lay.addWidget(self._bulk_row(kind, [g for _, g in items if g.kind is kind], device_kind))

        for sync, group in visible:
            card.lay.addWidget(self._decision_card(sync, group, show_pair, device_kind))
        if hidden:
            more_row = QHBoxLayout()
            more_row.setSpacing(12)
            more_row.addWidget(label(f"… et {len(hidden)} autres questions : "
                                     "règle-les d'un coup ci-dessus ou affiche toute la liste.",
                                     "small", wrap=True), 1)
            show_all = button(f"Tout afficher ({len(items)})", "small")
            show_all.clicked.connect(self._expand_questions)
            more_row.addWidget(show_all, 0, Qt.AlignVCenter)
            card.lay.addLayout(more_row)

        note = QFrame()
        note.setObjectName("softbox")
        n = QHBoxLayout(note)
        n.setContentsMargins(14, 12, 14, 12)
        n.setSpacing(10)
        pic = QLabel()
        pic.setPixmap(icons.pixmap("shield", theme.GREEN_TEXT, 18))
        n.addWidget(pic, 0, Qt.AlignVCenter)
        n.addWidget(label("Rien n'est effacé pour de bon : ce qui est retiré ou remplacé va dans la "
                          "corbeille de disKdenc (Historique › Corbeilles › Ouvrir).", "body", wrap=True), 1)
        card.lay.addWidget(note)
        return card

    def _bulk_row(self, kind: DecisionKind, groups: list[DecisionGroup], device_kind: str | None) -> QWidget:
        row = QFrame()
        row.setObjectName("softbox")
        lay = QVBoxLayout(row)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(10)
        text = label(_bulk_title(kind, device_kind, len(groups)), wrap=True)
        text.setStyleSheet("font-weight: 700; font-size: 13px;")
        lay.addWidget(text)
        buttons_wrap = FlowWidget(8, 8)
        common = [o for o in groups[0].options if all(o in g.options for g in groups)]
        for option in common:
            btn = button(choice_label(kind, option, device_kind), "small")
            btn.clicked.connect(lambda _=False, o=option, gs=groups: self._choose_all(gs, o))
            buttons_wrap.addWidget(btn)
        lay.addWidget(buttons_wrap)
        return row

    def _decision_card(self, sync, group: DecisionGroup, show_pair, device_kind: str | None) -> QWidget:
        card = QFrame()
        card.setObjectName("decision")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(badge(_kind_badge(group.kind, device_kind), theme.AMBER_TEXT, theme.AMBER_SOFT),
                      0, Qt.AlignVCenter)
        path = ElidedLabel(group.label_path)
        path.setToolTip("\n".join(d.path for d in group.decisions[:25]))
        top.addWidget(path, 1)
        if show_pair:
            top.addWidget(label(sync.pair.name, "small"), 0, Qt.AlignVCenter)
        done = label("✓ Choisi")
        done.setStyleSheet(f"color: {theme.GREEN_TEXT}; font-weight: 700; font-size: 13px;")
        done.setVisible(group.choice is not None)
        top.addWidget(done, 0, Qt.AlignVCenter)
        lay.addLayout(top)
        lay.addWidget(label(_decision_text(group, device_kind), "body", wrap=True))

        choices = FlowWidget(8, 8)
        btn_group = QButtonGroup(card)
        buttons = {}
        for option in group.options:
            btn = button(choice_label(group.kind, option, device_kind), "choice")
            btn.setCheckable(True)
            btn.setChecked(group.choice is option)
            btn_group.addButton(btn)
            btn.clicked.connect(lambda _=False, g=group, o=option: self._choose(g, o))
            choices.addWidget(btn)
            buttons[option] = btn
        lay.addWidget(choices)
        self.choice_widgets.append((group, buttons, done))
        return card

    # --- Interactions ---------------------------------------------------------------

    def _expand_questions(self) -> None:
        self._show_all_questions = True
        self.choice_widgets = []
        self._build()
        self._update()

    def _toggle(self, group: ActionGroup, on: bool) -> None:
        (self.excluded.discard if on else self.excluded.add)(id(group))
        self._update()

    def _choose(self, group: DecisionGroup, option: Choice) -> None:
        group.choose(option)
        self._sync_choice_widgets()
        self._update()

    def _choose_all(self, groups: list[DecisionGroup], option: Choice) -> None:
        for group in groups:
            group.choose(option)
        self._sync_choice_widgets()
        self._update()

    def _sync_choice_widgets(self) -> None:
        for group, buttons, done in self.choice_widgets:
            for option, btn in buttons.items():
                btn.setChecked(group.choice is option)
            done.setVisible(group.choice is not None)

    def _totals(self) -> tuple[dict[Side, list[int]], int]:
        totals = {Side.DEVICE: [0, 0], Side.PC: [0, 0]}
        deletions = 0
        for sync in self.syncs:
            for group in sync.plan.action_groups:
                if id(group) in self.excluded or group.is_move:
                    continue
                totals[group.side][0] += len(group.actions)
                totals[group.side][1] += group.size
            for d in sync.plan.decisions:
                if d.choice in (Choice.COPY_TO_DEVICE, Choice.KEEP_BOTH):
                    totals[Side.DEVICE][0] += 1
                    totals[Side.DEVICE][1] += d.pc.size
                if d.choice in (Choice.COPY_TO_PC, Choice.KEEP_BOTH):
                    totals[Side.PC][0] += 1
                    totals[Side.PC][1] += d.dev.size
                if d.choice in (Choice.DELETE_ON_PC, Choice.DELETE_ON_DEVICE):
                    deletions += 1
        return totals, deletions

    def _update(self) -> None:
        totals, deletions = self._totals()
        groups = [g for s in self.syncs for g in s.plan.groups]
        pending = sum(1 for g in groups if g.choice is None)
        self.tile_dev.value.setText(f"{plural(totals[Side.DEVICE][0], 'fichier')} · "
                                    f"{human_size(totals[Side.DEVICE][1])}")
        self.tile_pc.value.setText(f"{plural(totals[Side.PC][0], 'fichier')} · {human_size(totals[Side.PC][1])}")
        self.tile_q.value.setText(f"{len(groups) - pending} sur {len(groups)} réglé(s)" if groups else "Aucun")

        files = totals[Side.DEVICE][0] + totals[Side.PC][0]
        size = totals[Side.DEVICE][1] + totals[Side.PC][1]
        moves = sum(len(g.actions) for s in self.syncs for g in s.plan.action_groups
                    if g.is_move and id(g) not in self.excluded)
        has_work = files > 0 or moves > 0 or deletions > 0

        parts = [f"{plural(files, 'fichier')} · {human_size(size)} à transférer"]
        if moves:
            parts.append(plural(moves, "déplacement"))
        if deletions:
            parts.append(f"{plural(deletions, 'élément')} vers la corbeille")
        self.total_label.setText(" · ".join(parts))

        device = self.ctl.config.device(self.device_id)
        forms = kind_forms(device.kind if device else None)
        space_ok, space_text = True, ""
        dev_root = self.ctl.connected.get(self.device_id)
        if dev_root is not None:
            try:
                raw_free = shutil.disk_usage(long_path(dev_root)).free
            except OSError:
                raw_free = None
            if raw_free is not None:
                if totals[Side.DEVICE][1] > 0 and raw_free - totals[Side.DEVICE][1] - SPACE_MARGIN <= 0:
                    space_ok = False
                    space_text = f"Pas assez de place {forms['on_full']} : décoche des dossiers."
                else:
                    approx = max(0, raw_free - totals[Side.DEVICE][1])
                    space_text = f"Espace libre {forms['on_full']} après synchro : environ {human_size(approx)}"

        pc_needs: dict[str, tuple[object, int]] = {}
        for sync in self.syncs:
            need = sum(g.size for g in sync.plan.action_groups
                       if g.side is Side.PC and not g.is_move and id(g) not in self.excluded)
            need += sum(d.dev.size for d in sync.plan.decisions
                        if d.choice in (Choice.COPY_TO_PC, Choice.KEEP_BOTH))
            if need <= 0:
                continue
            vkey = _volume_key(sync.pc_root)
            prev_root, prev_need = pc_needs.get(vkey, (sync.pc_root, 0))
            pc_needs[vkey] = (prev_root, prev_need + need)
        for pc_root, need in pc_needs.values():
            try:
                free = shutil.disk_usage(long_path(pc_root)).free - need - SPACE_MARGIN
            except OSError:
                continue
            if free <= 0:
                space_ok = False
                drive = os.path.splitdrive(os.path.abspath(str(pc_root)))[0].upper()
                where = f"ton PC ({drive})" if drive else "ton PC"
                space_text = f"Pas assez de place sur {where} : décoche des dossiers."
                break
        self.space_label.setText(space_text)
        busy = self.ctl.sync_worker is not None
        if busy:
            self.pending_label.setText("Une autre synchro est en cours")
        elif pending:
            self.pending_label.setText(f"Encore {plural(pending, 'choix')} à faire")
        elif not has_work:
            self.pending_label.setText("Rien de sélectionné")
        else:
            self.pending_label.setText("")
        self.pending_label.setVisible(busy or pending > 0 or not has_work)
        self.sync_btn.setEnabled(pending == 0 and space_ok and not busy and has_work)

    def _start(self) -> None:
        prepared: list[PairSync] = []
        for sync in self.syncs:
            dropped = {id(a) for g in sync.plan.action_groups if id(g) in self.excluded for a in g.actions}
            if dropped:
                filtered_plan = replace(
                    sync.plan,
                    actions=[a for a in sync.plan.actions if id(a) not in dropped],
                    action_groups=[g for g in sync.plan.action_groups if id(g) not in self.excluded],
                )
                prepared.append(replace(sync, plan=filtered_plan))
            else:
                prepared.append(sync)
        self.start.emit(self.device_id, prepared)

    def _check_device(self) -> None:
        if self.isVisible() and self.device_id not in self.ctl.connected:
            self.back.emit()  # support débranché : le plan n'a plus de sens
