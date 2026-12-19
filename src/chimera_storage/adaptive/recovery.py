"""Inspect every independent checkpoint and recover into a fresh archive."""
from pathlib import Path
import shutil
import zlib

from . import catalog, history
from .trees import new_tree, separate


def _issue(error):
    # Keep local filenames out of aggregate health reports.
    if isinstance(error, FileNotFoundError):
        return "Missing file"
    if isinstance(error, OSError):
        return "File read failed"
    return str(error)


def health(directory, *, catalog_sha256):
    """A bad catalog leaves version numbers unknown. Never infer them from part names."""
    directory = Path(directory)
    try:
        table, count, spacing, parts = catalog.load(directory, catalog_sha256)
    except (OSError, ValueError) as exc:
        return dict(healthy=False, catalog_ok=False, error=_issue(exc), affected_ranges=None)
    affected = []
    verified = 0
    for index in range(parts):
        first = index * spacing + 1
        last = min(count, first + spacing - 1)
        try:
            history._check(directory, table, count, spacing, parts, index)
        except (OSError, ValueError, zlib.error) as exc:
            affected.append(dict(part=index + 1, first=first, last=last, error=_issue(exc)))
        else:
            verified += last - first + 1
    return dict(healthy=not affected, catalog_ok=True, parts=parts, versions=count,
                verified_restores=verified, affected_ranges=affected)


def _copy(directory, output, pin, replica=None):
    sources = [Path(directory)]
    if replica is not None:
        sources.append(Path(replica))
    separate(*sources, output)
    for source in sources:
        try:
            table, _, _, parts = catalog.load(source, pin)
            break
        except (OSError, ValueError):
            continue
    else:
        raise ValueError("No catalog matches the trusted SHA-256")

    # Always use the pinned table for BOTH locations. A part can be salvaged
    # from a disk with a lost catalog only if its complete digest matches.
    replaced = []
    with new_tree(output) as stage:
        (stage / "catalog.bin").write_bytes(table)
        for index in range(parts):
            name = catalog.name(index + 1)
            expected = catalog.row(table, index)
            for location, candidate in enumerate(sources):
                try:
                    stream = catalog.checked_open(candidate / name, expected)
                except (OSError, ValueError):
                    continue
                with stream, (stage / name).open("xb") as dest:
                    shutil.copyfileobj(stream, dest, length=1024 * 1024)
                if location:
                    replaced.append(index + 1)
                break
            else:
                raise ValueError(f"No verified copy of part {index + 1}")
        result = history.verify(stage, catalog_sha256=pin)
    return dict(**result, catalog_from_replica=source != sources[0], parts_from_replica=replaced)


def replicate(directory, output, *, catalog_sha256):
    """Copy independent files, then replay the destination under the original pin."""
    return _copy(directory, output, catalog_sha256)


def recover(directory, replica, output, *, catalog_sha256):
    """Combine intact parts from either location without changing either input."""
    return _copy(directory, output, catalog_sha256, replica)
