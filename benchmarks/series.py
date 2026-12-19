"""An exact 100 + 20 chunk example using two separate append calls."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from chimera_storage import series
from chimera_storage.series import payload


def scene(chunks):
    # One header plus one Maya anchor per curve. The long attribute spelling
    # stays with its node in the v1 anchor profile.
    return b"//Maya ASCII 2025 scene\n" + b"".join(
        (f'createNode animCurveTL -n "curve{i}";\n'
         f'setAttr ".keyTimeValue[0:1]" 1 {i} 2 {i+1};\n').encode()
        for i in range(chunks-1))


def demo():
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        store, ledger, backup = root / "series-data", root / "receipts", root / "copy"
        base, target = root / "base.ma", root / "target.ma"
        base.write_bytes(scene(100))
        target.write_bytes(scene(120))
        first = list(payload._parts(base.read_bytes()))
        second = list(payload._parts(target.read_bytes()))
        if len(set(first)) != 100 or len(set(second)) != 120 or second[:100] != first:
            raise ValueError("Unexpected chunk boundaries")
        start = series.init(store, ledger=ledger)
        a = series.append(store, [base], ledger=ledger, expected_version=0)
        series.replicate(store, backup, ledger=ledger, expected_head=a["head"])
        b = series.append(store, [target], ledger=ledger, expected_version=1,
                          expected_head=a["head"], strategy="chunks", replica=backup)
        decision, = b["decisions"]
        if decision["new_chunks"] != 20 or decision["reused_bytes"] != base.stat().st_size:
            raise ValueError("Unexpected cross-batch reuse")
        check = dict(ledger=ledger, expected_head=b["head"])
        out = root / "out"
        series.restore_all(store, out, **check)
        series.verify(backup, **check)
        for n, path in enumerate((base, target), 1):
            expected = sha256(path.read_bytes()).digest()
            if sha256((out / f"v{n:04d}.ma").read_bytes()).digest() != expected:
                raise ValueError("Checkout mismatch")
        return dict(generated=True, strategy="chunks", base_chunks=100, target_chunks=120,
                    reused_chunks=100, new_chunks=decision["new_chunks"],
                    target_original_bytes=target.stat().st_size,
                    target_reused_bytes=decision["reused_bytes"],
                    target_payload_bytes=decision["payload_bytes"],
                    target_metadata_bytes=b["growth_bytes"]-decision["payload_bytes"],
                    initial_bytes=start["archive_bytes"], first_growth_bytes=a["growth_bytes"],
                    second_growth_bytes=b["growth_bytes"], archive_bytes=b["archive_bytes"],
                    sha256_matches=2, replica_verified=True)


if __name__ == "__main__":
    print(json.dumps(demo(), indent=2))
