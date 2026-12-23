# Appendable Maya ASCII histories

Use a **series** when the next saved version arrives after the last batch has
closed. The artist keeps saving ordinary workfiles. Chimera reads completed
saves in the order supplied and leaves them in place. A checkout is a new
ordinary file that stays on disk. No Maya callbacks, close hooks or deletion
are installed.

This is an experimental format. Keep originals and independent backups.
Use the [adaptive prerequisites](adaptive.md), including a shared Zstandard
library, the `zstd` CLI for writing, and a local filesystem with hard links
and exclusive directory rename. The tests cover regular uncompressed
`.ma` inputs with Maya ASCII headers, up to 128 MiB each. No code in the
scene is executed. Referenced assets and workspace configuration stay external.

## Two saves in separate commands

Run this in a shell after installing Chimera. The temporary ledger is convenient
for the demonstration. In practice, protect the ledger separately and back it up.

```sh
work=$(mktemp -d)
mkdir "$work/scenes"
printf '%s\n' '//Maya ASCII 2025 scene' 'createNode animCurveTL -n "move";' 'setAttr ".ktv[0:1]" 1 0 24 5;' > "$work/scenes/a.ma"
sed 's/24 5;/24 6;/' "$work/scenes/a.ma" > "$work/scenes/b.ma"
store="$work/history"
ledger="$work/receipts"

chimera-storage series init "$store" --ledger "$ledger" --spacing 8 --named
chimera-storage series append "$store" "$work/scenes/a.ma" --ledger "$ledger" \
    --source-root "$work/scenes" --expected-version 0
chimera-storage series replicate "$store" --ledger "$ledger" --output "$work/replica"
chimera-storage series append "$store" "$work/scenes/b.ma" --ledger "$ledger" \
    --source-root "$work/scenes" --expected-version 1 --replica "$work/replica"
chimera-storage series info "$store" --ledger "$ledger"
chimera-storage series verify "$store" --ledger "$ledger"
chimera-storage series restore "$store" --ledger "$ledger" --version 2 --output "$work/one.ma"
chimera-storage series restore-all "$store" --ledger "$ledger" --output "$work/checkout"
cmp "$work/scenes/b.ma" "$work/one.ma"
cmp "$work/scenes/a.ma" "$work/checkout/a.ma"
cmp "$work/scenes/b.ma" "$work/checkout/b.ma"
```

`--expected-version` is the count already committed. Pass several paths to
append them as one transaction. For a named series, supply distinct filenames
under `--source-root`, or use `--tickets` with ordered tickets created by
[`adaptive enqueue`](recovery.md). Tickets are local metadata and contain
paths. The worker checks their file identities again before publication.
A series created without `--named` omits paths from its index and checks out
`v0001.ma`, `v0002.ma` and so on. Scene bytes may still contain private paths.

## Python API

```python
from pathlib import Path
from chimera_storage import series

archive, receipts = Path("my-history"), Path("my-receipts")
initial = series.init(archive, ledger=receipts)
saved = series.append(archive, ["v1.ma", "v2.ma"], ledger=receipts,
                      expected_version=0, expected_head=initial["head"])
series.verify(archive, ledger=receipts, expected_head=saved["head"])
series.restore(archive, "review.ma", ledger=receipts, version=2,
               expected_head=saved["head"])
```

Retain each returned `head` outside the archive. Passing it as
`--expected-head` also detects an older ledger with the same version count
or a missing tail receipt. Without it the supplied ledger defines the current
snapshot. The storage API accepts the same options as the CLI using underscores.
For example, an older ledger can pass verification for two committed saves
even when a newer copy contains four. To detect that situation, retain the
latest successful append's `head` independently of both storage locations.
Supply it to `verify`, `recover` and `restore-all` through `--expected-head`.
Keep a protected copy of the ledger too. The head alone cannot rebuild it.

`info` checks metadata only. `verify` replays every revision. For one checkout,
`--expected-sha256` checks an independently known scene digest, and
`--original-path` creates the recorded path under a new directory.

## Continue an existing adaptive archive

Use `series init ARCHIVE --ledger NEW_LEDGER --receipt EXISTING_PIN`, or
replace `--receipt` with `--catalog-sha256 HEX` from `adaptive pack`. Keep the
original pin. Initialization verifies every sealed part, inherits spacing and
naming, and adds a `series/` subdirectory. The original catalog and parts stay
byte-identical. Supply the sealed version count on the first append. The
last partial checkpoint can supply the parent of the first new revision,
even if the original workfiles are offline. The old `adaptive` commands
continue to see **only the sealed prefix**. Use `series` for the combined
history. A CHS1 packed file or a loose manifest uses its own reader.

For a mirrored series, create a new replica with `series replicate` after
initialization. Include `--replica` on **every** append that should update it.
An omitted copy falls behind and will fail validation against newer receipts.
Keep a matching protected ledger snapshot for a frozen copy, or create
another replica at a new location to catch up. A directory on the same
disk is useful for testing but cannot protect against losing that disk.

## Encoding and replay

Each interval starts independently at version 1, 1 + spacing, and so on.
A dependent revision references a single verified original within the
interval. The default selector tests the preceding save and can try an
earlier one. If a full save is no larger than the best delta, it starts a
new group early. [Checkpoint and base selection](checkpoints.md) explains
the controls, replay limits and a case where fixed spacing saves more. A batch boundary does not force another full save. An exact repeat
uses a zero-byte alias. The default `--strategy auto` tries both Maya-aware
chunk references and Zstandard patches. Choose `chunks` or `patches` to study
one dependent encoding. The default `--policy numeric` compares zlib,
Zstandard and reversible numeric layouts for packed frames. `cold` adds XZ.
The patch candidates preserve raw bytes, separate key times and values,
or intern repeated time schedules. Exactly one encoding is stored.

The v0.2.0 release candidate also accepts `--strategy patch-first` and
`--max-cache-bytes`. Review the [time and memory tradeoffs](checkpoints.md#optional-patch-first-search)
before changing either option. Both write the same record formats as v0.1.0.

For chunks, both writer and reader derive first-use BLAKE3 IDs from the
chosen parent using the same Maya and Gear boundaries. Only missing literals
and the ordered recipe enter the child frame. This works even when the
parent itself was a patch. Sharing is limited to the selected parent and
repeats inside the new frame. Complete checkpoint starts intentionally
duplicate bytes to keep recovery independent. `reused_bytes` measures
parent chunk references or aliases. It is null for full saves and patches.

Run `python benchmarks/series.py` from the source tree for the generated
100 shared plus 20 new chunk experiment. It explicitly selects the chunk
strategy, checks boundaries, updates a replica and compares both output
digests with the original inputs. It is a correctness demonstration.

## Visibility, damage and cost

If initialization stops before the first receipt is visible, retry the
same init command. A temporary intent in the ledger binds the settings,
destination and exact initial root. A different root fails validation.
If the first receipt already exists, use `info` to check the committed state.

1. The writer checks the expected count and optional head, snapshots inputs
   and reads prior metadata. For reuse it reconstructs the active checkpoint
   from the archive. Earlier source paths are never needed.
2. It writes new immutable payloads and a manifest. It reads them back,
   replays the active interval and all new versions on each requested copy,
   then checks the input snapshot and manifest chain again.
   `batch_copies_verified` covers versions from `verified_from` onward.
3. A no-replace hard link publishes one numbered SHA-256 receipt in the
   external ledger. Only one writer can claim a generation, including when
   two writers submit different batch lengths. Files are flushed before
   publication and POSIX directories are synced. If an operation reports
   an error, inspect the head and count before retrying. An interruption
   after publication can leave a committed batch without a success response.
   Uncommitted objects are ignored and may consume space. Never remove
   receipts or select revisions by globbing stored files.

Use `series health ARCHIVE --ledger LEDGER` to distinguish unreadable
revisions from children blocked by a missing parent. Damaged sealed parts
affect the entire part. If the index cannot be trusted, version numbers are
unknown. A single restore verifies the requested dependency chain. Batch
checkout publishes a new tree only after all files pass. To recover, run

```sh
chimera-storage series recover "$store" --ledger "$ledger" \
    --replica "$work/replica" --output "$work/recovered"
chimera-storage series verify "$work/recovered" --ledger "$ledger"
```

Recovery requires the trusted ledger and one intact copy of **each** needed
file, including the manifests. It publishes into a fresh directory. An append
does not rescan all closed payloads. Run a full verify periodically. Work in
trusted directories, protect the ledger from edits, and avoid concurrent
external changes to the directory tree. The hashes detect accidental damage.
They cannot authenticate a replacement of both the data and the trust anchor.

### Logical byte accounting

All integers are little-endian. Each append adds one 44-byte SB01 header
(previous 32-byte digest, first version and count after the magic), one
79-byte row per revision plus its optional UTF-8 path, and a 64-byte
hexadecimal receipt. A row binds a one-based parent (zero means full),
a one-byte tag, original length and SHA-256, stored length and SHA-256,
and a two-byte path length. The SI01 root costs 25 bytes plus an optional
32-byte sealed catalog pin and a 64-byte initial receipt. Each batch digest
covers the previous receipt and the ordered rows. Manifest and payload
filenames include their digest and ordinal. An alias has no payload file.

`archive_bytes` includes all committed payloads, the sealed catalog and
parts where applicable, series metadata and ledger receipts once.
`growth_bytes` is the change for this append. Both exclude replicas,
unused files, allocation rounding, directory entries, tickets and scratch
space. Tiny commits can cost much more physically on disk. A series trades
metadata and extra candidate encoding for incremental publication, selective
checkout and bounded replay. Keep this distinction when comparing it with
closed, jointly optimized archives.
