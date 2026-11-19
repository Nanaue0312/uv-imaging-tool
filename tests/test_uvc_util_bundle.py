from pathlib import Path
import runpy
import os
from unittest.mock import Mock

import pytest

from noise_detect.camera import macos_uvc


def make_executable(path: Path) -> Path:
    if os.name == 'nt':
        pytest.skip('macOS helper filesystem tests require POSIX execute bits and extensionless executables')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(0o755)
    return path


@pytest.fixture
def tool_root(tmp_path, monkeypatch):
    monkeypatch.delenv("NOISE_DETECT_UVC_UTIL", raising=False)
    monkeypatch.delenv("_MEIPASS", raising=False)  # environment must not determine bundle root
    monkeypatch.delattr(macos_uvc.sys, "_MEIPASS", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(macos_uvc, "__file__", str(tmp_path / "noise_detect/camera/macos_uvc.py"))
    return tmp_path


def test_source_bundle_is_found_independent_of_cwd(tool_root, monkeypatch):
    binary = make_executable(tool_root / "tools/macos/uvc-util")
    monkeypatch.chdir(tool_root.parent)
    assert macos_uvc.resolve_uvc_util() == str(binary)


def test_explicit_override_wins_over_bundle(tool_root, monkeypatch):
    make_executable(tool_root / "tools/macos/uvc-util")
    override = make_executable(tool_root / "override/uvc-util")
    monkeypatch.setenv("NOISE_DETECT_UVC_UTIL", str(override))
    assert macos_uvc.resolve_uvc_util() == str(override)


def test_invalid_override_does_not_silently_use_bundle(tool_root, monkeypatch):
    make_executable(tool_root / "tools/macos/uvc-util")
    monkeypatch.setenv("NOISE_DETECT_UVC_UTIL", str(tool_root / "missing"))
    with pytest.raises(macos_uvc.UvcControlError, match="取消该环境变量"):
        macos_uvc.resolve_uvc_util()


def test_pyinstaller_uses_extraction_directory(tool_root, monkeypatch):
    make_executable(tool_root / "tools/macos/uvc-util")
    extraction = tool_root / "_MEItest"
    binary = make_executable(extraction / "tools/macos/uvc-util")
    monkeypatch.setattr(macos_uvc.sys, "_MEIPASS", str(extraction), raising=False)
    assert macos_uvc.resolve_uvc_util() == str(binary)


def test_path_fallback_without_bundle(tool_root, monkeypatch):
    binary = make_executable(tool_root / "bin/uvc-util")
    monkeypatch.setenv("PATH", str(binary.parent))
    assert macos_uvc.resolve_uvc_util() == str(binary)


def test_non_executable_bundle_is_not_selected(tool_root):
    binary = make_executable(tool_root / "tools/macos/uvc-util")
    binary.chmod(0o644)
    with pytest.raises(macos_uvc.UvcControlError, match="未找到"):
        macos_uvc.resolve_uvc_util()


@pytest.mark.parametrize("platform", ["darwin", "win32", "linux"])
@pytest.mark.parametrize("spec", ["uv-imaging-tool.spec", "uv-imaging-tool-debug.spec"])
def test_specs_only_bundle_uvc_on_macos(platform, spec, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    analysis = Mock()
    exe = Mock()
    collect = Mock()
    monkeypatch.setattr('PyInstaller.utils.hooks.copy_metadata', lambda name: [(name + '-metadata', name + '.dist-info')])
    monkeypatch.setattr('PyInstaller.utils.hooks.collect_dynamic_libs', lambda name: [('libusb-library', name)])
    monkeypatch.setattr(macos_uvc.sys, "platform", platform)
    runpy.run_path(str(root / spec), init_globals={
        "SPECPATH": str(root), "Analysis": analysis, "PYZ": Mock(), "EXE": exe, "COLLECT": collect,
    })
    assert exe.call_args.kwargs['exclude_binaries'] is True
    assert exe.call_args.kwargs['upx'] is False
    assert collect.call_args.kwargs['upx'] is False
    args = analysis.call_args.kwargs
    shared = [('pyusb-metadata', 'pyusb.dist-info'), ('libusb-package-metadata', 'libusb-package.dist-info'),
              (str(root / 'noise_detect/dac/native/macos_iohost.m'), 'noise_detect/dac/native')]
    assert 'noise_detect.dac.worker' in args['hiddenimports']
    assert (str(root / 'docs/third-party'), 'licenses') in args['datas']
    non_ffmpeg_binaries = [item for item in args['binaries'] if item[1] != 'tools/ffmpeg']
    non_ffmpeg_datas = [item for item in args['datas'] if item[1] != 'tools/ffmpeg']
    if platform == "darwin":
        assert non_ffmpeg_binaries == [
            (str(root / "tools/macos/uvc-util"), "tools/macos"),
            ('libusb-library', 'libusb_package'),
        ]
        assert non_ffmpeg_datas == [
            (str(root / "tools/macos/uvc-util.LICENSE"), "tools/macos"),
            ('av-metadata', 'av.dist-info'),
            (str(root / 'docs/third-party'), 'licenses'),
        ] + shared
    else:
        assert non_ffmpeg_binaries == [('libusb-library', 'libusb_package')]
        assert non_ffmpeg_datas == [(str(root / 'docs/third-party'), 'licenses')] + shared


@pytest.mark.parametrize("platform,exe_name", [("win32", "ffmpeg.exe"), ("linux", "ffmpeg"), ("darwin", "ffmpeg")])
def test_specs_bundle_staged_ffmpeg_into_onedir_tools_folder(tmp_path, platform, exe_name, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    ffmpeg_dir = tmp_path / "tools" / "ffmpeg" / platform
    ffmpeg_dir.mkdir(parents=True)
    binary = ffmpeg_dir / exe_name
    binary.write_bytes(b"binary")
    manifest = ffmpeg_dir / "LGPL_SOURCE.json"
    manifest.write_text("{}", encoding="utf-8")

    analysis = Mock()
    monkeypatch.setattr('PyInstaller.utils.hooks.copy_metadata', lambda name: [(name + '-metadata', name + '.dist-info')])
    monkeypatch.setattr('PyInstaller.utils.hooks.collect_dynamic_libs', lambda name: [('libusb-library', name)])
    monkeypatch.setattr(macos_uvc.sys, "platform", platform)
    runpy.run_path(str(root / "uv-imaging-tool.spec"), init_globals={
        "SPECPATH": str(tmp_path), "Analysis": analysis, "PYZ": Mock(), "EXE": Mock(), "COLLECT": Mock(),
    })
    args = analysis.call_args.kwargs
    assert (str(binary), 'tools/ffmpeg') in args['binaries']
    assert (str(manifest), 'tools/ffmpeg') in args['datas']
