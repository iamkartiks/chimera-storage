# Maya saves, checkouts and recovery

Chimera leaves the artist's active scene and published assets in place. A studio
can queue a **closed, immutable Maya ASCII version** when its save tool confirms
a successful version-up. A worker reads the closed files later. An artist
checking out a version gets an ordinary, persistent `.ma` file. There is no
close handler, automatic deletion, reference rewriting or background service.

```mermaid
flowchart TD
    A[Successful version-up] --> B[Artist keeps working on new version]
    A --> C[Queue a ticket for previous closed version]
    C --> D[Worker checks ordered tickets and source identities]
    D --> E[Build archive in staging and verify against sources]
    E --> F[Copy replica and verify every revision]
    F --> G[Write catalog digest to protected storage]
    G --> H{What is needed?}
    H --> I[One revision]
    H --> J[Full history in one pass]
    I --> K[Verify bytes before publishing new output]
    J --> K
    H --> L[Check archive health]
    L --> M[Recover intact parts into a fresh archive]
    M --> K
```

## Run the generated recovery drill

Install the package and [adaptive dependencies](adaptive.md). Run
`python benchmarks/recovery.py` from the repository. It accepts no scene
paths. It creates five generated text fixtures, verifies two copies, takes
the sources offline, damages the first part of the disposable primary,
checks that revision 5 still restores and rebuilds the archive in a new
directory. A successful run reports five matching SHA-256 digests with
the original relative paths. Both copies use one temporary filesystem.
No Maya process or real workfile participates in this drill.

## Queue closed versions

For a hands-on exercise use a fresh shell with Chimera installed. These
examples use separate local directories for convenience. On a studio
installation, use separate storage systems for the two copies and independently
protect the receipt directory. A receipt stored beside writable archives is
insufficient if both can be replaced.

```sh
work=$(mktemp -d)
mkdir -p "$work/scenes/v001" "$work/scenes/v002"
printf '%s\n' '//Maya ASCII 2025 scene' 'createNode animCurveTL -n "move";' 'setAttr ".ktv[0:1]" 1 0 24 5;' > "$work/scenes/v001/step.ma"
sed 's/24 5;/24 6;/' "$work/scenes/v001/step.ma" > "$work/scenes/v002/step.ma"

chimera-storage adaptive enqueue "$work/scenes/v001/step.ma" \
  --source-root "$work/scenes" --ticket "$work/queue/001.json"
chimera-storage adaptive enqueue "$work/scenes/v002/step.ma" \
  --source-root "$work/scenes" --ticket "$work/queue/002.json"
```

Use one ticket per immutable version. Enqueue records file identity, size
and timestamps without hashing the scene. Tickets contain private paths.
Only trusted pipeline services should create or modify them. The worker must
see the same mount paths and file identities as the enqueue process.
For an artist repeatedly saving over a single path, wait until the pipeline
creates a stable version. A ticket cannot freeze a changing file.

## Seal a batch and protect its receipt

```sh
pin="$work/trusted/batch.pin"
chimera-storage adaptive worker "$work/queue/001.json" "$work/queue/002.json" \
  --output "$work/primary" --replica "$work/backup" --receipt "$pin"
chimera-storage adaptive health "$work/primary" --receipt "$pin"
```

Supply a single series in chronological order, oldest first. The worker
archives the ordered sources using named adaptive checkpoints, compares the
catalog to the source paths and SHA-256 digests, fully decodes both copies and
rechecks source identities before writing the 64-character catalog digest.
Treat a successful worker result and the protected receipt as the completion
signal. A queue ticket or archive alone does not establish completion.

- Run the worker via the studio scheduler, outside Maya. Check exit codes.
  Retry an interrupted job with the same tickets and destinations. The worker
  checks any existing archive against the ordered sources. It can resume
  after primary publication if the replica is absent. It refuses conflicting
  data or changed inputs. An existing verified archive keeps its original
  compression choices on retry.
- A batch is immutable. Use new archive, replica and receipt paths for the
  next batch. Queue related versions together to share data. Each batch and
  each checkpoint starts independently. A one-ticket job cannot reuse bytes
  from a previous job. There is no incremental append to a sealed archive.
- `--spacing` defaults to eight. Shorter intervals reduce the number of
  predecessors needed for one checkout and add more independently stored
  bases. `--policy cold` tries extra encoding alternatives. See the
  [format and cost model](adaptive.md).
- `same_device: true` means the two archive roots reported the same device
  ID. Different IDs alone cannot prove independent failure domains. Test
  recovery on a separate device before relying on it. Keep artist originals,
  publishes and existing backups. Keeping originals plus both copies costs
  additional space.

## Check out workfiles

```sh
chimera-storage adaptive restore "$work/primary" --receipt "$pin" \
  --version 2 --original-path --output "$work/one"
cmp "$work/scenes/v002/step.ma" "$work/one/v002/step.ma"

chimera-storage adaptive restore-all "$work/primary" --receipt "$pin" \
  --output "$work/all"
cmp "$work/scenes/v001/step.ma" "$work/all/v001/step.ma"
cmp "$work/scenes/v002/step.ma" "$work/all/v002/step.ma"
```

For a single explicit filename omit `--original-path` and provide a new file
as `--output`. Ordinals start at one in the supplied order. Bulk recovery
reads each part once for validation and replays each record once, checking
the restored files on disk. Older anonymous archives yield `v0001.ma`,
`v0002.ma` and so on. Names cannot be inferred from those archives.
For manual packing, `adaptive pack --source-root DIR` opts into relative
paths. The catalog rejects traversal, absolute paths, duplicate names and
case or normalization conflicts. To keep source, archive and checkout
locations separate on portable storage, use distinct directory names even
after Unicode normalization and case folding, including on Linux.
Use these names only in private storage.

Tree operations stage inside a private temporary directory beside the
requested output. The final destination must be unused. Publishing uses an
exclusive directory rename and refuses unsupported filesystems. Use stable,
trusted directories with hard-link support. Errors before publication leave
the target absent or its existing contents intact. A hard kill may leave
hidden staging data. This prototype does not promise durability after sudden
power loss. Allow enough free space for the complete checkout or recovered
archive, plus any encoding scratch space.

Open a checkout in its intended project and compare reference loading,
animation and playback with the original. Try a small edit, Save As to
another scratch location and reopen. External rigs, caches, textures,
plug-ins and color settings remain the responsibility of the project.

## Diagnose and recover

```sh
chimera-storage adaptive health "$work/primary" --receipt "$pin"
chimera-storage adaptive recover "$work/primary" --replica "$work/backup" \
  --receipt "$pin" --output "$work/recovered"
chimera-storage adaptive verify "$work/recovered" --receipt "$pin"
```

The example above also works on an intact archive. Use the generated drill
to exercise failures. Health returns zero for a complete verified history.
For damaged parts it exits nonzero and reports all blocked one-based ranges,
inclusive. A failed catalog check makes the ranges unknown. A bad part blocks
its entire group, including any earlier records in that part. Other verified
parts remain individually accessible with a valid catalog.

Recovery requires a catalog matching the protected digest at either location.
It selects each part by that catalog's expected size and hash, preferring the
primary, and verifies every reconstructed revision before publishing a fresh
archive. It leaves both inputs intact. With no valid copy of a part, recovery
stops. To make a new copy from one intact archive, use `adaptive replicate`
with `--output`. All adaptive read commands also accept `--catalog-sha256 HEX`
in place of `--receipt FILE`.

For separate loose-object stores, run
`chimera-storage health first.json second.json --chunks objects`. Supply all
relevant manifests in revision order. The report lists invalid manifests,
failed object checks and affected one-based positions. This checks internal
consistency. Protect manifests and expected source digests separately to
detect a valid manifest swapped for another. Adaptive recovery applies only
to checkpoint archives.

## Integrate an existing save tool

The optional [Maya adapter](../examples/maya_version_up.py) is a function
for a pipeline's **successful version-up** event. Load it from the examples
directory on the studio's Python path. Call it on Maya's main thread with
the previous closed path and the new active path. It queries the current scene
via Autodesk's [file command](https://help.autodesk.com/cloudhelp/ENU/MayaCRE-Tech-Docs/CommandsPython/file.html)
and refuses to queue the active file, including a hard-link alias.

```python
from maya_version_up import queue_previous

job = queue_previous(previous_file, active_file, source_root=series_root,
                     ticket=private_job_path, command=[chimera_executable])
```

Pass absolute paths from the pipeline and an approved external executable.
The default submitter starts the metadata command and returns a process.
Monitor its exit status outside the UI thread, or pass a scheduler function
as `submit` accepting a list of arguments. Surface failures to the operator.
The worker is a separate scheduled command. The adapter never registers
callbacks, saves a scene, changes a reference or deletes a file. Its automated
test uses a simulated Maya command interface. Validate inside Maya on
disposable copies before connecting to production.
