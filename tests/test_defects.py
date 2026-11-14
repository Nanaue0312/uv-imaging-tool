import pytest

from noise_detect.defects.document import DefectDocument
from noise_detect.defects.cal import parse_cal, serialize_cal, save_cal


def test_mark_export_roundtrip_uses_unique_sorted_1080p_coordinates():
    doc = DefectDocument()
    doc.mark([(1919, 1079)], 0)
    doc.mark([(0, 0)], 1)
    doc.mark([(0, 0)], 0)
    text = serialize_cal(doc.marks)
    assert text == 'BAD_PIXELS_V1 1920 1080 2\n0 0 0\n1919 1079 0\n'
    assert parse_cal(text).marks == {(0, 0): 0, (1919, 1079): 0}


def test_line_is_one_undoable_edit_and_failed_import_is_atomic():
    doc = DefectDocument()
    doc.line((0, 0), (3, 2), 1)
    assert doc.marks == {(0, 0): 1, (1, 1): 1, (2, 1): 1, (3, 2): 1}
    doc.undo()
    assert doc.marks == {}
    doc.redo()
    before = doc.marks
    with pytest.raises(ValueError):
        doc.import_marks({(0, 0): 0}, merge=True)
    assert doc.marks == before
    doc.delete((0, 0))
    assert (0, 0) not in doc.marks
    doc.undo()
    assert doc.marks == before
    with pytest.raises(ValueError):
        doc.mark([(10, 10), (1920, 0)], 0)
    assert doc.marks == before
    doc.marks.clear()
    assert doc.marks == before


def test_import_reports_duplicates_but_rejects_conflicts_with_line_number():
    result = parse_cal('BAD_PIXELS_V1 1920 1080 1\n1 2 0\n1 2 0\n')
    assert result.duplicates == 1
    with pytest.raises(ValueError, match='3'):
        parse_cal('BAD_PIXELS_V1 1920 1080 1\n1 2 0\n1 2 1\n')


@pytest.mark.parametrize('text', [
    '', 'BAD_PIXELS_V1 1280 720 0', 'BAD_PIXELS_V1 1920 1080 -1',
    'BAD_PIXELS_V1 1920 1080 2\n1 2 1',
    'BAD_PIXELS_V1 1920 1080 1\n1920 0 1',
    'BAD_PIXELS_V1 1920 1080 1\n0 1080 1',
    'BAD_PIXELS_V1 1920 1080 1\n0 0 2',
    'BAD_PIXELS_V1 1920 1080 1\n1.2 0 1',
])
def test_invalid_cal_rejected(text):
    with pytest.raises(ValueError):
        parse_cal(text)


def test_export_blocks_empty_and_failed_replace_preserves_existing(tmp_path, monkeypatch):
    path = tmp_path / 'camera.cal'
    save_cal(path, {(5, 6): 1})
    expected = path.read_bytes()
    with pytest.raises(ValueError):
        save_cal(path, {})
    def fail(*args):
        raise OSError('disk failure')
    monkeypatch.setattr('os.replace', fail)
    with pytest.raises(OSError):
        save_cal(path, {(1, 2): 0})
    assert path.read_bytes() == expected
    assert list(tmp_path.iterdir()) == [path]
