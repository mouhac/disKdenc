"""Tests de bout en bout sur de vrais dossiers temporaires."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from diskdenc import executor, fsutil
from diskdenc.config import Config, Pair
from diskdenc.device import read_identity, write_identity
from diskdenc.executor import NotEnoughSpace, execute
from diskdenc.models import ActionKind, Choice, DecisionKind, Mode
from diskdenc.scanner import DEFAULT_IGNORES
from diskdenc.state import StateStore
from diskdenc.sync import SyncError, apply, prepare

T0 = 1_700_000_000


class SyncTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.pc = root / "pc"
        self.disk = root / "disque"
        self.pc.mkdir()
        self.disk.mkdir()
        self.dev = self.disk / "Sauvegarde"
        self.store = StateStore(root / "etat.db")
        self.pair = Pair("p1", "Test", "dev1", str(self.pc), "Sauvegarde", Mode.BOTH)
        self.clock = 0

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def write(self, root, rel, text):
        path = fsutil.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        self.clock += 10  # chaque écriture est 10 s plus récente que la précédente
        os.utime(path, (T0 + self.clock, T0 + self.clock))

    def read(self, root, rel):
        with open(fsutil.join(root, rel), encoding="utf-8") as f:
            return f.read()

    def exists(self, root, rel):
        return os.path.exists(fsutil.join(root, rel))

    def prepare(self):
        return prepare(self.pair, self.disk, self.store, DEFAULT_IGNORES)

    def sync(self, choice=None):
        """Prépare, répond `choice` à toutes les questions, puis applique."""
        sync = self.prepare()
        for group in sync.plan.groups:
            group.choose(choice)
        return sync, apply(sync, self.store, "dev1")

    def trash_files(self, root):
        trash = Path(root) / ".diskdenc" / "corbeille"
        return sorted(p.relative_to(trash).as_posix().split("/", 1)[1]
                      for p in trash.rglob("*") if p.is_file()) if trash.exists() else []


class Synchronisation(SyncTestCase):
    def test_premiere_synchro_puis_tout_est_a_jour(self):
        self.write(self.pc, "a.txt", "A")
        self.write(self.pc, "docs/b.txt", "B")
        self.write(self.dev, "c.txt", "C")
        _, report = self.sync()
        self.assertEqual((report.copied_to_device, report.copied_to_pc, report.status), (2, 1, "réussie"))
        self.assertEqual(self.read(self.dev, "docs/b.txt"), "B")
        self.assertEqual(self.read(self.pc, "c.txt"), "C")
        self.assertTrue(self.prepare().plan.is_empty)

    def test_seuls_les_nouveaux_fichiers_sont_copies(self):
        self.write(self.pc, "a.txt", "A")
        self.sync()
        self.write(self.pc, "docs/nouveau.txt", "N")
        sync, report = self.sync()
        self.assertEqual([a.path for a in sync.plan.actions], ["docs/nouveau.txt"])
        self.assertEqual(report.copied_to_device, 1)
        self.assertEqual(self.read(self.dev, "docs/nouveau.txt"), "N")

    def test_modification_sur_l_appareil_ramenee_sur_le_pc(self):
        self.write(self.pc, "a.txt", "v1")
        self.sync()
        self.write(self.dev, "a.txt", "version 2")
        self.sync()
        self.assertEqual(self.read(self.pc, "a.txt"), "version 2")

    def test_fichiers_ignores(self):
        self.write(self.pc, "Thumbs.db", "x")
        self.write(self.pc, "photo.jpg", "x")
        self.sync()
        self.assertFalse(self.exists(self.dev, "Thumbs.db"))
        self.assertTrue(self.exists(self.dev, "photo.jpg"))

    def test_chemin_tres_long(self):
        rel = "/".join(f"sous-dossier-numero-{i:02d}-avec-un-nom-long" for i in range(8)) + "/fichier.txt"
        self.assertGreater(len(str(self.pc)) + len(rel), 300)
        self.write(self.pc, rel, "loin")
        _, report = self.sync()
        self.assertEqual(report.errors, [])
        self.assertEqual(self.read(self.dev, rel), "loin")


class Suppressions(SyncTestCase):
    def setUp(self):
        super().setUp()
        self.write(self.pc, "Cours/Anglais/1.txt", "1")
        self.write(self.pc, "Cours/Anglais/2.txt", "2")
        self.write(self.pc, "Cours/Dart/x.txt", "x")
        self.sync()

    def remove(self, root, rel):
        os.remove(fsutil.join(root, rel))

    def test_suppression_jamais_automatique(self):
        self.remove(self.dev, "Cours/Dart/x.txt")
        sync = self.prepare()
        self.assertEqual(sync.plan.actions, [])
        self.assertEqual(sync.plan.groups[0].kind, DecisionKind.DELETED_ON_DEVICE)

    def test_recopier_sur_l_appareil(self):
        self.remove(self.dev, "Cours/Dart/x.txt")
        self.sync(Choice.COPY_TO_DEVICE)
        self.assertEqual(self.read(self.dev, "Cours/Dart/x.txt"), "x")
        self.assertTrue(self.prepare().plan.is_empty)

    def test_ne_rien_faire_redemande_la_prochaine_fois(self):
        self.remove(self.dev, "Cours/Dart/x.txt")
        self.sync(Choice.SKIP)
        self.assertEqual(len(self.prepare().plan.groups), 1)

    def test_supprimer_du_pc_va_dans_la_corbeille(self):
        self.remove(self.dev, "Cours/Dart/x.txt")
        _, report = self.sync(Choice.DELETE_ON_PC)
        self.assertEqual(report.trashed, 1)
        self.assertFalse(self.exists(self.pc, "Cours/Dart/x.txt"))
        self.assertEqual(self.trash_files(self.pc), ["Cours/Dart/x.txt"])
        self.assertTrue(self.prepare().plan.is_empty)
        self.assertEqual(fsutil.trash_usage(self.pc), (1, 1))
        fsutil.empty_trash(self.pc)
        self.assertEqual(fsutil.trash_usage(self.pc), (0, 0))

    def test_dossier_entier_une_seule_question(self):
        self.remove(self.dev, "Cours/Anglais/1.txt")
        self.remove(self.dev, "Cours/Anglais/2.txt")
        os.rmdir(fsutil.join(self.dev, "Cours/Anglais"))
        groups = self.prepare().plan.groups
        self.assertEqual([(g.folder, len(g.decisions)) for g in groups], [("Cours/Anglais", 2)])

    def test_supprime_du_pc_retire_de_l_appareil(self):
        self.remove(self.pc, "Cours/Dart/x.txt")
        self.sync(Choice.DELETE_ON_DEVICE)
        self.assertFalse(self.exists(self.dev, "Cours/Dart/x.txt"))
        self.assertEqual(self.trash_files(self.dev), ["Cours/Dart/x.txt"])


class Conflits(SyncTestCase):
    def setUp(self):
        super().setUp()
        self.write(self.pc, "budget.txt", "v1")
        self.sync()
        self.write(self.pc, "budget.txt", "version PC")
        self.write(self.dev, "budget.txt", "version disque !")

    def test_garder_les_deux(self):
        self.sync(Choice.KEEP_BOTH)
        for root in (self.pc, self.dev):
            self.assertEqual(self.read(root, "budget.txt"), "version PC")
            self.assertEqual(self.read(root, "budget (version appareil).txt"), "version disque !")
        self.assertTrue(self.prepare().plan.is_empty)

    def test_garder_la_version_du_pc_met_l_autre_a_la_corbeille(self):
        self.sync(Choice.COPY_TO_DEVICE)
        self.assertEqual(self.read(self.dev, "budget.txt"), "version PC")
        self.assertEqual(self.trash_files(self.dev), ["budget.txt"])


class Deplacements(SyncTestCase):
    def test_deplacement_sans_recopie(self):
        self.write(self.pc, "a/photo.jpg", "image")
        self.sync()
        os.makedirs(self.pc / "b")
        os.rename(self.pc / "a" / "photo.jpg", self.pc / "b" / "photo.jpg")
        sync, report = self.sync()
        self.assertEqual([a.kind for a in sync.plan.actions], [ActionKind.MOVE_ON_DEVICE])
        self.assertEqual((report.moved, report.copied_to_device), (1, 0))
        self.assertTrue(self.exists(self.dev, "b/photo.jpg"))
        self.assertFalse(self.exists(self.dev, "a"))  # dossier devenu vide retiré
        self.assertTrue(self.prepare().plan.is_empty)

    def test_faux_deplacement_contenu_different_refuse(self):
        self.write(self.pc, "a.txt", "0123456789")
        self.sync()
        st = os.stat(fsutil.join(self.pc, "a.txt"))
        os.remove(fsutil.join(self.pc, "a.txt"))
        # Même taille et même date que l'ancien fichier, mais contenu différent !
        b_path = fsutil.join(self.pc, "b.txt")
        with open(b_path, "w", encoding="utf-8") as f:
            f.write("abcdefghij")
        os.utime(b_path, ns=(st.st_atime_ns, st.st_mtime_ns))
        sync = self.prepare()
        self.assertEqual([(a.kind, a.path) for a in sync.plan.actions],
                         [(ActionKind.COPY_TO_DEVICE, "b.txt")])
        self.assertEqual([d.kind for d in sync.plan.decisions], [DecisionKind.DELETED_ON_PC])

    def test_deplacements_en_chaine_et_echange(self):
        from diskdenc.models import Action, Plan, Reason
        self.write(self.dev, "a.txt", "contenu-A")
        self.write(self.dev, "b.txt", "contenu-BB")
        plan = Plan(actions=[
            Action(ActionKind.MOVE_ON_DEVICE, "b.txt", 9, Reason.MOVED, "a.txt"),
            Action(ActionKind.MOVE_ON_DEVICE, "a.txt", 10, Reason.MOVED, "b.txt"),
        ])
        report = execute(plan, self.pc, self.dev)
        self.assertEqual(report.errors, [])
        self.assertEqual(report.moved, 2)
        self.assertEqual(self.read(self.dev, "a.txt"), "contenu-BB")
        self.assertEqual(self.read(self.dev, "b.txt"), "contenu-A")

    def test_deplacement_en_chaine_a_vers_b_vers_c(self):
        from diskdenc.models import Action, Plan, Reason
        self.write(self.dev, "a.txt", "AAA")
        self.write(self.dev, "b.txt", "BBBB")
        # Même si a->b est listé avant b->c (ordre alphabétique), b->c doit passer en premier.
        plan = Plan(actions=[
            Action(ActionKind.MOVE_ON_DEVICE, "b.txt", 3, Reason.MOVED, "a.txt"),
            Action(ActionKind.MOVE_ON_DEVICE, "c.txt", 4, Reason.MOVED, "b.txt"),
        ])
        report = execute(plan, self.pc, self.dev)
        self.assertEqual(report.errors, [])
        self.assertEqual(report.moved, 2)
        self.assertEqual(self.read(self.dev, "b.txt"), "AAA")
        self.assertEqual(self.read(self.dev, "c.txt"), "BBBB")
        self.assertFalse(self.exists(self.dev, "a.txt"))


class Securite(SyncTestCase):
    def test_sens_unique_ne_touche_jamais_le_pc(self):
        self.pair.mode = Mode.PC_TO_DEVICE
        self.write(self.pc, "a.txt", "A")
        self.write(self.dev, "seulement-sur-le-disque.txt", "D")
        self.sync()
        self.assertTrue(self.exists(self.dev, "a.txt"))
        self.assertFalse(self.exists(self.pc, "seulement-sur-le-disque.txt"))
        self.assertEqual(self.prepare().plan.ignored, ["seulement-sur-le-disque.txt"])

    def test_dossier_de_l_appareil_disparu_ne_vaut_pas_suppression(self):
        self.write(self.pc, "a.txt", "A")
        self.sync()
        os.rename(self.dev, self.disk / "renomme")
        with self.assertRaises(SyncError):
            self.prepare()

    def test_questions_sans_reponse_bloquent(self):
        self.write(self.pc, "a.txt", "A")
        self.sync()
        os.remove(self.dev / "a.txt")
        sync = self.prepare()
        with self.assertRaises(ValueError):
            execute(sync.plan, sync.pc_root, sync.dev_root)

    def test_pas_assez_de_place(self):
        self.write(self.pc, "a.txt", "A" * 1000)
        sync = self.prepare()
        with mock.patch.object(executor.shutil, "disk_usage", return_value=mock.Mock(free=10)):
            with self.assertRaises(NotEnoughSpace):
                apply(sync, self.store, "dev1")
        self.assertFalse(self.exists(self.dev, "a.txt"))

    def test_copie_ratee_ne_laisse_rien_de_casse(self):
        self.write(self.pc, "a.txt", "A")
        sync = self.prepare()
        hashes = iter(["un", "autre"])
        with mock.patch.object(fsutil, "file_hash", side_effect=lambda _: next(hashes)):
            report = apply(sync, self.store, "dev1")
        self.assertEqual(len(report.errors), 1)
        self.assertEqual(report.status, "partielle")
        self.assertEqual(os.listdir(self.dev), [])  # ni fichier, ni copie provisoire
        self.assertEqual(len(self.prepare().plan.actions), 1)  # sera retenté

    def test_remplacement_fichier_lecture_seule_va_a_la_corbeille(self):
        import stat
        self.write(self.pc, "ro.txt", "v1")
        self.sync()
        dev_file = fsutil.join(self.dev, "ro.txt")
        os.chmod(dev_file, stat.S_IREAD)
        self.write(self.pc, "ro.txt", "v2-modifie")
        _, report = self.sync()
        self.assertEqual(report.errors, [])
        self.assertEqual(self.read(self.dev, "ro.txt"), "v2-modifie")
        self.assertEqual(self.trash_files(self.dev), ["ro.txt"])

    def test_decalage_heure_ete_fat32_contenu_identique(self):
        self.write(self.pc, "photo.jpg", "donnees-photo")
        self.sync()
        dev_file = fsutil.join(self.dev, "photo.jpg")
        st = os.stat(dev_file)
        # Décale de +3600 s (changement d'heure FAT32) sans changer le contenu
        os.utime(dev_file, ns=(st.st_atime_ns, st.st_mtime_ns + 3600 * 10**9))
        self.assertTrue(self.prepare().plan.is_empty)

    def test_plan_lecture_seule_ne_cree_pas_de_dossier(self):
        fresh = Pair("p2", "Neuf", "dev1", str(self.pc), "NouveauDossier", Mode.BOTH)
        self.write(self.pc, "x.txt", "hello")
        sync = prepare(fresh, self.disk, self.store, DEFAULT_IGNORES, read_only=True)
        self.assertFalse((self.disk / "NouveauDossier").exists())
        self.assertEqual(len(sync.plan.actions), 1)

    def test_progression_et_arret_en_cours_de_copie(self):
        self.write(self.pc, "gros.bin", "Z" * (2 * 1024 * 1024))
        sync = self.prepare()
        seen = []
        calls = 0

        def stop_after_first_chunk():
            nonlocal calls
            calls += 1
            return calls > 2

        report = apply(sync, self.store, "dev1",
                       progress=lambda done, total, path: seen.append((done, total, path)),
                       should_stop=stop_after_first_chunk)
        self.assertTrue(report.cancelled)
        self.assertEqual(os.listdir(self.dev), [])
        self.assertTrue(any(done > 0 for done, _, _ in seen))


class PlanPerime(SyncTestCase):
    def test_fichier_modifie_apres_l_analyse_jamais_ecrase(self):
        self.write(self.pc, "rapport.txt", "v1")
        self.sync()
        self.write(self.dev, "rapport.txt", "version disque")
        sync = self.prepare()  # le plan propose : disque -> PC
        self.write(self.pc, "rapport.txt", "modifié sur le PC pendant que le plan attendait")
        report = apply(sync, self.store, "dev1")
        self.assertEqual(len(report.errors), 1)
        self.assertEqual(self.read(self.pc, "rapport.txt"), "modifié sur le PC pendant que le plan attendait")
        self.assertEqual(self.prepare().plan.decisions[0].kind, DecisionKind.CONFLICT)  # reposé en question

    def test_version_remplacee_va_a_la_corbeille(self):
        self.write(self.pc, "a.txt", "v1")
        self.sync()
        self.write(self.pc, "a.txt", "version 2")
        self.sync()
        self.assertEqual(self.read(self.dev, "a.txt"), "version 2")
        self.assertEqual(self.trash_files(self.dev), ["a.txt"])


class PremiereSynchroIntelligente(SyncTestCase):
    def test_meme_contenu_dates_differentes_pas_de_conflit(self):
        self.write(self.pc, "a.txt", "pareil")
        self.write(self.dev, "a.txt", "pareil")  # 10 s plus tard : dates différentes
        self.assertTrue(self.prepare().plan.is_empty)
        self.assertEqual(len(self.store.load_base("p1")), 1)  # mémorisé : plus besoin de recomparer
        self.assertTrue(self.prepare().plan.is_empty)

    def test_contenu_different_reste_un_conflit(self):
        self.write(self.pc, "a.txt", "AAAA")
        self.write(self.dev, "a.txt", "BBBB")
        self.assertEqual([d.kind for d in self.prepare().plan.decisions], [DecisionKind.CONFLICT])


class Exclusions(SyncTestCase):
    def test_sous_dossier_exclu_jamais_touche(self):
        self.pair.exclude = ["Projets/cache"]
        self.write(self.pc, "Projets/a.txt", "A")
        self.write(self.pc, "Projets/cache/gros.bin", "X")
        self.sync()
        self.assertTrue(self.exists(self.dev, "Projets/a.txt"))
        self.assertFalse(self.exists(self.dev, "Projets/cache"))
        self.write(self.dev, "Projets/cache/autre.bin", "Y")
        self.assertTrue(self.prepare().plan.is_empty)


class NettoyageCorbeille(unittest.TestCase):
    def test_vide_seulement_les_vieux_passages(self):
        from datetime import datetime
        with tempfile.TemporaryDirectory() as tmp:
            trash = Path(tmp) / ".diskdenc" / "corbeille"
            for name in ("2026-01-01_120000", "2026-10-28_120000", "autre-dossier"):
                (trash / name).mkdir(parents=True)
                (trash / name / "f.txt").write_text("x")
            removed = fsutil.purge_trash(tmp, 30, now=datetime(2026, 10, 29))
            self.assertEqual(removed, 1)
            self.assertEqual(sorted(p.name for p in trash.iterdir()), ["2026-10-28_120000", "autre-dossier"])


class AppareilsEtReglages(unittest.TestCase):
    def test_identite_et_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            identity = write_identity(root, "Sauvegarde", "disk")
            self.assertEqual(read_identity(root)["id"], identity["id"])

            config = Config.load(root / "config.json")
            device = config.add_device(identity["id"], "Sauvegarde", "disk")
            docs = str(root / "Docs")
            autre = str(root / "Autre")
            docs_factures = str(root / "Docs" / "Factures")
            docs2 = str(root / "Docs2")
            config.add_pair("Docs", device.id, docs, "\\Sauvegarde\\Documents\\", Mode.PC_TO_DEVICE)
            config.save()
            again = Config.load(root / "config.json")
            self.assertEqual(again.find_device("sauvegarde").id, identity["id"])
            self.assertEqual(again.pairs[0].device_path, "Sauvegarde/Documents")
            self.assertIs(again.pairs[0].mode, Mode.PC_TO_DEVICE)
            with self.assertRaises(ValueError):
                again.add_pair("Doublon", device.id, autre, "Sauvegarde/Documents")
            with self.assertRaises(ValueError):  # dossier du PC à l'intérieur d'une paire existante
                again.add_pair("Imbriqué", device.id, docs_factures, "Factures")
            with self.assertRaises(ValueError):  # dossier de l'appareil à l'intérieur d'une paire existante
                again.add_pair("Imbriqué", device.id, autre, "Sauvegarde/Documents/Factures")
            # Le sens arrive parfois en texte (« both ») depuis l'interface : la paire doit rester enregistrable
            voisin = again.add_pair("Voisin", device.id, docs2, "Sauvegarde/Documents2", "both")
            self.assertIs(voisin.mode, Mode.BOTH)
            again.save()
            # Réglages anciens avec une paire imbriquée : la plus intérieure est repérée
            outer = again.pairs[0]
            inner = Pair("old", "Factures", device.id, docs_factures, "Factures")
            again.pairs.append(inner)
            self.assertIs(again.overlapping(inner), outer)
            self.assertIsNone(again.overlapping(outer))

            # Renommer et supprimer un appareil
            again.rename_device(device.id, "Mon Disque")
            self.assertEqual(again.device(device.id).name, "Mon Disque")
            removed_pairs = again.remove_device(device.id)
            self.assertEqual(len(removed_pairs), 3)
            self.assertEqual(again.devices, [])
            self.assertEqual(again.pairs, [])

            # Reprise propre sur config.json corrompu
            corrupt = root / "corrupt.json"
            corrupt.write_text("{pas du json", encoding="utf-8")
            recovered = Config.load(corrupt)
            self.assertEqual(recovered.devices, [])
            self.assertTrue(corrupt.with_suffix(".corrompu.json").exists())


if __name__ == "__main__":
    unittest.main()
