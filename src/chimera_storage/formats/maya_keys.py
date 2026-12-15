"""Find the changed interval in a complete indexed Maya key assignment.

A verified object is an opaque byte string. Only recognize a narrow subset at
offset zero. A missed match costs a possible optimization, never scene bytes.
"""
from collections import defaultdict
import re

_HEADER = re.compile(
    rb'\s*setAttr\s+(?:-(?:s|size)\s+\d{1,10}\s+)?'
    rb'"\.(?:ktv|keyTimeValue)\[(\d{1,10}):(\d{1,10})\]"\s+'
    rb'(?:-type\s+"double2"\s+)?'
)
_NUM = rb'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?'
_PAIR = re.compile(_NUM + rb'\s+' + _NUM + rb'(?=\s|;)\s*')


def _assignment(data):
    match = _HEADER.match(data)
    if not match:
        return None
    count = int(match[2]) - int(match[1]) + 1
    if not 2 <= count <= len(data) // 4:
        return None
    pos = match.end()
    offsets = [pos]
    for _ in range(count):
        pair = _PAIR.match(data, pos)
        if not pair:
            return None
        pos = pair.end()
        offsets.append(pos)
    if data[pos:pos + 1] == b";":
        return data[:match.end()], offsets
    return None


def _changed_intervals(objects, numbers):
    """Compare each variant to the first in linear time, including whitespace."""
    header = base = None
    first, last = None, None
    rows = {}
    for number in numbers:
        data = objects[number]
        parsed = _assignment(data)
        if parsed is None:
            return {}
        label, offsets = parsed
        rows[number] = offsets
        values = [data[a:b] for a, b in zip(offsets, offsets[1:])]
        if base is None:
            header, base = label, values
        elif label != header:
            return {}
        else:
            for i, (old, new) in enumerate(zip(base, values)):
                if old != new:
                    first = i if first is None else min(first, i)
                    last = i if last is None else max(last, i)
    if first is None:
        return {}
    return {number: (offsets[first], offsets[last + 1]) for number, offsets in rows.items()}


def key_intervals(sequences, objects):
    """Propose prefix, changed keys and suffix for objects after the same curve."""
    variants = defaultdict(dict)
    for ids in sequences:
        previous = None
        for current in ids:
            data = objects[current]
            if (previous is not None and len(data) <= 65536 and _HEADER.match(data)
                    and objects[previous].lstrip().startswith(b"createNode animCurve")):
                variants[previous][current] = None
            previous = current

    splits = {}
    for group in variants.values():
        if len(group) > 1:
            for number, interval in _changed_intervals(objects, group).items():
                # Identical objects always get the same cuts, even on other curves.
                splits.setdefault(number, interval)
    if not splits:
        return None

    return splits
