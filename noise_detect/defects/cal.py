from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Mapping
from pathlib import Path

from .storage import atomic_write

from .document import Point, validate_marks


@dataclass(frozen=True)
class CalImport:
    marks: dict[Point, int]
    duplicates: int = 0


def serialize_cal(marks: Mapping[Point, int]) -> str:
    validated = validate_marks(marks)
    if not validated:
        raise ValueError("零点校正表的相机端语义尚未确认，不能导出；可以保存空工程。")
    return f"BAD_PIXELS_V1 1920 1080 {len(validated)}\n" + ''.join(
        f"{x} {y} {kind}\n" for (x, y), kind in sorted(validated.items())
    )


def parse_cal(text: str) -> CalImport:
    numbered = [(number, line.split()) for number, line in enumerate(text.splitlines(), 1) if line.strip()]
    lines = [parts for _, parts in numbered]
    if not lines or len(lines[0]) != 4 or lines[0][:3] != ['BAD_PIXELS_V1', '1920', '1080']:
        raise ValueError("需要 BAD_PIXELS_V1 1920 1080 文件头。")
    count = int(lines[0][3])
    marks = {}
    duplicates = 0
    for number, parts in numbered[1:]:
        try:
            if len(parts) != 3:
                raise ValueError("坏点记录需要 x y type。")
            x, y, kind = map(int, parts)
            validate_marks({(x, y): kind})
            if (x, y) in marks:
                if marks[x, y] != kind:
                    raise ValueError("同一坐标存在类型冲突。")
                duplicates += 1
            marks[x, y] = kind
        except ValueError as error:
            raise ValueError(f"第 {number} 行：{error}") from error
    if len(marks) != count:
        raise ValueError("文件头数量与唯一坏点数量不符。")
    return CalImport(marks, duplicates)


def save_cal(path: Path, marks: Mapping[Point, int]) -> None:
    atomic_write(path, serialize_cal(marks).encode('utf-8'))
