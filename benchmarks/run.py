"""Run four deterministic edit histories. No scene files, network access or DCC required."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import zlib

from chimera_storage import compact, pack, restore_version, verify

CURVES = 256
KEYS = 96


def curve_values(number):
    data = hashlib.shake_256(f"curve-{number}".encode()).digest(2 * KEYS)
    return [int.from_bytes(data[i:i+2], "little") for i in range(0, len(data), 2)]


def vertices(versions):
    """One indexed vertex array. Move one vertex per revision."""
    count = 4096
    data = hashlib.shake_256(b"vertices").digest(6 * count)
    coords = [int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)]
    header = ('//Maya ASCII 2024 scene\ncreateNode mesh -n "shape";\n'
              f'    setAttr -s {count} ".vt[0:{count - 1}]" -type "float3"\n')
    for revision in range(versions):
        if revision:
            coords[3 * (revision * 983 % count)] += 1
        values = [f"{v // 1000}.{v % 1000:03}" for v in coords]
        yield (header + "\n".join(" ".join(values[i:i + 3]) for i in range(0, len(values), 3))
               + ";\n").encode()


def revisions(profile, versions):
    """Generate Maya ASCII text as a storage workload, with no input data."""
    if profile in ("vertices", "duplicate"):
        static = b""
        if profile == "duplicate":
            original = next(vertices(1))
            static = original.split(b"\n", 1)[1].replace(b'"shape"', b'"static0"')
        for data in vertices(versions):
            yield data + static
        return
    curves = {i: curve_values(i) for i in range(CURVES)}
    for revision in range(versions):
        if revision:
            action = revision % 6 if profile == "mixed" else 1
            if action == 1:
                curves[revision * 37 % CURVES][revision * 11 % KEYS] += 25
            elif action == 2:
                curves[CURVES] = curve_values(CURVES + revision)
            elif action in (3, 5):
                # Edit a range on a quarter of the curves or every key on all curves.
                for i, values in curves.items():
                    if action == 3 and i % 4:
                        continue
                    for k in (range(24, 48) if action == 3 else range(KEYS)):
                        values[k] += (i + k + revision) % 241
            elif action == 4:
                del curves[CURVES]
            # Action zero is a byte-identical save.
        lines = ['//Maya ASCII 2024 scene', 'requires maya "2024";', 'currentUnit -t film;']
        for i, values in curves.items():
            keys = " ".join(f"{k} {v // 1000}.{v % 1000:03}" for k, v in enumerate(values, 1))
            lines += [f'createNode transform -n "part{i}";', f'createNode animCurveTL -n "move{i}";',
                      f'    setAttr -s {KEYS} ".ktv[0:{KEYS-1}]" {keys};',
                      f'connectAttr "move{i}.o" "part{i}.tx";']
        yield ("\n".join(lines) + "\n").encode()


def summary(growth):
    return {"archive_bytes": sum(growth), "base_bytes": growth[0], "later_bytes": sum(growth[1:]),
            "growth_bytes": growth, "verified_restores": len(growth)}


def run(profile, versions, work):
    paths, checks, compressed = [], [], []
    original = 0
    for number, data in enumerate(revisions(profile, versions), 1):
        path = work / f"rev-{number}.ma"
        path.write_bytes(data)
        paths.append(path)
        original += len(data)
        checks.append(hashlib.sha256(data).digest())
        stream = zlib.compress(data, 6)
        if hashlib.sha256(zlib.decompress(stream)).digest() != checks[-1]:
            raise ValueError("Independent zlib restore mismatch")
        compressed.append(len(stream))

    results = {"independent_zlib6": summary(compressed)}
    archives = []
    for mode in ("raw", "maya"):
        for policy in ("stored", "rebuilt"):
            name = f"{mode}_{policy}"
            history = work / f"{name}.chs"
            stats = pack(paths, history, mode=mode, index=policy)
            rows = stats["revisions"]
            result = summary([row["growth_bytes"] for row in rows])
            if result["archive_bytes"] != history.stat().st_size:
                raise ValueError("Archive accounting mismatch")
            result.update(
                unique_chunks=stats["unique_chunks"],
                references=sum(r["references"] for r in rows),
                below_4k=sum(r["below_4k"] for r in rows),
                frame_bytes=sum(r["frame_bytes"] for r in rows),
                verified_index=stats["verified_index"],
                saving_vs_zlib_pct=round(100 * (1 - result["archive_bytes"] / sum(compressed)), 3),
                later_saving_vs_zlib_pct=round(100 * (1 - result["later_bytes"] / sum(compressed[1:])), 3),
            )
            results[name] = result
            archives.append(history)

    for name, keys, refine in (("joined", False, False), ("maya_keys", True, False),
                               ("refined", True, True)):
        history = work / f"{name}.chs"
        trial = compact(work / "maya_rebuilt.chs", history, maya_keys=keys, refine=refine)
        result = summary(trial["growth_bytes"])
        if result["archive_bytes"] != history.stat().st_size:
            raise ValueError("Compact accounting mismatch")
        result.update(
            strategy=trial["strategy"], trials=trial["trials"],
            unique_chunks=trial["unique_chunks"], references=trial["references"],
            verified_index=trial["verified_index"],
            saving_vs_zlib_pct=round(100 * (1 - result["archive_bytes"] / sum(compressed)), 3),
            later_saving_vs_zlib_pct=round(100 * (1 - result["later_bytes"] / sum(compressed[1:])), 3),
        )
        results[name] = result
        archives.append(history)

    # Remove only the generated scratch files. Every restore starts from disk.
    for source in paths:
        source.unlink()
    for history in archives:
        if verify(history)["verified_restores"] != versions:
            raise ValueError("Wrong revision count")
        for number, expected in enumerate(checks, 1):
            output = restore_version(history, work / "restore.ma", version=number)
            if hashlib.sha256(output.read_bytes()).digest() != expected:
                raise ValueError(f"Restore failed at revision {number}")
            output.unlink()
    return {"original_bytes": original, "methods": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--versions", type=int, default=12)
    args = parser.parse_args()
    if args.versions < 2:
        parser.error("Supply at least two revisions")
    report = {"versions": args.versions, "zlib_runtime": zlib.ZLIB_RUNTIME_VERSION}
    for profile in ("sparse", "mixed", "vertices", "duplicate"):
        print(f"Testing {profile} edits", file=sys.stderr, flush=True)
        with tempfile.TemporaryDirectory() as directory:
            report[profile] = run(profile, args.versions, Path(directory))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
