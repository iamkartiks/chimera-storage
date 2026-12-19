"""Catalog for independent adaptive groups and their ordered source digests."""
import hashlib
import os
from pathlib import Path
import stat
import struct

from .trees import check_names, new_tree, relative_names

MAX_SOURCE = 128 * 1024**2
MAYA_HEADERS = (b"//Maya ASCII", b"\xef\xbb\xbf//Maya ASCII")
HEADER = struct.Struct("<4sII")  # magic, revision count, maximum revisions per part
ENTRY = struct.Struct("<Q32s")  # byte count, SHA-256
MAGIC = b"HC01"
NAMED = b"HC02"


def _digest(stream):
    digest = hashlib.sha256()
    while block := stream.read(1024 * 1024):
        digest.update(block)
    return stream.tell(), digest.digest()


def entry(path):
    with path.open("rb") as stream:
        return _digest(stream)


def _identity(info):
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Expected a regular source")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _snapshot(sources):
    identities = [_identity(path.lstat()) for path in sources]
    entries = []
    for path, expected in zip(sources, identities):
        with path.open("rb") as stream:
            if _identity(os.fstat(stream.fileno())) != expected:
                raise ValueError("Source changed before reading")
            entries.append(_digest(stream))
    if identities != [_identity(path.lstat()) for path in sources]:
        raise ValueError("Source changed during snapshot")
    return identities, entries


def name(number):
    return f"part-{number:06d}.chs"


def _encode(parts, revisions, spacing, names):
    suffix = b"" if names is None else b"\0".join(n.encode("utf-8") for n in names)
    return (HEADER.pack(NAMED if names else MAGIC, len(revisions), spacing)
            + b"".join(ENTRY.pack(*row) for row in parts)
            + b"".join(ENTRY.pack(*row) for row in revisions) + suffix)


def paths(table):
    """Return the ordered relative paths, or generate ordinals for legacy archives."""
    tag, count, spacing = HEADER.unpack_from(table)
    if tag == MAGIC:
        return [f"v{i:04d}.ma" for i in range(1, count + 1)]
    start = HEADER.size + (count + (count + spacing - 1) // spacing) * ENTRY.size
    names = table[start:].decode("utf-8").split("\0")
    if len(names) != count:
        raise ValueError("Wrong number of paths in catalog")
    return check_names(names)


def load(directory, trusted):
    """Verify the complete catalog before interpreting any entries."""
    path = directory / "catalog.bin"
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular catalog")
    catalog = path.read_bytes()
    if not isinstance(trusted, str) or hashlib.sha256(catalog).hexdigest() != trusted.lower():
        raise ValueError("Untrusted catalog SHA-256")
    if len(catalog) < HEADER.size:
        raise ValueError("Truncated catalog")
    tag, count, spacing = HEADER.unpack_from(catalog)
    if tag not in (MAGIC, NAMED) or not count or not spacing:
        raise ValueError("Invalid catalog header")
    nparts = (count + spacing - 1) // spacing
    fixed = HEADER.size + (nparts + count) * ENTRY.size
    if len(catalog) < fixed or (tag == MAGIC and len(catalog) != fixed):
        raise ValueError("Invalid catalog length")
    if tag == NAMED:
        paths(catalog)
    return catalog, count, spacing, nparts


def row(catalog, index):
    return ENTRY.unpack_from(catalog, HEADER.size + ENTRY.size * index)


def _cost(catalog, parts):
    stored = sum(size for size, _ in parts)
    root = hashlib.sha256(catalog).hexdigest()
    return dict(parts=len(parts), part_bytes=stored, catalog_bytes=len(catalog),
                catalog_sha256=root, trusted_hex_bytes=len(root),
                archive_bytes=stored + len(catalog) + len(root))


def validate_sources(sources):
    """Common input contract for sealed and appendable Maya histories."""
    for path in sources:
        if path.suffix.lower() != ".ma" or not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError("Supply regular Maya ASCII .ma files")
        if not 0 < path.stat().st_size <= MAX_SOURCE:
            raise ValueError("Expected a nonempty Maya ASCII file of at most 128 MiB")
        with path.open("rb") as f:
            if not f.read(20).startswith(MAYA_HEADERS):
                raise ValueError("Expected an uncompressed Maya ASCII header")


def create(sources, directory, spacing, build_part, *, source_root=None):
    sources, directory = list(map(Path, sources)), Path(directory)
    if not 1 <= len(sources) < 2**32 or type(spacing) is not int or not 1 <= spacing < 2**32:
        raise ValueError("Expected nonempty sources and a positive uint32 spacing")
    validate_sources(sources)
    names = None if source_root is None else relative_names(sources, source_root)
    identities, revisions = _snapshot(sources)
    parts = []
    with new_tree(directory) as scratch:
        for number, start in enumerate(range(0, len(sources), spacing), 1):
            batch = sources[start:start + spacing]
            expected = revisions[start:start + spacing]
            target = scratch / name(number)
            checks = build_part(batch, target)
            if checks != expected:
                raise ValueError("Source changed or replay mismatch")
            parts.append(entry(target))
        if _snapshot(sources) != (identities, revisions):
            raise ValueError("Source changed during checkpoint creation")
        catalog = _encode(parts, revisions, spacing, names)
        (scratch / "catalog.bin").write_bytes(catalog)
    return _cost(catalog, parts)


def checked_open(path, expected):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Expected a regular part")
    stream = path.open("rb")
    try:
        if _digest(stream) != expected:
            raise ValueError("Part size or SHA-256 mismatch")
        stream.seek(0)
        return stream
    except BaseException:
        stream.close()
        raise
