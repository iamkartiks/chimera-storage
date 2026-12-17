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


def _split(payload):
    floats, ints = bytearray(), bytearray()

    def token(m):
        t = m[0]
        if not 2 <= len(t) <= 32:
            return t
        if b"." not in t and b"e" not in t and b"E" not in t:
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
    # A regex substitution over a million numbers builds a very large list.
    layout = bytearray()
    scan = pos = 0
    while True:
        header = COMMAND.search(payload, scan)
        if not header:
            break
        end = payload.find(b";", header.end())
        if end < 0:
            break
        scan = end + 1
        if scan - header.start() <= 96:
            continue
        for match in TOKEN.finditer(payload, header.start(), scan):
            layout.extend(payload[pos:match.start()])
            layout.extend(token(match))
            pos = match.end()
    layout.extend(payload[pos:])
    return layout, floats, ints


def variants(frame, *, index_only=False):
    """Try the index alone, then both integer layouts. Keep word order for floats."""
    mid, start, end = _layout(frame)
    index = (_planes(_difference(frame[HEADER.size:mid])) + _planes(frame[mid:start]))
    payload = frame[start:end]
    if MARK.search(payload):
        return
    if start > HEADER.size:
        yield META.pack(MAGIC, len(frame), 0, 0, 0) + frame[:HEADER.size] + index + frame[start:]
    if index_only:
        return
    layout, floats, ints = _split(payload)
    if not floats and not ints:
        return
    common = frame[:HEADER.size] + index + layout + floats
    for flag in ((0, DELTA) if ints else (0,)):
        head = META.pack(MAGIC, len(frame), flag, len(floats), len(ints))
        yield head + common + _planes(_difference(ints) if flag else ints) + frame[end:]


def inverse(data, limit):
    if len(data) < META.size:
        raise ValueError("Short numeric header")
    magic, size, flags, nf, ni = META.unpack_from(data)
    if magic != MAGIC or flags not in (0, DELTA) or (nf | ni) & 3 or size > limit:
        raise ValueError("Invalid numeric header")
    buf = data[META.size:]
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
    i, f, pos = 0, fpos, start
    for match in MARK.finditer(buf, start, fpos):
        out.extend(buf[pos:match.start()])
        key = match[0]
        if key in SPELL:
            if f >= ipos:
                raise ValueError("Missing packed float")
            value, = FLOAT.unpack_from(buf, f)
            if not math.isfinite(value):
                raise ValueError("Nonfinite packed float")
            out.extend(SPELL[key](value))
            f += 4
        else:
            if i >= ni:
                raise ValueError("Missing packed integer")
            n, = UINT.unpack_from(ints, i)
            out.extend(b"%d" % (~n if key == NEGATIVE else n))
            i += 4
        if len(out) > size:
            raise ValueError("Numeric expansion exceeds original extent")
        pos = match.end()
    if i != ni or f != ipos or len(out) + fpos - pos + len(buf) - end != size:
        raise ValueError("Numeric stream length mismatch")
    out.extend(buf[pos:fpos])
    out.extend(buf[end:])
    return bytes(out)
