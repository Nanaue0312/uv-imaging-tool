from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from noise_detect.models import DetectionSettings

CONFIG_PATH = Path.home() / ".noise_detect_tool.json"


class AppConfig:
    def __init__(
        self,
        detection: DetectionSettings | None = None,
        output_directory: Path | None = None,
    ) -> None:
        self.detection = detection or DetectionSettings()
        self.output_directory = output_directory or Path.cwd() / "output"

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
            return cls(
                detection=DetectionSettings.from_dict(detection_raw),
                output_directory=Path(str(output_raw)).expanduser(),
            )
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return cls()

    def save(self, path: Path = CONFIG_PATH) -> None:
        payload = {
            "detection": self.detection.to_dict(),
            "output_directory": str(self.output_directory),
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
