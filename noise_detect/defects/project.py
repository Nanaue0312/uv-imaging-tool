"""Marker projects: immutable image blobs and an atomically published manifest."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

from .document import DefectDocument, HEIGHT, WIDTH
from .storage import atomic_write


def _validate_identity(identity: str | None) -> None:
    if identity is not None and (not isinstance(identity, str) or len(identity) > 256
                                 or any(part in identity for part in ('://', '@', '\n', '\r'))):
        raise ValueError('来源标识必须是非敏感设备标识或主机名，不允许 URL 或凭证。')


class MarkerProject:
    def __init__(self, frame: np.ndarray, *, source_kind: str = 'usb', source_identity: str | None = None):
        if frame.dtype != np.uint8 or frame.shape != (HEIGHT, WIDTH, 3):
            raise ValueError('标记快照必须是 1920×1080 的 8-bit RGB 图像。')
        if source_kind not in ('usb', 'rtsp'):
            raise ValueError('不支持的快照来源。')
        # bytes-backed array cannot be made writable by a consumer.
        self.frame = np.frombuffer(frame.tobytes(), dtype=np.uint8).reshape(frame.shape)
        self.source_kind = source_kind
        _validate_identity(source_identity)
        self.source_identity = source_identity
        self.captured_at = datetime.now(timezone.utc).isoformat()
        self.document = DefectDocument()
        self._saved_marks: dict | None = None

    @property
    def dirty(self) -> bool:
        return self._saved_marks is None or self.document.marks != self._saved_marks

    def mark_saved(self) -> None:
        self._saved_marks = self.document.marks


def save_project(directory: Path, project: MarkerProject) -> None:
    _validate_identity(project.source_identity)
    directory.mkdir(parents=True, exist_ok=True)
    ok, image = cv2.imencode('.png', cv2.cvtColor(project.frame, cv2.COLOR_RGB2BGR))
    if not ok:
        raise OSError('无法编码快照。')
    data = image.tobytes()
    digest = hashlib.sha256(data).hexdigest()
    image_name = f'frame-{digest}.png'
    # Publishing a new image must never overwrite the image of the old manifest.
    atomic_write(directory / image_name, data)
    payload = {
        'version': 1, 'width': WIDTH, 'height': HEIGHT,
        'frame': image_name, 'sha256': digest,
        'source_kind': project.source_kind, 'source_identity': project.source_identity,
        'captured_at': project.captured_at,
        'marks': [[x, y, kind] for (x, y), kind in sorted(project.document.marks.items())],
    }
    atomic_write(directory / 'project.json', json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8'))
    project.mark_saved()


def load_project(directory: Path) -> MarkerProject:
    try:
        payload = json.loads((directory / 'project.json').read_text(encoding='utf-8'))
        if (not isinstance(payload, dict) or type(payload.get('version')) is not int
                or payload['version'] != 1 or payload.get('width') != WIDTH or payload.get('height') != HEIGHT):
            raise ValueError('不支持的工程版本或尺寸。')
        name = payload['frame']
        if not isinstance(name, str) or not re.fullmatch(r'frame-[0-9a-f]{64}\.png', name):
            raise ValueError('工程快照文件名无效。')
        path = directory / name
        if path.is_symlink():
            raise ValueError('快照不能是符号链接。')
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if payload['sha256'] != digest or name != f'frame-{digest}.png':
            raise ValueError('快照校验失败。')
        frame = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
        if frame is None or frame.dtype != np.uint8 or frame.shape != (HEIGHT, WIDTH, 3):
            raise ValueError('工程快照必须是 1080p 8-bit 三通道图像。')
        project = MarkerProject(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB), source_kind=payload['source_kind'],
                                source_identity=payload.get('source_identity'))
        captured_at = payload['captured_at']
        if not isinstance(captured_at, str):
            raise ValueError('快照时间无效。')
        datetime.fromisoformat(captured_at)
        project.captured_at = captured_at
        rows = payload['marks']
        if not isinstance(rows, list):
            raise ValueError('工程标记列表无效。')
        marks = {}
        for row in rows:
            if not isinstance(row, list) or len(row) != 3:
                raise ValueError('工程标记无效。')
            x, y, kind = row
            # Validate before constructing dictionary keys from untrusted JSON.
            if any(type(value) is not int for value in row):
                raise ValueError('工程标记必须是整数。')
            if (x, y) in marks:
                raise ValueError('工程有重复坐标。')
            marks[x, y] = kind
        project.document = DefectDocument(marks)
        project.mark_saved()
        return project
    except (KeyError, TypeError, cv2.error) as error:
        raise ValueError('工程文件结构无效。') from error
