"""In-memory reference frame, manual marks and reviewed scan associations."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

import numpy as np

from .document import DefectDocument, HEIGHT, WIDTH


def _validate_identity(identity: str | None) -> None:
    if identity is not None and (not isinstance(identity, str) or len(identity) > 256
                                 or any(part in identity for part in ('://', '@', '\n', '\r'))):
        raise ValueError('来源标识必须是非敏感设备标识或主机名，不允许 URL 或凭证。')


@dataclass(frozen=True)
class ScanRecord:
    """The most recent review and the capture sets behind its retained soft fit."""
    directories: tuple[str, str, str]
    asset: bytes | None = None
    cal_export: str | None = None
    soft_export: str | None = None
    # A later hard-only scan must not relabel an earlier soft fit's input frames.
    asset_directories: tuple[str, str, str] | None = None

    def __post_init__(self):
        groups = [self.directories] + ([self.asset_directories] if self.asset_directories is not None else [])
        if (any(not isinstance(group, tuple) or len(group) != 3 or
                not all(isinstance(path, str) and path for path in group) for group in groups)
                or any(path is not None and not isinstance(path, str) for path in (self.cal_export, self.soft_export))):
            raise ValueError('平场扫描关联无效。')


class MarkerProject:
    def __init__(self, frame: np.ndarray, *, source_kind: str = 'usb', source_identity: str | None = None):
        if frame.dtype != np.uint8 or frame.shape != (HEIGHT, WIDTH, 3):
            raise ValueError('标记快照必须是 1920×1080 的 8-bit RGB 图像。')
        if source_kind not in ('usb', 'rtsp'):
            raise ValueError('不支持的快照来源。')
        _validate_identity(source_identity)
        # bytes-backed array cannot be made writable by a consumer.
        self.frame = np.frombuffer(frame.tobytes(), dtype=np.uint8).reshape(frame.shape)
        self.source_kind = source_kind
        self.source_identity = source_identity
        self.captured_at = datetime.now(timezone.utc).isoformat()
        self.document = DefectDocument()
        self.native_confirmed = False
        self.scan: ScanRecord | None = None
