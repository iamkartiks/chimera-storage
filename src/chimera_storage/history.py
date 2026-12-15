"""Write one portable history and replay it without any source files."""
import os
from pathlib import Path
import struct

from blake3 import blake3

from .cdc import DEFAULT_SIZES
from .files import new_output, payloads
from .frames import Decoder, INDEX_FORMATS, UINT, encode

FILE_HEADER = struct.Struct("<4sI")
LENGTH = struct.Struct("<Q")


def _record_hash(header, number, length, frame):
    digest = blake3(header + UINT.pack(number) + length)
    digest.update(frame)
    return digest.digest()


def _read(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("Truncated history")
    return data


def _write_record(stream, header, number, frame):
    length = LENGTH.pack(len(frame))
    stream.write(length)
    stream.write(frame)
    stream.write(_record_hash(header, number, length, frame))


def _replay(stream, version=None, output=None, *, decoder=None):
    header = _read(stream, FILE_HEADER.size)
    magic, count = FILE_HEADER.unpack(header)
    if magic != b"CHS1" or not count:
        raise ValueError("Invalid history header")
    if version is None:
        version = count
    if type(version) is not int or not 1 <= version <= count:
        raise ValueError(f"Version must be between 1 and {count}")

    if decoder is None:
        decoder = Decoder()
    checks = []
    total = os.fstat(stream.fileno()).st_size
    for number in range(1, version + 1):
        length = _read(stream, LENGTH.size)
        size, = LENGTH.unpack(length)
        if size > total - stream.tell() - 32:
            raise ValueError(f"Truncated record {number}")
        frame = _read(stream, size)
        if _read(stream, 32) != _record_hash(header, number, length, frame):
            raise ValueError(f"Checksum mismatch at revision {number}")
        checks.append(decoder.decode(frame, output if number == version else None))
    if version == count and stream.read(1):
        raise ValueError("Unexpected data after the last revision")
    return decoder.index, checks


def pack(sources, output, *, mode="auto", index="rebuilt", sizes=DEFAULT_SIZES) -> dict:
    """Pack revisions supplied oldest first. Verify the entire file before publication."""
    sources = list(map(Path, sources))
    if not sources or index not in INDEX_FORMATS:
        raise ValueError("Supply at least one revision and a supported index format")
    header = FILE_HEADER.pack(b"CHS1", len(sources))
    known, checks, records = {}, [], []
    with new_output(Path(output)) as stream:
        stream.write(header)
        for number, source in enumerate(sources, 1):
            frame, stats, sha = encode(payloads(source, mode, sizes), known, index)
            _write_record(stream, header, number, frame)
            stats["frame_bytes"] = len(frame)
            stats["growth_bytes"] = len(frame) + LENGTH.size + 32 + (len(header) if number == 1 else 0)
            records.append(stats)
            checks.append(sha)

        archive_bytes = stream.tell()
        stream.flush()
        stream.seek(0)
        rebuilt, decoded = _replay(stream)
        if checks != decoded or rebuilt != known:
            raise ValueError("History verification failed")
    return {"archive_bytes": archive_bytes, "revisions": records, "unique_chunks": len(known),
            "verified_restores": len(decoded), "verified_index": True}


def restore_version(history, output, *, version=None) -> Path:
    """Restore the specified one-based revision, or the latest revision by default."""
    path = Path(output)
    with Path(history).open("rb") as stream, new_output(path) as staged:
        _replay(stream, version, staged)
    return path


def verify(history) -> dict:
    """Check every record without writing any files."""
    with Path(history).open("rb") as stream:
        index, checks = _replay(stream)
    return {"verified_restores": len(checks), "unique_chunks": len(index)}
