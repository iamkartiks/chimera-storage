"""Encode and verify a single compressed revision using prior object IDs."""
import hashlib
import struct
import zlib

from blake3 import blake3

HEADER = struct.Struct("<4sII32s")
UINT = struct.Struct("<I")
INDEX_FORMATS = {"stored": b"MP01", "rebuilt": b"MP02"}


def _checksum(header, references, sizes, hashes):
    checksum = blake3(header)
    checksum.update(references)
    checksum.update(sizes)
    checksum.update(hashes)
    return checksum.digest()


def encode(parts, index, policy):
    """Allocate IDs in first-use order across the entire history."""
    magic = INDEX_FORMATS[policy]
    refs, sizes, payload, hashes = (bytearray() for _ in range(4))
    whole, sha = blake3(), hashlib.sha256()
    prior = len(index)
    total = small = reused = reused_bytes = 0
    for data in parts:
        if not data:
            continue
        whole.update(data)
        sha.update(data)
        total += len(data)
        small += len(data) < 4096
        digest = blake3(data).digest()
        if digest not in index:
            index[digest] = len(index)
            sizes.extend(UINT.pack(len(data)))
            hashes.extend(digest)
            payload.extend(data)
        number = index[digest]
        if number < prior:
            reused += 1
            reused_bytes += len(data)
        refs.extend(UINT.pack(number))

    count = len(refs) // UINT.size
    header = HEADER.pack(magic, count, len(sizes) // UINT.size, whole.digest())
    trailer = hashes if policy == "stored" else _checksum(header, refs, sizes, hashes)
    compressor = zlib.compressobj(6)
    frame = b"".join(compressor.compress(part) for part in (header, refs, sizes, payload, trailer))
    stats = {
        "source_bytes": total, "references": count, "below_4k": small,
        "prior_references": reused, "prior_bytes": reused_bytes,
        "new_objects": len(index) - prior, "new_payload_bytes": len(payload),
        "repeat_references": count - reused - (len(index) - prior),
    }
    return frame + compressor.flush(), stats, sha.digest()


class Decoder:
    """Keep verified payloads in memory. The decoder never needs the encoder's index."""

    def __init__(self, *, on_revision=None):
        self.on_revision = on_revision
        self.objects = []
        self.index = {}

    def decode(self, frame, output=None):
        inflater = zlib.decompressobj()
        buf = memoryview(inflater.decompress(frame))
        if not inflater.eof or inflater.unused_data or len(buf) < HEADER.size:
            raise ValueError("Incomplete or trailing frame data")
        return self.decode_raw(buf, output, stored_size=len(frame))

    def decode_raw(self, buf, output=None, *, stored_size):
        """Verify an already inflated frame with the same object and file checks."""
        buf = memoryview(buf)
        if len(buf) < HEADER.size:
            raise ValueError("Incomplete frame data")
        magic, count, new, expected = HEADER.unpack_from(buf)
        offsets = HEADER.size + count * UINT.size
        start = offsets + new * UINT.size
        end = len(buf) - (32 if magic == b"MP02" else new * 32)
        if magic not in INDEX_FORMATS.values() or start > end or new > count:
            raise ValueError("Invalid frame layout")

        refs = buf[HEADER.size:offsets]
        sizes = buf[offsets:start]
        pending, additions, hashes = [], {}, bytearray()
        pos = start
        for i, (size,) in enumerate(UINT.iter_unpack(sizes)):
            if not size or pos + size > end:
                raise ValueError("Invalid payload length")
            # Keep the object without retaining every inflated reference table.
            data = bytes(buf[pos:pos + size])
            digest = blake3(data).digest()
            if digest in self.index or digest in additions:
                raise ValueError("Duplicate object in packed data")
            if magic == b"MP01" and digest != buf[end + 32 * i:end + 32 * (i + 1)]:
                raise ValueError("Stored chunk digest mismatch")
            hashes.extend(digest)
            additions[digest] = len(self.objects) + i
            pending.append(data)
            pos += size
        if pos != end:
            raise ValueError("Invalid payload extent")
        if magic == b"MP02" and _checksum(buf[:HEADER.size], refs, sizes, hashes) != buf[end:]:
            raise ValueError("Rebuilt object index checksum mismatch")

        whole, sha = blake3(), hashlib.sha256()
        for (number,) in UINT.iter_unpack(refs):
            if number >= len(self.objects) + new:
                raise ValueError("Invalid object reference")
            data = self.objects[number] if number < len(self.objects) else pending[number - len(self.objects)]
            whole.update(data)
            sha.update(data)
            if output is not None:
                output.write(data)
        if whole.digest() != expected:
            raise ValueError("Restored file digest mismatch")
        self.objects.extend(pending)
        self.index.update(additions)
        if self.on_revision is not None:
            self.on_revision(magic, refs, stored_size)
        return sha.digest()
