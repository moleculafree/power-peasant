# -*- mode: python ; coding: utf-8 -*-
import glob
import os
import sys

from PyInstaller.utils.hooks import collect_all

ROOT = os.path.dirname(SPECPATH)

datas, binaries, hiddenimports = [], [], []
for package in ("bleak", "winrt", "webview", "pystray", "PIL", "cryptography"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

# Protocol drivers are discovered at runtime from the package directory, which
# PyInstaller cannot see through dynamic imports: ship the sources as data and
# import every driver module explicitly. Adding a driver file is enough here.
proto_dir = os.path.join(ROOT, "scripts", "protocols")
proto_modules = [f"protocols.{os.path.splitext(os.path.basename(path))[0]}"
                 for path in sorted(glob.glob(os.path.join(proto_dir, "*.py")))
                 if not os.path.basename(path).startswith("_")
                 and os.path.basename(path) not in ("base.py", "registry.py")]
hiddenimports += proto_modules
datas.append((proto_dir, "protocols"))

if sys.platform == "win32":
    # The radio-state watcher imports this lazily, so PyInstaller cannot see it.
    hiddenimports += ["winrt.windows.devices.radios"]

version_file = os.environ.get("PP_VERSION_FILE") or os.path.join(SPECPATH, "version_info.txt")

a = Analysis(
    [os.path.join(ROOT, "scripts", "pp_monitor.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PowerPeasant",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=os.path.join(SPECPATH, "app.ico"),
    version=version_file,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="PowerPeasant",
)
