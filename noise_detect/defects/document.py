from __future__ import annotations

from collections.abc import Iterable, Mapping

WIDTH, HEIGHT = 1920, 1080
Point = tuple[int, int]


def validate_marks(marks: Mapping[Point, int]) -> dict[Point, int]:
    result = {}
    for point, kind in marks.items():
        if not isinstance(point, tuple) or len(point) != 2:
            raise ValueError("坏点坐标必须为 (x, y)。")
        x, y = point
        if type(x) is not int or type(y) is not int or not (0 <= x < WIDTH and 0 <= y < HEIGHT):
            raise ValueError("坏点坐标必须为 1920×1080 范围内的整数。")
        if type(kind) is not int or kind not in (0, 1):
            raise ValueError("坏点类型必须为 0 或 1。")
        result[point] = kind
    return result


class DefectDocument:
    def __init__(self, marks: Mapping[Point, int] | None = None):
        self._marks = validate_marks(marks or {})
        self._undo: list[dict[Point, int]] = []
        self._redo: list[dict[Point, int]] = []

    @property
    def marks(self) -> dict[Point, int]:
        return dict(self._marks)

    def mark(self, points: Iterable[Point], kind: int) -> None:
        updated = validate_marks(dict.fromkeys(points, kind))
        self._commit(self._marks | updated)

    def _commit(self, marks: dict[Point, int]) -> None:
        if marks != self._marks:
            self._undo.append(self._marks)
            self._undo = self._undo[-200:]
            self._redo.clear()
            self._marks = marks

    def line(self, start: Point, end: Point, kind: int) -> None:
        self.mark(line_pixels(start, end), kind)

    def delete(self, point: Point) -> None:
        updated = self.marks
        updated.pop(point, None)
        self._commit(updated)

    def import_marks(self, marks: Mapping[Point, int], *, merge: bool) -> None:
        incoming = validate_marks(marks)
        if merge and any(p in self._marks and self._marks[p] != t for p, t in incoming.items()):
            raise ValueError("合并存在同一坐标的类型冲突；请改用替换或手工处理。")
        self._commit(self._marks | incoming if merge else incoming)

    def undo(self) -> None:
        if self._undo:
            self._redo.append(self._marks)
            self._marks = self._undo.pop()

    def redo(self) -> None:
        if self._redo:
            self._undo.append(self._marks)
            self._marks = self._redo.pop()


def line_pixels(start: Point, end: Point) -> list[Point]:
    validate_marks({start: 0, end: 0})
    x, y = start
    tx, ty = end
    dx, dy = abs(tx - x), -abs(ty - y)
    sx, sy = (1 if x < tx else -1), (1 if y < ty else -1)
    error = dx + dy
    points = []
    while True:
        points.append((x, y))
        if (x, y) == end:
            return points
        twice = 2 * error
        if twice >= dy:
            error += dy
            x += sx
        if twice <= dx:
            error += dx
            y += sy
