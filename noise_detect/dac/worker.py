"""One bounded native DAC operation, run without Qt/OpenCV imports."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from .calibration import code
from .mode import mode


def backend():
    if sys.platform == 'darwin':
        from .native import backend_macos as result
    elif sys.platform == 'win32':
        from .native import backend_windows as result
    elif sys.platform.startswith('linux'):
        from .native import backend_linux as result
    else:
        raise RuntimeError('此平台尚无DAC控制后端')
    return result


def describe(endpoint, label, device):
    serial_identity = None
    attachment = endpoint
    video_id = endpoint
    if sys.platform == 'darwin':
        if device.location is None:
            raise RuntimeError('USB位置不明确，禁止控制同型号设备')
        video_id = f'0x{device.location:x}{device.vid:04x}{device.pid:04x}'
        attachment = f'{device.dev.bus}:{device.dev.address}'
        try:
            serial = device.dev.serial_number
        except Exception:
            serial = None
        if serial and serial.strip():
            serial_identity = f'usb:{device.vid:04x}:{device.pid:04x}:{serial.strip()}'
    elif sys.platform.startswith('linux'):
        path = Path('/sys/class/video4linux') / Path(endpoint).name / 'device'
        for parent in (path.resolve(), *path.resolve().parents):
            if (parent / 'idVendor').exists() and (parent / 'idProduct').exists():
                attachment = str(parent.stat().st_ino)
                serial_path = parent / 'serial'
                serial = serial_path.read_text().strip() if serial_path.exists() else ''
                if serial:
                    serial_identity = 'usb:%s:%s:%s' % (
                        (parent / 'idVendor').read_text().strip(),
                        (parent / 'idProduct').read_text().strip(), serial)
                break
    elif sys.platform == 'win32':
        video_id = endpoint.split('#node=')[0]
        # Windows-generated instance components contain '&' and are NOT serials.
        match = re.search(r'vid_([0-9a-f]{4})&pid_([0-9a-f]{4})[^#]*#([^#]+)#', video_id, re.I)
        if match and '&' not in match[3]:
            serial_identity = f'usb:{match[1].lower()}:{match[2].lower()}:{match[3].lower()}'
    return dict(endpoint=endpoint, label=label, video_id=video_id,
                serial_identity=serial_identity, attachment=attachment)


def execute(message):
    native = backend()
    operation = message['operation']
    if operation == 'list':
        results = []
        for endpoint, label in native.list_devices():
            device = native.open_device(endpoint)
            try:
                mode(device.get_mode())
                code(device.get_saturation())
                results.append(describe(endpoint, label, device))
            finally:
                device.close()
        return results
    if operation not in ('read', 'write', 'read_mode', 'write_mode'):
        raise ValueError('不支持的DAC操作')
    expected = message['device']
    device = native.open_device(expected['endpoint'])
    try:
        actual = describe(expected['endpoint'], '', device)
        actual.pop('label')
        if actual != expected:
            raise RuntimeError('设备身份或连接已变化，拒绝操作')
        if operation == 'read_mode':
            return mode(device.get_mode())
        if operation == 'write_mode':
            device.set_mode(mode(message['value']))
            return None
        if operation == 'read':
            return code(device.get_saturation())
        device.set_saturation(code(message['value']))
        return None
    finally:
        device.close()


def main():
    try:
        if len(sys.argv) == 4 and sys.argv[1] == '--dac-worker':
            source = Path(sys.argv[2])
            if source.stat().st_size > 65536:
                raise ValueError('请求过大')
            raw = source.read_text(encoding='utf-8')
        else:
            raw = sys.stdin.read(65537)
        if len(raw) > 65536:
            raise ValueError('请求过大')
        value = execute(json.loads(raw))
        reply = {'ok': True, 'value': value}
    except Exception as error:
        reply = {'ok': False, 'error': str(error)[:2000]}
    text = json.dumps(reply, ensure_ascii=False, allow_nan=False)
    if len(sys.argv) == 4 and sys.argv[1] == '--dac-worker':
        Path(sys.argv[3]).write_text(text, encoding='utf-8')
    else:
        print(text)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
