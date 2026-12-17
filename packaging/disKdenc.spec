# Recette PyInstaller multi-plateforme (Windows & Linux Ubuntu) :
# - Windows : dist\disKdenc\disKdenc.exe
# - Linux   : dist/disKdenc/disKdenc
import os
import sys

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
IS_WINDOWS = sys.platform == "win32"

datas = [
    (os.path.join(ROOT, "assets", "logo.png"), "assets"),
    (os.path.join(ROOT, "assets", "diskdenc.ico"), "assets"),
]

a = Analysis(
    [os.path.join(ROOT, "disKdenc.pyw")],
    pathex=[ROOT],
    datas=datas,
    hiddenimports=["diskdenc._diskdenc_rust"],
    excludes=["tkinter", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtOpenGL"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe_kwargs = dict(
    exclude_binaries=True,
    name="disKdenc" if IS_WINDOWS else "diskdenc",
    console=False,
    upx=False,
)
if IS_WINDOWS:
    exe_kwargs["icon"] = os.path.join(ROOT, "assets", "diskdenc.ico")
    exe_kwargs["version"] = os.path.join(SPECPATH, "version_info.txt")

exe = EXE(pyz, a.scripts, [], **exe_kwargs)
coll = COLLECT(exe, a.binaries, a.datas, name="disKdenc" if IS_WINDOWS else "diskdenc", upx=False)
