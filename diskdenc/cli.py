"""Ligne de commande de disKdenc : sert à tester le moteur avant l'interface graphique.

Exemples :
    python -m diskdenc ajouter-appareil E:\\ --nom Sauvegarde --type disque
    python -m diskdenc ajouter-paire --appareil Sauvegarde --pc "C:\\Users\\moi\\Documents" --cible Documents
    python -m diskdenc plan
    python -m diskdenc synchroniser
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from ._rust import backend_info
from .config import Config, Device, default_data_dir
from .device import find_connected, read_identity, update_identity_name, write_identity
from .eject import eject as eject_drive
from .executor import ExecutionReport, NotEnoughSpace
from .fsutil import empty_trash, trash_usage
from .models import ActionKind, DecisionGroup, Mode, Side
from .state import StateStore
from .sync import PairSync, SyncError, apply, prepare
from .texte import (DECISION_TITLES, MODE_LABELS, MODIFIED_NOTES, REASON_LABELS, choice_label,
                    human_size, plural)

SENS = {"deux-sens": Mode.BOTH, "pc-vers-appareil": Mode.PC_TO_DEVICE,
        "appareil-vers-pc": Mode.DEVICE_TO_PC}
TYPES = {"disque": "disk", "carte": "card", "cle": "usb", "usb": "usb"}
TYPE_LABELS = {"disk": "disque", "card": "carte mémoire", "usb": "clé USB"}
MAX_LINES = 15  # nombre de fichiers affichés par rubrique


# --- Commandes ----------------------------------------------------------------

def cmd_appareils(args, config: Config, store: StateStore) -> int:
    if not config.devices:
        print("Aucun appareil enregistré. Commence par : ajouter-appareil <lecteur> --nom <nom>")
        return 0
    connected = find_connected(config)
    for device in config.devices:
        root = connected.get(device.id)
        state = f"branché sur {root}" if root else "non branché"
        pairs = plural(len(config.pairs_for(device.id)), "paire")
        print(f"- {device.name} ({TYPE_LABELS.get(device.kind, device.kind)}) : {state}, {pairs}")
    return 0


def cmd_ajouter_appareil(args, config: Config, store: StateStore) -> int:
    root = Path(args.racine)
    if not root.is_dir():
        raise SyncError(f"Lecteur ou dossier introuvable : {root}")
    identity = read_identity(root) or write_identity(root, args.nom, TYPES[args.type])
    device = config.add_device(identity["id"], args.nom, TYPES[args.type])
    config.save()
    print(f"Appareil « {device.name} » enregistré. Il sera reconnu même si sa lettre de lecteur change.")
    return 0


def cmd_ajouter_paire(args, config: Config, store: StateStore) -> int:
    device = _device(config, args.appareil)
    pc = Path(args.pc).expanduser().resolve()
    if not pc.is_dir():
        raise SyncError(f"Dossier du PC introuvable : {pc}")
    pair = config.add_pair(args.nom or pc.name, device.id, str(pc), args.cible, SENS[args.sens])
    config.save()
    print(f"Paire « {pair.name} » créée : {pc}  <->  {device.name}:\\{pair.device_path} "
          f"({MODE_LABELS[pair.mode]}).")
    return 0


def cmd_paires(args, config: Config, store: StateStore) -> int:
    if not config.pairs:
        print("Aucune paire de dossiers. Ajoute-en une avec : ajouter-paire")
    for device in config.devices:
        for pair in config.pairs_for(device.id):
            print(f"- {pair.name} : {pair.pc_path}  <->  {device.name}:\\{pair.device_path} "
                  f"({MODE_LABELS[pair.mode]})")
    return 0


def cmd_plan(args, config: Config, store: StateStore) -> int:
    for device, root in _targets(args, config):
        for sync in _prepare_all(device, root, config, store, read_only=True):
            print_plan(sync)
    return 0


def cmd_synchroniser(args, config: Config, store: StateStore) -> int:
    verify = config.verify and not args.sans_verification
    trash_days = int(config.settings.get("trash_days", 0))
    for device, root in _targets(args, config):
        print(f"\n=== {device.name} ({root}) ===")
        for sync in _prepare_all(device, root, config, store):
            print_plan(sync)
            if sync.plan.is_empty:
                continue
            if sync.plan.groups and not ask_decisions(sync.plan.groups):
                print("  Synchro de cette paire annulée.")
                continue
            if not confirm("\n  Lancer la synchronisation de cette paire ? (o/n) "):
                print("  Rien n'a été modifié.")
                continue
            report = apply(sync, store, device.id, verify=verify,
                           progress=show_progress, trash_days=trash_days)
            print_report(report)
    return 0


def cmd_renommer_appareil(args, config: Config, store: StateStore) -> int:
    device = _device(config, args.appareil)
    old_name = device.name
    config.rename_device(device.id, args.nom)
    config.save()
    connected = find_connected(config)
    if device.id in connected:
        update_identity_name(connected[device.id], device.name)
    print(f"Appareil « {old_name} » renommé en « {device.name} ».")
    return 0


def cmd_supprimer_appareil(args, config: Config, store: StateStore) -> int:
    device = _device(config, args.appareil)
    removed_pairs = config.remove_device(device.id)
    for pair_id in removed_pairs:
        store.forget_pair(pair_id)
    config.save()
    print(f"Appareil « {device.name} » retiré ({plural(len(removed_pairs), 'paire')} supprimée(s)). "
          "Aucun fichier n'a été effacé.")
    return 0


def cmd_supprimer_paire(args, config: Config, store: StateStore) -> int:
    wanted = args.paire.casefold()
    matches = [p for p in config.pairs if p.id == args.paire or p.name.casefold() == wanted]
    if not matches:
        raise SyncError(f"Paire introuvable : « {args.paire} ».")
    if len(matches) > 1:
        ids = ", ".join(p.id for p in matches)
        raise SyncError(f"Plusieurs paires portent ce nom. Utilise son identifiant : {ids}")
    pair = matches[0]
    config.remove_pair(pair.id)
    store.forget_pair(pair.id)
    config.save()
    print(f"Paire « {pair.name} » supprimée. Aucun fichier n'a été effacé.")
    return 0


def cmd_ejecter(args, config: Config, store: StateStore) -> int:
    device = _device(config, args.appareil)
    connected = find_connected(config)
    root = connected.get(device.id)
    if root is None:
        raise SyncError(f"L'appareil « {device.name} » n'est pas branché.")
    err = eject_drive(str(root))
    if err:
        raise SyncError(err)
    print(f"Tu peux débrancher « {device.name} » ({root}) en toute sécurité.")
    return 0


def cmd_corbeille(args, config: Config, store: StateStore) -> int:
    connected = find_connected(config)
    seen: set[str] = set()
    roots: list[tuple[str, Path]] = []
    for pair in config.pairs:
        pc = Path(pair.pc_path)
        pc_key = str(pc.resolve()).casefold() if pc.exists() else str(pc).casefold()
        if pc_key not in seen:
            seen.add(pc_key)
            roots.append((f"« {pair.name} » (PC)", pc))
        dev_mount = connected.get(pair.device_id)
        if dev_mount is not None:
            dev_root = dev_mount / pair.device_path if pair.device_path else dev_mount
            dev_key = str(dev_root).casefold()
            if dev_key not in seen:
                seen.add(dev_key)
                device = config.device(pair.device_id)
                roots.append((f"« {pair.name} » ({device.name if device else 'appareil'})", dev_root))
    non_empty = []
    for title, root in roots:
        count, size = trash_usage(root)
        if count:
            non_empty.append((title, root, count, size))
            print(f"- {title} : {plural(count, 'fichier')} ({human_size(size)})")
    if not non_empty:
        print("Toutes les corbeilles sont vides.")
        return 0
    if args.vider:
        if confirm("Vider définitivement toutes ces corbeilles ? (o/n) "):
            for title, root, _, _ in non_empty:
                empty_trash(root)
            print("Corbeilles vidées.")
    return 0


def cmd_historique(args, config: Config, store: StateStore) -> int:
    names = {p.id: p.name for p in config.pairs}
    rows = store.history(args.nombre)
    if not rows:
        print("Aucune synchronisation pour l'instant.")
    for row in rows:
        date = row["started_at"].replace("T", " ")
        print(f"- {date}  {names.get(row['pair_id'], '?'):<20} {row['status']:<11} "
              f"vers l'appareil : {row['to_device']}, vers le PC : {row['to_pc']}, "
              f"déplacés : {row['moved']}, corbeille : {row['trashed']}, erreurs : {row['errors']}")
    return 0


# --- Aides --------------------------------------------------------------------

def _device(config: Config, name: str) -> Device:
    device = config.find_device(name)
    if device is None:
        raise SyncError(f"Appareil inconnu : « {name} ». Voir la liste avec : appareils")
    return device


def _targets(args, config: Config) -> list[tuple[Device, Path]]:
    """Les appareils à traiter : celui indiqué par --racine, sinon tous ceux qui sont branchés."""
    if args.racine:
        identity = read_identity(args.racine)
        device = next((d for d in config.devices if identity and d.id == identity["id"]), None)
        if device is None:
            raise SyncError(f"Aucun appareil enregistré à cet emplacement : {args.racine}")
        return [(device, Path(args.racine))]
    connected = find_connected(config)
    targets = [(d, connected[d.id]) for d in config.devices if d.id in connected]
    if args.appareil:
        wanted = _device(config, args.appareil)
        targets = [t for t in targets if t[0].id == wanted.id]
    if not targets:
        raise SyncError("Aucun appareil enregistré n'est branché.")
    return targets


def _prepare_all(device: Device, root: Path, config: Config, store: StateStore,
                 *, read_only: bool = False) -> list[PairSync]:
    result = []
    for pair in config.pairs_for(device.id):
        overlap = config.overlapping(pair)
        if overlap is not None:
            print(f"\nPaire « {pair.name} » ignorée : déjà incluse dans « {overlap.name} ».")
            continue
        try:
            result.append(prepare(pair, root, store, config.ignore, read_only=read_only))
        except (SyncError, OSError) as exc:
            print(f"\nPaire « {pair.name} » ignorée : {exc}")
    if not config.pairs_for(device.id):
        print(f"Aucune paire de dossiers pour « {device.name} ».")
    return result


def _list(items: list[str]) -> None:
    for line in items[:MAX_LINES]:
        print(f"      {line}")
    if len(items) > MAX_LINES:
        print(f"      ... et {len(items) - MAX_LINES} autres")


def print_plan(sync: PairSync) -> None:
    plan = sync.plan
    print(f"\nPaire « {sync.pair.name} » ({MODE_LABELS[sync.pair.mode]})")
    print(f"  PC       : {sync.pc_root}")
    print(f"  Appareil : {sync.dev_root}")
    if sync.unreadable:
        print(f"  Dossiers illisibles, laissés de côté : {', '.join(sync.unreadable)}")
    if plan.is_empty:
        print("  Tout est à jour." + (f" ({plural(len(plan.ignored), 'fichier')} ignoré(s) à cause du sens choisi)"
                                      if plan.ignored else ""))
        return
    for side, title in ((Side.DEVICE, "Du PC vers l'appareil"), (Side.PC, "De l'appareil vers le PC")):
        copies = [a for a in plan.actions_to(side) if a.is_copy]
        if copies:
            size = human_size(sum(a.size for a in copies))
            print(f"  {title} : {plural(len(copies), 'fichier')} ({size})")
            _list([f"+ {a.path}  ({REASON_LABELS[a.reason]})" for a in copies])
    moves = [a for a in plan.actions if not a.is_copy]
    if moves:
        print(f"  Déplacements (sans recopie) : {len(moves)}")
        where = {ActionKind.MOVE_ON_DEVICE: "sur l'appareil", ActionKind.MOVE_ON_PC: "sur le PC"}
        _list([f"> {a.source_path} -> {a.path}  ({where[a.kind]})" for a in moves])
    if plan.ignored:
        print(f"  Ignorés à cause du sens choisi : {plural(len(plan.ignored), 'fichier')}")
    if plan.groups:
        print(f"  À décider : {plural(len(plan.groups), 'question')}")


def ask_decisions(groups: list[DecisionGroup]) -> bool:
    """Pose une question par groupe. Renvoie False si l'utilisateur abandonne."""
    for i, group in enumerate(groups, 1):
        what = (f"Dossier {group.label_path} ({plural(len(group.decisions), 'fichier')})"
                if group.folder else group.label_path)
        print(f"\n  [{i}/{len(groups)}] {DECISION_TITLES[group.kind]} : {what}")
        if group.modified:
            print(f"      {MODIFIED_NOTES[group.kind]}")
        for n, option in enumerate(group.options, 1):
            print(f"      {n}) {choice_label(group.kind, option)}")
        while True:
            try:
                answer = input("      Ton choix (numéro, ou a pour abandonner) : ").strip().lower()
            except EOFError:
                return False
            if answer == "a":
                return False
            if answer.isdigit() and 1 <= int(answer) <= len(group.options):
                group.choose(group.options[int(answer) - 1])
                break
            print("      Réponse non comprise.")
    return True


def confirm(question: str) -> bool:
    try:
        return input(question).strip().lower() in ("o", "oui", "y", "yes")
    except EOFError:
        return False


def show_progress(done: int, total: int, current: str | None) -> None:
    percent = 100 if not total else done * 100 // total
    name = (current or "terminé")[-60:]
    sys.stdout.write(f"\r  {percent:3d} %  {name:<60}")
    if current is None:
        sys.stdout.write("\n")
    sys.stdout.flush()


def print_report(report: ExecutionReport) -> None:
    print(f"  Synchro {report.status} : {report.copied_to_device} vers l'appareil, "
          f"{report.copied_to_pc} vers le PC, {report.moved} déplacés, "
          f"{report.trashed} mis à la corbeille ({human_size(report.bytes_copied)} copiés).")
    for path, reason in report.errors:
        print(f"    ! {path} : {reason}")
    if report.aborted:
        print("  L'appareil n'est plus accessible. La synchro reprendra au prochain branchement.")


# --- Point d'entrée -----------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="diskdenc", description="Synchronise tes dossiers avec tes disques.")
    parser.add_argument("--version", action="version", version=f"disKdenc {__version__} · {backend_info()}")
    parser.add_argument("--donnees", help="dossier des réglages (par défaut %%APPDATA%%\\disKdenc)")
    sub = parser.add_subparsers(dest="commande", required=True)

    p = sub.add_parser("appareils", help="liste les appareils enregistrés")
    p.set_defaults(func=cmd_appareils)

    p = sub.add_parser("ajouter-appareil", help="enregistre un disque ou une carte")
    p.add_argument("racine", help="lecteur de l'appareil, ex. E:\\")
    p.add_argument("--nom", required=True)
    p.add_argument("--type", choices=TYPES, default="disque")
    p.set_defaults(func=cmd_ajouter_appareil)

    p = sub.add_parser("ajouter-paire", help="relie un dossier du PC à un dossier de l'appareil")
    p.add_argument("--appareil", required=True)
    p.add_argument("--pc", required=True, help="dossier sur le PC")
    p.add_argument("--cible", required=True, help="dossier sur l'appareil, relatif à sa racine")
    p.add_argument("--nom")
    p.add_argument("--sens", choices=SENS, default="deux-sens")
    p.set_defaults(func=cmd_ajouter_paire)

    p = sub.add_parser("paires", help="liste les paires de dossiers")
    p.set_defaults(func=cmd_paires)

    for name, func, text in (("plan", cmd_plan, "montre ce qui changerait, sans rien modifier"),
                             ("synchroniser", cmd_synchroniser, "synchronise après ta validation")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--appareil", help="limiter à cet appareil")
        p.add_argument("--racine", help="emplacement de l'appareil s'il n'est pas détecté tout seul")
        if name == "synchroniser":
            p.add_argument("--sans-verification", action="store_true",
                           help="ne relit pas les fichiers copiés (plus rapide)")
        p.set_defaults(func=func)

    p = sub.add_parser("historique", help="liste les dernières synchros")
    p.add_argument("--nombre", type=int, default=20)
    p.set_defaults(func=cmd_historique)

    p = sub.add_parser("renommer-appareil", help="renomme un appareil enregistré")
    p.add_argument("appareil", help="nom ou identifiant actuel")
    p.add_argument("--nom", required=True, help="nouveau nom")
    p.set_defaults(func=cmd_renommer_appareil)

    p = sub.add_parser("supprimer-appareil", help="retire un appareil (sans toucher aux fichiers)")
    p.add_argument("appareil", help="nom ou identifiant")
    p.set_defaults(func=cmd_supprimer_appareil)

    p = sub.add_parser("supprimer-paire", help="retire une paire (sans toucher aux fichiers)")
    p.add_argument("paire", help="nom ou identifiant de la paire")
    p.set_defaults(func=cmd_supprimer_paire)

    p = sub.add_parser("ejecter", help="éjecte un disque USB ou une carte mémoire en sécurité")
    p.add_argument("appareil", help="nom ou identifiant")
    p.set_defaults(func=cmd_ejecter)

    p = sub.add_parser("corbeille", help="affiche (ou vide) les corbeilles de disKdenc")
    p.add_argument("--vider", action="store_true", help="vide définitivement les corbeilles après confirmation")
    p.set_defaults(func=cmd_corbeille)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    data_dir = Path(args.donnees) if args.donnees else default_data_dir()
    config = Config.load(data_dir / "config.json")
    store = StateStore(data_dir / "etat.db")
    try:
        return args.func(args, config, store)
    except (SyncError, NotEnoughSpace, ValueError) as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrompu.")
        return 130
    finally:
        store.close()
