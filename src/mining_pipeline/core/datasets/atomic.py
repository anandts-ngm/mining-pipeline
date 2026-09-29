"""Atomic local publication shared by datasets and delivery writers."""

import os
import tempfile
import time
from pathlib import Path


def atomic_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(6):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                # Windows disallows replacing a manifest while another worker has it
                # open. Identical publication is already complete; otherwise retry.
                try:
                    if path.read_bytes() == data:
                        break
                except (PermissionError, FileNotFoundError):
                    pass
                if attempt == 5:
                    raise
                time.sleep(0.01 * 2**attempt)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
