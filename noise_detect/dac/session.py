"""Manual device-control lifecycle, independent of Qt and platform adapters.

A single owner must serialize calls. Samples carry capture-time monotonic stamps,
not the time a queued UI callback happened to run.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from .calibration import CalibrationProject, ManualPoint, NODE_X, code, utc_now


class SetpointDevice(Protocol):
    identity: str

    def read_setpoint(self) -> int: ...
    def write_setpoint(self, value: int) -> None: ...


@dataclass(frozen=True)
class BrightnessSample:
    mean: float
    captured_at: float


class ManualSession:
    def __init__(self, project: CalibrationProject, target: SetpointDevice,
                 reference: SetpointDevice, *, confirmed: bool,
                 settle_seconds: float = 0.5, clock: Callable[[], float] = time.monotonic):
        if confirmed is not True:
            raise ValueError('必须人工确认恒等映射、曝光增益与场景条件')
        project.require_devices(target.identity, reference.identity)
        if not math.isfinite(settle_seconds) or settle_seconds < 0:
            raise ValueError('稳定时间必须为有限非负数')
        # Both values are backed up before any writes, including failure paths.
        original_target = code(target.read_setpoint())
        original_reference = code(reference.read_setpoint())
        self.project, self.target, self.reference = project, target, reference
        self.settle_seconds, self.clock = settle_seconds, clock
        self.active = True
        self.x = self.y = None
        self.ready_at = float('inf')
        self.evidence = {'original_target': original_target, 'original_reference': original_reference,
                         'identity_confirmed': True, 'started_utc': utc_now(),
                         'stopped_utc': None, 'restore_errors': None}
        project.sessions.append(self.evidence)

    def _require_active(self):
        if not self.active:
            raise RuntimeError('标定已停止，需要重新连接并确认后开始')

    @staticmethod
    def _set(device: SetpointDevice, value: int):
        device.write_setpoint(code(value))
        if code(device.read_setpoint()) != value:
            raise ValueError('输入读回不一致，请检查dac_source和设备状态')

    def select(self, x: int) -> None:
        self._require_active()
        if code(x) not in NODE_X:
            raise ValueError('请选择固定17点中的参考输入')
        y = next((p.y for p in self.project.points if p.x == x), x)
        self.x = self.y = None
        self.ready_at = float('inf')
        try:
            self._set(self.reference, x)
            self._set(self.target, y)
        except Exception:
            self.stop()
            raise
        self.x, self.y = x, y
        self.ready_at = self.clock() + self.settle_seconds

    def adjust(self, y: int) -> None:
        self._require_active()
        code(y)
        if self.x is None:
            raise ValueError('请先选择参考点')
        self.y = None
        self.ready_at = float('inf')
        try:
            self._set(self.target, y)
        except Exception:
            self.stop()
            raise
        self.y = y
        self.ready_at = self.clock() + self.settle_seconds

    def record(self, reference: BrightnessSample, target: BrightnessSample) -> None:
        self._require_active()
        if self.x is None or self.y is None:
            raise ValueError('请先选择参考点并成功设置目标输入')
        try:
            if code(self.reference.read_setpoint()) != self.x or code(self.target.read_setpoint()) != self.y:
                raise ValueError('输入读回不一致，标定停止')
        except Exception:
            self.stop()
            raise
        now = self.clock()
        for sample in (reference, target):
            if (not math.isfinite(sample.captured_at) or sample.captured_at < self.ready_at
                    or not 0 <= now - sample.captured_at <= 2):
                raise ValueError('两路画面尚未稳定、已过期或时间无效')
        point = ManualPoint(self.x, self.y, reference.mean, target.mean, utc_now())
        self.project.record(point)

    def stop(self) -> tuple[str, ...]:
        if not self.active:
            return tuple(self.evidence['restore_errors'] or ())
        self.active = False
        self.x = self.y = None
        self.ready_at = float('inf')
        errors = []
        # Try each independently; a failed/disconnected reference must not prevent
        # attempting target restoration. No automatic retry after this shutdown.
        for name, device, value in (
            ('参考', self.reference, self.evidence['original_reference']),
            ('目标', self.target, self.evidence['original_target']),
        ):
            try:
                self._set(device, value)
            except Exception as error:
                errors.append(f'{name}输入恢复失败：{error}')
        self.evidence['restore_errors'] = errors
        self.evidence['stopped_utc'] = utc_now()
        return tuple(errors)
