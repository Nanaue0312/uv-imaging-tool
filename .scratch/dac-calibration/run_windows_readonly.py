"""Windows acceptance probe: enumerate only; never start cameras or write controls."""
import json
import platform
import sys
from dataclasses import asdict
from pathlib import Path

from PySide6.QtWidgets import QApplication
from PySide6.QtMultimedia import QMediaDevices

from noise_detect.dac.devices import discover_devices, match_device
from noise_detect.dac.native.backend_windows import _interfaces

app = QApplication([])
report = {
    'python': sys.version, 'platform': platform.platform(),
    'scope': 'read-only device and capability enumeration; no capture or setpoint writes',
    'qt_cameras': [{'id': bytes(d.id()).decode(), 'name': d.description()}
                   for d in QMediaDevices.videoInputs()],
    'ks_interfaces': list(_interfaces()),
}
try:
    devices = discover_devices()
    report['dac_devices'] = [asdict(d) for d in devices]
    for camera in report['qt_cameras']:
        try:
            camera['matched_control'] = match_device(camera['id'], devices).endpoint
        except ValueError as error:
            camera['match_error'] = str(error)
except Exception as error:
    report['discovery_error'] = str(error)
path = Path(sys.argv[1])
path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps(report, ensure_ascii=False, indent=2))
