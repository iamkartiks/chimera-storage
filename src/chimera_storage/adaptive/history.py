"""Select a complete chunk layout or a predecessor delta chain at each checkpoint."""
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from ..compact import compact
from ..files import new_output
from ..frames import Decoder, encode
from ..history import FILE_HEADER, LENGTH, _read, _record_hash, pack as pack_history
from . import catalog, codec, schedule
from .catalog import MAX_SOURCE
from .trees import new_tree, separate

PART = b"HP01"
SHIFT = 60
# Tags 0..4 encode a chunk group. 5..9 are standalone bases for a patch group.
BASE, RAW, LANES, INTERN = 5, 10, 11, 12


def _write(stream, header, n, tag, frame):
    if not 0 < len(frame) <= codec.MAX_FRAME:
        raise ValueError("Unsupported adaptive frame size")
    length = LENGTH.pack((tag << SHIFT) | len(frame))
    stream.write(length)
    stream.write(frame)
    stream.write(_record_hash(header, n, length, frame))


def _record(stream, header, n):
    length = _read(stream, LENGTH.size)
    tag, size = divmod(LENGTH.unpack(length)[0], 1 << SHIFT)
    if not 0 < size <= codec.MAX_FRAME:
        raise ValueError("Invalid adaptive frame size")
    frame = _read(stream, size)
    if _read(stream, 32) != _record_hash(header, n, length, frame):
        raise ValueError("Adaptive record checksum mismatch")
    return tag, frame


def _layout(data, tag):
    if data is None or tag == RAW:
        return data
    return schedule.forward(data, intern=tag == INTERN)


def _replay(stream, count, *, version=None, emit=None):
    header = _read(stream, FILE_HEADER.size)
    if header != FILE_HEADER.pack(PART, count):
        raise ValueError("Part header mismatch")
    checks = []
    previous = None
    decoder = Decoder()
    for n in range(1, (version or count) + 1):
        tag, frame = _record(stream, header, n)
        if n == 1:
            chunks = tag < BASE
        if chunks:
            if tag >= BASE:
                raise ValueError("Cannot change a chunk group into a patch chain")
            buf = BytesIO()
            digest = decoder.decode(codec.unpack(tag, frame), buf)
            data = buf.getvalue()
        else:
            if n == 1 and BASE <= tag < RAW:
                buf = BytesIO()
                decoder.decode(codec.unpack(tag - BASE, frame), buf)
                data = buf.getvalue()
            elif tag in (RAW, LANES, INTERN):
                # The child decides how to represent the previous original.
                packed = codec.unpatch(frame, _layout(previous, tag))
                data = packed if tag == RAW else schedule.inverse(packed, MAX_SOURCE)
            else:
                raise ValueError("Invalid patch layout or misplaced base")
            digest = sha256(data).digest()
            previous = data
        if not 0 < len(data) <= MAX_SOURCE:
            raise ValueError("Unsupported restored size")
        checks.append((len(data), digest))
        if emit is not None:
            emit(n, data, checks[-1])
    if len(checks) == count and stream.read(1):
        raise ValueError("Trailing part data")
    return checks


def _chunk_group(batch, target, policy):
    raw, joined = target.parent / "raw", target.parent / "joined"
    pack_history(batch, raw, mode="maya", index="rebuilt")
    compact(raw, joined, maya_keys=True, refine=True)
    with joined.open("rb") as src, target.open("xb") as dst:
        original = _read(src, FILE_HEADER.size)
        if original != FILE_HEADER.pack(b"CHS1", len(batch)):
            raise ValueError("Unexpected compaction output")
        header = FILE_HEADER.pack(PART, len(batch))
        dst.write(header)
        for n in range(1, len(batch)+1):
            tag, frame = _record(src, original, n)
            if tag:
                raise ValueError("Unexpected CHS1 tag")
            _write(dst, header, n, *codec.smallest(frame, policy))
        if src.read(1):
            raise ValueError("Trailing chunk data")


def _patch_group(batch, target, policy):
    header = FILE_HEADER.pack(PART, len(batch))
    with target.open("xb") as dst:
        dst.write(header)
        for i, path in enumerate(batch):
            data = path.read_bytes()
            best = None
            if i == 0:
                method, best = codec.smallest(encode([data], {}, "rebuilt")[0], policy)
                winner = BASE + method
            for tag in (RAW, LANES, INTERN):
                packed = _layout(data, tag)
                parent = target.parent / f"layout-{tag}-{1 - i % 2}"
                current = target.parent / f"layout-{tag}-{i % 2}"
                current.write_bytes(packed)
                if len(packed) > MAX_SOURCE or (i and parent.stat().st_size > MAX_SOURCE):
                    continue
                payload = codec.patch(current, parent if i else None)
                if best is None or len(payload) < len(best):
                    winner, best = tag, payload
            _write(dst, header, i+1, winner, best)


def pack(sources, output, *, policy="numeric", spacing=8, source_root=None):
    """Archive ordered Maya ASCII workfiles. Preserve the returned catalog SHA-256 separately."""
    if policy not in ("numeric", "cold"):
        raise ValueError("Unknown adaptive policy")
    groups = []

    def build(batch, target):
        with TemporaryDirectory(dir=target.parent) as temp:
            chunks, patches = Path(temp)/"chunks", Path(temp)/"patches"
            _chunk_group(batch, chunks, policy)
            _patch_group(batch, patches, policy)
            a, b = chunks.stat().st_size, patches.stat().st_size
            winner = chunks if a <= b else patches
            groups.append(dict(chunk_bytes=a, patch_bytes=b, choice=winner.name))
            winner.rename(target)
        with target.open("rb") as stream:
            return _replay(stream, len(batch))

    info = catalog.create(sources, output, spacing, build, source_root=source_root)
    return dict(**info, groups=groups, policy=policy, spacing=spacing)


def _check(directory, table, count, spacing, parts, index, version=None, emit=None):
    start = index * spacing
    path = directory / catalog.name(index + 1)

    def checked(ordinal, data, entry):
        number = start + ordinal
        if entry != catalog.row(table, parts + number - 1):
            raise ValueError("Replayed version length or SHA-256 mismatch")
        if emit is not None and (version is None or ordinal == version):
            emit(number, data, entry)

    with catalog.checked_open(path, catalog.row(table, index)) as stream:
        _replay(stream, min(spacing, count-start), version=version, emit=checked)


def verify(directory, *, catalog_sha256):
    """Check every part and revision against the pinned catalog."""
    directory = Path(directory)
    table, count, spacing, parts = catalog.load(directory, catalog_sha256)
    for index in range(parts):
        _check(directory, table, count, spacing, parts, index)
    return dict(parts=parts, verified_restores=count)


def restore_all(directory, output, *, catalog_sha256):
    """Replay each checkpoint once and publish all files as one verified tree."""
    directory = Path(directory)
    separate(directory, output)
    table, count, spacing, parts = catalog.load(directory, catalog_sha256)
    names = catalog.paths(table)
    written = 0
    with new_tree(output) as stage:
        def write(number, data, expected):
            nonlocal written
            path = stage / names[number - 1]
            with new_output(path) as stream:
                stream.write(data)
                stream.seek(0)
                if catalog._digest(stream) != expected:
                    raise ValueError("Staged revision size or SHA-256 mismatch")
            if catalog.entry(path) != expected:
                raise ValueError("Restored revision size or SHA-256 mismatch")
            written += 1

        for index in range(parts):
            _check(directory, table, count, spacing, parts, index, emit=write)
        if written != count:
            raise ValueError("Incomplete recovery")
    return dict(parts=parts, verified_restores=written, named=table.startswith(catalog.NAMED))


def restore(directory, output, *, version, catalog_sha256, expected_sha256=None,
            original_path=False):
    """Check the requested part, replay its prefix and publish one verified file."""
    directory, output = Path(directory), Path(output)
    table, count, spacing, parts = catalog.load(directory, catalog_sha256)
    if type(version) is not int or not 1 <= version <= count:
        raise ValueError(f"Version must be between 1 and {count}")
    separate(directory, output)
    if os.path.lexists(output):
        raise FileExistsError(output)
    expected = catalog.row(table, parts + version - 1)
    if expected_sha256 is not None and expected[1].hex() != expected_sha256.lower():
        raise ValueError("Requested version SHA-256 mismatch")
    index, offset = divmod(version-1, spacing)

    def write(path):
        with new_output(path) as staged:
            _check(directory, table, count, spacing, parts, index, version=offset + 1,
                   emit=lambda number, data, entry: staged.write(data))
            staged.seek(0)
            if catalog._digest(staged) != expected:
                raise ValueError("Restored file size or SHA-256 mismatch")

    if original_path:
        name = catalog.paths(table)[version - 1]
        with new_tree(output) as stage:
            write(stage / name)
        return output / name
    write(output)
    return output
