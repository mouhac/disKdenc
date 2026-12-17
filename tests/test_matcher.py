"""Tests de la recherche de dossiers jumeaux."""
import tempfile
import unittest
from pathlib import Path

from diskdenc.matcher import find_matches, normalize


def make(root: Path, rel: str, text: str = "x") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class Jumeaux(unittest.TestCase):
    def test_noms_equivalents(self):
        self.assertEqual(normalize("Sen-Makka_Travels"), normalize("sen makka travels"))
        self.assertEqual(normalize("Téléchargements"), "telechargements")

    def test_trouve_les_jumeaux(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            disk, home = tmp / "disque", tmp / "pc"
            for rel in ("Bureau/a.txt", "Bureau/b.txt", "Projets-Web/site/index.html", "Inconnu/z.txt"):
                make(disk, rel)
            make(home / "Desktop", "a.txt")
            make(home / "Desktop", "b.txt")
            make(home / "Documents" / "projets web", "site/index.html")
            pc_roots = [home / "Desktop", home / "Documents"]
            found = {s.device_folder: s for s in find_matches(disk, ["Bureau", "Projets-Web", "Inconnu"], pc_roots)}

            self.assertEqual(Path(found["Bureau"].pc_path), home / "Desktop")
            self.assertEqual(found["Bureau"].score, 1.0)
            self.assertEqual(Path(found["Projets-Web"].pc_path), home / "Documents" / "projets web")
            self.assertTrue(found["Projets-Web"].confident)
            self.assertIsNone(found["Inconnu"].pc_path)

    def test_score_multiensemble_ne_surestime_pas_doublons(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            disk, home = tmp / "disque", tmp / "pc"
            for i in range(10):
                make(disk, f"Projets/d{i}/index.html", "x")
            make(home / "Projets", "index.html", "x")
            found = find_matches(disk, ["Projets"], [home])[0]
            self.assertEqual(found.common, 1)
            self.assertAlmostEqual(found.score, 0.1)
