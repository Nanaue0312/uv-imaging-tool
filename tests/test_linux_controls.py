import errno
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from noise_detect.camera import linux_controls
from noise_detect.camera.macos_uvc import ControlRange


@pytest.fixture(autouse=True)
def linux_flags(monkeypatch):
    monkeypatch.setattr(linux_controls.os, "O_NONBLOCK", 0x800, raising=False)


def test_v4l2_query_reads_ranges_without_writes(monkeypatch):
    opened, closed = Mock(return_value=42), Mock()
    monkeypatch.setattr(linux_controls.os, "open", opened)
    monkeypatch.setattr(linux_controls.os, "close", closed)

    def ioctl(fd, request, buffer, mutate):
        assert (fd, request, mutate) == (42, 0xC0445624, True)
        control_id = linux_controls._QUERY.unpack(buffer)[0]
        if control_id == 0x00980902:
            buffer[:] = linux_controls._QUERY.pack(control_id, 1, b"Saturation", 0, 4095, 1, 0, 0, 0, 0)
        elif control_id == 0x00980900:
            # Disabled controls must not become editable.
            buffer[:] = linux_controls._QUERY.pack(control_id, 1, b"Brightness", 0, 255, 1, 0, 1, 0, 0)
        else:
            raise OSError(errno.EINVAL, "unsupported")

    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(ioctl=ioctl))
    assert linux_controls.read_pu_control_ranges("/dev/video2") == {
        "saturation": ControlRange(0, 4095, 1),
    }
    opened.assert_called_once_with("/dev/video2", linux_controls.os.O_RDONLY | linux_controls.os.O_NONBLOCK)
    closed.assert_called_once_with(42)


def test_v4l2_query_failure_closes_descriptor(monkeypatch):
    monkeypatch.setattr(linux_controls.os, "open", Mock(return_value=42))
    closed = Mock()
    monkeypatch.setattr(linux_controls.os, "close", closed)
    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(ioctl=Mock(side_effect=OSError(errno.EIO, "failed"))))
    with pytest.raises(OSError):
        linux_controls.read_pu_control_ranges("/dev/video2")
    closed.assert_called_once_with(42)
