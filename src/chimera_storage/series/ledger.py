"""Immutable series manifests. A numbered digest in the trusted ledger commits a batch."""
from dataclasses import dataclass, field
from hashlib import sha256
import os
from pathlib import Path
import stat
import struct

from ..adaptive import catalog, codec
from ..adaptive.trees import check_names, separate
from ..files import new_output
from . import payload

# The optional suffix of the root is the trusted SHA-256 of a sealed HC01/HC02
# prefix. The random ID prevents mixing even two empty series of the same shape.
ROOT = struct.Struct("<4s16sIB")     # magic, ID, maximum spacing, named
BATCH = struct.Struct("<4s32sII")   # magic, previous pin, first version, count
ROW = struct.Struct("<IBI32sI32sH")  # parent, tag, source + blob (size, SHA), path length
LIMIT = 2**32
EMPTY = sha256(b"").digest()


def receipt(ledger, generation):
    return ledger / f"{generation:010d}.pin"


def manifest(generation, digest):
    if not generation:
        return "root.bin"
    return f"batch-{generation:010d}-{digest.hex()}.idx"


def sync_dir(path):
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def publish(path, data):
    """No replace, even when another process is publishing the same slot."""
    with new_output(path) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    sync_dir(path.parent)


def read(path, size=None):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or (size is not None and info.st_size != size):
        raise ValueError("Expected a regular file of the recorded size")
    data = path.read_bytes()
    if size is not None and len(data) != size:
        raise ValueError("File size changed")
    return data


def checked(path, digest, size=None):
    data = read(path, size)
    if sha256(data).digest() != digest:
        raise ValueError("Series file SHA-256 mismatch")
    return data


def store(path, data):
    """A failed or concurrent writer can leave the exact same immutable object."""
    try:
        publish(path, data)
    except FileExistsError:
        if read(path, len(data)) != data:
            raise ValueError("Conflicting series object")
        sync_dir(path.parent)


def require_dir(path):
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise ValueError("Expected an ordinary directory")


def read_pins(ledger):
    require_dir(ledger)
    slots = sorted(p for p in ledger.iterdir() if not p.name.startswith("."))
    if not slots:
        raise ValueError("Empty series ledger")
    pins = []
    for n, path in enumerate(slots):
        if path != receipt(ledger, n):
            raise ValueError("Missing or unexpected series receipt")
        raw = read(path, 64)
        digest = bytes.fromhex(raw.decode("ascii"))
        if digest.hex().encode("ascii") != raw:
            raise ValueError("Invalid series receipt")
        pins.append(digest)
    return pins


@dataclass(frozen=True)
class Entry:
    parent: int
    tag: int
    size: int
    digest: bytes
    stored: int
    checksum: bytes
    name: str = ""

    @property
    def kind(self):
        return "sealed" if self.tag == -1 else payload.kind(self.tag, bool(self.parent))

    def filename(self, number):
        # Identical content in separate checkpoints gets independent storage.
        return f"v{number:010d}-{self.checksum.hex()}.bin"

    def pack(self):
        name = self.name.encode("utf-8")
        return ROW.pack(self.parent, self.tag, self.size, self.digest,
                        self.stored, self.checksum, len(name)) + name


def encode(previous, first, rows):
    return BATCH.pack(b"SB01", previous, first, len(rows)) + b"".join(r.pack() for r in rows)


@dataclass
class State:
    directory: Path
    ledger: Path
    spacing: int
    named: bool
    pins: list
    metadata: int
    prefix: tuple = ()
    rows: list = field(default_factory=list)
    start: int = 1

    @property
    def folder(self):
        return self.directory / "series"

    @property
    def head(self):
        return self.pins[-1].hex()

    @property
    def sealed(self):
        return self.prefix[1] if self.prefix else 0

    def path(self, number):
        return self.rows[number-1].name or f"v{number:04d}.ma"

    def replay_costs(self):
        """Ancestor count and decoded bytes per ordinal, excluding the requested scene."""
        costs = {}
        for n, row in enumerate(self.rows, 1):
            parent = row.parent
            if n <= self.sealed and (n-1) % self.spacing:
                # The old reader replays the prefix of its entire sealed part.
                parent = n-1
            if parent:
                depth, total = costs[parent]
                costs[n] = depth+1, total+self.rows[parent-1].size
            else:
                costs[n] = 0, 0
        return costs

    def summary(self):
        data = sum(r.stored for r in self.rows)
        if self.prefix:
            table, _, _, parts = self.prefix
            data += sum(catalog.row(table, i)[0] for i in range(parts))
        pins = 64 * len(self.pins)
        return dict(versions=len(self.rows), sealed_versions=self.sealed, head=self.head,
                    batches=len(self.pins)-1, spacing=self.spacing, named=self.named,
                    original_bytes=sum(r.size for r in self.rows), payload_bytes=data,
                    manifest_bytes=self.metadata, receipt_bytes=pins,
                    archive_bytes=data + self.metadata + pins)

    def extend(self, data):
        if len(data) < BATCH.size:
            raise ValueError("Truncated series manifest")
        magic, previous, first, count = BATCH.unpack_from(data)
        if (magic != b"SB01" or previous != self.pins[-1] or first != len(self.rows)+1
                or not count or first + count > LIMIT):
            raise ValueError("Invalid series order or previous receipt")
        pos = BATCH.size
        for number in range(first, first+count):
            if len(data) - pos < ROW.size:
                raise ValueError("Truncated series entry")
            *values, length = ROW.unpack_from(data, pos)
            pos += ROW.size
            if bool(length) != self.named or length > 4096 or pos+length > len(data):
                raise ValueError("Invalid series path length")
            row = Entry(*values, data[pos:pos+length].decode("utf-8"))
            pos += length
            if not 0 < row.size <= catalog.MAX_SOURCE:
                raise ValueError("Invalid series version size")
            if (number-1) % self.spacing == 0:
                self.start = number
            if row.parent:
                if not self.start <= row.parent < number:
                    raise ValueError("Invalid or out-of-checkpoint parent")
            else:
                self.start = number
            if row.kind == "alias":
                base = self.rows[row.parent-1]
                if (row.stored or row.checksum != EMPTY
                        or (row.size, row.digest) != (base.size, base.digest)):
                    raise ValueError("Invalid exact repeat")
            elif not 0 < row.stored <= codec.MAX_FRAME:
                raise ValueError("Invalid series object size")
            self.rows.append(row)
        if pos != len(data):
            raise ValueError("Trailing series metadata")
        self.metadata += len(data)
        self.pins.append(sha256(data).digest())

    def check_paths(self):
        if self.named:
            check_names([r.name for r in self.rows])


def load(directory, ledger, expected_head=None):
    directory, ledger = Path(directory), Path(ledger)
    separate(directory, ledger)
    require_dir(directory)
    folder = directory / "series"
    require_dir(folder)
    pins = read_pins(ledger)
    if expected_head is not None and expected_head != pins[-1].hex():
        raise ValueError("Series head differs from the expected receipt")
    root = checked(folder / manifest(0, pins[0]), pins[0])
    if len(root) not in (ROOT.size, ROOT.size + 32):
        raise ValueError("Invalid series header length")
    magic, _, spacing, named = ROOT.unpack_from(root)
    if magic != b"SI01" or not spacing or named > 1:
        raise ValueError("Invalid series header")
    state = State(directory, ledger, spacing, bool(named), pins[:1], len(root))
    if len(root) > ROOT.size:
        state.prefix = catalog.load(directory, root[ROOT.size:].hex())
        table, count, step, parts = state.prefix
        if step != spacing or table.startswith(catalog.NAMED) != state.named:
            raise ValueError("Sealed archive and series disagree")
        state.start = (parts-1) * spacing + 1
        state.metadata += len(table)
        paths = catalog.paths(table) if named else None
        for i in range(count):
            state.rows.append(Entry(0, -1, *catalog.row(table, parts+i), 0, EMPTY,
                                    paths[i] if named else ""))
    for generation, pin in enumerate(pins[1:], 1):
        state.extend(checked(folder / manifest(generation, pin), pin))
    state.check_paths()
    return state
