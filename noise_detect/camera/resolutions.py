"""Match camera format metadata by identity without opening a capture stream."""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
import sys
from typing import TYPE_CHECKING, Sequence

if TYPE_CHECKING:
    from PySide6.QtMultimedia import QCameraDevice
    from noise_detect.camera.capture_worker import VideoDevice


@dataclass(frozen=True, slots=True)
class CameraFormatInfo:
    width: int
    height: int
    pixel_format: str
    max_fps: float


# One camera can register both KS categories. DirectShow and Qt may expose
# different category links for the same device instance; neither GUID is a
# physical camera identity. Keep the entire instance path AND stream suffix.
_CAPTURE_CATEGORY = '65e8773d-8f56-11d0-a3b9-00a0c9223196'
_VIDEO_CAMERA_CATEGORY = 'e5323777-f976-4f5b-9b55-b94699c46e44'


def _identity(value: str) -> str:
    if sys.platform != 'win32':
        return value
    value = value.casefold().removeprefix('@device:pnp:')
    path = re.fullmatch(r'(.+)#\{([0-9a-f-]{36})\}(.*)', value)
    if path and path[2] in (_CAPTURE_CATEGORY, _VIDEO_CAMERA_CATEGORY):
        return f'{path[1]}#{{{_CAPTURE_CATEGORY}}}{path[3]}'
    return value


def _format_pixel_name(raw_format: object) -> str:
    if raw_format is None:
        return ""
    name = getattr(raw_format, "name", None)
    if isinstance(name, str) and name:
        return name.removeprefix("Format_")
    text = str(raw_format).strip()
    if "." in text:
        text = text.rsplit(".", 1)[-1]
    return text.removeprefix("Format_")


def camera_device_formats(camera: QCameraDevice) -> tuple[CameraFormatInfo, ...]:
    """Return distinct valid camera formats including pixel format and max FPS."""
    if camera is None:
        raise ValueError('未选择有效的相机设备，无法查询支持的视频格式。')
    formats: set[CameraFormatInfo] = set()
    for video_format in camera.videoFormats():
        size = video_format.resolution()
        if size.width() <= 0 or size.height() <= 0:
            continue
        raw_fps = video_format.maxFrameRate() if hasattr(video_format, "maxFrameRate") else 0.0
        try:
            max_fps = float(raw_fps)
        except (TypeError, ValueError):
            max_fps = 0.0
        if not math.isfinite(max_fps) or max_fps < 0:
            max_fps = 0.0
        raw_pix = video_format.pixelFormat() if hasattr(video_format, "pixelFormat") else ""
        formats.add(
            CameraFormatInfo(
                width=int(size.width()),
                height=int(size.height()),
                pixel_format=_format_pixel_name(raw_pix),
                max_fps=max_fps,
            )
        )
    if not formats:
        raise ValueError('相机未报告支持的视频格式，仅可使用设备默认设置。')
    return tuple(
        sorted(
            formats,
            key=lambda item: (item.width * item.height, item.width, item.height, -item.max_fps, item.pixel_format),
        )
    )


def supported_camera_formats(
    device: VideoDevice, cameras: Sequence[QCameraDevice],
) -> tuple[CameraFormatInfo, ...]:
    """Return declared camera formats matched strictly by device identity."""
    if not device.unique_id:
        raise ValueError('设备缺少唯一标识，无法查询支持的视频格式。')
    matches = [camera for camera in cameras
               if _identity(bytes(camera.id()).decode('utf-8')) == _identity(device.unique_id)]
    if len(matches) != 1:
        raise ValueError('无法通过设备标识唯一匹配视频格式列表，请刷新设备。')
    return camera_device_formats(matches[0])


def camera_device_resolutions(camera: QCameraDevice) -> tuple[tuple[int, int], ...]:
    """Return distinct valid sizes declared by a QCameraDevice, sorted by area then width/height."""
    if camera is None:
        raise ValueError('未选择有效的相机设备，无法查询支持的分辨率。')
    sizes: set[tuple[int, int]] = set()
    for video_format in camera.videoFormats():
        size = video_format.resolution()
        if size.width() > 0 and size.height() > 0:
            sizes.add((size.width(), size.height()))
    if not sizes:
        raise ValueError('相机未报告支持的分辨率，仅可使用设备默认设置。')
    return tuple(sorted(sizes, key=lambda size: (size[0] * size[1], *size)))


def supported_resolutions(
    device: VideoDevice, cameras: Sequence[QCameraDevice],
) -> tuple[tuple[int, int], ...]:
    """Return distinct declared sizes; never associate by name or list order.

    Qt capabilities describe the driver, not an OpenCV negotiation guarantee.
    Missing or ambiguous identities must not expose another camera's formats.
    """
    if not device.unique_id:
        raise ValueError('设备缺少唯一标识，无法查询支持的分辨率。')
    matches = [camera for camera in cameras
               if _identity(bytes(camera.id()).decode('utf-8')) == _identity(device.unique_id)]
    if len(matches) != 1:
        raise ValueError('无法通过设备标识唯一匹配分辨率列表，请刷新设备。')
    return camera_device_resolutions(matches[0])
