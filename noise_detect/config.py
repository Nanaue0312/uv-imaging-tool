from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from typing import Any

from noise_detect.models import DetectionSettings, UsbPuControlSettings

CONFIG_PATH = Path.home() / ".noise_detect_tool.json"
MODULE_NOISE_DETECT = "noise-detect"
MODULE_IMAGE_CALIB = "image-calib"
MODULE_DAC_CALIB = "dac-calib"


def default_output_directory() -> Path:
    if os.name == "posix" and Path("/tmp").exists():
        return Path("/tmp")
    return Path(tempfile.gettempdir())


def _load_output_root(raw: dict[str, Any]) -> Path:
    if raw.get("output_root"):
        return Path(raw["output_root"]).expanduser()

    # Older versions stored a shared destination, not a parent for module folders.
    default = default_output_directory()
    if not raw.get("output_directory"):
        return default
    legacy = Path(raw["output_directory"]).expanduser()
    cwd = Path.cwd()
    if legacy.absolute() in (cwd / "output", cwd / MODULE_NOISE_DETECT, default / MODULE_NOISE_DETECT):
        return default
    return legacy


class AppConfig:
    def __init__(
        self,
        detection: DetectionSettings | None = None,
        output_directory: Path | None = None,
        usb_pu_controls: UsbPuControlSettings | None = None,
        export_spot_coordinates: bool = False,
    ) -> None:
        self.detection = detection or DetectionSettings()
        self.output_directory = output_directory or default_output_directory()
        self.usb_pu_controls = usb_pu_controls or UsbPuControlSettings()
        self.export_spot_coordinates = export_spot_coordinates

    def module_output_directory(self, module: str) -> Path:
        return self.output_directory / module

    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> AppConfig:
        if not path.exists():
            return cls()
        try:
            raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
            detection_raw = raw.get("detection", {})
            if not isinstance(detection_raw, dict):
                raise ValueError("detection 配置必须是对象。")
            usb_pu_raw = raw.get("usb_pu_controls", {})
            if not isinstance(usb_pu_raw, dict):
                raise ValueError("usb_pu_controls 配置必须是对象。")
            export_coordinates_raw = raw.get("export_spot_coordinates", False)
            if isinstance(export_coordinates_raw, bool):
                export_coordinates = export_coordinates_raw
            elif isinstance(export_coordinates_raw, str) and export_coordinates_raw.lower() in {
                "true",
                "false",
            }:
                export_coordinates = export_coordinates_raw.lower() == "true"
            else:
                raise ValueError("export_spot_coordinates 配置必须是布尔值。")
            return cls(
                detection=DetectionSettings.from_dict(detection_raw),
                output_directory=_load_output_root(raw),
                usb_pu_controls=UsbPuControlSettings.from_dict(usb_pu_raw),
                export_spot_coordinates=export_coordinates,
            )
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return cls()

    def save(self, path: Path = CONFIG_PATH) -> None:
        payload = {
            "detection": self.detection.to_dict(),
            "output_root": str(self.output_directory),
            "usb_pu_controls": self.usb_pu_controls.to_dict(),
            "export_spot_coordinates": self.export_spot_coordinates,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
