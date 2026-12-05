import os
# PyInstaller spec for the Windows app. Build from the repository root:
#   pyinstaller packaging/windows/HomeWatch.spec --noconfirm
from pathlib import Path

from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules

root = Path(SPECPATH).parent.parent  # noqa: F821 - SPECPATH is set by PyInstaller

a = Analysis(
    [str(root / "packaging" / "windows" / "launch.py")],
    pathex=[str(root)],
    # ONNX Runtime's DLLs (including DirectML.dll for the graphics card)
    binaries=collect_dynamic_libs("onnxruntime"),
    datas=[
        (str(root / "homewatch" / "templates"), "homewatch/templates"),
        (str(root / "homewatch" / "static"), "homewatch/static"),
    ],
    hiddenimports=collect_submodules("homewatch") + collect_submodules("waitress")
    + collect_submodules("onnxruntime") + ["paho.mqtt.client", "psutil"],
    excludes=["tkinter", "matplotlib", "PyQt5", "PySide6", "IPython", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="HomeWatch",
    icon=os.path.join(SPECPATH, "HomeWatch.ico"),
    console=False,  # runs in the background; logs go to %LOCALAPPDATA%\HomeWatch\homewatch.log
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="HomeWatch", upx=False)
