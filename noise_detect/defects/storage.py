"""Atomic publication of one file; temporary files stay on the same volume."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path


def atomic_write(path: Path, data: bytes, *, sync: bool = True) -> None:
    """Publish a complete file; sync=False allows OS-cached, non-durable writes.

    Only high-throughput capture images opt out. Projects and manifests retain
    fsync by default. Atomic replacement is independent of crash durability.
    """
    descriptor, temporary = tempfile.mkstemp(prefix=f'.{path.name}-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            if sync:
                os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
