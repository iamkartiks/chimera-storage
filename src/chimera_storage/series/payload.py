"""Lossless encodings for one series entry and at most one verified parent.

Tags 0..4 rebuild MP02 IDs using only the parent's first distinct chunks.
The v1 Maya anchors, Gear table and cut rules (4096, 16384, 65536) are part
of this wire format. New boundaries must use new tags and retain the v1 reader.
Tags 5..9 wrap one MP02 literal. Both ranges use adaptive.codec.METHODS order.
Tags 10..12 are checksummed Zstd full files, 13..15 are Zstd prefix patches.
In both ranges the layout is raw, schedule lanes, or interned schedules.
Tag 16 refers to an identical parent without a payload. The enclosing ledger
authenticates the parent, encoded payload and reconstructed source by SHA-256.
"""
from contextlib import closing
from dataclasses import dataclass, field
from io import BytesIO
import lzma
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Optional
import zlib

from blake3 import blake3

from ..adaptive import codec, numbers, schedule
from ..adaptive.catalog import MAX_SOURCE
from ..cdc import iter_payloads
from ..formats.maya_ascii import maya_anchors
from ..frames import Decoder, encode, HEADER, UINT

FULL, RAW, PATCH, ALIAS = 5, 10, 13, 16


@dataclass(frozen=True)
class Candidate:
    tag: int
    blob: bytes = field(repr=False)
    reused_bytes: Optional[int] = None
    new_chunks: Optional[int] = None


def kind(tag: int, has_parent: bool) -> str:
    """Reject invalid tags and incompatible dependency declarations."""
    if type(tag) is int and type(has_parent) is bool:
        if not has_parent and FULL <= tag < PATCH:
            return "full"
        if has_parent:
            if 0 <= tag < FULL:
                return "chunks"
            if PATCH <= tag < ALIAS:
                return "patch"
            if tag == ALIAS:
                return "alias"
    raise ValueError("Invalid series payload tag or parent")


def _source(data):
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_SOURCE:
        raise ValueError("Invalid series source")


def _parts(data):
    stream = BytesIO(data)
    return iter_payloads(stream, (4096, 16384, 65536), maya_anchors(stream))


def _seed(parent, decoder=None):
    """Writers need IDs only. Readers also retain each distinct source chunk."""
    index = {} if decoder is None else decoder.index
    for part in _parts(parent):
        digest = blake3(part).digest()
        if digest not in index:
            index[digest] = len(index)
            if decoder is not None:
                decoder.objects.append(part)
    return index


def _layout(data, mode):
    return data if mode == 0 else schedule.forward(data, intern=mode == 2)


def _layouts(data, modes):
    if modes == range(3):
        yield data
        yield from schedule.layouts(data)
    else:
        for mode in modes:
            yield _layout(data, mode)


def _zstd(data, parent, modes=range(3)):
    # Isolate CLI input names and remove temporary sources even on failure.
    with TemporaryDirectory() as folder:
        current = Path(folder) / "current"
        previous = None if parent is None else Path(folder) / "previous"
        source = _layouts(data, modes)
        prefixes = _layouts(parent, modes) if parent is not None else None
        source_ok = prefix_ok = True
        for mode in modes:
            packed = next(source)
            prefix = next(prefixes) if prefixes is not None else None
            # An unchanged side keeps its last file and size check. If both
            # repeat, the earlier, smaller tag already won the exact tie.
            if packed is None and prefix is None:
                continue
            if packed is not None:
                source_ok = len(packed) <= MAX_SOURCE
                if source_ok:
                    current.write_bytes(packed)
            if prefix is not None:
                prefix_ok = len(prefix) <= MAX_SOURCE
                if prefix_ok:
                    previous.write_bytes(prefix)
            del packed, prefix
            if not (source_ok and prefix_ok):
                continue
            tag = (RAW if parent is None else PATCH) + mode
            yield Candidate(tag, codec.patch(current, previous))


def same_layout(data, parent, tag):
    """Try a previous patch layout once. An oversized transformed parent cannot be used."""
    if not PATCH <= tag < ALIAS:
        raise ValueError("Expected a patch tag")
    with closing(_zstd(data, parent, (tag-PATCH,))) as frames:
        return next(frames, None)


def _cost(candidate):
    return len(candidate.blob), candidate.tag


def independent(data: bytes, policy: str) -> Candidate:
    """Choose an independent checkpoint, including the compact single literal."""
    _source(data)
    if policy not in ("numeric", "cold"):
        raise ValueError("Unknown series policy")
    method, blob = codec.smallest(encode([data], {}, "rebuilt")[0], policy)
    literal = Candidate(FULL + method, blob)
    compressed = min(_zstd(data, None), key=_cost)
    return min(literal, compressed, key=_cost)


def dependent(data: bytes, parent: bytes, policy: str, strategy: str) -> Candidate:
    """Compare encodings for this parent only. No state leaks across batches."""
    _source(data)
    _source(parent)
    if policy not in ("numeric", "cold") or strategy not in ("auto", "chunks", "patches"):
        raise ValueError("Unknown series policy or strategy")
    if data == parent:
        return Candidate(ALIAS, b"", len(data), 0)
    choices = []
    if strategy != "patches":
        frame, stats, _ = encode(_parts(data), _seed(parent), "rebuilt")
        method, blob = codec.smallest(frame, policy)
        choices.append(Candidate(method, blob, stats["prior_bytes"], stats["new_objects"]))
    if strategy != "chunks":
        choices.append(min(_zstd(data, parent), key=_cost))
    return min(choices, key=_cost)


def _inflate(method, blob, limit, size):
    """Limit decompression before allocating a frame, including numeric planes."""
    name = codec.METHODS[method]
    numeric = name.startswith("numeric_")
    # Each numeric replacement consumes >=2 bytes and adds at most 3 bytes.
    bound = min(codec.MAX_FRAME, limit + numbers.META.size + 3 * (size // 2)) if numeric else limit
    if name.endswith("zstd"):
        raw = codec._zstd().decode(blob, limit=bound)
    else:
        try:
            if name.endswith("xz"):
                stream = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=32 * 1024**2)
            else:
                stream = zlib.decompressobj()
            raw = stream.decompress(blob, max_length=bound + 1)
        except (zlib.error, lzma.LZMAError) as exc:
            raise ValueError("Invalid compressed series frame") from exc
        if len(raw) > bound or not stream.eof or stream.unused_data:
            raise ValueError("Truncated, trailing or oversized series frame")
    return numbers.inverse(raw, limit=limit) if numeric else raw


class _Output(BytesIO):
    def __init__(self, size):
        super().__init__()
        self.size = size

    def write(self, data):
        if self.tell() + len(data) > self.size:
            raise ValueError("Series output exceeds recorded size")
        return super().write(data)


def _frame(tag, blob, parent, size):
    # Each byte can contribute at most one reference and one new length.
    count = 1 if parent is None else size
    limit = min(codec.MAX_FRAME, HEADER.size + 2 * UINT.size * count + size + 32)
    method = tag if parent is not None else tag - FULL
    raw = _inflate(method, blob, limit, size)
    if len(raw) < HEADER.size + 32:
        raise ValueError("Truncated MP02 frame")
    magic, refs, new, _ = HEADER.unpack_from(raw)
    stop = HEADER.size + UINT.size * refs
    extent = len(raw) - stop - UINT.size * new - 32
    if (magic != b"MP02" or not 0 < refs <= count or new > refs
            or not new <= extent <= size or (parent is None and new != 1)):
        raise ValueError("Invalid MP02 literal or reference count")
    decoder = Decoder()
    if parent is not None:
        _seed(parent, decoder)
    # Never allow hidden literals or forward assignments. Decoder checks
    # object digests, uniqueness, exact extents, MP02 checksum and whole file.
    next_id = len(decoder.objects)
    for (ref,) in UINT.iter_unpack(memoryview(raw)[HEADER.size:stop]):
        if ref > next_id:
            raise ValueError("Invalid MP02 first-use order")
        if ref == next_id:
            next_id += 1
    if next_id != len(decoder.objects) + new:
        raise ValueError("MP02 literal count mismatch")
    output = _Output(size)
    decoder.decode_raw(raw, output, stored_size=len(blob))
    return output.getvalue()


def decode(tag: int, blob: bytes, parent: Optional[bytes], size: int) -> bytes:
    """Decode a bounded record without the CLI or access to a source file."""
    method = kind(tag, parent is not None)
    if parent is not None:
        _source(parent)
    if (type(size) is not int or not 0 < size <= MAX_SOURCE or not isinstance(blob, bytes)
            or len(blob) > codec.MAX_FRAME or (not blob) != (method == "alias")):
        raise ValueError("Invalid series payload or size")
    if method == "alias":
        data = parent
    elif tag < RAW:
        data = _frame(tag, blob, parent, size)
    else:
        mode = tag - (RAW if parent is None else PATCH)
        prefix = None if parent is None else _layout(parent, mode)
        if prefix is not None and len(prefix) > MAX_SOURCE:
            raise ValueError("Oversized series prefix")
        # Each schedule command contributes fewer framing bytes than its header.
        limit = size if mode == 0 else min(MAX_SOURCE, 2 * size + 32)
        packed = codec._zstd().decode(blob, prefix, limit=limit)
        data = packed if mode == 0 else schedule.inverse(packed, size)
        if mode and _layout(data, mode) != packed:
            raise ValueError("Noncanonical series schedule layout")
    if len(data) != size:
        raise ValueError("Restored series size mismatch")
    return data
