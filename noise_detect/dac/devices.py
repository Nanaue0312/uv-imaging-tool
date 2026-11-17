"""Bounded subprocess access to native DAC controls; never probes by writing.

Endpoint addresses are routing information, not persistent device identities.
Devices without a unique serial can start a new session, but cannot resume a
saved project after refreshing/reopening the connection.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from dataclasses import asdict, dataclass, field, replace

from .calibration import code
from .mode import mode


def video_key(value: str, platform: str | None = None) -> str:
    platform = platform or sys.platform
    if platform == 'win32':
        return value.lower().removeprefix('@device:pnp:').split('#node=')[0].split('#{')[0]
    if platform == 'darwin':
        try:
            return hex(int(value, 16)) if value.startswith('0x') else value
        except ValueError:
            return value
    return value


@dataclass(frozen=True)
class DeviceDescriptor:
    endpoint: str
    label: str
    video_id: str
    serial_identity: str | None
    attachment: str
    connection_identity: str = field(default_factory=lambda: 'connection:' + uuid.uuid4().hex)
    persistent: bool = True

    @property
    def identity(self) -> str:
        return self.serial_identity if self.serial_identity and self.persistent else self.connection_identity

    def fingerprint(self) -> dict:
        return {k: v for k, v in asdict(self).items() if k not in ('label', 'connection_identity', 'persistent')}


def request(message: dict, *, timeout: float = 45) -> object:
    try:
        with tempfile.TemporaryDirectory(prefix='noise-dac-') as directory:
            if getattr(sys, 'frozen', False):
                # Windows windowed bundles have no sys.stdin/stdout. Transfer
                # JSON via private temporary files, never device data in argv.
                source, destination = Path(directory) / 'request.json', Path(directory) / 'reply.json'
                source.write_text(json.dumps(message), encoding='utf-8')
                command = [sys.executable, '--dac-worker', str(source), str(destination)]
                result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
                if result.returncode or not destination.exists() or destination.stat().st_size > 2_000_000:
                    raise RuntimeError('DAC 控制进程异常退出')
                text = destination.read_text(encoding='utf-8')
            else:
                command = [sys.executable, '-m', 'noise_detect.dac.worker']
                result = subprocess.run(command, input=json.dumps(message), capture_output=True,
                                        text=True, timeout=timeout, check=False)
                if result.returncode or len(result.stdout) > 2_000_000:
                    raise RuntimeError('DAC 控制进程异常退出')
                text = result.stdout
    except subprocess.TimeoutExpired as error:
        raise RuntimeError('DAC 控制超时；设备状态未知，停止标定并检查恢复结果') from error
    try:
        reply = json.loads(text)
    except (ValueError, TypeError) as error:
        raise RuntimeError('DAC 控制返回无效结果') from error
    if not isinstance(reply, dict) or type(reply.get('ok')) is not bool:
        raise RuntimeError('DAC 控制返回无效结果')
    if not reply['ok']:
        raise RuntimeError(str(reply.get('error', 'DAC 控制失败')))
    if 'value' not in reply:
        raise RuntimeError('DAC 控制返回缺少结果')
    return reply['value']


def discover_devices() -> list[DeviceDescriptor]:
    devices = [DeviceDescriptor(**row) for row in request({'operation': 'list'})]
    # A duplicate factory serial does not identify a physical unit.
    return [replace(d, persistent=False)
            if d.serial_identity and sum(x.serial_identity == d.serial_identity for x in devices) > 1
            else d for d in devices]


def match_device(camera_id: str, devices: list[DeviceDescriptor]) -> DeviceDescriptor:
    matches = [d for d in devices if video_key(d.video_id) == video_key(camera_id)]
    if len(matches) != 1:
        raise ValueError('无法唯一关联画面与DAC控制接口；禁止按名称猜测设备')
    return matches[0]


class SetpointConnection:
    def __init__(self, descriptor: DeviceDescriptor):
        self.descriptor = descriptor
        self.identity = descriptor.identity
        self.closed = False

    def _request(self, operation: str, **kwargs):
        if self.closed:
            raise RuntimeError('DAC连接已关闭')
        return request({'operation': operation, 'device': self.descriptor.fingerprint(), **kwargs})

    def read_setpoint(self) -> int:
        return code(self._request('read'))

    def write_setpoint(self, value: int) -> None:
        self._request('write', value=code(value))

    def read_mode(self) -> int:
        return mode(self._request('read_mode'))

    def write_mode(self, value: int) -> None:
        self._request('write_mode', value=mode(value))

    def close(self) -> None:
        self.closed = True
