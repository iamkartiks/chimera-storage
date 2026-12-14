"""Shared file operations for loose and packed storage."""
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .cdc import iter_payloads
from .formats import boundaries


@contextmanager
def new_output(path: Path):
    """Publish a fully written file once. A competing writer cannot be overwritten."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError(f"Output already exists: {path}")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".chimera-") as temp:
        yield temp
        temp.flush()
        os.link(temp.name, path)


def payloads(path: Path, mode: str, sizes):
    """Check for size, modification-time and file identity changes during ingestion."""
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        anchors = boundaries(stream, path, mode)
        count = 0
        for data in iter_payloads(stream, sizes, anchors):
            count += len(data)
            yield data
        after = path.stat()
        if (count != before.st_size or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns or not os.path.samestat(before, after)):
            raise ValueError(f"Source changed during ingest: {path}")
