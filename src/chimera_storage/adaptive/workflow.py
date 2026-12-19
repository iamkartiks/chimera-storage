"""External post-save jobs for completed, immutable Maya ASCII versions."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re

from ..files import new_output
from . import catalog, history, recovery
from .trees import check_names, relative_names, separate


def _read(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular ticket or receipt")
    return path.read_bytes()


def read_pin(receipt):
    """A protected receipt binds the ordered filenames, revision digests and parts."""
    pin = _read(Path(receipt)).decode("ascii").strip()
    if not re.fullmatch("[0-9a-f]{64}", pin):
        raise ValueError("Invalid catalog receipt")
    return pin


def _write_once(path, data):
    try:
        with new_output(path) as stream:
            stream.write(data)
    except FileExistsError:
        if _read(path) != data:
            raise FileExistsError("Conflicting ticket or receipt")
        return False
    return True


def enqueue(source, ticket, *, source_root):
    """Capture metadata only after a successful save. No scene hashing in this step."""
    source, ticket = Path(source), Path(ticket)
    root = Path(source_root).resolve(strict=True)
    separate(root, ticket)
    name, = relative_names([source], source_root)
    identity = catalog._identity(source.lstat())
    if not 0 < identity[2] <= catalog.MAX_SOURCE:
        raise ValueError("Unsupported source size")
    job = dict(schema=1, root=str(root), path=name, identity=identity)
    created = _write_once(ticket, json.dumps(job, sort_keys=True).encode("utf-8"))
    return dict(status="queued" if created else "already_queued")


def _jobs(tickets):
    jobs = [json.loads(_read(path)) for path in tickets]
    if not jobs or any(not isinstance(j, dict) or j.get("schema") != 1
                       or not isinstance(j.get("root"), str) or not isinstance(j.get("path"), str)
                       or not isinstance(j.get("identity"), list) for j in jobs):
        raise ValueError("Invalid or missing job ticket")
    root = Path(jobs[0]["root"])
    if not root.is_absolute() or any(j["root"] != str(root) for j in jobs):
        raise ValueError("Queue one source root at a time")
    names = check_names([job["path"] for job in jobs])
    sources = [root / name for name in names]
    expected = [tuple(job["identity"]) for job in jobs]

    def unchanged():
        if (relative_names(sources, root) != names or
                [catalog._identity(p.lstat()) for p in sources] != expected):
            raise ValueError("Source changed since enqueue")

    unchanged()
    return root, sources, names, unchanged


def _validate_primary(directory, pin, sources, names, spacing):
    # On a retry without a receipt, bind the archive to the actual queued inputs
    # before accepting any previous work. A self-consistent archive alone is insufficient.
    table, count, step, parts = catalog.load(directory, pin)
    if (not table.startswith(catalog.NAMED) or step != spacing
            or count != len(names) or catalog.paths(table) != names):
        raise ValueError("Archive order, names or spacing differ from the queued job")
    _, expected = catalog._snapshot(sources)
    if [catalog.row(table, parts + i) for i in range(count)] != expected:
        raise ValueError("Archive differs from the queued source bytes")
    history.verify(directory, catalog_sha256=pin)


def worker(tickets, output, *, replica, receipt, policy="numeric", spacing=8):
    """Seal ordered tickets as one immutable archive. The receipt commits both copies."""
    tickets = list(map(Path, tickets))
    output, replica, receipt = map(Path, (output, replica, receipt))
    root, sources, names, unchanged = _jobs(tickets)
    if policy not in ("cold", "numeric") or type(spacing) is not int or not 1 <= spacing < 2**32:
        raise ValueError("Invalid archive policy or spacing")
    separate(root, output, replica, receipt)
    for ticket in tickets:
        separate(ticket, output, replica, receipt)
    if output.is_symlink() or replica.is_symlink():
        raise ValueError("Use ordinary archive and replica directories")

    if os.path.lexists(receipt):
        pin = read_pin(receipt)
    elif os.path.lexists(output):
        # An interrupted job may have published a whole primary before making its replica.
        pin = sha256(_read(output / "catalog.bin")).hexdigest()
    else:
        if os.path.lexists(replica):
            raise FileExistsError("Unexpected pre-existing replica")
        info = history.pack(sources, output, policy=policy, spacing=spacing, source_root=root)
        pin = info["catalog_sha256"]

    _validate_primary(output, pin, sources, names, spacing)
    unchanged()
    if os.path.lexists(replica):
        history.verify(replica, catalog_sha256=pin)
        # A hard-linked copy cannot recover a damaged shared inode.
        parts = (len(names) + spacing - 1) // spacing
        for name in ["catalog.bin"] + [catalog.name(i + 1) for i in range(parts)]:
            if (output / name).samefile(replica / name):
                raise ValueError("Primary and replica share a file")
    else:
        recovery.replicate(output, replica, catalog_sha256=pin)
    unchanged()
    created = _write_once(receipt, pin.encode("ascii"))
    if read_pin(receipt) != pin:
        raise ValueError("Receipt readback failed")
    return dict(status="archived" if created else "verified_retry", versions=len(names),
                copies_verified=2, same_device=output.stat().st_dev == replica.stat().st_dev)
