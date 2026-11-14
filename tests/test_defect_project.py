import json
import os

import numpy as np
import pytest

from noise_detect.defects.project import MarkerProject, load_project, save_project


def test_project_roundtrip_preserves_independent_snapshot_and_marks(tmp_path):
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[10, 20] = [1, 2, 3]
    project = MarkerProject(frame, source_kind='rtsp', source_identity='RTSP camera.example.test:8554')
    project.document.mark([(20, 10)], 0)
    frame[:] = 255
    save_project(tmp_path, project)
    restored = load_project(tmp_path)
    assert restored.frame[10, 20].tolist() == [1, 2, 3]
    assert restored.frame[0, 0].tolist() == [0, 0, 0]
    assert restored.document.marks == {(20, 10): 0}
    assert restored.source_kind == 'rtsp'
    assert restored.source_identity == 'RTSP camera.example.test:8554'
    assert restored.dirty is False
    assert project.dirty is False


def test_failed_manifest_publication_preserves_previous_project(tmp_path, monkeypatch):
    old = MarkerProject(np.zeros((1080, 1920, 3), np.uint8))
    save_project(tmp_path, old)
    replacement = MarkerProject(np.full((1080, 1920, 3), 77, np.uint8))
    replace = os.replace
    def fail_manifest(source, target):
        if target.name == 'project.json':
            raise OSError('full disk')
        return replace(source, target)
    monkeypatch.setattr(os, 'replace', fail_manifest)
    with pytest.raises(OSError):
        save_project(tmp_path, replacement)
    assert replacement.dirty
    assert load_project(tmp_path).frame[0, 0].tolist() == [0, 0, 0]


@pytest.mark.parametrize('shape,dtype', [((720, 1280, 3), np.uint8), ((1080, 1920, 3), np.uint16)])
def test_snapshot_rejects_non_1080p_or_non_8bit(shape, dtype):
    with pytest.raises(ValueError):
        MarkerProject(np.zeros(shape, dtype))


@pytest.mark.parametrize('change', [
    {'version': 2}, {'width': 1280}, {'frame': '../frame.png'},
    {'marks': [[0, 0, 0], [0, 0, 1]]}, {'marks': [[1920, 0, 1]]},
    {'source_kind': 'rtsp://user:password@camera/live'},
])
def test_corrupt_project_rejected(tmp_path, change):
    save_project(tmp_path, MarkerProject(np.zeros((1080, 1920, 3), np.uint8)))
    manifest = tmp_path / 'project.json'
    payload = json.loads(manifest.read_text())
    payload.update(change)
    manifest.write_text(json.dumps(payload))
    with pytest.raises(ValueError):
        load_project(tmp_path)


def test_saved_project_tracks_undo_dirty_state_and_immutable_pixels(tmp_path):
    project = MarkerProject(np.zeros((1080, 1920, 3), np.uint8))
    save_project(tmp_path, project)
    project.document.mark([(2, 3)], 1)
    assert project.dirty
    project.document.undo()
    assert not project.dirty
    with pytest.raises(ValueError):
        project.frame[0, 0] = 1
    with pytest.raises(ValueError):
        project.frame.setflags(write=True)
