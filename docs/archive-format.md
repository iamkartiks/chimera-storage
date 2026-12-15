# Archive format

The input to storage is a sequence of byte strings. Both layouts preserve
their exact concatenation. Restore uses the stored recipe, so decoding does
not depend on a boundary algorithm, a DCC or the original files.

## Boundary selection

[Raw CDC](../src/chimera_storage/cdc.py) derives a 64-bit Gear table from the
first eight BLAKE3 bytes of each possible input byte, interpreted big-endian.
For each new chunk it starts at zero and begins testing after skipping MIN
bytes. The update is `h = (2 × h + gear[byte]) mod 2^64`. A match ends
the chunk just after the tested byte.

The mask checks `floor(log2(AVG))` low bits for zero, clamped to 8–24.
Before the midpoint of MIN and MAX it checks one extra bit, making early
cuts less likely. At MAX or EOF the chunk ends unconditionally. AVG is a
mask parameter. The observed average depends on the input and boundaries.

The [Maya ASCII adapter](../src/chimera_storage/formats/maya_ascii.py)
identifies UTF-8 lines containing animation curve declarations, key arrays
or selected typed payloads. These are byte offsets at the start of each
line. A hint within MAX bytes forces a cut there, even below MIN. Otherwise
the raw algorithm applies. A gzip signature or invalid UTF-8 disables all hints
for the file. No command is evaluated or normalized.

## Loose objects and JSON format 1

Each uncompressed chunk is stored once under its lowercase, 64-character
BLAKE3 hex digest. A manifest records `format`, `total_size`,
`whole_file_hash` and an ordered `chunks` array. Each entry has an
`offset`, `size` and `content_hash`. An empty file has one zero-length
object. Repeated digests can appear at multiple offsets.

Restoration requires contiguous offsets starting at zero. The reader
checks object sizes and digests, total length and the whole-file digest.
It accepts earlier recipes lacking `format` and ignores embedded filenames.
A missing or corrupt object can affect every recipe that references it.

## Packed history CHS1

Integers are unsigned little-endian. All binary digests below are 32-byte
BLAKE3 values. Write revisions in chronological order. The revision number
starts at 1. Object IDs start at 0 and are assigned in order of first use
across one history.

| Field | Encoding |
| --- | --- |
| File header | Four ASCII bytes `CHS1` and a u32 revision count |
| Record length | u64 byte length of the compressed frame |
| Frame | One zlib stream compressed at level 6 |
| Record digest | Hash of the file header, u32 revision number, encoded record length and compressed frame in order |

Repeat the last three fields once per revision. The file has no trailing data.
Inside each decompressed frame, read these fields in order.

| Field | Encoding |
| --- | --- |
| Header | Four ASCII bytes `MP01` or `MP02`, u32 reference count R, u32 new-object count N, whole-file digest |
| Recipe | R object IDs, each u32, in file order |
| Lengths | N byte counts, each u32, in new ID order |
| Payloads | Concatenated bytes of those N objects |
| Trailer | Stored or rebuilt index check as defined below |

For **MP01** (`--index stored`), the trailer contains one digest per
new object in new ID order. For **MP02** (`--index rebuilt`), the trailer
is a single hash of the uncompressed frame header, recipe, lengths and
the ordered sequence of new-object digests. The decoder recomputes these
digests from the payloads. Both variants reconstruct the same in-memory
digest-to-ID mapping. An empty revision has zero references and zero
new objects. A duplicate revision can reuse all earlier IDs.

## Verification and recovery limits

Packing replays all frames, compares the rebuilt index with the original
mapping and compares SHA-256 for each revision. SHA-256 is a run-time
cross-check. It is not stored in the archive.

The reader checks each record digest, decompresses its frame, checks
new objects and the trailer, follows the ordered recipe and checks the
whole-file digest. New IDs become available to later frames only after
validation succeeds. A requested restore reads through its chosen
revision, so damage after that revision may be detected only by a full
`verify`. An early failure prevents replay through the affected record.

The destination is staged in its parent directory and linked into place
only after validation. Existing outputs are preserved. These unkeyed
checksums detect accidental changes. They provide no authentication,
encryption or repair. Decode only trusted archives. Keep separate backups
and the original files during evaluation.


## Optional history compaction

`compact` writes the same CHS1 format with the same per-frame MP01 or MP02
policy. It may change object IDs, chunk boundaries and record lengths. Restored
files and revision order stay identical. A copy that wins no comparison
retains the complete original encoding. The [Maya note](maya-ascii.md)
describes the candidate layouts, acceptance rules and resource costs.
