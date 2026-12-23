# Chimera Storage releases

## v0.2.0rc1 · Release candidate

This candidate keeps automatic selection as the default and retains the
v0.1.0 record format. No history migration is required. Use a separate
environment for evaluation and keep your existing independent backups.

- Bound retained parent scenes to 64 MiB by default. Adjust this with
  `max_cache_bytes` or `series append --max-cache-bytes`. Evicted parents
  can be read back from verified storage. The budget covers the candidate
  cache only.
- Avoid replaying more expensive parents once a cheaper exact match is
  verified. Repeated saves still use the same parent ranking and exact
  byte comparison.
- Reuse Maya schedule scans, read long key arrays in batches of up to
  1,024 time/value pairs, reduce temporary numeric buffers and preserve
  the existing record format and default selection policy.
- Try [patch-first](docs/checkpoints.md) with the numeric policy. This
  optional speed experiment can miss a smaller chunk recipe.
- [Benchmark locally](docs/offline-benchmark.md) with generated or approved inputs,
  whole-file compression controls and an optional coarse report for review.
- The benchmark checks the entire input set before and after measurement,
  rejects repeated manifest fields and prepares both reports before publishing
  either file. Each report has its own final publication step.

## v0.1.0 · 20 December 2026

This first experimental release lets you add completed Maya ASCII saves to
a history, inspect their dependencies and restore them as ordinary files.
Chimera leaves the original workfiles in place.

### What you can try

- [Append one save or a batch](docs/series.md) through the Python API or
  `chimera-storage series`. Extend a verified HC01 or HC02 archive without
  rewriting its catalog or earlier parts. Each new batch has its own receipt.
- [Compare base selection and checkpoint spacing](docs/checkpoints.md).
  Try an earlier take, limit the prior bytes a checkout decodes, or keep a
  fixed predecessor for comparison.
- [Check individual versions and recover from a replica](docs/series.md#visibility-damage-and-cost).
  Restore a single version or publish a checked directory of named files.
- Use [sealed adaptive archives](docs/adaptive.md) for closed Maya histories,
  or [general byte chunking](docs/archive-format.md) for other file types.

### Install or run the release

Download the [release files](https://github.com/iamkartiks/chimera-storage/releases/tag/v0.1.0).
Use Python 3.10 or newer on Linux or macOS. The release includes a Python
wheel, a source distribution, a portable CLI and `SHA256SUMS`. After
downloading all three packages and the checksum file, run these commands
from that directory. On Linux you can also use `sha256sum -c SHA256SUMS`.

```sh
shasum -a 256 -c SHA256SUMS
python3 -m venv .venv
. .venv/bin/activate
python -m pip install ./chimera_storage-0.1.0-py3-none-any.whl
chimera-storage --version
chimera-storage series --help
```

The portable CLI uses the same Python dependencies. It requires `blake3`
in the environment. For adaptive and series commands, use Python with
`lzma`, a shared Zstandard library and the `zstd` command with
`--patch-from` support. Use a local filesystem with hard links and
exclusive directory rename. See the [setup guide](docs/adaptive.md).
These examples use temporary generated files and print JSON.

```sh
python chimera-storage-0.1.0.pyz demo
python chimera-storage-0.1.0.pyz compare
python chimera-storage-0.1.0.pyz recovery-demo
```

The first example explicitly selects chunk reuse. It checks a 100-chunk
save followed by 120 chunks, verifies 20 new chunks and compares both
restores with their originals. The second shows how the choice of base
affects storage and replay. The third damages a disposable sealed archive
and checks recovery. Rebuild the portable CLI from a clean source tree
with `python tools/build_zipapp.py local.pyz`.

### Limits

Keep original scenes, a separately protected receipt ledger, the matching
reader and independent backups. The incremental and sealed Maya formats
accept uncompressed `.ma` files up to 128 MiB each. Referenced assets,
plug-ins, permissions and project configuration stay external. A successful
byte comparison does not establish that Maya can load every dependency.
Replica recovery requires an intact copy of each required file. Separate
physical-device failures and native Maya integration remain to be evaluated
for the incremental workflow.
