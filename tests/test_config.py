from pathlib import Path

from noise_detect.config import AppConfig
from noise_detect.models import DetectionSettings


def test_config_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    expected = AppConfig(
        detection=DetectionSettings(white_threshold=201, min_spot_area=9),
        output_directory=tmp_path / "records",
    )
    expected.save(path)

    loaded = AppConfig.load(path)

    assert loaded.detection == expected.detection
    assert loaded.output_directory == expected.output_directory
