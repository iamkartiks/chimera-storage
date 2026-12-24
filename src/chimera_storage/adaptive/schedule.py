"""Losslessly separate Maya ASCII time schedules from key values before compression.

MSL1 holds skeleton, schedules and values. MSI1 adds explicit first-use interning
of schedules. MSR1 is a literal fallback. The outer archive must verify integrity.
"""
import re
import struct

from ..formats.maya_keys import _NUM as _NUMBER, _PAIR


TRIVIA = re.compile(rb"\s+|//[^\r\n]*|/\*.*?\*/", re.DOTALL)
SPECIAL = re.compile(rb'[";]|//|/\*')
EOL = re.compile(rb"[\r\n]")
_HEADER = re.compile(
    rb'setAttr\s+(?:-(?:s|size)\s+\d{1,10}\s+)?(?:-(?:ch|capacityHint)\s+\d{1,10}\s+)?'
    rb'"\.(?:ktv|keyTimeValue)'
    rb'\[(?P<first>\d{1,10})(?::(?P<last>\d{1,10}))?\]"\s+'
    rb'(?:-type\s+"(?P<type>\w+)"\s+)?'
)
# A dense array can contain millions of keys. Bound transient token lists
# and only cut between complete time/value pairs, including their spacing.
_RUN = re.compile(rb"(?:" + _PAIR.pattern + rb"){1,1024}")
_TOKEN = re.compile(rb"\S+\s*")


def command_end(data, start):
    pos = start
    while True:
        token = SPECIAL.search(data, pos)
        if token is None:
            raise ValueError("Unterminated command at byte {}".format(start))
        pos = token.end()
        if token[0] == b";":
            return pos
        if token[0] == b"//":
            newline = EOL.search(data, pos)
            pos = newline.end() if newline else len(data)
        elif token[0] == b"/*":
            close = data.find(b"*/", pos)
            if close < 0:
                raise ValueError("Unterminated block comment at byte {}".format(token.start()))
            pos = close + 2
        else:
            while True:
                quote = data.find(b'"', pos)
                if quote < 0:
                    raise ValueError("Unterminated string in command at byte {}".format(start))
                back = quote
                while back > pos and data[back - 1] == 92:
                    back -= 1
                pos = quote + 1
                if (quote - back) % 2 == 0:
                    break


def _row(data, pos, end, count):
    times, values = [], []
    while count > 0 and pos < end - 1:
        run = _RUN.match(data, pos, end)
        if not run:
            return None
        tokens = _TOKEN.findall(data, pos, run.end())
        count -= len(tokens) // 2
        times.append(b"".join(tokens[::2]))
        values.append(b"".join(tokens[1::2]))
        pos = run.end()
    if count == 0 and pos == end - 1:
        return b"".join(times), b"".join(values)


def _arrays(data):
    """Find complete indexed key assignments outside comments and strings."""
    start = 3 if data.startswith(b"\xef\xbb\xbf") else 0
    if not data.startswith(b"//Maya ASCII", start):
        return
    while start < len(data):
        trivia = TRIVIA.match(data, start)
        if trivia:
            start = trivia.end()
            continue
        end = command_end(data, start)
        header = _HEADER.match(data, start, end)
        start = end
        if not header or header["type"] not in (None, b"double2"):
            continue
        first = int(header["first"])
        last = int(header["last"] or header["first"])
        if not first <= last <= 0xFFFFFFFF or last-first+1 > end-header.end():
            continue
        lanes = _row(data, header.end(), end, last-first+1)
        if lanes is not None:
            yield header.end(), end, lanes


SEP = b"\x00"
BOUNDARY = SEP * 2
SCHEDULE = re.compile(_NUMBER + rb"\s+")
VALUE = re.compile(_NUMBER + rb"(?=\s|$)\s*")
SIZE = struct.Struct("<Q")
MAX_EXPANSION = 64


def _split(data):
    """Keep the complete prefix of each validated command and its terminal ';'."""
    if (SEP in data or b"setAttr" not in data or
            (b".ktv[" not in data and b".keyTimeValue[" not in data)):
        return None
    chunks, times, values = [], [], []
    source = memoryview(data)
    schedules = {}
    last = 0
    try:
        for pos, end, (schedule, row) in _arrays(data):
            # Many short headers are smaller than a memoryview object.
            chunks.append(data[last:pos] if pos-last < 192 else source[last:pos])
            last = end - 1
            times.append(schedules.setdefault(schedule, schedule))
            values.append(row)
    except ValueError:
        return None
    if not times:
        return None
    chunks.append(source[last:])
    return SEP.join(chunks), times, values


def _width(n):
    return max(1, ((n - 1).bit_length() + 7) // 8)


def forward(data: bytes, *, intern=False) -> bytes:
    """Encode an individual file deterministically. Never normalize numeric strings."""
    return _encode(data, _split(data), intern)


def _encode(data, parts, intern):
    if parts is None:
        return b"MSR1" + data
    skeleton, times, values = parts
    if intern:
        ids = {}
        order = [ids.setdefault(row, len(ids)) for row in times]
        width = _width(len(ids))
        references = bytes(order) if width == 1 else b"".join(i.to_bytes(width, "little") for i in order)
        packed = b"".join((b"MSI1", SIZE.pack(len(data)), skeleton, BOUNDARY, SEP.join(ids),
                           BOUNDARY, SEP.join(values), BOUNDARY, references))
        if len(data) <= MAX_EXPANSION * len(packed):
            return packed
    return b"".join((b"MSL1", skeleton, BOUNDARY, SEP.join(times), BOUNDARY, SEP.join(values)))


def layouts(data):
    """Generate the two schedule encodings with one scan, in tag order.

    None means the interned encoding is exactly the first one. The prefix
    must also be identical to omit a patch trial.
    """
    parts = _split(data)
    yield _encode(data, parts, False)
    packed = _encode(data, parts, True) if parts is not None else None
    yield packed if packed and packed.startswith(b"MSI1") else None


def _tokens(row, pattern):
    pos = 0
    while pos < len(row):
        match = pattern.match(row, pos)
        if not match:
            raise ValueError("Invalid numeric token")
        yield match[0]
        pos = match.end()


def inverse(encoded: bytes, limit: int) -> bytes:
    """Reassemble the original byte stream. Reject structurally inconsistent rows."""
    tag = encoded[:4]
    if tag == b"MSR1":
        return encoded[4:]
    if tag not in (b"MSL1", b"MSI1"):
        raise ValueError("Unknown schedule format")
    intern = tag == b"MSI1"
    if intern:
        if len(encoded) < 4 + SIZE.size:
            raise ValueError("Truncated schedule header")
        size, = SIZE.unpack_from(encoded, 4)
        if size > MAX_EXPANSION * len(encoded):
            raise ValueError("Excessive expansion")
        skeleton, schedules, values, references = encoded[4 + SIZE.size:].split(BOUNDARY, 3)
    else:
        skeleton, schedules, values = encoded[4:].split(BOUNDARY)
        size = len(encoded)
    parts = skeleton.split(SEP)
    rows = values.split(SEP)
    table = schedules.split(SEP)
    if len(parts) != len(rows) + 1 or not all(parts) or not all(table) or not all(rows):
        raise ValueError("Invalid schedule structure")
    if intern:
        width = _width(len(table))
        if len(references) != width * len(rows):
            raise ValueError("Invalid schedule reference length")
        order = [int.from_bytes(references[i:i+width], "little")
                 for i in range(0, len(references), width)]
        if max(order) >= len(table):
            raise ValueError("Invalid schedule reference")
    else:
        if len(table) != len(rows):
            raise ValueError("Invalid schedule count")
        order = range(len(rows))
    predicted = sum(map(len, parts)) + sum(map(len, rows)) + sum(len(table[i]) for i in order)
    if predicted > limit or predicted > size or (intern and predicted != size):
        raise ValueError("Invalid restored size")
    output = bytearray(parts[0])
    for idx, row, tail in zip(order, rows, parts[1:]):
        times = _tokens(table[idx], SCHEDULE)
        for value in _tokens(row, VALUE):
            time = next(times, None)
            if time is None:
                raise ValueError("Missing time token")
            output.extend(time)
            output.extend(value)
        if next(times, None) is not None:
            raise ValueError("Missing value token")
        output.extend(tail)
    return bytes(output)
