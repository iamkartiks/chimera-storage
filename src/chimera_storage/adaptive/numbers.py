"""Lossless storage filters on already deduplicated MP01/MP02 frames.

Payloads are concatenated novel chunks and may begin or end mid-command.
The regex only hints where to look. Byte equality decides every replacement.
"""
import math
import re
from struct import Struct

from ..frames import HEADER, UINT

# Prefix the original frame with the original length, layout flags, and stream sizes.
META = Struct("<4sIIII")
MAGIC = b"MN01"
DELTA = 1
FLOAT = Struct("<f")
MASK = (1 << 32) - 1
COMMAND = re.compile(rb'setAttr\s[^";]{0,96}"\.(?:n|vt|pt|uvst|ed|fc)\[[^";]{0,100}"')
TOKEN = re.compile(rb'(?<=\s)-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?(?=\s|;)')
MARK = re.compile(rb"[\x01-\x05]")
BLOCK = 65536
NEGATIVE, POSITIVE = b"\x01", b"\x02"
# These are spelling recipes. A decimal which fails all three stays literal.
SPELL = {b"\x03": lambda x: b"%.8g" % x,
         b"\x04": lambda x: (b"%.8f" % x).rstrip(b"0").rstrip(b"."),
         b"\x05": lambda x: (b"%.9f" % x).rstrip(b"0").rstrip(b".")}


def _layout(frame):
    if len(frame) < HEADER.size:
        raise ValueError("Short source frame")
    magic, refs, new, _ = HEADER.unpack_from(frame)
    start = HEADER.size + 4 * (refs + new)
    tail = 32 if magic == b"MP02" else new * 32
    if magic not in (b"MP01", b"MP02") or new > refs or start + tail > len(frame):
        raise ValueError("Invalid source frame")
    return HEADER.size + 4 * refs, start, len(frame) - tail


def _planes(data):
    return b"".join(data[j::4] for j in range(4))


def _words(data):
    buf = bytearray(len(data))
    n = len(data) // 4
    for j in range(4):
        buf[j::4] = data[j*n:(j+1)*n]
    return buf


def _difference(data, *, decode=False):
    out = bytearray()
    previous = 0
    for (v,) in UINT.iter_unpack(data):
        w = (previous + v if decode else v - previous) & MASK
        out.extend(UINT.pack(w))
        previous = w if decode else v
    return out


def _split(payload, start, stop):
    floats, ints = bytearray(), bytearray()

    def token(m):
        t = m[0]
        if not 2 <= len(t) <= 32:
            return t
        if t.isdigit() or (t[0] == 45 and t[1:].isdigit()):
            if t == b"-0":
                return t
            v = int(t)
            # Keep orientation in the marker. Reverse the complement on decode.
            code = ~v if v < 0 else v
            if code > MASK:
                return t
            ints.extend(UINT.pack(code))
            return NEGATIVE if v < 0 else POSITIVE
        try:
            packed = FLOAT.pack(float(t))
        except OverflowError:
            return t
        x, = FLOAT.unpack(packed)
        for key, fmt in SPELL.items():
            if fmt(x) == t:
                floats.extend(packed)
                return key
        return t

    # Consume each interval once, even for a payload ending mid-command.
    # A single regex substitution over a million numbers builds a very
    # large list. Use bounded substitutions and stream unusually long runs.
    layout = bytearray()
    scan = pos = start
    while True:
        header = COMMAND.search(payload, scan, stop)
        if not header:
            break
        end = payload.find(b";", header.end(), stop)
        if end < 0:
            break
        scan = end + 1
        if scan - header.start() <= 96:
            continue
        if scan - header.start() <= BLOCK:
            layout.extend(memoryview(payload)[pos:header.start()])
            layout.extend(TOKEN.sub(token, payload[header.start():scan]))
            pos = scan
            continue
        for match in TOKEN.finditer(payload, header.start(), scan):
            layout.extend(payload[pos:match.start()])
            layout.extend(token(match))
            pos = match.end()
    layout.extend(memoryview(payload)[pos:stop])
    return layout, floats, ints


def variants(frame, *, index_only=False):
    """Try the index alone, then both integer layouts. Keep word order for floats."""
    mid, start, end = _layout(frame)
    index = (_planes(_difference(frame[HEADER.size:mid])) + _planes(frame[mid:start]))
    if MARK.search(frame, start, end):
        return
    orig = memoryview(frame)
    if start > HEADER.size:
        yield b"".join((META.pack(MAGIC, len(frame), 0, 0, 0), orig[:HEADER.size], index, orig[start:]))
    if index_only:
        return
    layout, floats, ints = _split(frame, start, end)
    if not floats and not ints:
        return
    for flag in ((0, DELTA) if ints else (0,)):
        head = META.pack(MAGIC, len(frame), flag, len(floats), len(ints))
        yield b"".join((head, orig[:HEADER.size], index, layout, floats,
                        _planes(_difference(ints) if flag else ints), orig[end:]))


def inverse(data, limit):
    if len(data) < META.size:
        raise ValueError("Short numeric header")
    magic, size, flags, nf, ni = META.unpack_from(data)
    if magic != MAGIC or flags not in (0, DELTA) or (nf | ni) & 3 or size > limit:
        raise ValueError("Invalid numeric header")
    buf = memoryview(data)[META.size:]
    mid, start, end = _layout(buf)
    fpos, ipos = end - ni - nf, end - ni
    if fpos < start or size < start + len(buf) - end:
        raise ValueError("Invalid numeric streams")
    ints = _words(buf[ipos:end])
    if flags:
        ints = _difference(ints, decode=True)
    out = bytearray(buf[:HEADER.size])
    out.extend(_difference(_words(buf[HEADER.size:mid]), decode=True))
    out.extend(_words(buf[mid:start]))
    integers = UINT.iter_unpack(ints)
    floats = FLOAT.iter_unpack(buf[fpos:ipos])

    def restore(match):
        key = match[0]
        if key in SPELL:
            word = next(floats, None)
            if word is None:
                raise ValueError("Missing packed float")
            value, = word
            if not math.isfinite(value):
                raise ValueError("Nonfinite packed float")
            return SPELL[key](value)
        word = next(integers, None)
        if word is None:
            raise ValueError("Missing packed integer")
        n, = word
        return b"%d" % (~n if key == NEGATIVE else n)

    # Markers are single bytes, so no spill between bounded blocks is needed.
    remaining = size - (len(buf) - end)
    for pos in range(start, fpos, BLOCK):
        block = MARK.sub(restore, buf[pos:min(fpos, pos+BLOCK)])
        if len(out) + len(block) > remaining:
            raise ValueError("Numeric expansion exceeds original extent")
        out.extend(block)
    if (next(integers, None) is not None or next(floats, None) is not None
            or len(out) != remaining):
        raise ValueError("Numeric stream length mismatch")
    out.extend(buf[end:])
    return bytes(out)
