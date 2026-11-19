# -*- mode: python ; coding: utf-8 -*-


import sys
from pathlib import Path
from PyInstaller.utils.hooks import copy_metadata, collect_dynamic_libs

macos_tools = Path(SPECPATH) / 'tools' / 'macos'
uvc_binaries = [(str(macos_tools / 'uvc-util'), 'tools/macos')] if sys.platform == 'darwin' else []
uvc_datas = [(str(macos_tools / 'uvc-util.LICENSE'), 'tools/macos')] if sys.platform == 'darwin' else []
av_datas = copy_metadata('av') if sys.platform == 'darwin' else []
license_datas = [(str(Path(SPECPATH) / 'docs' / 'third-party'), 'licenses')]

ffmpeg_platform = 'win32' if sys.platform == 'win32' else ('darwin' if sys.platform == 'darwin' else 'linux')
ffmpeg_dir = Path(SPECPATH) / 'tools' / 'ffmpeg' / ffmpeg_platform
ffmpeg_binaries = []
ffmpeg_datas = []
if ffmpeg_dir.is_dir():
    for entry in sorted(ffmpeg_dir.iterdir()):
        if not entry.is_file():
            continue
        if (
            entry.suffix.lower() in ('.exe', '.dll', '.dylib')
            or '.so' in entry.suffixes
            or entry.name in ('ffmpeg', 'ffprobe')
        ):
            ffmpeg_binaries.append((str(entry), 'tools/ffmpeg'))
        else:
            ffmpeg_datas.append((str(entry), 'tools/ffmpeg'))

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=uvc_binaries + ffmpeg_binaries + collect_dynamic_libs('libusb_package'),
    datas=uvc_datas + av_datas + license_datas + ffmpeg_datas
          + copy_metadata('pyusb') + copy_metadata('libusb-package')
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
    [],
    exclude_binaries=True,
    name='NoiseDetectTool_Debug',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='NoiseDetectTool_Debug',
)
