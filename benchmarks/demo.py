"""100 shared objects and 20 additions. All inputs are generated in a temporary directory."""
from hashlib import sha256
import json
from pathlib import Path
import tempfile

from chimera_storage import archive, pack, restore, restore_version


def run(work):
    header = b'//Maya ASCII 2025 scene\nrequires maya "2025";\n'
    curves = [f'createNode animCurveTL -n "track{i:03}";\n'.encode() for i in range(119)]
    chunks = work / "objects"
    scenes = [work / "v1.ma", work / "v2.ma"]
    manifests = [work / "v1.json", work / "v2.json"]
    history = work / "pair.chs"
    checks, loose, totals = [], [], []
    for scene, recipe, count in zip(scenes, manifests, [99, 119]):
        # One header chunk plus one chunk per curve declaration.
        data = header + b"".join(curves[:count])
        scene.write_bytes(data)
        checks.append(sha256(data).digest())
        loose.append(archive(scene, chunks, recipe))
        totals.append(len(list(chunks.iterdir())))
    packed = pack(scenes, history)
    first, second = packed["revisions"]
    observed = (first["references"], second["references"], second["prior_references"],
                second["new_objects"], packed["unique_chunks"])
    if totals != [100, 120] or observed != (100, 120, 100, 20, 120):
        raise ValueError("Object accounting failed")
    for scene in scenes:
        scene.unlink()  # Only the two fixtures created for this demonstration.
    for i, digest in enumerate(checks, 1):
        a = restore(manifests[i - 1], chunks, work / f"loose-{i}.ma")
        b = restore_version(history, work / f"packed-{i}.ma", version=i)
        for restored in (a, b):
            if sha256(restored.read_bytes()).digest() != digest:
                raise ValueError("Restoration failed")
    return {"loose_object_counts": totals, "loose": loose, "packed": packed,
            "sha256_matches_after_removing_fixtures": 4}


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(run(Path(tmp)), indent=2))
