import time
from dataclasses import dataclass

import cv2
import numpy as np
import pytest
from PySide6.QtCore import QSize
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from noise_detect.camera.capture_worker import CaptureWorker, VideoDevice, VideoSource
from noise_detect.camera.resolutions import CameraFormatInfo, supported_camera_formats, supported_resolutions
from noise_detect.config import AppConfig
from noise_detect.models import DetectionSettings
from noise_detect.ui.main_window import MainWindow


@dataclass
class CameraFormat:
    width: int
    height: int

    def resolution(self):
        return QSize(self.width, self.height)


@dataclass
class CameraMetadata:
    identity: str
    sizes: tuple = ((640, 480), (1280, 720))

    def id(self):
        return self.identity.encode()

    def description(self):
        return 'Same camera'

    def videoFormats(self):
        return [CameraFormat(*size) for size in self.sizes]


def test_supported_sizes_use_identity_not_name_or_enumeration_order():
    device = VideoDevice(0, 'Same camera', 'target')
    cameras = [CameraMetadata('other', ((1920, 1080),)),
               CameraMetadata('target', ((1280, 720), (640, 480), (640, 480), (0, 0)))]
    assert supported_resolutions(device, cameras) == ((640, 480), (1280, 720))


@pytest.mark.parametrize('identity,cameras', [
    (None, [CameraMetadata('target')]),
    ('missing', [CameraMetadata('target')]),
    ('target', [CameraMetadata('target'), CameraMetadata('target')]),
    ('target', [CameraMetadata('target', ())]),
])
def test_missing_ambiguous_or_empty_capabilities_fail_explicitly(identity, cameras):
    with pytest.raises(ValueError):
        supported_resolutions(VideoDevice(0, 'Same camera', identity), cameras)


def test_windows_path_normalization_does_not_change_camera_identity(monkeypatch):
    monkeypatch.setattr('noise_detect.camera.resolutions.sys.platform', 'win32')
    assert supported_resolutions(
        VideoDevice(0, 'Camera', '@device:pnp:DEVICE-A'), [CameraMetadata('device-a')],
    ) == ((640, 480), (1280, 720))


CAPTURE_CATEGORY = '65e8773d-8f56-11d0-a3b9-00a0c9223196'
VIDEO_CAMERA_CATEGORY = 'e5323777-f976-4f5b-9b55-b94699c46e44'


def windows_camera_path(category, instance='test-instance', interface='00', stream='global'):
    slash = chr(92)
    return (slash * 2 + '?' + slash
            + f'usb#vid_1234&pid_5678&mi_{interface}#{instance}#{{{category}}}'
            + slash + stream)


def test_windows_capture_and_video_camera_categories_match_same_device(monkeypatch):
    monkeypatch.setattr('noise_detect.camera.resolutions.sys.platform', 'win32')
    device = VideoDevice(0, 'Same camera', windows_camera_path(CAPTURE_CATEGORY))
    metadata = CameraMetadata(windows_camera_path(VIDEO_CAMERA_CATEGORY))
    assert supported_resolutions(device, [metadata]) == ((640, 480), (1280, 720))


@pytest.mark.parametrize('overrides', [
    {'instance': 'another-device'}, {'interface': '01'}, {'stream': 'other-stream'},
    {'category': '00000000-0000-0000-0000-000000000000'},
])
def test_windows_category_alias_does_not_merge_other_devices_or_streams(monkeypatch, overrides):
    monkeypatch.setattr('noise_detect.camera.resolutions.sys.platform', 'win32')
    device = VideoDevice(0, 'Same camera', windows_camera_path(CAPTURE_CATEGORY))
    params = {'category': VIDEO_CAMERA_CATEGORY, **overrides}
    with pytest.raises(ValueError, match='唯一匹配'):
        supported_resolutions(device, [CameraMetadata(windows_camera_path(**params))])


def test_windows_category_alias_still_rejects_ambiguous_matches(monkeypatch):
    monkeypatch.setattr('noise_detect.camera.resolutions.sys.platform', 'win32')
    device = VideoDevice(0, 'Same camera', windows_camera_path(CAPTURE_CATEGORY))
    cameras = [CameraMetadata(windows_camera_path(category))
               for category in (CAPTURE_CATEGORY, VIDEO_CAMERA_CATEGORY)]
    with pytest.raises(ValueError, match='唯一匹配'):
        supported_resolutions(device, cameras)


def test_camera_category_alias_is_windows_only(monkeypatch):
    monkeypatch.setattr('noise_detect.camera.resolutions.sys.platform', 'linux')
    device = VideoDevice(0, 'Same camera', windows_camera_path(CAPTURE_CATEGORY))
    with pytest.raises(ValueError, match='唯一匹配'):
        supported_resolutions(device, [CameraMetadata(windows_camera_path(VIDEO_CAMERA_CATEGORY))])


@pytest.mark.parametrize('kind,preview_only,requested,expected', [
    ('usb', False, (640, 480), [(cv2.CAP_PROP_FRAME_WIDTH, 640), (cv2.CAP_PROP_FRAME_HEIGHT, 480)]),
    ('usb', False, None, []),
    ('usb', True, (640, 480), [(cv2.CAP_PROP_FRAME_WIDTH, 640), (cv2.CAP_PROP_FRAME_HEIGHT, 480)]),
    ('usb', True, None, [(cv2.CAP_PROP_FRAME_WIDTH, 1920), (cv2.CAP_PROP_FRAME_HEIGHT, 1080)]),
    ('rtsp', False, (640, 480), []),
])
def test_worker_requests_usb_size_before_reading_without_affecting_other_modes(
        monkeypatch, kind, preview_only, requested, expected):
    source = VideoSource.usb(0) if kind == 'usb' else VideoSource.rtsp('rtsp://example.test/live')
    worker = CaptureWorker(source, DetectionSettings(), preview_only=preview_only, usb_resolution=requested)

    class Capture:
        calls = []
        def isOpened(self): return True
        def set(self, prop, value):
            self.calls.append((prop, value))
            return True
        def get(self, prop):
            return 30 if prop == cv2.CAP_PROP_FPS else 8
        def read(self):
            assert self.calls == expected
            worker.stop()
            return True, np.zeros((8, 8, 3), np.uint8)
        def release(self): pass

    capture = Capture()
    monkeypatch.setattr('noise_detect.camera.capture_worker.open_capture', lambda source: capture)
    worker.run()
    assert capture.calls == expected
    assert worker.take_latest().plain_frame.shape == (8, 8, 3)


@pytest.fixture
def window(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    devices = [VideoDevice(0, 'Same camera', 'target'), VideoDevice(1, 'Same camera', 'other')]
    cameras = [CameraMetadata('other', ((1920, 1080),)), CameraMetadata('target')]
    monkeypatch.setattr(AppConfig, 'load', lambda: AppConfig(output_directory=tmp_path))
    monkeypatch.setattr('noise_detect.ui.main_window.probe_video_devices', lambda: devices)
    monkeypatch.setattr('noise_detect.ui.main_window.QMediaDevices.videoInputs', lambda: cameras)
    instance = MainWindow()
    yield instance, cameras
    instance.close()
    app.processEvents()


def wait_for(predicate):
    deadline = time.monotonic() + 3
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


def select_size(combo, size):
    combo.setCurrentIndex(next(index for index in range(combo.count()) if combo.itemData(index) == size))


def test_ui_refresh_accepts_windows_camera_category_alias(window, monkeypatch):
    instance, cameras = window
    monkeypatch.setattr('noise_detect.camera.resolutions.sys.platform', 'win32')
    instance._cached_video_devices[0] = VideoDevice(0, 'Same camera', windows_camera_path(CAPTURE_CATEGORY))
    cameras[1].identity = windows_camera_path(VIDEO_CAMERA_CATEGORY)
    instance.refresh_button.click()
    instance.device_combo.setCurrentIndex(0)
    assert instance.usb_resolution_combo.isEnabled()
    assert instance.usb_resolution_combo.count() == 3
    assert '唯一匹配' not in instance.usb_resolution_status.text()


def test_ui_lists_only_selected_device_sizes_and_retains_per_device_choice(window):
    instance, cameras = window
    combo = instance.usb_resolution_combo
    assert [combo.itemData(i) for i in range(combo.count())] == [None, (640, 480), (1280, 720)]
    select_size(combo, (1280, 720))
    instance.device_combo.setCurrentIndex(1)
    assert [combo.itemData(i) for i in range(combo.count())] == [None, (1920, 1080)]
    instance.device_combo.setCurrentIndex(0)
    assert combo.currentData() == (1280, 720)
    cameras[1].sizes = ((640, 480),)
    instance.refresh_button.click()
    assert combo.currentData() is None
    cameras[1].identity = 'unmatched'
    instance.refresh_button.click()
    assert not combo.isEnabled()
    assert '标识' in instance.usb_resolution_status.text()


@pytest.mark.parametrize('honor_request', [False, True])
def test_preopen_resolution_is_used_and_locked_until_close(window, monkeypatch, honor_request):
    instance, _ = window
    captures = []

    class Capture:
        released = False
        def __init__(self):
            self.width, self.height = 640, 480
            self.requests = []
        def isOpened(self): return True
        def set(self, prop, value):
            self.requests.append((prop, value))
            if honor_request:
                if prop == cv2.CAP_PROP_FRAME_WIDTH:
                    self.width = value
                elif prop == cv2.CAP_PROP_FRAME_HEIGHT:
                    self.height = value
            return honor_request
        def get(self, prop):
            return {cv2.CAP_PROP_FPS: 30, cv2.CAP_PROP_FRAME_WIDTH: self.width,
                    cv2.CAP_PROP_FRAME_HEIGHT: self.height}.get(prop, 0)
        def read(self):
            time.sleep(0.01)
            return True, np.zeros((self.height, self.width, 3), np.uint8)
        def release(self): self.released = True

    def open_capture(source):
        capture = Capture()
        captures.append(capture)
        return capture

    monkeypatch.setattr('noise_detect.camera.capture_worker.open_capture', open_capture)
    assert instance.usb_resolution_combo.isEnabled()
    select_size(instance.usb_resolution_combo, (1280, 720))
    instance.open_button.click()
    wait_for(lambda: instance.source_fps > 0)
    assert len(captures) == 1
    assert captures[0].requests[:2] == [(cv2.CAP_PROP_FRAME_WIDTH, 1280), (cv2.CAP_PROP_FRAME_HEIGHT, 720)]
    assert not instance.usb_resolution_combo.isEnabled()
    assert not hasattr(instance, 'apply_usb_resolution_button')
    assert instance.resolution == ((1280, 720) if honor_request else (640, 480))
    if honor_request:
        assert '未采用' not in instance.usb_resolution_status.text()
    else:
        assert '640' in instance.usb_resolution_status.text()
        assert '未采用' in instance.usb_resolution_status.text()

    instance.close_button.click()
    assert instance.worker is None
    assert captures[0].released
    assert instance.usb_resolution_combo.isEnabled()
    select_size(instance.usb_resolution_combo, (640, 480))
    instance.open_button.click()
    wait_for(lambda: instance.source_fps > 0)
    assert len(captures) == 2
    assert captures[1].requests[:2] == [(cv2.CAP_PROP_FRAME_WIDTH, 640), (cv2.CAP_PROP_FRAME_HEIGHT, 480)]
    assert not instance.usb_resolution_combo.isEnabled()

@pytest.mark.parametrize('busy_attribute', ['session', 'recorder', 'analysis_worker'])
def test_busy_task_locks_preopen_resolution(window, busy_attribute):
    instance, _ = window
    setattr(instance, busy_attribute, object())
    try:
        instance._update_controls()
        assert not instance.usb_resolution_combo.isEnabled()
        assert not instance._can_change_usb_resolution()
    finally:
        setattr(instance, busy_attribute, None)

def test_resolution_controls_work_across_all_three_tabs_and_disable_for_rtsp(window, monkeypatch):
    instance, cameras = window
    monkeypatch.setattr('noise_detect.ui.main_window.QCameraDevice', CameraMetadata)
    instance.show()
    assert instance.usb_resolution_panel.parentWidget() is instance.open_button.parentWidget()
    assert instance.usb_resolution_panel.isVisible()
    assert '仅用于“噪声监测”' not in instance.usb_resolution_combo.toolTip()

    # Tab 0: 噪声监测
    assert instance.usb_resolution_combo.isEnabled()
    instance.source_combo.setCurrentIndex(1)
    assert not instance.usb_resolution_combo.isEnabled()
    assert 'RTSP' in instance.usb_resolution_status.text()

    # Tab 1: 人工缺陷标记
    instance.source_combo.setCurrentIndex(0)
    instance.tabs.setCurrentIndex(1)
    assert instance.usb_resolution_combo.isEnabled()
    assert '不使用此设置' not in instance.usb_resolution_status.text()
    instance.source_combo.setCurrentIndex(1)
    assert not instance.usb_resolution_combo.isEnabled()
    assert 'RTSP' in instance.usb_resolution_status.text()

    # Tab 2: DAC 曲线标定目标设备（自动同步先前选定的目标设备，选回占位项时禁用）
    instance.source_combo.setCurrentIndex(0)
    instance.tabs.setCurrentIndex(2)
    assert instance.usb_resolution_combo.isEnabled()
    assert [instance.usb_resolution_combo.itemData(i) for i in range(instance.usb_resolution_combo.count())] == [
        None, (640, 480), (1280, 720),
    ]
    assert '不使用此设置' not in instance.usb_resolution_status.text()
    instance.device_combo.setCurrentIndex(0)
    assert not instance.usb_resolution_combo.isEnabled()  # Placeholder disables resolution selection
    instance.device_combo.setCurrentIndex(2)  # CameraMetadata('target', ((640, 480), (1280, 720)))
    assert instance.usb_resolution_combo.isEnabled()
    select_size(instance.usb_resolution_combo, (1280, 720))
    instance.device_combo.setCurrentIndex(1)  # CameraMetadata('other', ((1920, 1080),))
    assert [instance.usb_resolution_combo.itemData(i) for i in range(instance.usb_resolution_combo.count())] == [
        None, (1920, 1080),
    ]
    instance.device_combo.setCurrentIndex(2)
    assert instance.usb_resolution_combo.currentData() == (1280, 720)
    instance.source_combo.setCurrentIndex(1)
    assert not instance.usb_resolution_combo.isEnabled()
    assert 'RTSP' in instance.usb_resolution_status.text()


def test_marker_tab_uses_selected_usb_resolution_and_gates_capture_on_1080p(window, monkeypatch):
    instance, cameras = window
    cameras[1].sizes = ((1280, 720), (1920, 1080))
    instance.refresh_button.click()
    captures = []

    class Capture:
        def __init__(self):
            self.width, self.height = 1920, 1080
            self.requests = []
        def isOpened(self): return True
        def set(self, prop, value):
            self.requests.append((prop, value))
            if prop == cv2.CAP_PROP_FRAME_WIDTH:
                self.width = value
            elif prop == cv2.CAP_PROP_FRAME_HEIGHT:
                self.height = value
            return True
        def get(self, prop):
            return {cv2.CAP_PROP_FPS: 30, cv2.CAP_PROP_FRAME_WIDTH: self.width,
                    cv2.CAP_PROP_FRAME_HEIGHT: self.height}.get(prop, 0)
        def read(self):
            time.sleep(0.01)
            return True, np.zeros((self.height, self.width, 3), np.uint8)
        def release(self): pass

    def open_capture(source):
        capture = Capture()
        captures.append(capture)
        return capture

    monkeypatch.setattr('noise_detect.camera.capture_worker.open_capture', open_capture)
    instance.tabs.setCurrentIndex(1)
    select_size(instance.usb_resolution_combo, (1280, 720))
    instance.open_button.click()
    wait_for(lambda: instance.source_fps > 0 and instance.resolution == (1280, 720))
    assert captures[0].requests[:2] == [(cv2.CAP_PROP_FRAME_WIDTH, 1280), (cv2.CAP_PROP_FRAME_HEIGHT, 720)]
    assert not instance.usb_resolution_combo.isEnabled()
    assert not instance.marker_panel.freeze_button.isEnabled()
    assert not instance.marker_panel.capture_button.isEnabled()
    assert '1920 × 1080' in instance.usb_resolution_status.text()

    instance.close_button.click()
    assert instance.worker is None
    assert instance.usb_resolution_combo.isEnabled()
    select_size(instance.usb_resolution_combo, None)
    instance.open_button.click()
    wait_for(lambda: instance.marker_panel.freeze_button.isEnabled())
    assert captures[1].requests[:2] == [(cv2.CAP_PROP_FRAME_WIDTH, 1920), (cv2.CAP_PROP_FRAME_HEIGHT, 1080)]
    assert instance.resolution == (1920, 1080)
    assert instance.marker_panel.capture_button.isEnabled()


def test_dac_tab_passes_target_resolution_and_locks_while_connected_active_or_busy(window, monkeypatch):
    from types import SimpleNamespace
    instance, cameras = window
    monkeypatch.setattr('noise_detect.ui.main_window.QCameraDevice', CameraMetadata)
    opened = []

    def fake_open_target(camera, target_resolution=None):
        opened.append((camera, target_resolution))
        target_preview = SimpleNamespace(
            requested_resolution=target_resolution,
            selected_resolution=(640, 480),
            resolution_matched=False,
            actual_resolution=(640, 480),
        )
        instance.dac_panel.previews = [SimpleNamespace(), target_preview]
        instance.dac_panel.state_changed.emit()

    monkeypatch.setattr(instance.dac_panel, 'open_target', fake_open_target)
    monkeypatch.setattr(instance.dac_panel, 'close_connection', lambda: (
        instance.dac_panel.previews.clear(),
        instance.dac_panel.state_changed.emit(),
        True,
    )[-1])

    instance.tabs.setCurrentIndex(2)
    instance.device_combo.setCurrentIndex(2)
    select_size(instance.usb_resolution_combo, (1280, 720))
    instance.open_button.click()
    assert opened == [(cameras[1], (1280, 720))]
    assert not instance.usb_resolution_combo.isEnabled()
    assert not instance._can_change_usb_resolution()
    assert '640 × 480' in instance.usb_resolution_status.text()
    assert '未采用' in instance.usb_resolution_status.text()

    instance.close_button.click()
    assert instance.usb_resolution_combo.isEnabled()
    assert instance._can_change_usb_resolution()

    for attr, value in (('session', SimpleNamespace(active=True)), ('job', object())):
        setattr(instance.dac_panel, attr, value)
        try:
            instance.dac_panel.state_changed.emit()
            assert not instance.usb_resolution_combo.isEnabled()
            assert not instance._can_change_usb_resolution()
        finally:
            setattr(instance.dac_panel, attr, None)
    instance.dac_panel.state_changed.emit()
    assert instance.usb_resolution_combo.isEnabled()

def test_resolution_stays_locked_until_worker_is_fully_closed(window):
    from unittest.mock import Mock
    instance, _ = window
    worker = Mock()
    worker.isRunning.return_value = True
    worker.usb_resolution = None
    instance.worker = worker
    instance.active_source = VideoSource.usb(0, device_unique_id='target')
    instance.resolution = (640, 480)
    try:
        instance._update_controls()
        assert not instance.usb_resolution_combo.isEnabled()
        assert not instance._can_change_usb_resolution()
        worker.isRunning.return_value = False
        instance._update_controls()
        assert not instance.usb_resolution_combo.isEnabled()
    finally:
        instance.worker = None
        instance.active_source = None
        instance.resolution = None
    instance._update_controls()
    assert instance.usb_resolution_combo.isEnabled()

def test_received_pixels_override_reported_camera_dimensions(window):
    from unittest.mock import Mock
    from noise_detect.camera.frames import FramePacket
    instance, _ = window
    worker = Mock()
    worker.usb_resolution = (1280, 720)
    detection = instance._display_detection
    worker.take_latest.return_value = FramePacket(1, time.monotonic(), np.zeros((480, 640, 3), np.uint8), 30, detection)
    instance.worker = worker
    instance.active_source = VideoSource.usb(0, device_unique_id='target')
    instance.resolution = (1280, 720)  # Driver property readback was inaccurate.
    try:
        instance._poll_preview()
        assert instance.resolution == (640, 480)
        assert '未采用' in instance.usb_resolution_status.text()
        assert '640' in instance.device_status_label.text()
    finally:
        instance.worker = None
        instance.active_source = None
        instance.resolution = None


@pytest.mark.parametrize('size', [(0, 480), (640, -1), (640, True), (640,), (640.0, 480)])
def test_worker_rejects_invalid_resolution(size):
    with pytest.raises(ValueError):
        CaptureWorker(VideoSource.usb(0), DetectionSettings(), usb_resolution=size)


def test_supported_camera_formats_preserves_pixel_format_and_max_fps():
    @dataclass
    class DetailedFormat:
        width: int
        height: int
        pixel_format: str
        max_fps: float

        def resolution(self):
            return QSize(self.width, self.height)

        def pixelFormat(self):
            return self.pixel_format

        def maxFrameRate(self):
            return self.max_fps

    @dataclass
    class DetailedCamera:
        identity: str
        formats: tuple

        def id(self):
            return self.identity.encode()

        def videoFormats(self):
            return list(self.formats)

    device = VideoDevice(0, 'Cam', 'cam-id')
    cameras = [
        DetailedCamera(
            'cam-id',
            (
                DetailedFormat(1920, 1080, 'Format_YUYV', 5.0),
                DetailedFormat(1920, 1080, 'Format_NV12', 30.0),
                DetailedFormat(1280, 720, 'Format_MJPEG', 60.0),
            ),
        )
    ]
    formats = supported_camera_formats(device, cameras)
    assert formats == (
        CameraFormatInfo(1280, 720, 'MJPEG', 60.0),
        CameraFormatInfo(1920, 1080, 'NV12', 30.0),
        CameraFormatInfo(1920, 1080, 'YUYV', 5.0),
    )
