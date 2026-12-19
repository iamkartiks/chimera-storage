"""Exercise recovery using only newly generated text and private temporary storage."""
from hashlib import sha256, shake_256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from chimera_storage import adaptive
from chimera_storage.adaptive import workflow


def demo():
    with TemporaryDirectory(prefix="chimera-recovery-demo-") as tmp:
        root = Path(tmp)
        source, primary, backup = root / "work", root / "archive", root / "replica"
        receipt = root / "trusted" / "batch.pin"
        expected, jobs = {}, []
        for i, seed in enumerate((0, 1, 0, 1, 1), 1):
            path = source / f"v{i:03d}" / "test scene.ma"
            path.parent.mkdir(parents=True)
            text = shake_256(bytes([seed])).hexdigest(4096)
            scene = f'//Maya ASCII 2025 scene\nsetAttr ".foo" -type "string" "{text}";\n'.encode()
            path.write_bytes(scene)
            expected[path.relative_to(source)] = sha256(scene).digest()
            ticket = root / "queue" / f"{i}.json"
            workflow.enqueue(path, ticket, source_root=source)
            jobs.append(ticket)

        job = workflow.worker(jobs, primary, replica=backup, receipt=receipt, spacing=3)
        pin = workflow.read_pin(receipt)
        source.rename(root / "offline")
        # Simulate a damaged checkpoint only in this disposable demonstration.
        (primary / "part-000001.chs").write_bytes(b"damage")
        status = adaptive.health(primary, catalog_sha256=pin)
        if (status["verified_restores"] != 2 or len(status["affected_ranges"]) != 1
                or status["affected_ranges"][0]["first"] != 1
                or status["affected_ranges"][0]["last"] != 3):
            raise ValueError("Unexpected health report")
        one = adaptive.restore(primary, root / "single", version=5, original_path=True,
                               catalog_sha256=pin)
        if sha256(one.read_bytes()).digest() != expected[one.relative_to(root / "single")]:
            raise ValueError("Intact checkpoint failed verification")
        recovered = root / "recovered"
        report = adaptive.recover(primary, backup, recovered, catalog_sha256=pin)
        out = root / "checkout"
        batch = adaptive.restore_all(recovered, out, catalog_sha256=pin)
        actual = {p.relative_to(out): sha256(p.read_bytes()).digest() for p in out.rglob("*.ma")}
        if actual != expected or report["parts_from_replica"] != [1]:
            raise ValueError("Recovered names or bytes differ")
        return dict(demo=True, job=job, affected_versions=[1, 2, 3], intact_version_checked=5,
                    recovery=report, checkout=batch, sha256_matches=len(actual))


if __name__ == "__main__":
    print(json.dumps(demo(), indent=2))
