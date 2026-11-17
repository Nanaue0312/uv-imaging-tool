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
from .mode import NORMAL, CALIBRATION_LINEAR, MODE_PROTOCOL, mode


class SetpointDevice(Protocol):
    identity: str

    def read_setpoint(self) -> int: ...
    def write_setpoint(self, value: int) -> None: ...
    def read_mode(self) -> int: ...
    def write_mode(self, value: int) -> None: ...


class SessionStartError(RuntimeError):
    """Keep partial-start recovery evidence available to the UI."""

    def __init__(self, session: ManualSession, cause: Exception):
        self.session = session
        errors = session.stop()
        super().__init__(f'进入标定模式失败：{cause}；' +
                         ('；'.join(errors) if errors else '原输入与模式已恢复'))


@dataclass(frozen=True)
class BrightnessSample:
    mean: float
    captured_at: float


class ManualSession:
    def __init__(self, project: CalibrationProject, target: SetpointDevice,
                 reference: SetpointDevice, *, confirmed: bool,
                 settle_seconds: float = 0.5, clock: Callable[[], float] = time.monotonic):
        if confirmed is not True:
            raise ValueError('必须人工确认曝光增益与场景条件')
        project.require_devices(target.identity, reference.identity)
        if not math.isfinite(settle_seconds) or settle_seconds < 0:
            raise ValueError('稳定时间必须为有限非负数')
        # Back up both devices completely before the first write.
        original_target_mode = mode(target.read_mode())
        original_reference_mode = mode(reference.read_mode())
        original_target = code(target.read_setpoint())
        original_reference = code(reference.read_setpoint())
        if original_target_mode != NORMAL or original_reference_mode != NORMAL:
            raise ValueError('检测到残留线性模式；请先点击“恢复正常模式”并确认，再开始标定')
        self.project, self.target, self.reference = project, target, reference
        self.settle_seconds, self.clock = settle_seconds, clock
        self.active = True
        self.x = self.y = None
        self.ready_at = float('inf')
        self.evidence = {'original_target': original_target, 'original_reference': original_reference,
                         'mode_protocol': MODE_PROTOCOL,
                         'original_target_mode': original_target_mode,
                         'original_reference_mode': original_reference_mode,
                         'target_linear_verified': False, 'restore_results': {},
                         'identity_confirmed': True, 'started_utc': utc_now(),
                         'stopped_utc': None, 'restore_errors': None}
        project.sessions.append(self.evidence)
        try:
            self._set_mode(target, CALIBRATION_LINEAR)
            self._check_modes()
            self.evidence['target_linear_verified'] = True
            self.ready_at = self.clock() + self.settle_seconds
        except Exception as error:
            raise SessionStartError(self, error) from error

    def _require_active(self):
        if not self.active:
            raise RuntimeError('标定已停止，需要重新连接并确认后开始')

    @staticmethod
    def _set(device: SetpointDevice, value: int):
        device.write_setpoint(code(value))
        if code(device.read_setpoint()) != value:
            raise ValueError('输入读回不一致，请检查dac_source和设备状态')

    @staticmethod
    def _set_mode(device: SetpointDevice, value: int) -> None:
        device.write_mode(mode(value))
        if mode(device.read_mode()) != value:
            raise ValueError('DAC 模式读回不一致')

    def _check_modes(self) -> None:
        if (mode(self.target.read_mode()) != CALIBRATION_LINEAR
                or mode(self.reference.read_mode()) != NORMAL):
            raise ValueError('DAC 模式变化：目标必须为线性模式，参考必须为正常模式')

    def select(self, x: int) -> None:
        self._require_active()
        if code(x) not in NODE_X:
            raise ValueError('请选择固定17点中的参考输入')
        y = next((p.y for p in self.project.points if p.x == x), x)
        self.x = self.y = None
        self.ready_at = float('inf')
        try:
            self._check_modes()
            self._set(self.reference, x)
            self._set(self.target, y)
            self._check_modes()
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
            self._check_modes()
            self._set(self.target, y)
            self._check_modes()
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
            self._check_modes()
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
        # Each step is independent: even a failed input restore must not leave
        # the target in linear mode without attempting mode restoration.
        for name, key, device in (('参考', 'reference', self.reference),
                                  ('目标', 'target', self.target)):
            for kind in ('input', 'mode'):
                result_key = f'{key}_{kind}'
                try:
                    if kind == 'input':
                        self._set(device, self.evidence[f'original_{key}'])
                    else:
                        original = self.evidence[f'original_{key}_mode']
                        try:
                            current = mode(device.read_mode())
                        except Exception:
                            current = None
                        if current != original:
                            self._set_mode(device, original)
                    self.evidence['restore_results'][result_key] = 'verified'
                except Exception as error:
                    self.evidence['restore_results'][result_key] = 'unknown'
                    label = '输入' if kind == 'input' else '模式'
                    errors.append(f'{name}{label}恢复失败：{error}')
        self.evidence['restore_errors'] = errors
        self.evidence['stopped_utc'] = utc_now()
        return tuple(errors)
