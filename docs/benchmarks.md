# Reproducing the storage benchmark

The benchmark measures how much disk space a history takes compared with
compressing each revision independently. It measures logical file lengths.
The fixtures are deterministic Maya ASCII text generated solely by
[the benchmark script](../benchmarks/run.py). No scenes or external downloads
are needed to run the installed code.

## Run

After [installing the package](../README.md#install-locally), run from the checkout

```sh
python benchmarks/run.py --versions 12 > results.json
```

Progress goes to stderr. The JSON report includes per-revision growth,
reference counts, unique objects, index verification and the zlib runtime.
Temporary files are removed when each workload finishes. Running the script
without options also generates 12 revisions per workload.

## What changes

The initial file has 256 transforms with a translation curve each.
Each curve has 96 keys. SHAKE-256 expands the string `curve-N` for curve
number N into deterministic integer values, printed with three decimal places.
Both workloads start with the same file and use separate archives.

- **Sparse** changes one value on one curve per subsequent revision.
- **Mixed** cycles through six changes. It edits one key, inserts a transform
  and curve, adjusts keys 25–48 on every fourth curve, removes the new pair
  of nodes, applies a change across all curves and saves an identical copy.
  Twelve versions contain the base, one complete cycle and the first five
  changes of the next cycle.

The four pack variants use the default CDC settings of 4,096, 16,384 and
65,536 bytes. They deduplicate across all earlier revisions of that workload.
Every method uses zlib level 6. Each independent baseline stream contains one
whole revision. Every packed archive includes the header, all object data,
references, lengths, index information and record checksums.

## Measured bytes

Reference run on CPython 3.11.15 with blake3 1.0.8 and zlib 1.2.12.
Compression sizes can vary between zlib builds. Each row covers 12 revisions.
The last column compares the **entire** archive with independent zlib for that workload.

| Workload | Method | First revision | Following 11 | Total bytes | Saved vs zlib |
| --- | --- | ---: | ---: | ---: | ---: |
| Sparse | Independent zlib | 107,189 | 1,179,036 | 1,286,225 | — |
| Sparse | Raw CDC, stored | 108,252 | 133,933 | 242,185 | 81.171% |
| Sparse | Raw CDC, rebuilt | 107,553 | 133,917 | 241,470 | 81.226% |
| Sparse | Maya, stored | 126,614 | 17,565 | 144,179 | 88.791% |
| Sparse | Maya, rebuilt | 109,378 | 17,555 | 126,933 | 90.131% |
| Mixed | Independent zlib | 107,189 | 1,181,133 | 1,288,322 | — |
| Mixed | Raw CDC, stored | 108,252 | 498,599 | 606,851 | 52.896% |
| Mixed | Raw CDC, rebuilt | 107,553 | 496,313 | 603,866 | 53.128% |
| Mixed | Maya, stored | 126,614 | 309,798 | 436,412 | 66.126% |
| Mixed | Maya, rebuilt | 109,378 | 286,421 | 395,799 | 69.278% |

Uncompressed input totals are 3,309,156 bytes for sparse edits and
3,313,932 bytes for mixed edits. The percentage formula is
`100 × (1 − archive_bytes / independent_zlib_bytes)`. For
`later_saving_vs_zlib_pct`, both terms exclude revision 1.
The first packed revision includes the shared 8-byte file header.
Every revision includes 40 bytes outside its compressed frame.
These measurements exclude filesystem allocation, directory entries,
backup copies and memory used while packing or restoring.

## Interpreting the result

Maya boundaries isolate small key edits on this highly regular input.
For sparse edits they produce 6,156 references, all shorter than 4 KiB,
compared with 156 raw references. Their cost matters. Rebuilding the Maya
index saves 17,246 bytes across the sparse history and 40,613 across the
mixed history compared with storing individual digests. The index is
checked at decode time in both variants.

These fixtures emphasize animation curves. They cannot predict typical
savings for arbitrary scenes, binary formats or workloads dominated by
other commands. The benchmark measures storage and byte integrity. It
does not measure latency, peak memory or scene behavior inside Maya.

## Restore checks

1. Compute SHA-256 for every generated input and check each independent
   zlib stream against its input.
2. Write four packed histories. Replay each one and compare the reconstructed
   object index and revision digests with the encoder's results. Check byte
   accounting against the actual file length.
3. Remove the generated source files. Verify each history and restore each
   revision from disk into a new file. Compare its SHA-256 with the saved digest.

A successful default run checks 96 packed restores and 24 independent zlib
round trips. A mismatch fails the run. No external reference files or application
settings are evaluated.
