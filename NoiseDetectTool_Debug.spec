# -*- mode: python ; coding: utf-8 -*-


import sys
from pathlib import Path
from PyInstaller.utils.hooks import copy_metadata, collect_dynamic_libs

macos_tools = Path(SPECPATH) / 'tools' / 'macos'
uvc_binaries = [(str(macos_tools / 'uvc-util'), 'tools/macos')] if sys.platform == 'darwin' else []
uvc_datas = [(str(macos_tools / 'uvc-util.LICENSE'), 'tools/macos')] if sys.platform == 'darwin' else []
av_datas = (copy_metadata('av') + [(str(Path(SPECPATH) / 'docs' / 'third-party'), 'licenses')]) if sys.platform == 'darwin' else []

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=uvc_binaries + collect_dynamic_libs('libusb_package'),
    datas=uvc_datas + av_datas + copy_metadata('pyusb') + copy_metadata('libusb-package')
          + [(str(Path(SPECPATH) / 'noise_detect/dac/native/macos_iohost.m'), 'noise_detect/dac/native')],
    hiddenimports=['usb.backend.libusb1', 'noise_detect.dac.worker'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='NoiseDetectTool_Debug',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
