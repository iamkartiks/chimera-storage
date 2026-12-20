# How much does an additional version cost?

This page measures completed archives. To test incremental appends,
see the [offline benchmark for ongoing histories](offline-benchmark.md).

On twelve generated Maya ASCII revisions with one key changed per save,
compaction reduced the last eleven saves from **17,555 to 2,110 bytes**.
Including the first revision, the history shrank **13.6%**. Mixed edits
and a single vertex array saw no benefit. These are controlled examples.
The measurement uses logical file lengths and includes reconstruction data.

## Run

After [installing locally](../README.md#install-locally), run from the checkout

```sh
python benchmarks/demo.py
python benchmarks/run.py --versions 12 > results.json
```

The [two-version demo](../benchmarks/demo.py) checks reuse and restore.
The [history benchmark](../benchmarks/run.py) writes progress to stderr
and reports byte counts, per-revision growth, strategy decisions and restore
checks as JSON. Both generate their own text in temporary directories.
No input files, Maya installation or network access are needed.

## Workloads

- **Sparse** starts with 256 transforms, one translation curve per transform
  and 96 keys per curve. Each later revision changes one value.
- **Mixed** starts with the same data. It cycles through one key change,
  adding a curve and transform, adjusting keys 25–48 on every fourth
  curve, removing the new nodes, changing all curves and repeating a save.
- **Vertices** moves one vertex per save in an indexed array of 4,096
  three-dimensional points.
- **Duplicate** adds an unchanged copy of the initial vertex array on a
  second mesh. This control deliberately creates repeated geometry.

SHAKE-256 expands fixed labels to deterministic 16-bit numbers printed
with three decimals. Each profile has its own archive. The generated text
exercises storage behavior. It has not been evaluated as a scene in Maya.

## Measured bytes

The reference run used CPython 3.11.15, blake3 1.0.8 and zlib 1.2.12.
Compression sizes and winning layouts can vary with zlib. Each row sums
12 saves. The final column compares the last two columns of packed totals,
using ordinary Maya packing as the baseline.

| Workload | Original bytes | Independent zlib | Raw CDC | Maya | Best guarded output | Extra saving vs Maya |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Sparse | 3,309,156 | 1,286,225 | 241,470 | 126,933 | 109,675 | 13.60% |
| Mixed | 3,313,932 | 1,288,322 | 603,866 | 395,799 | 395,799 | 0% |
| Vertices | 1,010,028 | 452,053 | 176,145 | 176,145 | 176,145 | 0% |
| Duplicate | 2,019,792 | 887,245 | 222,516 | 222,516 | 43,894 | 80.27% |

The largest percentage depends on a second mesh sharing the initial geometry.
The vertices control reveals what happens when that redundancy is absent.
For sparse edits, the final archive is 91.47% smaller than independently
compressing every revision. Ordinary Maya packing already saved 90.13%
on this workload. The choice of denominator matters.

### First version and growth

| Workload | Method | First revision | Following 11 | Total bytes | References |
| --- | --- | ---: | ---: | ---: | ---: |
| Sparse | Maya | 109,378 | 17,555 | 126,933 | 6,156 |
| Sparse | Join stable runs | 107,596 | 8,775 | 116,371 | 276 |
| Sparse | Join and test key intervals | 107,565 | 2,110 | 109,675 | 276 |
| Mixed | Maya retained | 109,378 | 286,421 | 395,799 | 6,164 |
| Vertices | Maya retained | 37,944 | 138,201 | 176,145 | 48 |
| Duplicate | Maya | 58,772 | 163,744 | 222,516 | 84 |
| Duplicate | Refine large objects | 38,240 | 5,654 | 43,894 | 588 |

On the sparse input, key grouping made a difference even with the same
number of references as joining alone. On duplicate geometry, the recipe
has seven times as many references, yet the archive is smaller. Choosing
by chunk count would have missed both outcomes.

## Controls and verification

Each independent baseline compresses one complete revision with zlib
level 6. Four packed histories use raw CDC or Maya hints at 4/16/64 KiB
and either stored or rebuilt indexes. Both tables use rebuilt indexes.
For comparison, storing individual digests takes the sparse Maya history
to 144,179 bytes and the mixed one to 436,412 bytes. Reports include both.

Three further histories start from ordinary Maya packing. They run
`compact`, `compact --maya-keys` and `compact --maya-keys --refine`.
Every trial includes the header, all payloads, ordered references, lengths,
index information and checksums. [The selection rule](maya-ascii.md#choose-by-measured-cost-and-verify)
rejects any candidate that increases a single record. Retaining the
original makes the output a separate identical copy. Do not count both
copies as space reclaimed.

1. Hash each generated input with SHA-256 and verify each independent zlib stream.
2. Pack and compact, check indexes and verify archive lengths on disk.
3. Remove the generated inputs. Verify each history and restore each
   revision into a fresh file. Compare its SHA-256 with the original digest.

The default run tests 336 packed restores and 48 independent zlib round
trips. A mismatch fails the run. These figures exclude physical allocation,
scratch space, replicated copies and dependencies. Timing, memory usage
and native Maya editability require separate evaluation.
