# Chimera Storage

Chimera stores file revisions as ordered references to shared byte sequences.
It supports content-defined chunking (CDC) on any file and optional
Maya ASCII boundaries for animation curves and typed arrays. It preserves
the input bytes, including whitespace, comments and line endings.

This is a research prototype. Keep independent backups. The [benchmarks](docs/benchmarks.md)
use generated text and check exact restoration without launching Maya.

**[Download v0.1.0](https://github.com/iamkartiks/chimera-storage/releases/tag/v0.1.0)**
or read the [release notes](CHANGELOG.md). For ongoing Maya work, start
with the [incremental storage guide](docs/series.md). For a sequence of
already completed saves, see [adaptive checkpoints](docs/adaptive.md).

The development branch adds an [offline comparison](docs/offline-benchmark.md).
After installing this checkout, run `chimera-storage benchmark --demo --controls`
to compare independent saves, chunks, patches and the optional faster writer.
The published v0.1.0 CLI predates this command.

![Six steps from a Maya ASCII save through shared chunks to a verified workfile](docs/figures/maya-workflow.svg)

Read [what changes when an animator moves one key](docs/maya-ascii.md)
for an illustrated walkthrough of Maya commands, the **100 shared + 20 new**
example and how the archive accounts for every reference.

## Install locally

Use Python 3.10 or newer. From the repository root on Linux or macOS, run

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
chimera-storage --version
chimera-storage --help
```

The Python import is `chimera_storage`. The package depends on `blake3`.
No DCC installation is needed. For Maya series and adaptive storage, also
install the [Zstandard prerequisites](docs/adaptive.md#try-two-generated-revisions).

## Try a two-version round trip

Start with an unused `demo/` directory. The example creates two tiny text fixtures
that differ in one key value. Use the benchmark for storage measurements.

```sh
mkdir demo
printf '%s\n' '//Maya ASCII 2024 scene' 'createNode animCurveTL -n "move";' 'setAttr ".ktv[0:1]" 1 0 24 5;' > demo/v1.ma
sed 's/24 5;/24 6;/' demo/v1.ma > demo/v2.ma

chimera-storage pack demo/v1.ma demo/v2.ma --output demo/history.chs
chimera-storage verify demo/history.chs
chimera-storage restore demo/history.chs --version 2 --output demo/restored.ma
cmp demo/v2.ma demo/restored.ma
```

`cmp` exits silently on a match. Supply inputs oldest first. Versions start at 1
and omitting `--version` selects the last revision. The archive contains no
filenames, so keep a separate record of which revision is which.

| Option | Behavior |
| --- | --- |
| `--mode auto` | Default. Use Maya hints for `.ma` files and raw CDC for other files. |
| `--mode raw` | Apply Gear CDC to the byte stream. |
| `--mode maya` | Require a `.ma` extension. Gzip and invalid UTF-8 use raw CDC. |
| `--sizes MIN AVG MAX` | Set the raw CDC parameters in bytes. Defaults to `4096 16384 65536`. Maya hints can produce smaller chunks. |
| `--index rebuilt` | Default for `pack`. Derive object hashes during replay and check a single digest per frame. |
| `--index stored` | Write a 32-byte digest for every new object. |

## Compact a completed history

The optional offline pass works directly from an existing packed history.
It checks the original, tries smaller layouts and verifies a separate output.
The default pass joins chunks that always occur together. Add `--maya-keys`
to isolate changed key ranges and `--refine` to test smaller cuts inside
large objects. The original file stays intact.

```sh
chimera-storage compact demo/history.chs --maya-keys --refine --output demo/compact.chs
chimera-storage restore demo/compact.chs --version 1 --output demo/first.ma
cmp demo/v1.ma demo/first.ma
```

Each candidate must reduce total bytes without increasing **any** revision's
growth. A tiny example can produce `"strategy": "original"` and zero savings.
See [four generated workloads](docs/benchmarks.md) for both improvements
and cases where the original wins. Compaction uses extra time, RAM and
scratch space. It is intended for closed histories.

## Experimental adaptive checkpoints

For a closed Maya ASCII history, [adaptive storage](docs/adaptive.md) tries
chunk deduplication and delta compression for each independent group of
revisions. Use `chimera-storage adaptive --help` for the opt-in commands.
The experimental reader requires a trusted catalog digest. Standard CHS1
commands and their dependencies stay unchanged.

The [save and recovery walkthrough](docs/recovery.md) shows how to queue closed
versions, verify a second copy, check which versions are affected by damage and
restore named files in one pass. Run `python benchmarks/recovery.py` with the
adaptive prerequisites to try a complete recovery using disposable generated inputs.

## Append one save at a time

[Appendable Maya series](docs/series.md) can start empty or extend a sealed
adaptive archive. Use `chimera-storage series --help` for incremental writes,
inspection, selective checkout and replica recovery. A protected, separate
ledger commits each batch. Run `python benchmarks/series.py` to verify
100 reused chunks and 20 new chunks across two appends with generated data.
The [checkpoint controls](docs/checkpoints.md) compare previous and earlier
bases, show when an early full save costs more, and explain how to limit
the number of prior bytes a checkout must reconstruct.

## Choose a storage layout

**Packed history** (`pack`) writes one compressed file containing all revisions
in the supplied order. Packing checks the index and replays all revisions
before publishing the file. Restoring revision N checks records 1 through N.
Run `verify` to check the complete history.

**Loose objects** (`chunk`) let independent JSON manifests reuse a directory
of uncompressed chunks. Repeating an identical request adds zero bytes.
To use the same two fixtures, run

```sh
chimera-storage chunk demo/v1.ma --chunks demo/chunks --manifest demo/v1.json
chimera-storage chunk demo/v2.ma --chunks demo/chunks --manifest demo/v2.json
chimera-storage restore demo/v1.json --chunks demo/chunks --output demo/loose.ma
cmp demo/v1.ma demo/loose.ma
```

Keep the manifests together with the chunk directory. The [format guide](docs/archive-format.md)
covers object IDs, verification and failure modes.

## Limits

- Use trusted local inputs and a filesystem with hard links. Restores publish
  to a new path after verification. They refuse to overwrite an existing file.
- The packed decoder holds unique payloads in memory. A damaged early record
  can prevent later restores. Adaptive recovery needs a verified copy of
  every affected part.
- The archive stores file content only. File permissions, application state,
  referenced assets, plug-ins and external caches remain separate.
- The archive formats are experimental. Keep original workfiles and the
  release used to create each archive.

## Develop and reproduce

```sh
python -m unittest discover -s tests -v
python benchmarks/demo.py
python benchmarks/run.py
```

The [benchmark guide](docs/benchmarks.md) describes each edit and the byte accounting.
The [boundary adapters](src/chimera_storage/formats) supply offsets into the
original bytes. Storage and restore are shared across file types.
For contributions, generate fixtures from scratch in temporary directories.
Keep scene files, archives, manifests, machine paths and local reports out of Git.

Released under the [MIT license](LICENSE).
