"""Offline compaction of a closed CHS1 history, using only its verified recipes."""
from array import array
import io
import os
from pathlib import Path
import shutil
import sys
import tempfile

from .cdc import iter_payloads
from .files import new_output
from .formats.maya_keys import key_intervals
from .frames import Decoder, INDEX_FORMATS, UINT, encode
from .history import FILE_HEADER, LENGTH, _replay, _write_record

_LIMIT = 65536
_UNSEEN, _BREAK = -2, -1
_POLICIES = {magic: policy for policy, magic in INDEX_FORMATS.items()}


def _links(sequences, count):
    """Retain A -> B only if all instances of A and B occur as that pair."""
    left = array("q", [_UNSEEN]) * count
    right = array("q", [_UNSEEN]) * count
    for sequence in sequences:
        previous = _BREAK
        for current in sequence:
            if left[current] == _UNSEEN:
                left[current] = previous
            elif left[current] != previous:
                left[current] = _BREAK
            if previous != _BREAK:
                if right[previous] == _UNSEEN:
                    right[previous] = current
                elif right[previous] != current:
                    right[previous] = _BREAK
            previous = current
        if previous != _BREAK:
            right[previous] = _BREAK
    return bytearray(b >= 0 and left[b] == a for a, b in enumerate(right))


def _pieces(sequence, objects, links):
    run = []
    size = 0
    for number in sequence:
        data = objects[number]
        if run and size + len(data) > _LIMIT:
            yield b"".join(run)
            run.clear()
            size = 0
        if not run and not links[number]:
            yield data
            continue
        run.append(data)
        size += len(data)
        if not links[number]:
            yield b"".join(run)
            run.clear()
            size = 0
    if run:
        raise ValueError("Unexpected open run at end of revision")


def _expanded(sequences, objects, cuts):
    """Intern temporary pieces by byte equality. Only final objects need BLAKE3 IDs."""
    pieces = list(objects)
    ids = {data: i for i, data in enumerate(objects)}
    replacements = {}
    for number, parts in cuts:
        replacement = array("I")
        for part in parts:
            index = ids.setdefault(part, len(pieces))
            if index == len(pieces):
                pieces.append(part)
            replacement.append(index)
        replacements[number] = replacement
    result = []
    for sequence in sequences:
        expanded = array("I")
        for number in sequence:
            if number in replacements:
                expanded.extend(replacements[number])
            else:
                expanded.append(number)
        result.append(expanded)
    return result, pieces


def _key_parts(objects, splits):
    for number, (start, end) in splits.items():
        data = objects[number]
        yield number, (data[:start], data[start:end], data[end:])


def _refinements(objects):
    for number, data in enumerate(objects):
        if len(data) > 1024:
            yield number, iter_payloads(io.BytesIO(data), (64, 256, 1024))


def _trial(target, sequences, objects, policies, expected, ceiling, *, split=False):
    links = _links(sequences, len(objects))
    if not split and not any(links):
        return "no_joins", None
    growth, index, references = [], {}, 0
    header = FILE_HEADER.pack(b"CHS1", len(sequences))
    target.write(header)
    start = 0
    for i, sequence in enumerate(sequences):
        frame, stats, check = encode(_pieces(sequence, objects, links), index, policies[i])
        if check != expected[i]:
            raise ValueError("Compaction changed revision bytes")
        _write_record(target, header, i + 1, frame)
        growth.append(target.tell() - start)
        references += stats["references"]
        start = target.tell()
        if growth[-1] > ceiling[i]:
            return "larger_revision", None
    if sum(growth) == sum(ceiling):
        return "tie", None
    return "smaller", (growth, references, index)


def _replace(target, source):
    # IDs depend on earlier frames. Never splice the two layouts.
    target.seek(0)
    target.truncate()
    source.seek(0)
    shutil.copyfileobj(source, target)


def _attempt(source, target, maya_keys, refine):
    sequences, policies, baseline = [], [], []

    def observe(magic, refs, size):
        ids = array("I")
        if ids.itemsize != UINT.size:
            raise RuntimeError("Compaction requires a 32-bit unsigned int")
        ids.frombytes(refs)
        if sys.byteorder == "big":
            ids.byteswap()
        policies.append(_POLICIES[magic])
        baseline.append(size + LENGTH.size + 32 + (0 if sequences else FILE_HEADER.size))
        sequences.append(ids)

    decoder = Decoder(on_revision=observe)
    original_index, expected = _replay(source, decoder=decoder)
    before = len(original_index)
    original_index.clear()  # The recipes and unique payloads suffice for planning.
    counts = sum(map(len, sequences))
    reason, winner = _trial(target, sequences, decoder.objects, policies, expected, baseline)
    strategy = "joined" if winner else "original"
    trials = {"joined": reason}
    candidates = {}
    if maya_keys:
        intervals = key_intervals(sequences, decoder.objects)
        trials["maya_keys"] = "no_intervals"
        if intervals:
            candidates["maya_keys"] = _key_parts(decoder.objects, intervals)
    if refine:
        trials["refine"] = "no_large_objects"
        if any(len(data) > 1024 for data in decoder.objects):
            candidates["refine"] = _refinements(decoder.objects)

    for method, cuts in candidates.items():
        # Challenge the winner so enabling an option cannot grow any record.
        ceiling = winner[0] if winner else baseline
        with tempfile.TemporaryFile(dir=Path(target.name).parent) as alternate:
            decision, result = _trial(alternate, *_expanded(sequences, decoder.objects, cuts),
                                      policies, expected, ceiling, split=True)
            trials[method] = decision
            if result:
                _replace(target, alternate)
                strategy, reason, winner = method, decision, result

    if winner:
        growth, references, index = winner
    else:
        _replace(target, source)
        growth, references, index = baseline, counts, None

    report = {
        "decision": reason, "strategy": strategy, "trials": trials,
        "input_bytes": sum(baseline), "archive_bytes": sum(growth),
        "saved_bytes": sum(baseline) - sum(growth),
        "input_growth_bytes": baseline, "growth_bytes": growth,
        "input_references": counts, "references": references,
        "input_unique_chunks": before, "unique_chunks": len(index) if index is not None else before,
    }
    return report, expected, index


def compact(history, output, *, maya_keys=False, refine=False) -> dict:
    """Create a verified copy. Keep original bytes on ties or any record growth."""
    path = Path(history)
    with path.open("rb") as source, new_output(Path(output)) as staged:
        before = os.fstat(source.fileno())
        report, expected, index = _attempt(source, staged, maya_keys, refine)
        after = path.stat()
        if (not os.path.samestat(before, after) or before.st_mtime_ns != after.st_mtime_ns
                or before.st_size != after.st_size or after.st_size != report["input_bytes"]):
            raise ValueError("History changed during compaction")
        if staged.tell() != report["archive_bytes"]:
            raise ValueError("Compacted history length mismatch")
        staged.flush()
        staged.seek(0)
        rebuilt, checks = _replay(staged)
        if (checks != expected or len(rebuilt) != report["unique_chunks"]
                or (index is not None and index != rebuilt)):
            raise ValueError("Compacted history failed verification")
    return dict(report, verified_restores=len(checks), verified_index=True)
