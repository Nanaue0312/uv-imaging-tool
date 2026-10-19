from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from noise_detect.models import DetectionSettings, UsbPuControlSettings

CONFIG_PATH = Path.home() / ".noise_detect_tool.json"


class AppConfig:
    def __init__(
        self,
        detection: DetectionSettings | None = None,
        output_directory: Path | None = None,
        usb_pu_controls: UsbPuControlSettings | None = None,
        export_spot_coordinates: bool = False,
    ) -> None:
        self.detection = detection or DetectionSettings()
        self.output_directory = output_directory or Path.cwd() / "output"
        self.usb_pu_controls = usb_pu_controls or UsbPuControlSettings()
        self.export_spot_coordinates = export_spot_coordinates

    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> AppConfig:
        if not path.exists():
            return cls()
        try:
            raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
            detection_raw = raw.get("detection", {})
            if not isinstance(detection_raw, dict):
                raise ValueError("detection 配置必须是对象。")
            output_raw = raw.get("output_directory", str(Path.cwd() / "output"))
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
                output_directory=Path(str(output_raw)).expanduser(),
                usb_pu_controls=UsbPuControlSettings.from_dict(usb_pu_raw),
                export_spot_coordinates=export_coordinates,
            )
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return cls()

    def save(self, path: Path = CONFIG_PATH) -> None:
        payload = {
            "detection": self.detection.to_dict(),
            "output_directory": str(self.output_directory),
            "usb_pu_controls": self.usb_pu_controls.to_dict(),
            "export_spot_coordinates": self.export_spot_coordinates,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
