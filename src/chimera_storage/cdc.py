"""Chimera's two-phase Gear CDC over original file bytes."""
from typing import BinaryIO, Iterable, Iterator

from blake3 import blake3


GEAR = tuple(int.from_bytes(blake3(bytes([i])).digest(length=8), "big") for i in range(256))
UINT64 = (1 << 64) - 1
DEFAULT_SIZES = (4096, 16384, 65536)


def _raw_cut(data: bytes, minimum: int, maximum: int, mask: int) -> int:
    middle = min(len(data), (minimum + maximum) // 2)
    gear_hash = 0
    for start, stop, phase_mask in ((minimum, middle, (mask << 1) | 1),
                                    (middle, len(data), mask)):
        for i in range(start, stop):
            gear_hash = ((gear_hash << 1) + GEAR[data[i]]) & UINT64
            if gear_hash & phase_mask == 0:
                return i + 1
    return len(data)


def iter_payloads(stream: BinaryIO, sizes: tuple[int, int, int],
                  anchors: Iterable[int] = ()) -> Iterator[bytes]:
    """Read a seekable file from offset zero. Anchors are increasing byte offsets."""
    minimum, average, maximum = sizes
    if not 0 < minimum <= average <= maximum <= 0xFFFFFFFF:
        raise ValueError("chunk sizes must satisfy 0 < MIN <= AVG <= MAX < 2**32")
    mask = (1 << max(8, min(24, average.bit_length() - 1))) - 1
    cuts = iter(anchors)
    anchor = next(cuts, None)
    offset = 0
    stream.seek(0)
    while True:
        while anchor is not None and anchor <= offset:
            anchor = next(cuts, None)
        forced = anchor is not None and anchor - offset <= maximum
        data = stream.read(anchor - offset if forced else maximum)
        if not data:
            if offset == 0:
                yield b""
            return
        cut = len(data) if forced else _raw_cut(data, minimum, maximum, mask)
        yield data[:cut]
        offset += cut
        if cut < len(data):
            stream.seek(offset)
