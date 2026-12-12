import json
from pathlib import Path

from noise_detect.config import (
    AppConfig,
    MODULE_DAC_CALIB,
    MODULE_IMAGE_CALIB,
    MODULE_NOISE_DETECT,
    default_output_directory,
)
from noise_detect.models import DetectionSettings, UsbPuControlSettings


def test_config_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    expected = AppConfig(
        detection=DetectionSettings(white_threshold=201, min_spot_area=9),
        output_directory=tmp_path / "records",
        usb_pu_controls=UsbPuControlSettings(brightness=10.0, contrast=20.0),
        export_spot_coordinates=True,
    )
    expected.save(path)

    loaded = AppConfig.load(path)

    assert loaded.detection == expected.detection
    assert loaded.output_directory == expected.output_directory
    assert loaded.usb_pu_controls == expected.usb_pu_controls
    assert loaded.export_spot_coordinates is True


def test_default_output_and_module_subdirectories(tmp_path: Path) -> None:
    cfg = AppConfig()
    assert cfg.output_directory == default_output_directory()
    custom = AppConfig(output_directory=tmp_path)
    assert custom.module_output_directory(MODULE_NOISE_DETECT) == tmp_path / "noise-detect"
    assert custom.module_output_directory(MODULE_IMAGE_CALIB) == tmp_path / "image-calib"
    assert custom.module_output_directory(MODULE_DAC_CALIB) == tmp_path / "dac-calib"


def test_legacy_output_directory_is_not_used_as_a_module_root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "config.json"
    for legacy in (tmp_path / "output", tmp_path / "noise-detect", default_output_directory() / "noise-detect"):
        path.write_text(json.dumps({"output_directory": str(legacy), "export_spot_coordinates": True}))
        config = AppConfig.load(path)
        assert config.output_directory == default_output_directory()
        assert config.export_spot_coordinates is True

    custom = tmp_path / "records"
    path.write_text(json.dumps({"output_directory": str(custom)}))
    assert AppConfig.load(path).output_directory == custom

    # A root explicitly selected after the upgrade must survive a restart.
    AppConfig(output_directory=tmp_path / "output").save(path)
    assert AppConfig.load(path).output_directory == tmp_path / "output"
