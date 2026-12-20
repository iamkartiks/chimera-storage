"""Append without changing any previously committed metadata, parts or objects."""
from hashlib import sha256
import os
from pathlib import Path
from secrets import token_bytes

from ..adaptive import catalog, history, workflow
from ..adaptive.trees import check_names, new_tree, relative_names, separate
from . import ledger as log, reader
from .selection import DEFAULT_CACHE_BYTES, Selector


def _prepare(directory, ledger, prefix, spacing, named):
    # An archive and ledger can be on different filesystems. Establish intent
    # on the trusted side before publishing a root. A retry can only finish
    # this exact initialization, never adopt a pre-existing untrusted header.
    target = directory / "series" if prefix else directory
    pending = ledger / ".initializing"
    destination = os.fsencode(target.resolve())
    if os.path.lexists(ledger):
        log.require_dir(ledger)
        if list(ledger.iterdir()) != [pending]:
            raise FileExistsError("Expected a new ledger directory")
        intent = log.read(pending, 32 + log.ROOT.size + len(prefix))
        root = intent[32:]
        identity = log.ROOT.unpack_from(root)[1]
        if (root != log.ROOT.pack(b"SI01", identity, spacing, named) + prefix
                or intent[:32] != sha256(root + destination).digest()):
            raise ValueError("Pending initialization has different settings or destination")
    else:
        if os.path.lexists(target):
            raise FileExistsError(target)
        root = log.ROOT.pack(b"SI01", token_bytes(16), spacing, named) + prefix
        with new_tree(ledger) as stage:
            log.publish(stage / pending.name, sha256(root + destination).digest() + root)
        log.sync_dir(ledger.parent)
    pin = sha256(root).digest()
    name = log.manifest(0, pin)
    if not os.path.lexists(target):
        with new_tree(target) as stage:
            folder = stage if prefix else stage / "series"
            if not prefix:
                folder.mkdir(mode=0o700)
            log.publish(folder / name, root)
            log.sync_dir(stage)
    log.sync_dir(target.parent)
    log.require_dir(directory)
    folder = directory / "series"
    log.require_dir(folder)
    if list(folder.iterdir()) != [folder / name]:
        raise ValueError("Unexpected files during initialization")
    log.checked(folder / name, pin, len(root))
    log.publish(log.receipt(ledger, 0), pin.hex().encode("ascii"))
    pending.unlink()
    log.sync_dir(ledger)
    return log.load(directory, ledger, pin.hex()).summary()


def init(directory, *, ledger, catalog_sha256=None, spacing=None, named=None):
    """Create an empty series, or give a verified sealed archive an append area."""
    directory, ledger = Path(directory), Path(ledger)
    separate(directory, ledger)
    if ((named is not None and type(named) is not bool) or
            (spacing is not None and (type(spacing) is not int or not 1 <= spacing < log.LIMIT))):
        raise ValueError("Expected a boolean naming mode and positive uint32 spacing")
    prefix = b""
    if catalog_sha256 is not None:
        log.require_dir(directory)
        table, _, step, _ = catalog.load(directory, catalog_sha256)
        has_names = table.startswith(catalog.NAMED)
        if ((spacing is not None and spacing != step)
                or (named is not None and named != has_names)):
            raise ValueError("Use the sealed archive's spacing and naming mode")
        history.verify(directory, catalog_sha256=catalog_sha256)
        prefix = bytes.fromhex(catalog_sha256)
        spacing, named = step, has_names
    if spacing is None:
        spacing = 8
    if named is None:
        named = False
    return _prepare(directory, ledger, prefix, spacing, named)


def _independent(a, b):
    def paths():
        if a.prefix:
            yield "catalog.bin"
            for n in range(1, a.prefix[3]+1):
                yield catalog.name(n)
        for n, pin in enumerate(a.pins):
            yield Path("series") / log.manifest(n, pin)
        for n, row in enumerate(a.rows, 1):
            if row.stored:
                yield Path("series") / row.filename(n)

    for path in paths():
        if (a.directory / path).samefile(b.directory / path):
            raise ValueError("Primary and replica share a file")


def append(directory, sources, *, ledger, expected_version, expected_head=None,
           source_root=None, replica=None, policy="numeric", strategy="auto",
           tickets=False, bases="auto", checkpoints="adaptive", max_ancestor_bytes=None,
           max_cache_bytes=DEFAULT_CACHE_BYTES):
    """Commit an ordered batch once. Never read earlier input paths or edit a workfile."""
    roots = [Path(directory), Path(ledger)]
    if replica is not None:
        roots.append(Path(replica))
    separate(*roots)
    state = log.load(directory, ledger, expected_head)
    if type(expected_version) is not int or expected_version != len(state.rows):
        raise ValueError("Stale or invalid expected version")
    copies = [state]
    if replica is not None:
        copies.append(log.load(replica, ledger, state.head))
    paths = list(map(Path, sources))
    if not paths or expected_version + len(paths) >= log.LIMIT:
        raise ValueError("Supply a nonempty batch within the series limit")
    for path in paths:
        separate(*roots, path)
    if tickets:
        if source_root is not None:
            raise ValueError("Tickets already include a source root")
        source_root, paths, _, unchanged = workflow._jobs(paths)
    if state.named != (source_root is not None):
        raise ValueError("Only named series require a source root or save tickets")
    if state.named:
        separate(*roots, source_root)
        names = relative_names(paths, source_root)
        check_names([r.name for r in state.rows] + names)
    else:
        names = [""] * len(paths)
    catalog.validate_sources(paths)
    snapshot = catalog._snapshot(paths)
    before = state.summary()["archive_bytes"]
    chooser = Selector(state, policy, strategy, bases, checkpoints, max_ancestor_bytes,
                       max_cache_bytes)
    rows, decisions = [], []
    for number, (path, name, entry) in enumerate(zip(paths, names, snapshot[1]), expected_version+1):
        data = log.checked(path, entry[1], entry[0])
        if not data.startswith(catalog.MAYA_HEADERS):
            raise ValueError("Maya ASCII header changed before the snapshot")
        parent, choice, details = chooser.add(data)
        row = log.Entry(parent, choice.tag, *entry, len(choice.blob),
                        sha256(choice.blob).digest(), name)
        if row.stored:
            for copy in copies:
                log.store(copy.folder / row.filename(number), choice.blob)
        chooser.staged(row)
        rows.append(row)
        decisions.append(dict(version=number, parent=parent or None, kind=row.kind,
                              payload_bytes=row.stored, reused_bytes=choice.reused_bytes,
                              new_chunks=choice.new_chunks, **details))
        del data, choice
    # The readback below must use stored records, without retaining another
    # checkpoint's worth of original scene bytes while it replays them.
    del chooser

    # A manifest and its payloads are unreachable until the new ledger slot exists.
    # Competing writers can have different batch lengths but share the same slot.
    batch = log.encode(state.pins[-1], expected_version+1, rows)
    digest = sha256(batch).digest()
    generation = len(state.pins)
    first = state.start if expected_version % state.spacing else expected_version+1
    for copy in copies:
        path = copy.folder / log.manifest(generation, digest)
        log.store(path, batch)
        copy.extend(log.checked(path, digest, len(batch)))
        copy.check_paths()
        reader.walk(copy, first=first)
    if replica is not None:
        _independent(*copies)
    if catalog._snapshot(paths) != snapshot:
        raise ValueError("Source changed during append")
    if tickets:
        unchanged()
    # A long replay may outlast a competing append or a lost manifest.
    # Re-read the trust chain before the exclusive slot publication.
    for copy in copies:
        log.load(copy.directory, ledger, state.pins[-2].hex())
        log.checked(copy.folder / log.manifest(generation, digest), digest, len(batch))
    pin = log.receipt(state.ledger, generation)
    log.publish(pin, digest.hex().encode("ascii"))
    if log.read(pin, 64) != digest.hex().encode("ascii"):
        raise ValueError("Series receipt readback failed")
    result = state.summary()
    result.update(added=len(rows), growth_bytes=result["archive_bytes"]-before,
                  batch_copies_verified=len(copies), verified_from=first, decisions=decisions)
    return result
