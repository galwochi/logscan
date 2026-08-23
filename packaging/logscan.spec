# PyInstaller build spec for LogScan (US-20: installer/packaging).
#
# Build mode is deliberately --onedir, NOT --onefile -- this was decided
# back in US-03 (tech stack), not re-litigated here: --onefile has to
# unpack itself into a temp directory on every single launch, which Gal's
# own approved architecture doc measured at roughly 50s cold-start vs.
# roughly 8s for --onedir, and this app has an explicit 30s cold-start
# NFR. --onedir produces a folder of files (one .exe plus its
# dependencies) instead of a single .exe -- the Inno Setup installer
# script (installer.iss, same folder) is what turns that folder into the
# single-file installer.exe an end user actually double-clicks; the
# --onedir .exe itself is never handed to Gal directly.
#
# Run from the repo root (the folder containing run_app.py and this
# packaging/ folder):
#   pyinstaller packaging/logscan.spec
# Output lands in dist/LogScan/ (the --onedir folder) -- see
# installer.iss's [Files] section, which packages exactly that folder.
#
# This file intentionally does NOT hardcode a version number -- LogScan's
# own __version__ (logscan_desktop_app/__init__.py) is the single source
# of truth, read directly by installer.iss's build-time preprocessor
# define instead of being duplicated here (see build-windows-installer.yml
# for how that's wired end to end in CI).

# -*- mode: python ; coding: utf-8 -*-

import sys
from pathlib import Path

block_cipher = None

# repo root = parent of this packaging/ folder, regardless of the cwd
# PyInstaller is invoked from.
REPO_ROOT = Path(SPECPATH).parent

a = Analysis(
    [str(REPO_ROOT / "run_app.py")],
    pathex=[str(REPO_ROOT)],
    binaries=[],
    datas=[],
    # PySide6 is normally auto-detected by PyInstaller's own hook, but
    # is listed explicitly here as insurance -- a silent missing-plugin
    # failure (e.g. no platform plugin found) is exactly the kind of
    # "looked fine in dev, breaks for the end user" gap this project
    # tries hard to avoid everywhere else (see the AST networking-import
    # scan run before every delivered zip for the same reasoning applied
    # to a different risk).
    hiddenimports=["PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="LogScan",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # UPX compression saves disk space but has a real history of
    # false-positive AV detections on Windows -- not worth the risk for a
    # small internal tool; revisit only if disk size ever actually matters.
    console=False,  # a real GUI app -- no console window on launch.
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    # icon=str(REPO_ROOT / "packaging" / "logscan.ico"),  # no icon asset
    # exists yet (US-12's approved wireframes didn't include one) -- add
    # one here and uncomment when Gal has a real .ico to ship. Until
    # then this deliberately falls back to PyInstaller's own default
    # icon rather than silently failing on a missing file path.
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="LogScan",
)
