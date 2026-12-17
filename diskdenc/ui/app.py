"""Fenêtre principale de disKdenc : menu latéral et écrans.

Lancement :  python -m diskdenc.ui   (ajouter --tray pour démarrer caché près de l'horloge)
Variables utiles pour les essais :
    DISKDENC_DATA         dossier des réglages (par défaut %APPDATA%\\disKdenc ou ~/.config/diskdenc)
    DISKDENC_EXTRA_ROOTS  dossiers à traiter comme des appareils branchés (séparés par ; ou :)
"""
from __future__ import annotations

import hashlib
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QProcess, Qt, QThread
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (QApplication, QButtonGroup, QDialog, QHBoxLayout, QMainWindow,
                               QMessageBox, QStackedWidget, QSystemTrayIcon, QVBoxLayout, QWidget)

from .. import __version__, autostart
from ..config import default_data_dir
from . import icons, theme
from .common import device_ref
from .controller import Controller
from .dialogs import AddDeviceDialog, PairDialog
from .pages.device import DevicePage
from .pages.folders import FoldersPage
from .pages.history import HistoryPage
from .pages.home import HomePage, sidebar_device_row
from .pages.plan import PlanPage
from .pages.progress import ProgressPage
from .pages.settings import SettingsPage
from .tray import Tray
from .widgets import button, clear_layout, label

NAV = [("home", "Accueil", "home"), ("device", "Contenu du disque", "hdd"),
       ("folders", "Mes dossiers", "folder"), ("history", "Historique", "clock"),
       ("settings", "Paramètres", "sliders")]


class Sidebar(QWidget):
    def __init__(self, ctl: Controller, on_navigate, on_select_device):
        super().__init__()
        self.ctl = ctl
        self._on_select_device = on_select_device
        self.setObjectName("sidebar")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedWidth(248)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 22, 16, 18)
        lay.setSpacing(24)

        brand = QHBoxLayout()
        brand.setSpacing(12)
        logo = label()
        logo.setPixmap(icons.app_logo_pixmap(42))
        logo.setFixedSize(42, 42)
        brand.addWidget(logo, 0, Qt.AlignVCenter)
        names = QVBoxLayout()
        names.setSpacing(1)
        title = label("disKdenc")
        title.setStyleSheet("font-size: 18px; font-weight: 800;")
        names.addWidget(title)
        names.addWidget(label("Synchro de dossiers", "small"))
        brand.addLayout(names, 1)
        lay.addLayout(brand)

        nav = QVBoxLayout()
        nav.setSpacing(4)
        self.buttons = {}
        group = QButtonGroup(self)
        for key, text, icon_name in NAV:
            btn = button("  " + text, "nav", icon_name, theme.TEXT2, 20)
            btn.setCheckable(True)
            btn.clicked.connect(lambda _=False, k=key: on_navigate(k))
            group.addButton(btn)
            nav.addWidget(btn)
            self.buttons[key] = btn
        lay.addLayout(nav)
        lay.addStretch()

        self.devices = QWidget()
        self.devices.setObjectName("softbox")
        self.devices.setAttribute(Qt.WA_StyledBackground, True)
        self.devices.setStyleSheet(f"QWidget#softbox {{ background: {theme.SOFT}; border-radius: 16px; }}")
        self.devices_lay = QVBoxLayout(self.devices)
        self.devices_lay.setContentsMargins(14, 14, 14, 14)
        self.devices_lay.setSpacing(8)
        lay.addWidget(self.devices)
        ctl.devices_changed.connect(self.refresh)
        ctl.config_changed.connect(self.refresh)
        self.refresh()

    def set_current(self, key: str) -> None:
        self.buttons[key].setChecked(True)
        icon_map = {n[0]: n[2] for n in NAV}
        for k, btn in self.buttons.items():
            btn.setIcon(icons.icon(icon_map[k], theme.BLUE_DARK if k == key else theme.TEXT2, 20))

    def refresh(self) -> None:
        clear_layout(self.devices_lay)
        self.devices_lay.addWidget(label("MES SUPPORTS", "eyebrow"))
        if not self.ctl.config.devices:
            self.devices_lay.addWidget(label("Aucun pour l'instant", "small"))
        for device in self.ctl.config.devices:
            root = self.ctl.connected.get(device.id)
            row = sidebar_device_row(
                device.name,
                root is not None,
                root,
                selected=device.id == self.ctl.current_device_id and root is not None,
                on_click=(lambda d=device.id: self._on_select_device(d)) if root is not None else None,
            )
            self.devices_lay.addWidget(row)


class MainWindow(QMainWindow):
    def __init__(self, ctl: Controller):
        super().__init__()
        self.ctl = ctl
        self.tray: Tray | None = None
        self._quitting = False
        self.setWindowTitle("disKdenc")
        self.setWindowIcon(icons.app_icon())
        self.resize(1240, 820)
        self.setMinimumSize(980, 640)

        central = QWidget()
        lay = QHBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.sidebar = Sidebar(ctl, self.navigate, self._select_sidebar_device)
        lay.addWidget(self.sidebar)
        self.stack = QStackedWidget()
        lay.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        self.home = HomePage(ctl)
        self.plan = PlanPage(ctl)
        self.progress = ProgressPage(ctl)
        self.folders = FoldersPage(ctl)
        self.history = HistoryPage(ctl)
        self.settings = SettingsPage(ctl, self.restart)
        self.device = DevicePage(ctl)
        self.pages = {"home": self.home, "plan": self.plan, "progress": self.progress, "device": self.device,
                      "folders": self.folders, "history": self.history, "settings": self.settings}
        for page in self.pages.values():
            self.stack.addWidget(page)

        self.home.open_plan.connect(self.open_plan)
        self.home.show_progress.connect(lambda: self.show_page("progress"))
        self.home.add_device.connect(self.add_device)
        self.home.add_drive.connect(self.add_device)
        self.home.add_pair.connect(self.add_pair)
        self.home.show_contents.connect(lambda: self.show_page("device"))
        self.device.link_folder.connect(self.link_folder)
        self.device.pairs_created.connect(lambda: self.show_page("home"))
        ctl.eject_done.connect(self._ejected)
        ctl.error.connect(lambda title, text: QMessageBox.warning(self, title, text))
        self.plan.back.connect(lambda: self.show_page("home"))
        self.plan.start.connect(self.start_sync)
        self.progress.go_home.connect(lambda: self.show_page("home"))
        self.folders.add_pair.connect(self.add_pair)
        self.folders.edit_pair.connect(self.edit_pair)
        self.folders.add_device.connect(self.add_device)
        self.show_page("home")

    # --- Navigation -----------------------------------------------------------------

    def _select_sidebar_device(self, device_id: str) -> None:
        self.ctl.select_device(device_id)
        self.navigate("home")

    def navigate(self, key: str) -> None:
        if key == "home" and self.ctl.sync_worker is not None:
            key = "progress"  # pendant une synchro, l'accueil montre la progression
        self.show_page(key)

    def show_page(self, key: str) -> None:
        self.stack.setCurrentWidget(self.pages[key])
        self.sidebar.set_current(key if key in self.sidebar.buttons else "home")

    def open_plan(self, device_id: str) -> None:
        analysis = self.ctl.analyses.get(device_id)
        if analysis is not None:
            self.plan.load(device_id, analysis)
            self.show_page("plan")

    def start_sync(self, device_id: str, syncs) -> None:
        if self.ctl.sync_worker is not None:  # une seule synchro à la fois
            QMessageBox.information(self, "Une synchro est déjà en cours",
                                    "Attends qu'elle se termine avant d'en lancer une autre.")
            self.show_page("progress")
            return
        device = self.ctl.config.device(device_id)
        if device is None:
            return
        self.progress.run(device, syncs)
        self.show_page("progress")

    # --- Fenêtres -------------------------------------------------------------------

    def add_device(self, root=None) -> None:
        AddDeviceDialog(self, self.ctl, root).exec()

    def link_folder(self, device_id: str, target: str) -> None:
        device = self.ctl.config.device(device_id)
        if device is not None:
            PairDialog(self, self.ctl, device, target=target).exec()

    def _ejected(self, device_id: str, error) -> None:
        if not self.isVisible() or self.tray is not None:
            return  # la notification près de l'horloge s'en charge
        device = self.ctl.config.device(device_id)
        ref = device_ref(device)
        if error:
            QMessageBox.warning(self, "Éjection impossible", error)
        else:
            QMessageBox.information(self, "Tu peux débrancher", f"{ref.capitalize()} a été éjecté en toute sécurité.")

    def add_pair(self, device_id: str) -> None:
        device = self.ctl.config.device(device_id)
        if device is not None and PairDialog(self, self.ctl, device).exec():
            if self.stack.currentWidget() is not self.folders:
                self.show_page("home")

    def edit_pair(self, pair) -> None:
        device = self.ctl.config.device(pair.device_id)
        if device is not None:
            PairDialog(self, self.ctl, device, pair).exec()

    # --- Fenêtre, icône près de l'horloge et fermeture -------------------------------

    def bring_to_front(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event) -> None:
        if not self._quitting and self.tray is not None and self.ctl.setting("close_to_tray"):
            event.ignore()
            self.hide()  # disKdenc continue de surveiller les appareils
            if not self.ctl.setting("tray_hint_shown", False):
                self.ctl.set_setting("tray_hint_shown", True)
                self.tray.notify("disKdenc reste actif en arrière-plan",
                                 "Je te préviens dès que tu branches un disque ou une carte. "
                                 "Clic droit sur l'icône pour quitter.")
            return
        if self._quitting or self.request_quit():
            event.accept()
        else:
            event.ignore()

    def request_quit(self) -> bool:
        """Quitte vraiment l'application (après confirmation si une synchro est en cours)."""
        if self.ctl.sync_worker is not None:
            self.bring_to_front()
            answer = QMessageBox.question(self, "Synchronisation en cours",
                                          "Une synchro est en cours. L'arrêter et quitter ?\n"
                                          "Ce qui est déjà copié reste en place.")
            if answer != QMessageBox.Yes:
                return False
        self._quitting = True
        self.ctl.shutdown()
        if self.tray is not None:
            self.tray.hide()
        QApplication.quit()
        return True

    def restart(self) -> None:
        """Relance disKdenc (ex. : pour appliquer un nouveau thème)."""
        if self.ctl.sync_worker is not None:
            QMessageBox.information(self, "Synchronisation en cours",
                                    "Attends la fin de la synchro pour redémarrer disKdenc.")
            return
        global _mutex
        if _server is not None:
            _server.close()  # libère la place pour la nouvelle instance
        if _mutex and sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.CloseHandle(_mutex)
            _mutex = None
        parts = autostart.launch_parts()
        self._quitting = True
        self.ctl.shutdown()
        if self.tray is not None:
            self.tray.hide()
        QProcess.startDetached(parts[0], parts[1:])
        QApplication.quit()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        theme.apply_title_bar(self)


class _TitleBarFilter(QObject):
    """Assortit la barre de titre des boîtes de dialogue au thème."""

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Show and isinstance(obj, QDialog):
            theme.apply_title_bar(obj)
        return False


_server: QLocalServer | None = None
_mutex = None  # repère « disKdenc est ouvert » pour l'installeur Windows


def _instance_name(data_dir: Path) -> str:
    digest = hashlib.sha1(str(data_dir).lower().encode()).hexdigest()[:12]
    return f"diskdenc-{digest}"


def _wake_running_instance(name: str) -> bool:
    """Si disKdenc tourne déjà, lui demande de s'afficher et renvoie True."""
    socket = QLocalSocket()
    socket.connectToServer(name)
    if socket.waitForConnected(500):
        socket.write(b"show")
        socket.waitForBytesWritten(500)
        socket.disconnectFromServer()
        return True
    return False


def _install_error_report(data_dir: Path, window: QWidget) -> None:
    """Plus jamais d'erreur silencieuse : on l'écrit dans erreurs.log et on la montre."""
    def report(kind, value, tb) -> None:
        text = "".join(traceback.format_exception(kind, value, tb))
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
            with open(data_dir / "erreurs.log", "a", encoding="utf-8") as log:
                log.write(f"--- {datetime.now():%Y-%m-%d %H:%M:%S} · disKdenc {__version__}\n{text}\n")
        except OSError:
            pass
        app = QApplication.instance()
        if app is not None and QThread.currentThread() == app.thread():
            QMessageBox.critical(window, "Erreur inattendue",
                                 f"disKdenc a rencontré un problème : {value}\n\n"
                                 f"Le détail est enregistré dans {data_dir / 'erreurs.log'}. "
                                 "Aucun fichier n'a été supprimé.")
    sys.excepthook = report


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
    start_hidden = "--tray" in argv
    app = QApplication(argv)
    app.setApplicationName("disKdenc")
    if hasattr(app, "setDesktopFileName"):
        app.setDesktopFileName("diskdenc")
    app.setWindowIcon(icons.app_icon())
    app.setQuitOnLastWindowClosed(False)  # fermer la fenêtre ne quitte pas : l'icône reste
    if sys.platform == "win32":
        import ctypes  # icône et nom corrects dans la barre des tâches et les notifications
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("disKdenc.app")

    global _server, _mutex
    data_dir = Path(os.environ["DISKDENC_DATA"]) if os.environ.get("DISKDENC_DATA") else default_data_dir()
    name = _instance_name(data_dir)
    if _wake_running_instance(name):
        return 0
    server = _server = QLocalServer()
    if not server.listen(name):
        QLocalServer.removeServer(name)  # reste d'un arrêt brutal
        server.listen(name)
    if sys.platform == "win32":
        import ctypes
        _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "disKdencRunning")

    raw_extra = os.environ.get("DISKDENC_EXTRA_ROOTS", "")
    extra = [Path(p) for p in raw_extra.split(os.pathsep) if p.strip()]
    ctl = Controller(data_dir, extra)
    theme.apply_theme(app, ctl.setting("theme", "auto"), cache_dir=data_dir / "cache")
    title_filter = _TitleBarFilter(app)
    app.installEventFilter(title_filter)
    window = MainWindow(ctl)
    _install_error_report(data_dir, window)
    if QSystemTrayIcon.isSystemTrayAvailable():
        window.tray = Tray(window, ctl)

    def _on_wake() -> None:
        while (sock := server.nextPendingConnection()) is not None:
            sock.close()
            sock.deleteLater()
        window.bring_to_front()

    server.newConnection.connect(_on_wake)
    if not start_hidden or window.tray is None:
        window.show()
    ctl.start()
    return app.exec()
