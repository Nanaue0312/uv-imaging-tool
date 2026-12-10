"""Task-local scan assets and lossless, paired verification images."""
from __future__ import annotations

from datetime import datetime
from itertools import count
from pathlib import Path
import re

import cv2
import numpy as np

from noise_detect.recording.file_naming import build_session_directory_name

from .flatfield import FlatfieldAsset, load_asset
from .storage import atomic_write


_RUN = re.compile(r'run-[0-9]{3,}')
_PAIR = re.compile(r'([0-9]{6,})-(original|corrected)\.png')


def _check_local(path: Path) -> None:
    # new_task returns canonical paths. Never follow a redirected task, run or
    # verify folder (including a Windows junction) to an unrelated directory.
    if path.resolve(strict=True) != path.absolute():
        raise ValueError('扫描输出路径不能包含符号链接、目录联接或上级目录。')


def new_task(root: Path, device_name: str) -> Path:
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    prefix = build_session_directory_name(datetime.now(), device_name)
    for number in count(1):
        task = root / (prefix if number == 1 else f'{prefix}-{number}')
        try:
            task.mkdir()
        except FileExistsError:
            continue
        return task


def new_run(task: Path, asset_bytes: bytes) -> tuple[Path, FlatfieldAsset]:
    """Keep the exact supplied bytes and return the asset loaded from the new file."""
    _check_local(task)
    for number in count(1):
        run = task / f'run-{number:03d}'
        try:
            run.mkdir()
        except FileExistsError:
            continue
        break
    path = run / 'flatfield.npz'
    try:
        atomic_write(path, asset_bytes)
        asset = load_asset(path)
        (run / 'verify').mkdir()
    except Exception:
        path.unlink(missing_ok=True)
        run.rmdir()
        raise
    return path, asset


def _verify_directory(run: Path) -> Path:
    if not _RUN.fullmatch(run.name):
        raise ValueError('请选择任务中的扫描轮次目录。')
    verify = run / 'verify'
    _check_local(verify)
    return verify


def _png(rgb: np.ndarray) -> bytes:
    if rgb.dtype != np.uint8 or rgb.ndim != 3 or rgb.shape[2] != 3 or min(rgb.shape[:2]) < 1:
        raise ValueError('验证图像必须是 8-bit RGB 三通道画面。')
    ok, encoded = cv2.imencode('.png', cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
    if not ok:
        raise OSError('验证图像编码失败。')
    return encoded.tobytes()


def save_verification(run: Path, rgb: np.ndarray) -> Path:
    verify = _verify_directory(run)
    data = _png(rgb)
    last = max((int(m[1]) for p in verify.iterdir() if (m := _PAIR.fullmatch(p.name))), default=0)
    for number in count(last + 1):
        original = verify / f'{number:06d}-original.png'
        try:
            atomic_write(original, data, overwrite=False)
        except FileExistsError:
            continue  # Another writer published this number first.
        return original


def save_corrected(original_path: Path, rgb: np.ndarray) -> Path:
    """Publish the original's paired output exactly once; never rewrite either image."""
    match = _PAIR.fullmatch(original_path.name)
    if not match or match[2] != 'original' or original_path.parent.name != 'verify':
        raise ValueError('请选择扫描轮次内的原始验证图像。')
    verify = _verify_directory(original_path.parent.parent)
    _check_local(original_path)
    if not original_path.is_file():
        raise ValueError('原始验证图像不是普通文件。')
    path = verify / f'{match[1]}-corrected.png'
    atomic_write(path, _png(rgb), overwrite=False)
    return path
