"""Short generated controls for parent choice, checkpoint resets and replay cost."""
from hashlib import sha256, shake_256
import json
from pathlib import Path
from random import Random
from struct import unpack
from tempfile import TemporaryDirectory

from chimera_storage import series


def curves(take, edit):
    """Two takes share three quarters of their curves. Each return changes one key."""
    text = ["//Maya ASCII 2025 scene"]
    for curve in range(64):
        rng = Random(curve + (take if curve >= 48 else 0) * 1000)
        values = [rng.randrange(10**6) for _ in range(16)]
        if curve == 0:
            values[4] += edit
        pairs = " ".join(f"{i+1} {v}" for i, v in enumerate(values))
        text.extend([f'createNode animCurveTL -n "move{curve}";',
                     f'    setAttr -s 16 ".ktv[0:15]" {pairs};'])
    return ("\n".join(text)+"\n").encode()


def dense_edit(version):
    """Shift one in four values and make a sparse edit on a different curve."""
    lines = ['//Maya ASCII 2025 scene', 'requires maya "2025";']
    for curve in range(48):
        block = shake_256(f"curve0-{curve}".encode()).digest(128)
        values = list(unpack("<64H", block))
        if curve == version*17 % 48:
            values[version*13 % 64] += 25
        for t in range(0, 64, 4):
            values[t] += version*5
        pairs = " ".join(f"{t+1} {v//1000:02d}.{v%1000:03d}" for t, v in enumerate(values))
        lines.extend([f'createNode animCurveTL -n "curve{curve}";',
                      f'  setAttr -s 64 ".ktv[0:63]" {pairs};'])
    return ("\n".join(lines)+"\n").encode()


def histories():
    yield "one_key", [curves(0, i) for i in range(8)]
    yield "returning", [curves(i % 2, i//2) for i in range(8)]
    yield "dense", [dense_edit(i) for i in range(8)]
    block = shake_256(b"new-scene").hexdigest(4096)
    replacement = (f'//Maya ASCII 2025 scene\ncreateNode transform -n "other";\n'
                   f'addAttr -ln "label" -dt "string";\n'
                   f'setAttr ".label" -type "string" "{block}";\n').encode()
    yield "new_scene", [curves(0, 0), curves(0, 1), replacement, replacement,
                        curves(1, 0), curves(1, 1)]


def measure(scenes, *, bases="auto", checkpoints="adaptive", max_ancestor_bytes=None):
    """One transaction per scene. Check both the individual restores and metadata totals."""
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        archive, ledger = root / "history", root / "ledger"
        report = series.init(archive, ledger=ledger, spacing=8)
        decisions = []
        for i, data in enumerate(scenes):
            path = root / f"scene-{i+1}.ma"
            path.write_bytes(data)
            report = series.append(archive, [path], ledger=ledger, expected_version=i,
                                   expected_head=report["head"], bases=bases, checkpoints=checkpoints,
                                   max_ancestor_bytes=max_ancestor_bytes)
            decisions.extend(report["decisions"])
        if sum(p.stat().st_size for p in (archive / "series").iterdir()) + sum(
                p.stat().st_size for p in ledger.iterdir()) != report["archive_bytes"]:
            raise ValueError("Incorrect logical archive size")
        for i, data in enumerate(scenes, 1):
            scene = series.restore(archive, root / f"out-{i}.ma", ledger=ledger,
                                   expected_head=report["head"], version=i,
                                   expected_sha256=sha256(data).hexdigest())
            if scene.read_bytes() != data:
                raise ValueError("Checkout differs")
        return dict(archive_bytes=report["archive_bytes"],
                    parents=[d["parent"] for d in decisions],
                    max_depth=max(d["depth"] for d in decisions),
                    max_ancestor_bytes=max(d["ancestor_bytes"] for d in decisions),
                    bases_encoded=sum(d["bases_encoded"] for d in decisions),
                    verified=len(scenes))


def demo():
    result = {}
    for name, scenes in histories():
        result[name] = dict(
            previous_fixed=measure(scenes, bases="previous", checkpoints="fixed"),
            auto_fixed=measure(scenes, checkpoints="fixed"),
            auto_adaptive=measure(scenes),
            all_adaptive=measure(scenes, bases="all"),
            budgeted=measure(scenes, max_ancestor_bytes=2 * len(scenes[0])))
    return result


if __name__ == "__main__":
    print(json.dumps(demo(), indent=2))
