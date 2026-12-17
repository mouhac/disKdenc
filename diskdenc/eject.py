"""Retirer un disque, une carte ou une clé USB en toute sécurité (Windows & Linux Ubuntu)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from ._rust import RUST

IS_WINDOWS = os.name == "nt"
IS_LINUX = sys.platform.startswith("linux")
SUPPORTED = IS_WINDOWS or IS_LINUX

if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    _cfgmgr = ctypes.WinDLL("cfgmgr32")

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8)]

    class STORAGE_DEVICE_NUMBER(ctypes.Structure):
        _fields_ = [("DeviceType", wintypes.DWORD), ("DeviceNumber", wintypes.DWORD),
                    ("PartitionNumber", wintypes.DWORD)]

    class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("InterfaceClassGuid", GUID), ("Flags", wintypes.DWORD),
                    ("Reserved", ctypes.c_size_t)]

    class SP_DEVINFO_DATA(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("ClassGuid", GUID), ("DevInst", wintypes.DWORD),
                    ("Reserved", ctypes.c_size_t)]

    GUID_DEVINTERFACE_DISK = GUID(0x53F56307, 0xB6BF, 0x11D0,
                                  (ctypes.c_ubyte * 8)(0x94, 0xF2, 0x00, 0xA0, 0xC9, 0x1E, 0xFB, 0x8B))
    INVALID_HANDLE = ctypes.c_void_p(-1).value
    IOCTL_STORAGE_GET_DEVICE_NUMBER = 0x2D1080

    _k32.CreateFileW.restype = ctypes.c_void_p
    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                 wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    _k32.DeviceIoControl.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                     ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                     ctypes.c_void_p]
    _k32.CloseHandle.argtypes = [ctypes.c_void_p]
    _setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    _setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wintypes.LPCWSTR, ctypes.c_void_p,
                                               wintypes.DWORD]
    _setupapi.SetupDiEnumDeviceInterfaces.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(GUID),
                                                      wintypes.DWORD, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)]
    _setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA), ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(SP_DEVINFO_DATA)]
    _setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    _cfgmgr.CM_Get_Device_IDW.restype = wintypes.DWORD
    _cfgmgr.CM_Get_Device_IDW.argtypes = [wintypes.DWORD, wintypes.LPWSTR, wintypes.ULONG, wintypes.ULONG]
    _cfgmgr.CM_Get_Parent.restype = wintypes.DWORD
    _cfgmgr.CM_Get_Parent.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, wintypes.ULONG]
    _cfgmgr.CM_Request_Device_EjectW.restype = wintypes.DWORD
    _cfgmgr.CM_Request_Device_EjectW.argtypes = [
        wintypes.DWORD, ctypes.POINTER(ctypes.c_int), wintypes.LPWSTR, wintypes.ULONG, wintypes.ULONG
    ]


def _device_number(path: str) -> tuple[int, int] | None:
    handle = _k32.CreateFileW(path, 0, 3, None, 3, 0, None)  # partage lecture/écriture, OPEN_EXISTING
    if handle in (None, INVALID_HANDLE):
        return None
    try:
        number, returned = STORAGE_DEVICE_NUMBER(), wintypes.DWORD()
        ok = _k32.DeviceIoControl(handle, IOCTL_STORAGE_GET_DEVICE_NUMBER, None, 0, ctypes.byref(number),
                                  ctypes.sizeof(number), ctypes.byref(returned), None)
        return (number.DeviceType, number.DeviceNumber) if ok else None
    finally:
        _k32.CloseHandle(handle)


def _disk_devinst(wanted: tuple[int, int]) -> int | None:
    devs = _setupapi.SetupDiGetClassDevsW(ctypes.byref(GUID_DEVINTERFACE_DISK), None, None, 0x12)
    if devs in (None, INVALID_HANDLE):
        return None
    try:
        index = 0
        while True:
            iface = SP_DEVICE_INTERFACE_DATA(cbSize=ctypes.sizeof(SP_DEVICE_INTERFACE_DATA))
            if not _setupapi.SetupDiEnumDeviceInterfaces(devs, None, ctypes.byref(GUID_DEVINTERFACE_DISK),
                                                         index, ctypes.byref(iface)):
                return None
            index += 1
            size = wintypes.DWORD(0)
            _setupapi.SetupDiGetDeviceInterfaceDetailW(devs, ctypes.byref(iface), None, 0, ctypes.byref(size), None)
            cb_detail = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            if size.value < cb_detail:
                continue
            buffer = ctypes.create_string_buffer(size.value)
            ctypes.cast(buffer, ctypes.POINTER(wintypes.DWORD))[0] = cb_detail
            info = SP_DEVINFO_DATA(cbSize=ctypes.sizeof(SP_DEVINFO_DATA))
            if not _setupapi.SetupDiGetDeviceInterfaceDetailW(devs, ctypes.byref(iface), buffer, size,
                                                              None, ctypes.byref(info)):
                continue
            path = ctypes.wstring_at(ctypes.addressof(buffer) + 4)
            if _device_number(path) == wanted:
                return info.DevInst
    finally:
        _setupapi.SetupDiDestroyDeviceInfoList(devs)


def device_id(devinst: int) -> str:
    buffer = ctypes.create_unicode_buffer(400)
    _cfgmgr.CM_Get_Device_IDW(devinst, buffer, 400, 0)
    return buffer.value


def _drive_letter(root: str) -> str | None:
    """Renvoie 'E:' uniquement si `root` est la racine d'un lecteur Windows (pas un sous-dossier)."""
    cleaned = str(root).rstrip("\\/")
    if len(cleaned) == 2 and cleaned[1] == ":" and cleaned[0].isalpha():
        return cleaned.upper()
    return None


def find_ejectable(root: str) -> int | None:
    """Le périphérique à éjecter pour ce lecteur Windows (ex. « D:\\ »), ou None."""
    if not IS_WINDOWS:
        return None
    drive = _drive_letter(root)
    if drive is None:
        return None
    number = _device_number("\\\\.\\" + drive)
    disk = _disk_devinst(number) if number else None
    if disk is None:
        return None
    parent = wintypes.DWORD()
    if _cfgmgr.CM_Get_Parent(ctypes.byref(parent), disk, 0) != 0:
        return None
    return parent.value


EJECTABLE_BUSES = ("USB", "USBSTOR", "UASPSTOR", "SD", "SDBUS", "USB4")


# --- Support Linux Ubuntu (udisksctl / sysfs) ---------------------------------

def _linux_block_device(root: str) -> str | None:
    from .device import _linux_device_for_mount

    dev = _linux_device_for_mount(root)
    if not dev or not dev.startswith("/dev/"):
        return None
    return os.path.realpath(dev)


def _linux_parent_disk(block_dev: str) -> str | None:
    """/dev/sdb1 -> sdb ; /dev/mmcblk0p1 -> mmcblk0 ; /dev/nvme0n1p1 -> nvme0n1."""
    name = Path(block_dev).name
    sys_class = Path("/sys/class/block") / name
    if (sys_class / "partition").exists():
        # Le parent de /sys/class/block/sdb1 (résolu) est /sys/devices/.../block/sdb
        try:
            parent_name = sys_class.resolve().parent.name
            if (Path("/sys/block") / parent_name).exists():
                return parent_name
        except OSError:
            pass
    if (Path("/sys/block") / name).exists():
        return name
    m = re.match(r"^(mmcblk\d+|nvme\d+n\d+)p\d+$", name)
    if m:
        return m.group(1)
    m = re.match(r"^([a-z]+)\d+$", name)
    return m.group(1) if m else None


def _linux_can_eject(root: str) -> bool:
    norm = os.path.normpath(str(root))
    if not norm.startswith(("/media/", "/run/media/", "/mnt/")):
        return False
    block_dev = _linux_block_device(norm)
    if not block_dev:
        return False
    disk = _linux_parent_disk(block_dev)
    if not disk:
        return False
    sys_block = Path("/sys/block") / disk
    try:
        if (sys_block / "removable").read_text().strip() == "1":
            return True
    except OSError:
        pass
    try:
        real = str(sys_block.resolve())
        if "/usb" in real or "/mmc" in real:
            return True
    except OSError:
        pass
    return False


def _linux_eject(root: str) -> str | None:
    if not _linux_can_eject(root):
        return "Ce lecteur n'est pas un disque USB ou une carte mémoire : disKdenc ne l'éjecte pas."
    block_dev = _linux_block_device(root)
    if not block_dev:
        return "Impossible de retrouver le périphérique correspondant."
    parent = _linux_parent_disk(block_dev)
    if shutil.which("udisksctl"):
        res = subprocess.run(
            ["udisksctl", "unmount", "-b", block_dev],
            capture_output=True, text=True, check=False,
        )
        if res.returncode != 0:
            err = (res.stderr or res.stdout).strip()
            if "busy" in err.lower() or "target is busy" in err.lower():
                return ("Un logiciel utilise encore ce support (gestionnaire de fichiers, fichier ouvert…). "
                        "Ferme-le puis réessaie.")
            return f"Impossible de démonter le support : {err}"
        if parent:
            subprocess.run(
                ["udisksctl", "power-off", "-b", f"/dev/{parent}"],
                capture_output=True, text=True, check=False,
            )
        return None
    if shutil.which("gio"):
        res = subprocess.run(["gio", "mount", "-u", str(root)], capture_output=True, text=True, check=False)
        if res.returncode == 0:
            return None
        return f"Impossible de démonter le support : {(res.stderr or res.stdout).strip()}"
    res = subprocess.run(["umount", str(root)], capture_output=True, text=True, check=False)
    if res.returncode == 0:
        return None
    return f"Impossible de démonter le support : {(res.stderr or res.stdout).strip()}"


def can_eject(root: str) -> bool:
    """Vrai seulement pour un disque USB, une clé USB ou une carte mémoire (jamais le disque système)."""
    if RUST is not None:
        return RUST.can_eject_native(str(root))
    if IS_WINDOWS:
        drive = _drive_letter(root)
        if drive is None or drive == os.environ.get("SystemDrive", "C:").upper():
            return False
        devinst = find_ejectable(root)
        return devinst is not None and device_id(devinst).upper().startswith(EJECTABLE_BUSES)
    if IS_LINUX:
        return _linux_can_eject(root)
    return False


def eject(root: str) -> str | None:
    """Demande au système d'éjecter le support. Renvoie None si c'est fait, sinon la raison du refus."""
    if RUST is not None:
        return RUST.eject_native(str(root))
    if IS_LINUX:
        return _linux_eject(root)
    if not can_eject(root):
        return "Ce lecteur n'est pas un disque USB ou une carte mémoire : disKdenc ne l'éjecte pas."
    devinst = find_ejectable(root)
    last_veto = ""
    for attempt in range(5):  # un fichier peut être encore ouvert un court instant : on réessaie
        if attempt:
            time.sleep(1)
        veto_type, veto_name = ctypes.c_int(0), ctypes.create_unicode_buffer(260)
        result = _cfgmgr.CM_Request_Device_EjectW(devinst, ctypes.byref(veto_type), veto_name, 260, 0)
        if result == 0 and veto_type.value == 0:
            return None
        last_veto = veto_name.value.strip()
    detail = f" ({last_veto})" if last_veto else ""
    return (f"Un logiciel utilise encore le disque{detail} (une fenêtre de l'Explorateur, un fichier ouvert…). "
            "Ferme-le puis réessaie.")
