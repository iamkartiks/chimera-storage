"""Verify every dependency before use. Single checkouts follow only their own chain."""
from hashlib import sha256
from pathlib import Path
import zlib

from ..adaptive import catalog, history
from ..adaptive.trees import new_tree, separate
from ..files import new_output
from . import ledger as log, payload

ERRORS = (OSError, ValueError, zlib.error)


def info(directory, *, ledger, expected_head=None):
    """Read authenticated metadata and logical storage costs, without decoding scenes."""
    state = log.load(directory, ledger, expected_head)
    result = state.summary()
    costs = state.replay_costs()
    result["records"] = [
        dict(version=n, kind=r.kind, parent=r.parent or None, original_bytes=r.size,
             depth=costs[n][0], ancestor_bytes=costs[n][1],
             payload_bytes=None if n <= state.sealed else r.stored)
        for n, r in enumerate(state.rows, 1)
    ]
    return result


def decode(state, number, row, parent):
    blob = (log.checked(state.folder / row.filename(number), row.checksum, row.stored)
            if row.stored else b"")
    data = payload.decode(row.tag, blob, parent, row.size)
    if len(data) != row.size or sha256(data).digest() != row.digest:
        raise ValueError("Restored revision size or SHA-256 mismatch")
    return data


def one(state, number):
    chain = []
    while number > state.sealed:
        row = state.rows[number-1]
        chain.append((number, row))
        number = row.parent
    data = None
    if number:
        index, offset = divmod(number-1, state.spacing)
        result = []
        history._check(state.directory, *state.prefix, index, version=offset+1,
                       emit=lambda n, data, check: result.append(data))
        data = result.pop()
    for n, row in reversed(chain):
        data = decode(state, n, row, data)
    return data


def walk(state, *, emit=None, tolerate_damage=False, first=1):
    """Start at a checkpoint. Keep parents until their last direct consumer."""
    needed = {r.parent: n for n, r in enumerate(state.rows, 1) if r.parent and n >= first}
    cache = {}
    damaged = []
    blocked = []

    def accept(number, data, _entry=None):
        if number in needed:
            cache[number] = data
        if emit is not None:
            emit(number, data)

    if first <= state.sealed:
        for index in range((first-1)//state.spacing, state.prefix[3]):
            try:
                history._check(state.directory, *state.prefix, index, emit=accept)
            except ERRORS:
                if not tolerate_damage:
                    raise
                start = index * state.spacing + 1
                for n in range(start, min(start + state.spacing, state.sealed+1)):
                    cache.pop(n, None)
                    damaged.append(n)

    for number in range(max(state.sealed+1, first), len(state.rows)+1):
        row = state.rows[number-1]
        if row.parent and row.parent not in cache:
            if not tolerate_damage:
                raise ValueError("Missing series parent")
            blocked.append(number)
            continue
        try:
            data = decode(state, number, row, cache.get(row.parent))
        except ERRORS:
            if not tolerate_damage:
                raise
            damaged.append(number)
        else:
            accept(number, data)
        if needed.get(row.parent) == number:
            cache.pop(row.parent, None)
    count = len(state.rows) - first + 1
    affected = sorted(damaged + blocked)
    return dict(healthy=not affected, metadata_ok=True, versions=count,
                verified_restores=count-len(affected), damaged=damaged,
                blocked=blocked, affected_versions=affected)


def verify(directory, *, ledger, expected_head=None):
    """Replay every committed source, stopping on the first failure."""
    state = log.load(directory, ledger, expected_head)
    return dict(head=state.head, **walk(state))


def health(directory, *, ledger, expected_head=None):
    """List unreadable revisions and descendants blocked by missing parents."""
    try:
        state = log.load(directory, ledger, expected_head)
    except ERRORS:
        return dict(healthy=False, metadata_ok=False, affected_versions=None)
    return dict(head=state.head, **walk(state, tolerate_damage=True))


def _write(path, data, row):
    with new_output(path) as stream:
        stream.write(data)
        stream.seek(0)
        if catalog._digest(stream) != (row.size, row.digest):
            raise ValueError("Staged checkout size or SHA-256 mismatch")


def restore(directory, output, *, ledger, version, expected_sha256=None,
            original_path=False, expected_head=None):
    """Publish one verified revision to a new file or an original relative path."""
    separate(directory, ledger, output)
    state = log.load(directory, ledger, expected_head)
    if type(version) is not int or not 1 <= version <= len(state.rows):
        raise ValueError("Version outside the committed series")
    row = state.rows[version-1]
    if expected_sha256 is not None and expected_sha256 != row.digest.hex():
        raise ValueError("Unexpected source SHA-256")
    data = one(state, version)
    output = Path(output)
    if original_path:
        with new_tree(output) as stage:
            _write(stage / state.path(version), data, row)
        return output / state.path(version)
    _write(output, data, row)
    return output


def restore_all(directory, output, *, ledger, expected_head=None):
    """Publish a new directory only after checking every revision."""
    separate(directory, ledger, output)
    state = log.load(directory, ledger, expected_head)
    with new_tree(output) as stage:
        def write(number, data):
            _write(stage / state.path(number), data, state.rows[number-1])

        result = walk(state, emit=write)
    return dict(head=state.head, named=state.named, **result)
