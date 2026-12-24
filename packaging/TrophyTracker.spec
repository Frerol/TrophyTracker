# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir specification for TrophyTracker (Linux and Windows)."""
from pathlib import Path
import os
import sys

_spec_file = globals().get("__file__")
_spec_dir = Path(globals().get("SPECPATH") or Path(_spec_file).resolve().parent)
if str(_spec_dir) not in sys.path:
    sys.path.insert(0, str(_spec_dir))

import tt_manifest
from PyInstaller.utils.hooks import copy_metadata

_root = tt_manifest.repository_root()
_platform = os.environ.get("TT_PACKAGING_PLATFORM") or tt_manifest.host_platform()
_manifest = tt_manifest.build_manifest(_root, _platform)

# Data files keep their approved bundle-relative locations.  Only runtime
# artwork, fonts and an all-or-nothing RAHasher notice set are included.
_datas = []
for _source, _relative in _manifest.assets:
    _parent = str(Path(_relative).parent).replace("\\", "/")
    _datas.append((str(_source), _parent))

_binaries = []
for _source, _relative in _manifest.helper:
    _parent = str(Path(_relative).parent).replace("\\", "/")
    if _relative.lower().endswith(".exe") or _source.name in ("RAHasher", "RAHasher.exe"):
        _binaries.append((str(_source), _parent))
    else:
        _datas.append((str(_source), _parent))

for _package in _manifest.metadata_packages:
    _datas += copy_metadata(_package)

_icon = None
if _platform == "windows":
    try:
        from PIL import Image
    except ImportError as _error:
        raise SystemExit("Pillow is required to build the Windows application icon.") from _error
    _icon_file = Path(WORKPATH) / "trophytracker.ico"
    _icon_file.parent.mkdir(parents=True, exist_ok=True)
    _image = Image.open(_root / "assets" / "branding" / "icon.png").convert("RGBA")
    _image.save(
        _icon_file,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    _icon = str(_icon_file)

_a = Analysis(
    [str(_root / "src" / "trophytracker" / "__main__.py")],
    pathex=[str(_root / "src")],
    binaries=_binaries,
    datas=_datas,
    hiddenimports=list(_manifest.hidden_imports),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(_root / "packaging" / "frozen_bootstrap.py")],
    excludes=[],
    noarchive=False,
    optimize=0,
)

_pyz = PYZ(_a.pure, _a.zipped_data, cipher=None)

_exe = EXE(
    _pyz,
    _a.scripts,
    [],
    exclude_binaries=True,
    name="TrophyTracker",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=(_platform != "windows"),
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=_icon,
    contents_directory="_internal",
)

_coll = COLLECT(
    _exe,
    _a.binaries,
    _a.datas,
    _a.zipped_data,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="TrophyTracker",
)
