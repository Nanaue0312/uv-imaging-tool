from __future__ import annotations

from datetime import datetime
from pathlib import Path

from noise_detect.recording.file_naming import (  # type: ignore[import-not-found]
    MAX_DEVICE_NAME_LENGTH,
    build_csv_filename,
    build_session_directory_name,
    parse_fps_from_csv_filename,
    sanitize_device_name,
)


def test_csv_filename_rounds_camera_fps_to_integer() -> None:
    assert build_csv_filename(30.00003) == "spot_counts_fps_30.csv"
    assert build_csv_filename(29.6) == "spot_counts_fps_30.csv"
    assert build_csv_filename(29.4) == "spot_counts_fps_29.csv"
    assert parse_fps_from_csv_filename(Path("spot_counts_fps_30.csv")) == 30.0


def test_sanitize_device_name_handles_special_and_reserved_names() -> None:
    assert sanitize_device_name("UV CAM-7B6B7A49") == "UV_CAM-7B6B7A49"
    assert sanitize_device_name("紫外相机 1") == "紫外相机_1"
    assert sanitize_device_name("RTSP 192.168.1.10:554") == "RTSP_192.168.1.10_554"
    assert sanitize_device_name('  ..cam<>:"/\\|?*\x00name..  ') == "cam_name"
    assert sanitize_device_name("CON") == "device_CON"
    assert sanitize_device_name("aux.1") == "device_aux.1"
    assert sanitize_device_name("COM1") == "device_COM1"
    assert sanitize_device_name("LPT9") == "device_LPT9"
    assert sanitize_device_name(None) == ""
    assert sanitize_device_name("   ...///___   ") == ""

    long_name = "A" * (MAX_DEVICE_NAME_LENGTH + 20)
    assert len(sanitize_device_name(long_name)) == MAX_DEVICE_NAME_LENGTH


def test_build_session_directory_name_combines_device_and_timestamp() -> None:
    started_at = datetime(2026, 12, 2, 14, 8, 31, 123456)
    assert (
        build_session_directory_name(started_at, "UV CAM-7B6B7A49")
        == "UV_CAM-7B6B7A49_20261202_140831_123456"
    )
    assert (
        build_session_directory_name(started_at, "RTSP 192.168.1.10:554")
        == "RTSP_192.168.1.10_554_20261202_140831_123456"
    )
    assert build_session_directory_name(started_at, None) == "20261202_140831_123456"
    assert build_session_directory_name(started_at, "///") == "20261202_140831_123456"
