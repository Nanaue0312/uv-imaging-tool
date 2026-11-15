"""Opt-in real USB acceptance harness. Run with PYTHONPATH pointing at a checkout.

Only device 0 / UV CAM-EC50C064 is used; enumeration must be verified beforehand.
No UVC writes are configured. Qt is offscreen: this does not certify native GPU UI.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import time

import cv2
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from noise_detect.camera.capture_worker import VideoDevice
from noise_detect.config import AppConfig
from noise_detect.ui import main_window
from noise_detect.ui.results_dialog import ResultsDialog

parser = argparse.ArgumentParser()
parser.add_argument('--seconds', type=float, required=True)
parser.add_argument('--mode', choices=['monitor', 'record'], required=True)
parser.add_argument('--output', type=Path, required=True)
parser.add_argument('--report', type=Path, required=True)
parser.add_argument('--revision', required=True)
parser.add_argument('--opencv-threads', type=int)
args = parser.parse_args()
if args.opencv_threads is not None:
    cv2.setNumThreads(args.opencv_threads)
args.output.mkdir(parents=True, exist_ok=True)
args.report.parent.mkdir(parents=True, exist_ok=True)

errors = []
reads = [0]
original_capture = cv2.VideoCapture

class CountingCapture:
    def __init__(self, *a, **kw):
        if not a or a[0] != 0:
            raise RuntimeError('Acceptance harness refuses any device except verified USB index 0')
        self.capture = original_capture(*a, **kw)
    def __getattr__(self, name):
        return getattr(self.capture, name)
    def read(self):
        ok, frame = self.capture.read()
        if ok:
            reads[0] += 1
        return ok, frame

cv2.VideoCapture = CountingCapture
main_window.probe_video_devices = lambda: [VideoDevice(0, 'UV CAM-EC50C064', '0x113000022070016')]
AppConfig.load = staticmethod(lambda: AppConfig(output_directory=args.output))
ResultsDialog.exec = lambda self: 0

def report_dialog(*a, **kw):
    errors.append(str(a[2])[:300] if len(a) > 2 else 'UI error')
    return QMessageBox.StandardButton.Ok

QMessageBox.warning = report_dialog
QMessageBox.critical = report_dialog
app = QApplication([])
window = main_window.MainWindow()
window.resize(1180, 700)
window.show()
window.open_button.click()
opened_at = time.monotonic()
started = None
cpu_start = None
read_start = 0
samples = []
finishing = False
final_stats = {}


def publish(state):
    payload = {
        'state': state, 'revision': args.revision, 'source': 'USB UV CAM-EC50C064 (index 0)',
        'mode': args.mode, 'requested_seconds': args.seconds, 'opencv_threads': cv2.getNumThreads(),
        'errors': errors, 'samples': samples, 'result': final_stats,
        'limitations': ['Qt offscreen, not native display/GPU validation',
                        'Read count excludes packets/frames lost inside device or driver',
                        'CPU 100 percent = one core; RSS sampled via ps'],
    }
    temporary = args.report.with_suffix('.tmp')
    temporary.write_text(json.dumps(payload, indent=2), encoding='utf-8')
    os.replace(temporary, args.report)


def finish():
    global finishing, final_stats
    if not finishing:
        finishing = True
        elapsed = time.monotonic() - started if started else 0
        final_stats = {
            'elapsed_seconds': elapsed,
            'cpu_percent_one_core': 100 * (time.process_time() - cpu_start) / elapsed if elapsed else 0,
            'read_frames': reads[0] - read_start,
            'read_fps': (reads[0] - read_start) / elapsed if elapsed else 0,
            'resolution': window.resolution, 'source_fps': window.source_fps,
        }
        window._stop_recording()
        window._close_camera()
    if window.session is not None or window.worker is not None:
        return
    sessions = list(args.output.glob('*/session.json'))
    if sessions:
        metadata = json.loads(sessions[-1].read_text())
        final_stats['recorded_frames'] = metadata['total_frames']
        final_stats['session_status'] = metadata.get('status', 'legacy-completed')
        final_stats['recording_directory'] = str(sessions[-1].parent)
    final_stats['peak_sampled_rss_bytes'] = max((s['rss_bytes'] for s in samples), default=0)
    publish('failed' if errors or final_stats.get('session_status') == 'failed' else 'succeeded')
    window.close()
    print('Acceptance complete:', json.dumps(final_stats), flush=True)
    app.quit()


def tick():
    global started, cpu_start, read_start
    now = time.monotonic()
    if finishing:
        finish()
        return
    if errors:
        finish()
        return
    if started is None:
        if now - opened_at > 15 and not window.source_fps:
            errors.append('Source did not become ready')
            finish()
            return
        if not window.source_fps or now - opened_at < 5:
            return
        if args.mode == 'record':
            window.start_button.click()
            if window.session is None:
                errors.append('Recording did not start')
                finish()
                return
        started, cpu_start, read_start = time.monotonic(), time.process_time(), reads[0]
        publish('running')
        return
    elapsed = now - started
    if not samples or elapsed - samples[-1]['elapsed_seconds'] >= 1:
        rss = int(subprocess.check_output(['ps', '-o', 'rss=', '-p', str(os.getpid())], timeout=2).strip()) * 1024
        samples.append({'elapsed_seconds': elapsed, 'rss_bytes': rss,
                        'read_frames': reads[0] - read_start,
                        'cpu_seconds': time.process_time() - cpu_start})
        if len(samples) % 10 == 0:
            publish('running')
        if len(samples) % 30 == 0:
            print(f'{args.mode}: {elapsed:.1f}s, frames={reads[0]-read_start}, RSS={rss}', flush=True)
    if elapsed >= args.seconds:
        finish()

publish('opening')
timer = QTimer()
timer.setInterval(100)
timer.timeout.connect(tick)
timer.start()
app.exec()
