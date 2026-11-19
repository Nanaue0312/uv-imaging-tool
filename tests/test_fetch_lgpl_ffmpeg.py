from __future__ import annotations

import pytest

from tools import fetch_lgpl_ffmpeg


def test_verify_lgpl_ffmpeg_accepts_gpl_by_default_and_rejects_when_require_lgpl(tmp_path, monkeypatch):
    fake_exe = tmp_path / "ffmpeg.exe"
    fake_exe.write_bytes(b"stub")

    responses = {
        ("-version",): "ffmpeg version 8.0-full\nconfiguration: --enable-gpl --enable-libx264",
        ("-buildconf",): "configuration:\n  --enable-gpl\n  --enable-libx264",
        ("-encoders",): " V..... libx264\n V..... h264_nvenc\n V..... h264_mf",
        ("-bsfs",): "h264_metadata",
    }
    monkeypatch.setattr(
        fetch_lgpl_ffmpeg,
        "_run_ffmpeg_query",
        lambda _path, args: responses[tuple(args)],
    )

    info = fetch_lgpl_ffmpeg.verify_lgpl_ffmpeg(fake_exe, platform_key="win32")
    assert info["is_gpl"] is True
    assert "libx264" in info["h264_encoders"]

    with pytest.raises(RuntimeError, match="Forbidden GPL/nonfree"):
        fetch_lgpl_ffmpeg.verify_lgpl_ffmpeg(fake_exe, platform_key="win32", require_lgpl=True)


def test_verify_lgpl_ffmpeg_rejects_missing_hardware_encoder_or_bsf(tmp_path, monkeypatch):
    fake_exe = tmp_path / "ffmpeg.exe"
    fake_exe.write_bytes(b"stub")

    responses = {
        ("-version",): "ffmpeg version 7.1-lgpl\nconfiguration: --enable-shared",
        ("-buildconf",): "configuration:\n  --enable-shared",
        ("-encoders",): " V..... h264_nvenc",
        ("-bsfs",): "h264_metadata",
    }
    monkeypatch.setattr(
        fetch_lgpl_ffmpeg,
        "_run_ffmpeg_query",
        lambda _path, args: responses[tuple(args)],
    )

    with pytest.raises(RuntimeError, match="h264_mf"):
        fetch_lgpl_ffmpeg.verify_lgpl_ffmpeg(fake_exe, platform_key="win32")

    responses[("-encoders",)] = " V..... h264_nvenc\n V..... h264_mf"
    responses[("-bsfs",)] = "aac_adtstoasc"
    with pytest.raises(RuntimeError, match="h264_metadata"):
        fetch_lgpl_ffmpeg.verify_lgpl_ffmpeg(fake_exe, platform_key="win32")


def test_verify_lgpl_ffmpeg_accepts_clean_lgpl_build(tmp_path, monkeypatch):
    fake_exe = tmp_path / "ffmpeg.exe"
    fake_exe.write_bytes(b"stub")

    responses = {
        ("-version",): "ffmpeg version 7.1-lgpl\nconfiguration: --enable-shared --enable-version3",
        ("-buildconf",): "configuration:\n  --enable-shared\n  --enable-version3",
        ("-encoders",): " V..... h264_nvenc\n V..... h264_mf\n V..... h264_qsv",
        ("-bsfs",): "h264_metadata",
    }
    monkeypatch.setattr(
        fetch_lgpl_ffmpeg,
        "_run_ffmpeg_query",
        lambda _path, args: responses[tuple(args)],
    )

    info = fetch_lgpl_ffmpeg.verify_lgpl_ffmpeg(fake_exe, platform_key="win32")
    assert info["is_gpl"] is False
    assert info["is_nonfree"] is False
    assert info["has_h264_metadata_bsf"] is True
    assert info["h264_encoders"] == ["h264_mf", "h264_nvenc", "h264_qsv"]


def test_select_archive_urls_prefers_stable_gpl_releases_by_default():
    checksums = {
        "ffmpeg-master-latest-win64-gpl-shared.zip": "a" * 64,
        "ffmpeg-n8.1-latest-win64-gpl-shared-8.1.zip": "b" * 64,
        "ffmpeg-n8.0-latest-win64-gpl-shared-8.0.zip": "c" * 64,
        "ffmpeg-n8.0-latest-win64-lgpl-shared-8.0.zip": "d" * 64,
    }
    urls = fetch_lgpl_ffmpeg.select_archive_urls("win32", checksums)
    names = [url.rsplit("/", 1)[-1] for url in urls]
    assert names[:3] == [
        "ffmpeg-n8.0-latest-win64-gpl-shared-8.0.zip",
        "ffmpeg-n8.1-latest-win64-gpl-shared-8.1.zip",
        "ffmpeg-master-latest-win64-gpl-shared.zip",
    ]
    assert all("lgpl" not in name for name in names)
