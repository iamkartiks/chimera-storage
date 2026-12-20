# Choosing a base and a checkpoint

A [series](series.md) stores an ordered list of saves. It can restore a
version using a **different** order of reads. For example, an artist may
try a second take and then return to the first. The writer can save version
3 as a delta from version 1. A checkout of 3 then skips the payload for 2.

```text
save order          1      2      3      4      5
                    A      B      A'     B'     C

one possible        1 ──┬─►2 ──────────► 4      5
dependency graph        └────────► 3            ↑
                                              full
```

An arrow points from a base to a dependent save. Here a damaged payload at
2 blocks 2 and 4. Version 3 still needs 1. Version 5 starts independently.
The graph is authenticated by the [manifest chain](series.md#logical-byte-accounting).
Catalog or ledger damage can affect more versions than a payload failure.

## Options

Set `--spacing` at initialization. Set the other choices on each append.
The reader gets the exact parent and encoding from the manifest. It does
not rerun the selection algorithm or need the original Maya files.

| Goal | Options for `series append` |
| --- | --- |
| Compare the predecessor with an earlier save and allow early resets | `--bases auto --checkpoints adaptive` (default) |
| Reproduce the simple predecessor baseline | `--bases previous --checkpoints fixed` |
| Keep the entire current interval available for possible returns | `--bases auto --checkpoints fixed` |
| Price every eligible earlier save | `--bases all` |
| Limit prior original bytes decoded for each new checkout to 64 MiB | `--max-ancestor-bytes 67108864` with adaptive checkpoints |
| Test only chunk references or only patches on dependent records | `--strategy chunks` or `--strategy patches` |
| Try skipping expensive chunk comparisons on small ordered edits | `--strategy patch-first` with the numeric policy and adaptive checkpoints |
| Limit previously decoded scenes retained by the selector | `--max-cache-bytes 16777216` for 16 MiB |

An interval of eight forces independent versions 1, 9, 17 and so on. The
absolute boundaries do not move when a batch ends or an extra full save
wins. A spacing of one always stores independent versions. Within an
interval, an early full save closes the preceding dependency group. The
next save cannot refer behind it. There is no cross-interval deduplication.

### What gets measured

For each new save the writer compares actual encoded byte lengths. All
candidates for this save have the same fixed row and optional name cost.

1. Discard bases outside the current group. A byte limit also discards
   a base if its own original size plus its ancestors would exceed the
   limit. If no eligible base remains, store a complete save. With
   `previous` the only possible base is the immediate predecessor.
2. For an exact byte match, keep a zero-payload alias to the eligible match
   with the lowest replay cost. Otherwise, adaptive mode encodes a full
   candidate. Every eligible predecessor gets a real delta trial.
3. In `auto`, choose at most one other base using sampled byte windows.
   In up to 64 regions, take a 128-byte probe starting at the highest
   lexicographic four-byte sequence among the first 512 positions.
   Region widths are powers of two, at least 64 bytes. Rank by count of
   shared probes, then size difference, then replay cost. When no probes
   match, break size ties by recency. An exact duplicate of a candidate
   uses its cheapest replay path and leaves room for a different take. Samples
   only order candidates. No sample substitutes for a digest or a checkout.
4. If the predecessor's best patch costs at most 1/64 of the measured full
   candidate, try that patch layout on the alternate base. Otherwise test
   the allowed encodings on the alternate. The 1/64 cutoff is a heuristic.
   `all` tries every eligible base with every allowed encoding unless an
   exact repeat already wins. This is exhaustive for the open group and
   the current save. It cannot predict later changes.
5. Prefer fewer stored bytes, breaking delta ties by fewer original bytes
   to replay, then fewer ancestors, then the newer base. In adaptive mode,
   a full save wins any tie with the best delta. Fixed mode uses a full
   save only at a required interval boundary.
6. Verify the actual persisted objects and reconstructed SHA-256 digests
   before publishing the new ledger receipt.

With the default `auto` strategy, when equivalent appends use the same inputs, policies, spacing, batching
and compressor builds, and no byte limit, the previous-version delta is
always available between mandatory starts. Consequently, the selected
payload can never exceed that simple fixed-predecessor candidate. This
bound is relative to one candidate. An earlier full save can prevent a
better future match with an older base. Sealed adaptive archives optimize
a different unit and can be smaller. The selector also uses more CPU and
keeps candidates for at most one open interval.

### Optional patch-first search

The default still compares both methods on the immediately preceding save.
For `strategy="patch-first"`, the writer first prices a real patch. It may
omit a chunk trial when the patch costs at most 1/64 of the full candidate
and the scene still appears to be in order. It looks for twelve evenly
spaced 64-byte slices of the new scene in the parent. At least nine must
match in sequence. A slice found only before the current cursor prompts a
full comparison, as do short scenes. Whole blocks moved around the file
can make a very small patch, yet an even smaller chunk recipe.

This is an opt-in heuristic. Sampling can miss a reorder and skipping a
trial can increase storage. The previous-version size bound above applies
to `auto`. With cold compression, fixed checkpoints or exhaustive base
search the writer uses the usual comparisons. Both paths verify the chosen
payload. The reader and stored record tags are unchanged.

### Memory used by the writer

The writer retains up to 64 MiB of decoded candidate scenes by default.
Set `max_cache_bytes` in Python or pass `--max-cache-bytes` on each append.
An evicted candidate stays eligible. The writer retains ranking information
and reconstructs that candidate from verified archive records when needed,
including records already staged in this transaction. Zero disables retention.
Replay can take extra time. The cache does not change checkout dependencies.

The limit covers only those scene bytes between choices. The current save,
active replay chain, other decoder buffers, metadata, probes and compressor
memory can raise process memory above the limit. Use `--max-ancestor-bytes`
to control checkout replay separately.

During schedule encoding, long key arrays are split into batches of at most
1,024 complete time/value pairs for tokenization. Each pair keeps the
original number spelling and whitespace. The resulting time and value
streams are identical to the whole-array representation. These batches
do not add archive boundaries, records or restore dependencies.

### Interpreting the report

`decisions` records the selected parent and kind plus the following fields.

| Field | Meaning |
| --- | --- |
| `reason` | `interval` for a required start, `full_cost` for a cost-based reset, `replay_limit` for a budget reset, or `repeat`, `previous`, `earlier` |
| `bases_encoded` | Number of earlier originals tried as delta bases. One base can involve several codecs. |
| `depth` | Number of prior versions a single checkout decodes |
| `ancestor_bytes` | Sum of those prior uncompressed lengths, excluding the requested output |
| `chunk_trials_skipped` | Extra chunk trials omitted by the patch-first shortcut, recorded only in that mode |
| `order_fallbacks` | Tiny patches that still received a chunk trial after the order check, recorded only in patch-first mode |

For sealed parents the reader decodes the preceding revisions in the
same sealed part. The byte budget includes these revisions. It excludes
stored-file checksum reads, metadata I/O, the requested version, RAM
overhead and elapsed time. It is a limit on new decisions only. Zero
makes every new save independent. A tight limit can cost extra bytes.

## Reproduce the short controls

Run `python benchmarks/checkpoints.py` after installation. It generates
four disposable sequences, archives one save per call and checks the
bytes of every individual restore. The rows below are a local example
with Python 3.11, Zstandard 1.5.7 and zlib 1.2.12. Compression builds can
affect the result. Numbers include manifests and ledger receipts.

| Generated sequence | Previous, fixed | Auto, fixed | Auto, adaptive | All, adaptive |
| --- | ---: | ---: | ---: | ---: |
| One key, 8 saves | 5,511 | 5,511 | 5,511 | 5,511 |
| Alternating takes, 8 saves | 11,779 | 6,403 | 6,403 | 6,403 |
| Dense value changes, 8 saves | 22,037 | 18,268 | 18,268 | 17,474 |
| Scene replacement and return, 6 saves | 13,278 | 10,408 | 13,197 | 13,197 |

On the one-key sequence the maximum number of ancestors fell from seven
to one at equal size. On alternating takes the short search matched all
eligible bases. On dense edits the heuristic cost 794 more bytes than
searching every eligible base. On the replacement sequence an early reset shortened
the maximum chain from two to one compared with auto fixed, but cost
2,789 extra bytes when the earlier content returned. These designed cases
isolate a behavior. They do not estimate savings on an artist's next save.
