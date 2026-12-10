"""Atomic publication of one file; temporary files stay on the same volume."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path


def atomic_write(path: Path, data: bytes, *, sync: bool = True, overwrite: bool = True) -> None:
    """Publish a complete file, optionally failing if the destination already exists.

    Only high-throughput capture images opt out of fsync. Atomic publication is
    independent of crash durability.
    """
    descriptor, temporary = tempfile.mkstemp(prefix=f'.{path.name}-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            if sync:
                os.fsync(stream.fileno())
        if overwrite:
            os.replace(temporary, path)
        elif os.name == 'nt':
            os.rename(temporary, path)  # Windows rename never replaces an existing file.
        else:
            os.link(temporary, path)  # Publish the finished inode only if the name is free.
    finally:
        Path(temporary).unlink(missing_ok=True)
