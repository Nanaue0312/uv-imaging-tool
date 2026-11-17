"""Device-independent manual points, firmware LUT and editable projects.

The interpolation and delivery format follow dac-curve-gui/manual_calibration.py;
this module has no import-time hardware access or dependency on that repository.
"""
from __future__ import annotations

import csv
import io
import json
import math
import struct
import zipfile
import zlib
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from noise_detect.defects.storage import atomic_write
from .mode import MODE_PROTOCOL, mode

NODE_X = (*range(0, 4096, 256), 4095)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def code(value: object) -> int:
    if type(value) is not int or not 0 <= value <= 4095:
        raise ValueError('设定值/输出码必须为0–4095整数')
    return value


@dataclass(frozen=True)
class ManualPoint:
    x: int
    y: int
    reference_mean: float
    target_mean: float
    recorded_utc: str

    def __post_init__(self):
        code(self.x)
        code(self.y)
        if self.x not in NODE_X:
            raise ValueError('不是固定17点中的参考输入')
        for value in (self.reference_mean, self.target_mean):
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 255:
                raise ValueError('画面亮度必须为0–255有限数值')
        try:
            timestamp = datetime.fromisoformat(self.recorded_utc)
        except (TypeError, ValueError) as error:
            raise ValueError('标定点时间无效') from error
        if timestamp.tzinfo is None:
            raise ValueError('标定点时间必须包含时区')


class CalibrationProject:
    def __init__(self, target_identity: str, reference_identity: str):
        if not all(type(v) is str and v.strip() for v in (target_identity, reference_identity)):
            raise ValueError('需要两台设备的明确身份')
        if target_identity == reference_identity:
            raise ValueError('目标与参考不能是同一台设备')
        self.target_identity = target_identity
        self.reference_identity = reference_identity
        self._points: dict[int, ManualPoint] = {}
        self.sessions: list[dict] = []

    @property
    def points(self) -> tuple[ManualPoint, ...]:
        return tuple(self._points[x] for x in sorted(self._points))

    def record(self, point: ManualPoint) -> None:
        if not isinstance(point, ManualPoint):
            raise ValueError('无效标定点')
        self._points[point.x] = point

    def require_devices(self, target_identity: str, reference_identity: str) -> None:
        if (target_identity, reference_identity) != (self.target_identity, self.reference_identity):
            raise ValueError('设备身份不匹配，不能续标；可查看或导出已有有效结果')

    def save(self, path: Path) -> None:
        doc = {'format': 'dac-calibration-project', 'version': 2,
               'target_identity': self.target_identity, 'reference_identity': self.reference_identity,
               'points': [asdict(p) for p in self.points], 'sessions': self.sessions}
        atomic_write(Path(path), json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8'))

    @classmethod
    def load(cls, path: Path) -> CalibrationProject:
        path = Path(path)
        if path.stat().st_size > 2_000_000:
            raise ValueError('标定工程过大')
        try:
            doc = json.loads(path.read_text(encoding='utf-8'))
            if (not isinstance(doc, dict) or doc.get('format') != 'dac-calibration-project'
                    or type(doc.get('version')) is not int or doc['version'] not in (1, 2)):
                raise ValueError('不支持的标定工程版本')
            result = cls(doc['target_identity'], doc['reference_identity'])
            rows = doc['points']
            if not isinstance(rows, list) or len(rows) > 17:
                raise ValueError('标定点列表无效')
            for row in rows:
                point = ManualPoint(**row)
                if point.x in result._points:
                    raise ValueError('工程含重复参考输入')
                result.record(point)
            sessions = doc.get('sessions', [])
            if not isinstance(sessions, list) or len(sessions) > 1000:
                raise ValueError('标定会话历史无效')
            for entry in sessions:
                if not isinstance(entry, dict):
                    raise ValueError('标定会话记录无效')
                code(entry['original_target'])
                code(entry['original_reference'])
                if entry.get('identity_confirmed') is not True:
                    raise ValueError('缺少标定前提确认')
                # Legacy sessions remain historical evidence only; every new
                # session independently queries and verifies the device modes.
                if 'mode_protocol' in entry:
                    if entry['mode_protocol'] != MODE_PROTOCOL:
                        raise ValueError('不支持的 DAC 模式协议')
                    mode(entry['original_target_mode'])
                    mode(entry['original_reference_mode'])
                    if type(entry['target_linear_verified']) is not bool:
                        raise ValueError('模式确认记录无效')
                    results = entry['restore_results']
                    if (not isinstance(results, dict)
                            or not set(results) <= {'target_input', 'target_mode',
                                                    'reference_input', 'reference_mode'}
                            or any(v not in ('verified', 'unknown') for v in results.values())):
                        raise ValueError('模式恢复记录无效')
                for key in ('started_utc', 'stopped_utc'):
                    value = entry.get(key)
                    if value is None and key == 'stopped_utc':
                        continue
                    if not isinstance(value, str) or datetime.fromisoformat(value).tzinfo is None:
                        raise ValueError('会话时间无效')
                errors = entry.get('restore_errors')
                if errors is not None and (not isinstance(errors, list)
                        or not all(isinstance(e, str) for e in errors)):
                    raise ValueError('恢复结果无效')
                result.sessions.append(entry)
            return result
        except (KeyError, TypeError, UnicodeError, json.JSONDecodeError) as error:
            raise ValueError('标定工程格式无效') from error

    def lut(self) -> tuple[int, ...]:
        if set(self._points) != set(NODE_X):
            raise ValueError(f'需要全部17点，当前{len(self._points)}/17')
        for a, b in zip(self.points, self.points[1:]):
            if a.y > b.y:
                raise ValueError(f'下降冲突：x={a.x}的y={a.y} > x={b.x}的y={b.y}')
        values = []
        for x in range(4096):
            index = min(x // 256, 15)
            a, b = self._points[NODE_X[index]], self._points[NODE_X[index + 1]]
            width = b.x - a.x
            values.append(a.y + (2 * (x - a.x) * (b.y - a.y) + width) // (2 * width))
        return tuple(values)

    def export_bundle(self) -> bytes:
        lut = self.lut()
        payload = struct.pack('<4096H', *lut)
        doc = {
            'format': 'dac-manual-lut', 'version': 1, 'created_utc': utc_now(),
            'device_applied': False, 'selected_source': 'manual',
            'metadata': {'target_identity': self.target_identity, 'reference_identity': self.reference_identity,
                         'sessions': self.sessions},
            'target_identity_confirmation': 'manual' if self.sessions else 'not_recorded',
            'fit': {'method': 'piecewise_linear_half_up', 'manual_inputs': list(NODE_X),
                    'verified_inputs': [], 'all_inputs_verified': False, 'monotonic_correction': False},
            'mapping': {'count': 4096, 'encoding': 'uint16-le', 'bytes': len(payload),
                        'crc32_ieee': f'{zlib.crc32(payload) & 0xffffffff:08x}', 'values': lut},
            'manual_points': [asdict(p) for p in self.points],
            'warning': '人工匹配；插值点未经实测，不代表已部署或效果已验证。',
        }
        csv_out = io.StringIO(newline='')
        writer = csv.writer(csv_out)
        writer.writerow(['x', 'y', 'manual_point', 'reference_mean', 'target_mean'])
        for x, y in enumerate(lut):
            point = self._points.get(x)
            writer.writerow([x, y, int(point is not None),
                             point.reference_mean if point else '', point.target_mean if point else ''])
        out = io.BytesIO()
        with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('curve.bin', payload)
            archive.writestr('curve.csv', csv_out.getvalue())
            archive.writestr('curve.json', json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False))
        return out.getvalue()
