"""Publish one reviewed table. Camera-only reload is a separate, opt-in transaction."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
import hashlib
import re
import subprocess
import tempfile
import uuid

from .cal import serialize_cal
from .document import Point
from .flatfield import FlatfieldAsset
from .region_table import compile_region_table, parse_region_table

DIRECTORY = '/oem/usr/share'
TARGET = f'{DIRECTORY}/bad_pixels_1920x1080.cal'
REGION_TARGET = '/userdata/uvc-calibration/regions_1920x1080.bin'
REGION_RELOAD_NOTE = ('区域表已部署并通过 SHA-256 回读，待重新加载。未重启相机应用。'
                      '请在维护窗口重新加载并核对区域表日志、设备序列号及实际画面；旧固件不读取区域表。')
RELOAD_NOTE = ('文件已部署，待重新加载。未重启相机应用。请另行安排中断视频的维护窗口；'
               '旧固件手动重启可能断开 ADB。重载后核对 ImageCalib: applied 的点数、'
               'ImageInpaint: buildRuntimeMap 日志与实际画面。仅重开 PC 预览不能证明生效。')


class DeployError(RuntimeError):
    pass


@dataclass(frozen=True)
class Device:
    serial: str
    details: str  # Includes transport_id where available, to detect a stale selection.


@dataclass(frozen=True)
class Receipt:
    serial: str
    backup: str | None
    target: str = TARGET
    sha256: str = ''

    def recovery(self) -> str:
        target = self.target
        prefix = f'adb -s {self.serial} shell'
        if self.backup is None:
            return (f'部署前没有旧表。若需恢复，请核实仍是该设备及本次文件，再手工移除：\n'
                    f'{prefix} rm -f {target}')
        return (f'请保存旧表备份路径（设备端）：{self.backup}\n若需恢复，请核实设备及备份后手工执行'
                f'（同目录替换，将消耗该备份）：\n{prefix} mv -f {self.backup} {target}')


class Adb:
    def __init__(self, run: Callable = subprocess.run):
        self._run = run

    def _command(self, *args: str) -> str:
        try:
            result = self._run(['adb', *args], capture_output=True, timeout=30,
                               stdin=subprocess.DEVNULL, check=False)
        except FileNotFoundError as exc:
            raise DeployError('找不到 adb，请安装 Android SDK Platform-Tools 并加入 PATH。') from exc
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DeployError(f'无法完成 ADB 操作：{exc}') from exc
        if result.returncode:
            detail = (result.stderr or result.stdout).decode('utf-8', 'replace').strip()
            raise DeployError(f'ADB 操作失败：{detail or result.returncode}')
        return result.stdout.decode('utf-8', 'replace').strip()

    def devices(self, *, serial: str | None = None) -> list[Device]:
        # Initial discovery is the only command which cannot have a serial.
        prefix = ('-s', serial) if serial is not None else ()
        lines = self._command(*prefix, 'devices', '-l').splitlines()
        if not lines or lines[0].strip() != 'List of devices attached':
            raise DeployError('无法识别 adb devices -l 的输出。')
        devices = []
        seen = set()
        for line in lines[1:]:
            fields = line.split(maxsplit=2)
            if len(fields) < 2 or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]*', fields[0]):
                continue
            if fields[0] in seen:
                raise DeployError('ADB 序列号重复；请断开无法区分的设备再刷新。')
            seen.add(fields[0])
            if fields[1] == 'device':
                devices.append(Device(fields[0], fields[2] if len(fields) > 2 else ''))
        return devices

    def deploy(self, marks: Mapping[Point, int], device: Device, *, source_identity: str,
               confirmed_serial: str, native_geometry_confirmed: bool) -> Receipt:
        payload = serialize_cal(marks).encode('ascii')  # rejects empty, invalid, non-1080p points
        return self._publish(payload, TARGET, device, source_identity, confirmed_serial, native_geometry_confirmed)

    def deploy_regions(self, asset: FlatfieldAsset, marks: Mapping[Point, int], device: Device, *,
                       source_identity: str, confirmed_serial: str, native_geometry_confirmed: bool,
                       board_y_domain: str) -> Receipt:
        payload = compile_region_table(asset, marks, source_identity=source_identity,
                                       confirmed_serial=confirmed_serial, native_geometry_confirmed=native_geometry_confirmed,
                                       board_y_domain=board_y_domain)
        return self._publish(payload, REGION_TARGET, device, source_identity, confirmed_serial, native_geometry_confirmed)

    def deploy_region_binary(self, payload: bytes, device: Device) -> Receipt:
        """Validate a compiled UVCRGN1 .bin payload, verify serial match, and publish via ADB."""
        try:
            info = parse_region_table(payload)
        except ValueError as exc:
            raise DeployError(str(exc)) from exc
        if info.serial != device.serial:
            raise DeployError(f'区域表绑定序列号（{info.serial}）与所选设备（{device.serial}）不一致，不允许上传。')
        return self._publish_bytes(payload, REGION_TARGET, device)

    def deploy_npz(self, asset: FlatfieldAsset, device: Device, *, board_y_domain: str = 'decoded-full') -> Receipt:
        """Compile an arbitrary 1920x1080 NPZ asset for ``device`` and publish via ADB."""
        try:
            payload = compile_region_table(
                asset,
                {},
                source_identity=asset.source_identity or device.serial,
                confirmed_serial=device.serial,
                native_geometry_confirmed=True,
                board_y_domain=board_y_domain,
                strict_source=False,
            )
        except ValueError as exc:
            raise DeployError(str(exc)) from exc
        return self._publish_bytes(payload, REGION_TARGET, device, source_identity=asset.source_identity)

    def _camera_service(self, device: Device, receipt: Receipt, *, restart: bool) -> None:
        # Bind the mutating command to the original transport, not a replacement
        # which happens to enumerate with the same serial after unplug/replug.
        match = re.search(r'(?:^|\s)transport_id:([1-9][0-9]*)(?:\s|$)', device.details)
        if (not match or receipt.serial != device.serial or receipt.target not in (REGION_TARGET, TARGET)
                or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._:-]*', device.serial)
                or not re.fullmatch(r'[0-9a-f]{64}', receipt.sha256)):
            raise DeployError('无法绑定本次部署回执与 ADB 连接，不允许自动重载。')
        if device not in self.devices(serial=device.serial):
            raise DeployError('设备离线或 ADB 连接已变化；未发出重启命令。')
        gadget = '/sys/kernel/config/usb_gadget/rockchip'
        guard = (f'[ "$(cat {gadget}/strings/0x409/serialnumber)" = "{device.serial}" ] && '
                 f'[ "$(cat {gadget}/functions/uvc.gs1/independent_control)" = 1 ] && '
                 '[ -x /etc/init.d/S20uvcgadget ] && [ -x /etc/init.d/S21appinit ] && '
                 '/oem/usr/bin/adb-service status || { echo UNSUPPORTED; exit; }; ')
        if receipt.target == TARGET:
            guard += f'if [ -e {REGION_TARGET} ] || [ -L {REGION_TARGET} ]; then echo SHADOWED; exit; fi; '
        guard += (f'sum=$(sha256sum {receipt.target}) && [ ! -L {receipt.target} ] && '
                  f'[ "${{sum%% *}}" = "{receipt.sha256}" ] || {{ echo TABLE_CHANGED; exit; }}; ')
        action = 'echo READY'
        if restart:
            # shell-v1 may not return a remote exit status. Detach with setsid so
            # closing the ADB PTY does not send SIGHUP to the restarted service,
            # and verify the new PID remains alive after a 1s settle window.
            action = ('old=$(pidof rk_mpi_uvc); '
                      'if command -v setsid >/dev/null 2>&1; then '
                      'setsid /etc/init.d/S21appinit restart </dev/null >/dev/null 2>&1; '
                      'else /etc/init.d/S21appinit restart; fi && { '
                      'n=0; while [ "$n" -lt 10 ]; do new=$(pidof rk_mpi_uvc); '
                      'if [ -f /tmp/uvc_app_ready ] && [ -n "$new" ] && [ "$old" != "$new" ]; then '
                      'sleep 1; [ "$(pidof rk_mpi_uvc)" = "$new" ] && { echo CAMERA_UP; exit; }; fi; '
                      'n=$((n+1)); sleep 1; done; }')
        reply = self._command('-t', match[1], 'shell', guard + action).splitlines()
        result = reply[-1] if reply else ''
        if result == 'SHADOWED':
            raise DeployError('设备已有优先级更高的区域表；本次 CAL 不会单独生效。请将旧硬点合并进区域工程。')
        if result == 'TABLE_CHANGED':
            raise DeployError('设备文件校验与本次回执不符或无法核实；未重启。')
        if result == 'UNSUPPORTED':
            raise DeployError('未确认目标为就绪的分服务固件；仅支持手动核对与加载。')
        if result != ('CAMERA_UP' if restart else 'READY'):
            raise DeployError('未收到预期的设备回执；请人工核实状态，不要自动重试。')

    def check_reload(self, device: Device, receipt: Receipt) -> None:
        self._camera_service(device, receipt, restart=False)

    def reload_camera(self, device: Device, receipt: Receipt) -> None:
        self._camera_service(device, receipt, restart=True)

    def _publish(self, payload, target, device, source_identity, confirmed_serial, native_geometry_confirmed):
        if (not isinstance(source_identity, str) or not source_identity.strip()
                or confirmed_serial != device.serial or native_geometry_confirmed is not True):
            raise DeployError('请核对采集来源、目标设备序列号和原生几何。')
        return self._publish_bytes(payload, target, device, source_identity=source_identity)

    def _publish_bytes(self, payload: bytes, target: str, device: Device, *, source_identity: str | None = None) -> Receipt:
        serial = device.serial
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]*', serial):
            raise DeployError('无效的 ADB 序列号。')

        def check_device():
            online = self.devices(serial=serial)
            if device not in online:
                raise DeployError('目标设备已离线或连接已改变；请刷新并重新核对。')
            # UVC identifiers usually aren't ADB serials; don't guess by substring.
            # If the capture does name another online serial exactly, fail closed.
            if (isinstance(source_identity, str) and source_identity.strip()
                    and any(d.serial == source_identity.strip() and d.serial != serial for d in online)):
                raise DeployError('采集来源标识匹配另一台在线设备，不能部署。')

        def shell(script):
            return self._command('-s', serial, 'shell', script)

        def checked(script):
            # Legacy adbd shell v1 may return host exit code 0 on remote failure.
            reply = shell(f'{script} && echo DEPLOY_OK')
            if reply != 'DEPLOY_OK':
                raise DeployError(f'设备未确认操作成功：{reply or "无回应"}')

        check_device()
        directory, name = target.rsplit('/', 1)  # Device paths are POSIX even on Windows hosts.
        if target == REGION_TARGET:
            checked(f'[ ! -L {directory} ] && mkdir -p {directory}')
        stem = f'{directory}/.{name}.{uuid.uuid4().hex}'
        checksum = hashlib.sha256(payload).digest()
        stage, backup = stem + '.tmp', stem + '.bak'
        receipt = None
        publishing = False
        stage_created = False
        try:
            # Test actual write access, not mode bits; never try remounting.
            checked(f'set -C; : > {stage}')
            stage_created = True
            kind = shell(f'if [ -L {target} ]; then echo other; elif [ -f {target} ]; then echo file; '
                         f'elif [ ! -e {target} ]; then echo absent; else echo other; fi')
            if kind == 'file':
                checked(f'cp -p {target} {backup} && cmp -s {target} {backup}')
                receipt = Receipt(serial, backup, target, checksum.hex())
                unchanged = f'[ -f {target} ] && cmp -s {target} {backup}'
            elif kind == 'absent':
                receipt = Receipt(serial, None, target, checksum.hex())
                unchanged = f'[ ! -e {target} ]'
            else:
                raise DeployError('目标状态未知或不是常规文件，未替换。')

            with tempfile.TemporaryDirectory() as work:
                source = Path(work) / name
                readback = Path(work) / 'readback'
                source.write_bytes(payload)
                self._command('-s', serial, 'push', str(source), stage)
                checked(f'chmod 644 {stage}')
                self._command('-s', serial, 'pull', stage, str(readback))
                if hashlib.sha256(readback.read_bytes()).digest() != checksum:
                    raise DeployError('临时表回读字节不一致。')
                check_device()
                publishing = True
                checked(f'[ ! -L {target} ] && {unchanged} && mv -f {stage} {target}')
                # A fresh local path cannot accidentally satisfy verification with an earlier pull.
                final = Path(work) / 'published'
                self._command('-s', serial, 'pull', target, str(final))
                if hashlib.sha256(final.read_bytes()).digest() != checksum:
                    raise DeployError('最终文件回读字节不一致。')
            return receipt
        except (OSError, DeployError) as exc:
            message = ('替换结果未确认，请勿重试或重启；重连后先核对最终文件。' if publishing
                       else '未替换目标表。请检查设备连接、目录权限及可用空间；不会自动 remount。')
            if receipt and (publishing or receipt.backup):
                message += '\n' + receipt.recovery()
            if stage_created:
                try:
                    checked(f'rm -f {stage}')
                except DeployError:
                    message += f'\n未能确认清理临时文件：{stage}'
            raise DeployError(f'{exc}\n{message}') from exc
