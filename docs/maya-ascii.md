# What changes when an animator moves one key?

This technical note describes the Maya ASCII path in Chimera Storage.
The goal is to make an additional revision cheaper while retaining the exact
bytes of every revision. All illustrations use generated text. [Run the
experiments](benchmarks.md) to check the sizes and restore the fixtures.

## Read the file as bytes

A plain `.ma` scene is a sequence of Maya commands. The [Maya ASCII format
guide](https://download.autodesk.com/us/maya/2010help/files/Maya_ASCII_file_format_Organization_of_Maya_ASCII_files.htm)
describes the header, dependency declarations, environment and scene graph.
A typical fragment looks like this.

```text
//Maya ASCII 2025 scene
requires maya "2025";
currentUnit -t film;
createNode transform -n "ball";
createNode animCurveTL -n "lift";
    setAttr -s 3 ".ktv[0:2]" 1 0 24 5 48 0;
connectAttr "lift.o" "ball.ty";
```

Chimera reads bytes and never runs the scene. Each part suggests different
opportunities for reuse.

| Region | What can change | Storage decision |
| --- | --- | --- |
| Header, `fileInfo`, comments | Save metadata, spelling, line endings | Keep every byte. Removing volatile text would require a reversible correction stream. |
| `file -r`, `requires`, `currentUnit` | Paths, plug-ins and units | Preserve the declarations. External assets and plug-ins need their own storage. |
| `createNode`, parenting, `select` | Object identity and command context | Start a chunk at an animation curve declaration. Creating every node need not create a chunk. |
| `setAttr` | Scalars, keys, arrays spanning lines, strings and typed data | Recognize selected boundaries. A line break alone does not identify an element. |
| `connectAttr`, `disconnectAttr` | Links between plugs | Keep these bytes in order. A separate object for each short link would add a reference even if nothing changed. |
| Script nodes and quoted strings | Text can resemble other commands | Treat them as opaque bytes. An apparent boundary inside text can affect efficiency only. |

The suffix is a hint. Maya's [Compressed save and extension
options](https://help.autodesk.com/cloudhelp/2026/ENU/Maya-Basics/files/GUID-5F0D8CCE-8B33-442A-ACED2B8EA7A8.htm)
allow gzip with or without `.gz`. Chimera detects the gzip signature on
`.ma` inputs and uses raw CDC on the compressed bytes. Auto mode treats
`.ma.gz` and `.mb` as raw streams. It never decompresses and recompresses
a source to guess its original representation. Packing a history applies
a separate zlib level 6 stream to each revision record's contents.

## Find boundaries and identify duplicates

The [Maya adapter](../src/chimera_storage/formats/maya_ascii.py) suggests
original byte offsets at lines beginning with `createNode animCurve`, at
`setAttr` lines containing `.ktv[` and at selected typed payloads such as
`polyFaces` and `nurbsCurve`. It ignores leading whitespace when recognizing
commands. It scans UTF-8 physical lines, so it may miss other layouts.
Invalid UTF-8 selects raw CDC for the complete input.

An upcoming hint within the maximum chunk length takes precedence, even
inside the usual 4 KiB minimum. Elsewhere [two-phase Gear CDC](archive-format.md#boundary-selection)
looks for cuts determined by local bytes. Its rolling value decides where
to cut. A different function, BLAKE3, identifies the resulting payload.
A repeated payload can reuse an earlier ID even if its position changed.

![The second file reuses one hundred objects and introduces twenty more.](figures/reuse.svg)

Run `python benchmarks/demo.py` to exercise both layouts. The first file has
one header and 99 distinct curve declarations. The second appends 20 more
declarations. The loose store goes from 100 to 120 objects. The packed
history holds 220 ordered references across both recipes and 120 distinct
payloads. The demo removes its temporary inputs, restores both revisions
from each layout and checks four SHA-256 matches.

| Generated example | First revision | Second revision |
| --- | ---: | ---: |
| Source bytes | 3,808 | 4,568 |
| Payload bytes already present | 0 | 3,808 |
| New uncompressed payload bytes | 3,808 | 760 |
| Loose JSON recipe bytes | 10,895 | 13,055 |
| Packed archive growth including metadata | 683 | 450 |

These figures use the [benchmark environment](benchmarks.md#measured-bytes).
Tiny chunks make a deliberately expensive JSON example. The two packed
records together occupy 1,133 bytes on that run. The compressed recipe,
lengths and payload share a stream, so there is no exact separate compressed
manifest length. The reference count alone cannot predict savings.

In `pack` output, `prior_references` counts occurrences of objects present
before the revision. `new_objects` counts distinct additions. `repeat_references`
counts further uses of these additions within this revision. These three counts
sum to `references`. `prior_bytes` and `new_payload_bytes` count uncompressed
bytes. Use `growth_bytes` to budget for storage. Each `pack` invocation creates
a new history from all supplied sources. It does not append to a prior archive.

## Try a smaller layout offline

```sh
chimera-storage compact history.chs --maya-keys --refine --output candidate.chs
chimera-storage verify candidate.chs
chimera-storage restore candidate.chs --version 2 --output restored.ma
```

The input is a complete verified history. No source workfiles are needed.
The first candidate joins adjacent objects only if **every** occurrence
of A is immediately followed by B and **every** occurrence of B is immediately
preceded by A. File ends, file starts and conflicting neighbors block a join.
A combined run stops at 65,536 bytes. Consider two ordered recipes.

```text
v1    A B C D E      →      [A B] [C] [D E]
v2    A B X D E      →      [A B] [X] [D E]
```

A and B always travel together, as do D and E. This saves four references.
If a third file starts with B, the A–B boundary must remain.

![A change to the value at frame 24 keeps the original prefix and suffix.](figures/key-edit.svg)

With `--maya-keys`, the next candidate looks for variants of an indexed
key assignment directly after the same animation curve object. Autodesk
defines [`ktv` as a compound of time and value](https://help.autodesk.com/cloudhelp/2025/ENU/Maya-Tech-Docs/Nodes/animCurveTL.html).
The [scanner](../src/chimera_storage/formats/maya_keys.py) requires the
same declaration bytes and validates the inclusive range, number of pairs,
numeric syntax and semicolon. It handles simple `.ktv` or `.keyTimeValue`
ranges, optional `-s` or `-size` and optional `-type "double2"`.
The [size flag](https://help.autodesk.com/cloudhelp/2025/ENU/Maya-Tech-Docs/Commands/setAttr.html)
can be an allocation hint. The range determines the expected pair count.

Across all recognized variants, the earliest and latest differing pairs
bound one interval. Chimera preserves the original numeric spelling,
whitespace and separators in the three slices. It then tries joining stable
neighbors again. Two distant edits may include many unchanged keys in the
middle. An assignment split across objects, an insertion that changes the
declared range or a modified curve declaration can prevent this optimization.
Ordinary deduplication remains available in every case.

### Look inside large payloads

The optional `--refine` candidate independently subdivides each original
object larger than 1,024 bytes using Gear CDC with 64 / 256 / 1,024 byte
parameters. It computes the cuts once per unique object, expands the recipes
and tries joining stable neighbors. This can uncover shared runs in array
data without knowing the attribute type. Many extra IDs can require more
memory and make some archives larger. This candidate competes against the
best previous layout, including the key candidate when both flags are set.

## Choose by measured cost and verify

Each candidate builds a fresh set of IDs, retaining each record's index
format. The byte budget includes the history header on revision one,
each compressed frame, its length and the record checksum. A candidate
wins only when the complete file is smaller and **every** record costs no
more than the current winner. On a tie the incumbent stays. IDs depend on
earlier revisions, so mixing individual winning records would be incorrect.
If no candidate wins, the new output is an exact copy of the input history.

The [compactor](../src/chimera_storage/compact.py) verifies the original,
encodes candidates and replays the selected result. It checks the index and
each reconstructed revision's SHA-256 against the verified input before
publishing to a fresh path. The [CHS1 decoder](archive-format.md) uses ordered
IDs and length tables. It needs no knowledge of Maya, boundaries or keys.
Checks detect damage. Independent backups remain necessary for recovery.

This comparison covers the supplied batch only. It does not bound CPU, RAM,
scratch space, physical block allocation or the cost of a future version.
The compactor retains unique payloads, object IDs and temporary plans in
memory. Keep it off the interactive save path. Test opening, playing, editing,
saving and reopening trusted restored copies inside the required Maya project
before relying on a studio workflow.

## Research context

[FAST 2010](https://www.usenix.org/conference/fast-10/bimodal-content-defined-chunking-backup-streams)
discusses chunk sizes and combining adjacent data. [HotStorage 2015](https://www.usenix.org/conference/hotstorage15/workshop-program/presentation/lin)
discusses format-aware deduplication. Here the question is whether isolating
changed key ranges pays for its own metadata **after** compression and
joining. The [generated controls](benchmarks.md) separate these effects.
They cannot establish typical savings for a production project.
