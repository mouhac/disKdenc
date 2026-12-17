"""Tests de la comparaison à trois (sans toucher au disque)."""
import unittest

from diskdenc.models import (ActionKind, BaseRecord, Choice, DecisionKind, FileEntry, Mode, Reason,
                             path_key)
from diskdenc.planner import build_plan

T0 = 1_700_000_000 * 10**9


def e(path, size=10, t=0):
    """Un fichier de `size` octets modifié `t` secondes après T0."""
    return FileEntry(path, size, T0 + t * 10**9)


def files(*entries):
    return {path_key(x.path): x for x in entries}


def synced(*entries):
    """État mémorisé où chaque fichier était identique des deux côtés."""
    return {path_key(x.path): BaseRecord(x, x) for x in entries}


def summary(plan):
    return {(a.kind, a.path) for a in plan.actions}


class PremiereSynchro(unittest.TestCase):
    def test_nouveaux_fichiers_de_chaque_cote(self):
        plan = build_plan(files(e("a.txt")), files(e("b.txt")), {})
        self.assertEqual(summary(plan), {(ActionKind.COPY_TO_DEVICE, "a.txt"),
                                         (ActionKind.COPY_TO_PC, "b.txt")})
        self.assertEqual(plan.decisions, [])

    def test_fichier_identique_des_deux_cotes(self):
        plan = build_plan(files(e("a.txt")), files(e("a.txt", t=1)), {})
        self.assertTrue(plan.is_empty)

    def test_fichiers_differents_sans_historique_conflit(self):
        plan = build_plan(files(e("a.txt", 10)), files(e("a.txt", 20)), {})
        self.assertEqual([d.kind for d in plan.decisions], [DecisionKind.CONFLICT])
        self.assertEqual(plan.actions, [])


class Changements(unittest.TestCase):
    def setUp(self):
        self.a = e("docs/a.txt")
        self.base = synced(self.a)

    def test_modifie_sur_le_pc(self):
        plan = build_plan(files(e("docs/a.txt", 12, t=100)), files(self.a), self.base)
        self.assertEqual(summary(plan), {(ActionKind.COPY_TO_DEVICE, "docs/a.txt")})
        self.assertEqual(plan.actions[0].reason, Reason.MODIFIED)

    def test_modifie_sur_l_appareil(self):
        plan = build_plan(files(self.a), files(e("docs/a.txt", 12, t=100)), self.base)
        self.assertEqual(summary(plan), {(ActionKind.COPY_TO_PC, "docs/a.txt")})

    def test_modifie_des_deux_cotes(self):
        plan = build_plan(files(e("docs/a.txt", 11, t=50)), files(e("docs/a.txt", 12, t=60)), self.base)
        self.assertEqual([d.kind for d in plan.decisions], [DecisionKind.CONFLICT])
        self.assertEqual(plan.decisions[0].options,
                         [Choice.COPY_TO_DEVICE, Choice.COPY_TO_PC, Choice.KEEP_BOTH, Choice.SKIP])

    def test_modifie_pareil_des_deux_cotes(self):
        same = e("docs/a.txt", 11, t=50)
        self.assertTrue(build_plan(files(same), files(same), self.base).is_empty)

    def test_nouveau_sur_le_pc_apres_synchro(self):
        plan = build_plan(files(self.a, e("docs/b.txt", 5, t=9)), files(self.a), self.base)
        self.assertEqual(summary(plan), {(ActionKind.COPY_TO_DEVICE, "docs/b.txt")})

    def test_supprime_de_l_appareil_est_une_question(self):
        plan = build_plan(files(self.a), {}, self.base)
        self.assertEqual(plan.actions, [])
        self.assertEqual(plan.decisions[0].kind, DecisionKind.DELETED_ON_DEVICE)
        self.assertEqual(plan.decisions[0].options,
                         [Choice.COPY_TO_DEVICE, Choice.DELETE_ON_PC, Choice.SKIP])

    def test_supprime_du_pc_est_une_question(self):
        plan = build_plan({}, files(self.a), self.base)
        self.assertEqual(plan.actions, [])
        self.assertEqual(plan.decisions[0].kind, DecisionKind.DELETED_ON_PC)

    def test_supprime_d_un_cote_modifie_de_l_autre(self):
        plan = build_plan(files(e("docs/a.txt", 99, t=70)), {}, self.base)
        self.assertEqual(plan.decisions[0].kind, DecisionKind.DELETED_ON_DEVICE)
        self.assertTrue(plan.decisions[0].modified)

    def test_supprime_des_deux_cotes(self):
        self.assertTrue(build_plan({}, {}, self.base).is_empty)

    def test_tolerance_de_deux_secondes(self):
        self.assertTrue(build_plan(files(e("docs/a.txt", t=1)), files(self.a), self.base).is_empty)
        plan = build_plan(files(e("docs/a.txt", t=3)), files(self.a), self.base)
        self.assertEqual(summary(plan), {(ActionKind.COPY_TO_DEVICE, "docs/a.txt")})


class Deplacements(unittest.TestCase):
    def test_deplacement_sur_le_pc_devient_deplacement_sur_l_appareil(self):
        old = e("a/photo.jpg", 500)
        plan = build_plan(files(e("b/photo.jpg", 500)), files(old), synced(old))
        self.assertEqual(len(plan.actions), 1)
        action = plan.actions[0]
        self.assertEqual((action.kind, action.source_path, action.path),
                         (ActionKind.MOVE_ON_DEVICE, "a/photo.jpg", "b/photo.jpg"))
        self.assertEqual(plan.decisions, [])

    def test_deplacement_ambigu_pas_devine(self):
        old = e("a/x.jpg", 500)
        plan = build_plan(files(e("b/x.jpg", 500), e("c/x.jpg", 500)), files(old), synced(old))
        self.assertTrue(all(a.kind is ActionKind.COPY_TO_DEVICE for a in plan.actions))
        self.assertEqual(plan.decisions[0].kind, DecisionKind.DELETED_ON_PC)


class Regroupement(unittest.TestCase):
    def test_dossier_supprime_une_seule_question(self):
        f1, f2, f3 = e("Cours/Anglais/1.txt"), e("Cours/Anglais/2.txt"), e("Cours/Dart/x.txt")
        plan = build_plan(files(f1, f2, f3), files(f3), synced(f1, f2, f3))
        self.assertEqual(len(plan.groups), 1)
        self.assertEqual(plan.groups[0].folder, "Cours/Anglais")
        self.assertEqual(len(plan.groups[0].decisions), 2)

    def test_fichier_isole_sa_propre_question(self):
        f1, f2 = e("Cours/1.txt"), e("Cours/2.txt")
        plan = build_plan(files(f1, f2), files(f2), synced(f1, f2))
        self.assertIsNone(plan.groups[0].folder)
        self.assertEqual(plan.groups[0].label_path, "Cours/1.txt")


class RegroupementCopies(unittest.TestCase):
    def test_dossier_nouveau_et_fichiers_d_un_dossier_existant(self):
        old = e("Photos/a.jpg")
        pc = files(old, e("Photos/2026/Oct/1.jpg"), e("Photos/2026/Oct/2.jpg"),
                   e("Photos/b.jpg"), e("Photos/c.jpg"))
        plan = build_plan(pc, files(old), synced(old))
        rows = sorted((g.label_path, len(g.actions), g.new_folder) for g in plan.action_groups)
        self.assertEqual(rows, [("Photos/", 2, None), ("Photos/2026/", 2, "Photos/2026")])


class Sens(unittest.TestCase):
    def test_pc_vers_appareil_n_ecrit_jamais_sur_le_pc(self):
        plan = build_plan(files(e("pc.txt")), files(e("disque.txt")), {}, Mode.PC_TO_DEVICE)
        self.assertEqual(summary(plan), {(ActionKind.COPY_TO_DEVICE, "pc.txt")})
        self.assertEqual(plan.ignored, ["disque.txt"])

    def test_pc_vers_appareil_modif_sur_l_appareil_demande(self):
        a = e("a.txt")
        plan = build_plan(files(a), files(e("a.txt", 30, t=9)), synced(a), Mode.PC_TO_DEVICE)
        self.assertEqual(plan.actions, [])
        self.assertEqual(plan.decisions[0].options, [Choice.COPY_TO_DEVICE, Choice.SKIP])

    def test_pc_vers_appareil_suppression_ne_propose_pas_d_effacer_le_pc(self):
        a = e("a.txt")
        plan = build_plan(files(a), {}, synced(a), Mode.PC_TO_DEVICE)
        self.assertEqual(plan.decisions[0].options, [Choice.COPY_TO_DEVICE, Choice.SKIP])

    def test_appareil_vers_pc(self):
        plan = build_plan(files(e("pc.txt")), files(e("DCIM/1.jpg")), {}, Mode.DEVICE_TO_PC)
        self.assertEqual(summary(plan), {(ActionKind.COPY_TO_PC, "DCIM/1.jpg")})
        self.assertEqual(plan.ignored, ["pc.txt"])


if __name__ == "__main__":
    unittest.main()
