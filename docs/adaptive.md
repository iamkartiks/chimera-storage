# Adaptive Maya ASCII storage

This experimental command archives a closed sequence of Maya ASCII workfiles.
The standard `pack`, `compact`, `verify`, `restore` and loose-object commands
keep their existing formats and behavior. Adaptive archives require their own
reader. Keep the reader, original scenes and independent backups.

## Try two generated revisions

Install Chimera as described in the [README](../README.md). Use Python with
lzma, the shared Zstandard library and a filesystem with hard links and
exclusive directory rename support for tree publication. Encoding
also needs the `zstd` command on PATH with support for `--patch-from` and
`--single-thread`. The reader only needs the library for Zstandard. The
example uses an empty temporary directory and ordinary shell commands.

```sh
work=$(mktemp -d)
printf '%s\n' '//Maya ASCII 2025 scene' 'createNode animCurveTL -n "move";' 'setAttr ".ktv[0:1]" 1 0 24 5;' > "$work/v1.ma"
sed 's/24 5;/24 6;/' "$work/v1.ma" > "$work/v2.ma"
chimera-storage adaptive pack "$work/v1.ma" "$work/v2.ma" \
    --spacing 8 --policy cold --output "$work/archive" > "$work/receipt.json"
pin=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["catalog_sha256"])' < "$work/receipt.json")
chimera-storage adaptive verify "$work/archive" --catalog-sha256 "$pin"
chimera-storage adaptive restore "$work/archive" --version 2 \
    --catalog-sha256 "$pin" --output "$work/checkout.ma"
cmp "$work/v2.ma" "$work/checkout.ma"
```

Supply files oldest first. Revision numbers start at one. Each source must be
a regular, uncompressed `.ma` file with a Maya ASCII header, up to 128 MiB.
The tool reads saved bytes without evaluating scene commands. It leaves
artist workfiles in place. Supply `--source-root` to record filenames relative
to that directory. Without it, keep an external mapping from revision numbers
to filenames. Referenced rigs, textures and caches remain external assets.
See [verified recovery and post-save jobs](recovery.md).

For independent identity checks, retain the returned catalog SHA-256 digest
outside the archive on protected storage. Optionally pass the trusted original
file digest to `restore --expected-sha256 HEX`. The example keeps the receipt
beside the archive for convenience. Replacing both would defeat this check.

## How the choice works

The encoder starts over after each group of at most `--spacing` revisions
(default 8). At spacing 8, versions 1, 9 and 17 start new groups. A shorter
spacing reduces replay depth and repeats more full saves. Each group gets
two complete candidates.

1. **Chunks.** Start with Maya-aware CHS1 packing and the existing compactor
   with key intervals and refinement. Try reversible packing of the ordered
   object IDs and selected numeric text. Replace a decimal only if its exact
   original spelling can be reproduced. Preserve literal bytes otherwise.
2. **Patches.** Try a complete base followed by previous-revision Zstandard
   deltas. Try each revision as original text, as separate key times and values,
   and with repeated time rows stored once. Rebuild the previous original in
   the child's representation when layouts switch. The key scanner is part
   of the format. Changing it can invalidate earlier patch prefixes.

The numeric policy considers zlib and Zstandard for chunk records and the
single-object base. The cold policy also tries XZ. Both policies use Zstandard
for the subsequent deltas. The encoder keeps the smaller **whole group**,
favoring chunks on ties. An arbitrary chunk recipe can refer to objects
absent from a patch chain. Every selected group is replayed before publication.
The search uses CPU, memory and temporary storage for both alternatives.
No individual revision or execution-time saving is guaranteed.

## Stored bytes and recovery

Each archive directory contains `catalog.bin` and numbered
`part-000001.chs` files. The HC01 catalog has a 12-byte header with version
count and spacing. It contains 40 bytes per part followed by 40 per revision,
each entry holding a 64-bit byte count and SHA-256. Each HP01 part contains
an 8-byte header followed by records. Each record includes a tagged 64-bit
length, the payload and a 32-byte BLAKE3 digest binding the part header,
record position, tagged length and payload. All integers are little-endian.

`--source-root` selects HC02. It changes the magic and appends exactly one
UTF-8 relative path per revision, in order, separated by NUL bytes with no
trailing delimiter. The same catalog digest covers the names, order and
fixed-width rows. The paths count toward catalog and archive size. The part
format is unchanged. Readers limited to HC01 cannot open HC02. This reader
accepts both. Keep the reader with its archives.

Tags use the high four length bits. Tags 0–4 encode chunk frames, 5–9 a
single-object delta base in the same codec order (zlib, Zstandard, filtered
Zstandard, XZ, filtered XZ). Tags 10–12 encode original, separate-row and
interned-row Zstandard frames respectively. At the first record these contain
a full save. Later records use the preceding original as a reference.

The pack report gives the two candidate costs per part including framing.
`archive_bytes` charges the selected parts, catalog and 64 hexadecimal
characters for the protected digest. It excludes working files, JSON reports,
backups and filesystem allocation.

Verification checks the pinned catalog and replays all parts. Restore checks
the whole requested part, replays through the requested version, checks each
revision's length and SHA-256, and publishes the verified output at a new
path. A damaged part can block every revision within it. Other intact parts
remain accessible with a valid catalog. To recover a file from a known good
replica, run the same restore command against that copy with the original
protected pin. To combine intact parts from two copies, use `adaptive recover`
with a fresh destination. Confirm asset loading and animation playback in the
intended Maya project separately.
