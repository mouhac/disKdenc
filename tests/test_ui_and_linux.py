"""Tests des textes adaptés aux supports, du formatage, des aides Linux et du rendu des écrans UI."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from diskdenc import autostart, device, texte
from diskdenc.config import Device
from diskdenc.models import Choice, DecisionKind, Mode


class TextesEtFormatage(unittest.TestCase):
    def test_formatage_milliers_et_pluriel(self):
        self.assertEqual(texte.fmt_int(137134), "137\u00a0134")
        self.assertEqual(texte.plural(137134, "fichier"), "137\u00a0134 fichiers")
        self.assertEqual(texte.plural(1, "fichier"), "1 fichier")

    def test_libelles_adaptes_au_type_de_support(self):
        self.assertEqual(
            texte.choice_label(DecisionKind.DELETED_ON_DEVICE, Choice.COPY_TO_DEVICE, "disk"),
            "Recopier sur le disque",
        )
        self.assertEqual(
            texte.choice_label(DecisionKind.DELETED_ON_DEVICE, Choice.COPY_TO_DEVICE, "card"),
            "Recopier sur la carte",
        )
        self.assertEqual(
            texte.choice_label(DecisionKind.DELETED_ON_DEVICE, Choice.COPY_TO_DEVICE, "usb"),
            "Recopier sur la clé USB",
        )
        self.assertEqual(
            texte.choice_label(DecisionKind.CONFLICT, Choice.COPY_TO_PC, "card"),
            "Garder celle de la carte",
        )

    def test_decodage_montage_linux(self):
        self.assertEqual(
            device._unescape_mount_path(r"/media/mouha/Disque\040externe\040Perso"),
            "/media/mouha/Disque externe Perso",
        )


class LinuxAutostart(unittest.TestCase):
    def test_xdg_autostart_linux(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}), \
                 mock.patch.object(autostart, "IS_WINDOWS", False), \
                 mock.patch.object(autostart, "IS_LINUX", True), \
                 mock.patch.object(autostart, "SUPPORTED", True):
                self.assertFalse(autostart.is_enabled())
                autostart.enable("/usr/bin/diskdenc --tray")
                self.assertTrue(autostart.is_enabled())
                self.assertEqual(autostart.registered_command(), "/usr/bin/diskdenc --tray")
                desktop = Path(tmp) / "autostart" / "diskdenc.desktop"
                self.assertTrue(desktop.is_file())
                self.assertIn("Icon=diskdenc", desktop.read_text(encoding="utf-8"))
                autostart.disable()
                self.assertFalse(autostart.is_enabled())


class InterfaceGraphique(unittest.TestCase):
    def test_construction_complete_et_logo(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from diskdenc.ui import common, icons, theme
        from diskdenc.ui.app import MainWindow
        from diskdenc.ui.controller import Controller

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            theme.apply_theme(app, "light", cache_dir=data / "cache")
            ctl = Controller(data)
            win = MainWindow(ctl)
            try:
                for page_key in ("home", "device", "folders", "history", "settings"):
                    win.show_page(page_key)
                self.assertFalse(icons.app_logo_pixmap(48).isNull())
                self.assertFalse(icons.app_icon().isNull())
                disk = Device("d1", "Disque externe Perso", "disk")
                card = Device("d2", "carte m", "card")
                usb = Device("d3", "Cours", "usb")
                self.assertIn("disque externe", common.send_label(12, disk))
                self.assertIn("carte mémoire", common.send_label(12, card))
                self.assertIn("clé USB", common.send_label(12, usb))
                self.assertIn("PC ⇄ Cours", common.mode_label_for(Mode.BOTH, usb))
                svg_bytes = icons.illustration(True, kind="card", device_name="carte m", to_device=True, to_pc=False)
                self.assertIn(b"carte m", svg_bytes)
            finally:
                win.close()
                ctl.shutdown()


if __name__ == "__main__":
    unittest.main()
