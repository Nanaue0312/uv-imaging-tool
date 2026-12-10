import numpy as np
import pytest

from noise_detect.defects.marking import MarkerProject, ScanRecord


def test_snapshot_is_an_independent_immutable_reference_for_marks():
    frame = np.zeros((1080, 1920, 3), np.uint8)
    frame[10, 20] = [1, 2, 3]
    project = MarkerProject(frame, source_kind='rtsp', source_identity='RTSP camera.example.test:8554')
    frame[:] = 255
    project.document.mark([(20, 10)], 0)
    assert project.frame[10, 20].tolist() == [1, 2, 3]
    assert project.frame[0, 0].tolist() == [0, 0, 0]
    assert project.document.marks == {(20, 10): 0}
    assert project.source_kind == 'rtsp'
    assert project.source_identity == 'RTSP camera.example.test:8554'
    assert project.scan is None and not project.native_confirmed
    with pytest.raises(ValueError):
        project.frame[0, 0] = 1
    with pytest.raises(ValueError):
        project.frame.setflags(write=True)
    project.document.undo()
    assert not project.document.marks


@pytest.mark.parametrize('shape,dtype', [((720, 1280, 3), np.uint8), ((1080, 1920, 3), np.uint16),
                                         ((1080, 1920), np.uint8)])
def test_snapshot_rejects_non_native_rgb(shape, dtype):
    with pytest.raises(ValueError):
        MarkerProject(np.zeros(shape, dtype))


@pytest.mark.parametrize('kwargs', [{'source_kind': 'file'}, {'source_identity': 'rtsp://user:secret@cam/live'},
                                     {'source_identity': 'camera\n1'}, {'source_identity': 'x' * 257}])
def test_snapshot_rejects_invalid_source(kwargs):
    with pytest.raises(ValueError):
        MarkerProject(np.zeros((1080, 1920, 3), np.uint8), **kwargs)


def test_keep_fitted_frame_sets_separate_from_latest_scan():
    project = MarkerProject(np.zeros((1080, 1920, 3), np.uint8))
    project.scan = ScanRecord(('d', 'e', 'f'), b'previous fit', asset_directories=('a', 'b', 'c'))
    assert project.scan.asset_directories == ('a', 'b', 'c')
    assert project.scan.directories == ('d', 'e', 'f')
    with pytest.raises(ValueError):
        ScanRecord(('d', 'e', 'f'), asset_directories=('a', '', 'c'))
