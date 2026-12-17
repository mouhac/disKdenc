"""Lancement de disKdenc à l'ouverture de session (Windows : registre HKCU ; Linux : XDG autostart)."""
from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "disKdenc"
IS_WINDOWS = os.name == "nt"
IS_LINUX = sys.platform.startswith("linux")
SUPPORTED = IS_WINDOWS or IS_LINUX


def _linux_desktop_path() -> Path:
    config_home = os.environ.get("XDG_CONFIG_HOME")
    base = Path(config_home) if config_home else (Path.home() / ".config")
    return base / "autostart" / "diskdenc.desktop"


def launch_parts() -> list[str]:
    """Programme (et script) qui lancent disKdenc, en version packagée ou depuis les sources."""
    if getattr(sys, "frozen", False):  # version packagée (.exe Windows ou binaire Linux)
        return [sys.executable]
    exe = Path(sys.executable)
    if IS_WINDOWS:
        pythonw = exe.with_name("pythonw.exe")  # pas de fenêtre noire
        return [str(pythonw if pythonw.exists() else exe),
                str(Path(__file__).resolve().parent.parent / "disKdenc.pyw")]
    return [str(exe), "-m", "diskdenc.ui"]


def launch_command(tray: bool = True) -> str:
    """Commande qui lance disKdenc ; --tray le démarre discrètement en arrière-plan."""
    parts = [*launch_parts(), "--tray"] if tray else launch_parts()
    if IS_WINDOWS:
        return " ".join(f'"{p}"' if p != "--tray" else p for p in parts)
    return " ".join(shlex.quote(p) for p in parts)


def registered_command(key_path: str = RUN_KEY) -> str | None:
    if IS_WINDOWS:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                value, _ = winreg.QueryValueEx(key, VALUE_NAME)
                return value
        except OSError:
            return None
    if IS_LINUX:
        desktop = _linux_desktop_path()
        if not desktop.is_file():
            return None
        try:
            for line in desktop.read_text(encoding="utf-8").splitlines():
                if line.startswith("Exec="):
                    return line[5:].strip()
        except OSError:
            return None
    return None


def is_enabled(key_path: str = RUN_KEY) -> bool:
    return registered_command(key_path) is not None


def enable(command: str | None = None, key_path: str = RUN_KEY) -> None:
    if not SUPPORTED:
        raise OSError("Le lancement automatique n'est disponible que sous Windows et Linux.")
    cmd = command or launch_command()
    if IS_WINDOWS:
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, cmd)
        return
    if IS_LINUX:
        desktop = _linux_desktop_path()
        desktop.parent.mkdir(parents=True, exist_ok=True)
        content = (
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Version=1.0\n"
            "Name=disKdenc\n"
            "Comment=Synchronise tes dossiers avec tes disques externes et cartes mémoire\n"
            f"Exec={cmd}\n"
            "Icon=diskdenc\n"
            "Terminal=false\n"
            "Categories=Utility;FileTools;\n"
            "X-GNOME-Autostart-enabled=true\n"
        )
        desktop.write_text(content, encoding="utf-8")


def disable(key_path: str = RUN_KEY) -> None:
    if IS_WINDOWS:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, VALUE_NAME)
        except FileNotFoundError:
            pass
    elif IS_LINUX:
        desktop = _linux_desktop_path()
        try:
            desktop.unlink()
        except FileNotFoundError:
            pass
