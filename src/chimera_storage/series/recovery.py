"""Build a fresh series copy from committed records under the external ledger."""
from pathlib import Path
import shutil

from ..adaptive import catalog
from ..adaptive.trees import new_tree, separate
from . import ledger as log, reader


def _copy_file(sources, stage, name, digest, size=None):
    for index, source in enumerate(sources):
        path = source / name
        try:
            log.require_dir(source)
            if path.parent != source:
                log.require_dir(path.parent)
            expected = path.lstat().st_size if size is None else size
            stream = catalog.checked_open(path, (expected, digest))
        except (OSError, ValueError):
            continue
        with stream, (stage / name).open("xb") as dest:
            shutil.copyfileobj(stream, dest, length=1024 * 1024)
        return index
    raise ValueError("No verified copy of a committed series file")


def _copy(sources, output, ledger, expected_head):
    ledger = Path(ledger)
    separate(*sources, output, ledger)
    pins = log.read_pins(ledger)
    head = pins[-1].hex()
    if expected_head is not None and expected_head != head:
        raise ValueError("Series head differs from the expected receipt")

    # Establish the manifest chain before using any filenames or object digests.
    with new_tree(output) as stage:
        folder = Path("series")
        (stage / folder).mkdir(mode=0o700)
        copied = 0
        replaced = 0

        def copy(name, digest, size=None):
            nonlocal copied, replaced
            replaced += _copy_file(sources, stage, name, digest, size)
            copied += 1

        for generation, pin in enumerate(pins):
            copy(folder / log.manifest(generation, pin), pin)
        root = (stage / folder / log.manifest(0, pins[0])).read_bytes()
        if len(root) == log.ROOT.size + 32:
            copy("catalog.bin", root[log.ROOT.size:])
        state = log.load(stage, ledger, head)
        if state.prefix:
            table, _, _, parts = state.prefix
            for i in range(parts):
                size, digest = catalog.row(table, i)
                copy(catalog.name(i+1), digest, size)
        for number, row in enumerate(state.rows, 1):
            if row.stored:  # Sealed revisions and exact repeats have no object.
                copy(folder / row.filename(number), row.checksum, row.stored)

        result = reader.verify(stage, ledger=ledger, expected_head=head)
        if log.read_pins(ledger) != pins:
            raise ValueError("Series advanced during replication")
    return dict(**result, copied_files=copied, files_from_replica=replaced)


def replicate(directory, output, *, ledger, expected_head=None):
    """Copy committed files only and replay the new archive before publishing."""
    return _copy([Path(directory)], output, ledger, expected_head)


def recover(directory, replica, output, *, ledger, expected_head=None):
    """Salvage each pinned file independently without changing either input."""
    return _copy([Path(directory), Path(replica)], output, ledger, expected_head)
