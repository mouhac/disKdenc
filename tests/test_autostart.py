"""Tests du lancement automatique (avec repli simulé si le registre est restreint)."""
import unittest
from pathlib import Path
from unittest import mock

from diskdenc import autostart

TEST_KEY = r"Software\disKdenc-tests\Run"


class _FakeWinreg:
    HKEY_CURRENT_USER = object()
    REG_SZ = 1
    KEY_SET_VALUE = 2

    def __init__(self):
        self.data: dict[tuple[str, str], str] = {}

    class _Key:
        def __init__(self, store, path):
            self.store, self.path = store, path

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    def CreateKey(self, _hive, path):
        return self._Key(self.data, path)

    def OpenKey(self, _hive, path, *_):
        return self._Key(self.data, path)

    def SetValueEx(self, key, name, _res, _kind, value):
        key.store[(key.path, name)] = value

    def QueryValueEx(self, key, name):
        if (key.path, name) not in key.store:
            raise FileNotFoundError(name)
        return key.store[(key.path, name)], self.REG_SZ

    def DeleteValue(self, key, name):
        if (key.path, name) not in key.store:
            raise FileNotFoundError(name)
        del key.store[(key.path, name)]


@unittest.skipUnless(autostart.IS_WINDOWS, "Windows uniquement")
class LancementAutomatique(unittest.TestCase):
    def tearDown(self):
        import winreg
        try:
            autostart.disable(TEST_KEY)
        except OSError:
            pass
        for key in (TEST_KEY, r"Software\disKdenc-tests"):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
            except OSError:
                pass

    def test_activer_puis_desactiver(self):
        fake = _FakeWinreg()
        with mock.patch.dict("sys.modules", {"winreg": fake}):
            self.assertFalse(autostart.is_enabled(TEST_KEY))
            autostart.enable("\"C:\\app.exe\" --tray", TEST_KEY)
            self.assertTrue(autostart.is_enabled(TEST_KEY))
            self.assertEqual(autostart.registered_command(TEST_KEY), "\"C:\\app.exe\" --tray")
            autostart.disable(TEST_KEY)
            self.assertFalse(autostart.is_enabled(TEST_KEY))
            autostart.disable(TEST_KEY)  # désactiver deux fois ne pose pas de problème

    def test_commande_pointe_sur_le_lanceur(self):
        command = autostart.launch_command()
        self.assertTrue(command.endswith(" --tray"))
        launcher = Path(command.split('"')[3])
        self.assertEqual(launcher.name, "disKdenc.pyw")
        self.assertTrue(launcher.exists())
