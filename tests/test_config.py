from pathlib import Path

from noise_detect.config import AppConfig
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
