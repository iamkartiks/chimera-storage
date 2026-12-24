"""Invariants for append visibility, dependency isolation and CLI round trips."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from chimera_storage import series
from chimera_storage.adaptive import workflow
from chimera_storage.series import ledger, reader


def scene(count):
    header = b"//Maya ASCII 2025 scene\r\n"
    rows = [f'createNode animCurveTL -n "curve{i}";\nsetAttr ".ktv[0:1]" 1 {i} 2 {i*3};\n'.encode()
            for i in range(count)]
    return header + b"".join(rows)


@unittest.skipUnless(shutil.which("zstd"), "series encoding requires zstd")
class SeriesTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = self.root / "history"
        self.ledger = self.root / "ledger"
        self.folder = self.store / "series"
        self.files = self.root / "scenes"
        self.files.mkdir()
        self.paths = []
        for i, n in enumerate((100, 120, 120, 140, 141), 1):
            path = self.files / f"take {i}.ma"
            path.write_bytes(scene(n))
            self.paths.append(path)

    def init(self, **kw):
        return series.init(self.store, ledger=self.ledger, **kw)

    def append(self, expected, *paths, **kw):
        return series.append(self.store, paths, ledger=self.ledger, expected_version=expected, **kw)

    def test_multi_batch_reuse_and_cost_accounting_without_sources(self):
        initial = self.init(spacing=3)
        a, b, c, d, _ = self.paths
        first = self.append(0, a)
        old = {p: (p.stat().st_mtime_ns, p.read_bytes())
               for parent in (self.folder, self.ledger) for p in parent.iterdir()}
        a.unlink()
        added = self.append(1, b, c, d, strategy="chunks", expected_head=first["head"])
        delta, repeat, independent = added["decisions"]
        self.assertEqual(delta["kind"], "chunks")
        self.assertEqual(delta["reused_bytes"], len(scene(100)))
        # Both the curve declaration and its .ktv assignment are distinct.
        self.assertEqual(delta["new_chunks"], 40)
        self.assertEqual((repeat["kind"], repeat["payload_bytes"]), ("alias", 0))
        self.assertEqual((independent["kind"], independent["parent"]), ("full", None))
        self.assertEqual(added["archive_bytes"], sum(p.stat().st_size
                         for parent in (self.folder, self.ledger) for p in parent.iterdir()))
        self.assertEqual(added["archive_bytes"], initial["archive_bytes"]
                         + first["growth_bytes"] + added["growth_bytes"])
        for p, expected in old.items():
            self.assertEqual((p.stat().st_mtime_ns, p.read_bytes()), expected)
        self.files.rename(self.root / "offline")
        out = self.root / "out"
        series.restore_all(self.store, out, ledger=self.ledger, expected_head=added["head"])
        for i, n in enumerate((100, 120, 120, 140), 1):
            self.assertEqual((out / f"v{i:04d}.ma").read_bytes(), scene(n))

    def test_interrupted_commit_can_be_retried_without_rewriting_the_past(self):
        self.init()
        first = self.append(0, self.paths[0])
        original = ledger.publish

        def interrupt(path, data):
            if path.suffix == ".pin":
                raise OSError("simulated power interruption before publication")
            original(path, data)

        with patch.object(ledger, "publish", side_effect=interrupt), self.assertRaises(OSError):
            self.append(1, *self.paths[1:3])
        verified = series.verify(self.store, ledger=self.ledger)
        self.assertEqual((verified["head"], verified["verified_restores"]), (first["head"], 1))
        self.assertEqual(self.append(1, *self.paths[1:3])["versions"], 3)

    def test_interrupted_init_only_resumes_the_authenticated_root(self):
        original = ledger.publish

        def interrupt(path, data):
            if path.suffix == ".pin":
                raise OSError("interrupted initialization")
            original(path, data)

        with patch.object(ledger, "publish", side_effect=interrupt), self.assertRaises(OSError):
            self.init(spacing=4)
        with self.assertRaises(ValueError):
            self.init(spacing=5)
        with self.assertRaises(ValueError):
            series.init(self.root / "second", ledger=self.ledger, spacing=4)
        with self.assertRaises(ValueError):
            series.info(self.store, ledger=self.ledger)
        header = self.folder / "root.bin"
        prior = header.read_bytes()
        header.write_bytes(b"x" * len(prior))
        with self.assertRaises(ValueError):
            self.init(spacing=4)
        header.write_bytes(prior)
        result = self.init(spacing=4)
        self.assertEqual(result["head"], sha256(prior).hexdigest())
        self.assertEqual(result["versions"], 0)

    def test_missing_prior_manifest_during_replay_aborts_append(self):
        self.init()
        self.append(0, self.paths[0])
        old = next(self.folder.glob("batch-*.idx"))
        walk = reader.walk

        def lose_manifest(*args, **kwargs):
            result = walk(*args, **kwargs)
            old.unlink()
            return result

        with patch.object(reader, "walk", side_effect=lose_manifest), self.assertRaises(OSError):
            self.append(1, self.paths[1])
        self.assertEqual(len(ledger.read_pins(self.ledger)), 2)

    def test_concurrent_writers_with_different_batch_lengths_have_one_winner(self):
        self.init()
        original = ledger.publish
        barrier = Barrier(2, timeout=20)

        def publish(path, data):
            if path.suffix == ".pin":
                barrier.wait()
            original(path, data)

        def writer(batch):
            try:
                return self.append(0, *batch)["versions"]
            except FileExistsError:
                return None

        with patch.object(ledger, "publish", side_effect=publish), ThreadPoolExecutor(2) as pool:
            results = list(pool.map(writer, (self.paths[:1], self.paths[1:3])))
        self.assertEqual(results.count(None), 1)
        result = series.verify(self.store, ledger=self.ledger)
        self.assertEqual(result["verified_restores"], next(n for n in results if n))
        self.assertEqual(len(ledger.read_pins(self.ledger)), 2)

    def test_source_change_or_bad_encoded_data_never_commits(self):
        self.init()
        path = self.paths[0]
        walk = reader.walk

        def changed(*args, **kwargs):
            result = walk(*args, **kwargs)
            path.write_bytes(scene(102))
            return result

        with patch.object(reader, "walk", side_effect=changed), self.assertRaises(ValueError):
            self.append(0, path)
        with patch.object(reader, "decode", side_effect=ValueError("bad blob")), self.assertRaises(ValueError):
            self.append(0, path)
        self.assertEqual(series.verify(self.store, ledger=self.ledger)["verified_restores"], 0)

    def test_replaced_header_between_preflight_and_snapshot(self):
        self.init()
        from chimera_storage.adaptive import catalog
        snapshot = catalog._snapshot

        def replace(paths):
            paths[0].write_bytes(b"FOR4")
            return snapshot(paths)

        with patch.object(catalog, "_snapshot", side_effect=replace), self.assertRaises(ValueError):
            self.append(0, self.paths[0])
        self.assertEqual(len(ledger.read_pins(self.ledger)), 1)

    def test_tickets_and_mirrored_appends(self):
        self.init(named=True)
        replica = self.root / "backup"
        series.replicate(self.store, replica, ledger=self.ledger)
        a, b = self.paths[:2]
        jobs = [self.root / f"job{i}.json" for i in (1, 2)]
        for path, ticket in zip((a, b), jobs):
            workflow.enqueue(path, ticket, source_root=self.files)
        self.append(0, jobs[0], tickets=True, replica=replica)
        b.write_bytes(scene(99))
        with self.assertRaisesRegex(ValueError, "changed"):
            self.append(1, jobs[1], tickets=True, replica=replica)
        for copy in (self.store, replica):
            self.assertEqual(series.verify(copy, ledger=self.ledger)["verified_restores"], 1)

    def test_hard_linked_replica_fails_before_publication(self):
        self.init()
        replica = self.root / "replica"
        shutil.copytree(self.store, replica, copy_function=os.link)
        with self.assertRaisesRegex(ValueError, "share"):
            self.append(0, self.paths[0], replica=replica)
        self.assertEqual(len(ledger.read_pins(self.ledger)), 1)

    def test_damage_isolated_and_active_checkpoint_required(self):
        self.init(spacing=3)
        self.append(0, *self.paths[:3])
        blob = next(self.folder.glob("v0000000001-*.bin"))
        blob.write_bytes(b"damaged")
        self.append(3, *self.paths[3:])
        result = series.health(self.store, ledger=self.ledger)
        self.assertEqual((result["damaged"], result["blocked"]), ([1], [2, 3]))
        out = self.root / "out"
        with self.assertRaises(ValueError):
            series.restore_all(self.store, out, ledger=self.ledger)
        self.assertFalse(out.exists())
        series.restore(self.store, out, version=5, ledger=self.ledger)
        self.assertEqual(out.read_bytes(), self.paths[4].read_bytes())
        next(self.folder.glob("v0000000004-*.bin")).unlink()
        with self.assertRaises(OSError):
            self.append(5, self.paths[0])
        self.assertEqual(series.info(self.store, ledger=self.ledger)["versions"], 5)

    def test_receipts_order_and_head_guard(self):
        self.init()
        self.append(0, self.paths[0])
        head = self.append(1, self.paths[1])["head"]
        pin = ledger.receipt(self.ledger, 2)
        pin.unlink()
        with self.assertRaises(ValueError):
            series.verify(self.store, ledger=self.ledger, expected_head=head)
        pin.write_text(head)
        ledger.receipt(self.ledger, 1).unlink()
        self.assertFalse(series.health(self.store, ledger=self.ledger)["metadata_ok"])
        with self.assertRaises(ValueError):
            series.info(self.store, ledger=self.ledger)

    def test_invalid_pinned_rows_never_decode(self):
        self.init(spacing=1)
        self.append(0, self.paths[0])
        state = ledger.load(self.store, self.ledger)
        row = state.rows[0]
        from dataclasses import replace
        from chimera_storage.series.payload import ALIAS
        for invalid in (replace(row, tag=254), replace(row, size=0), replace(row, name="../x.ma"),
                        replace(row, tag=ALIAS, parent=1, stored=0, checksum=ledger.EMPTY),
                        replace(row, parent=2)):
            batch = ledger.encode(state.pins[-1], 2, [invalid])
            with self.assertRaises(ValueError):
                ledger.load(self.store, self.ledger).extend(batch)
        batch = ledger.encode(state.pins[-1], 2, [row])
        for invalid in (batch[:-1], batch+b"junk", batch[:10], ledger.encode(ledger.EMPTY, 2, [row])):
            with self.assertRaises(ValueError):
                ledger.load(self.store, self.ledger).extend(invalid)

    def test_cli_in_independent_processes(self):
        def cli(action, *args, success=True):
            cmd = [sys.executable, "-B", "-m", "chimera_storage", "series", action,
                   self.store, *args, "--ledger", self.ledger]
            run = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0 if success else 1, run.stderr)
            if success:
                return json.loads(run.stdout)

        cli("init", "--named", "--spacing", "3")
        cli("append", self.paths[0], "--source-root", self.files, "--expected-version", "0")
        replica = self.root / "replica"
        cli("replicate", "--output", replica)
        cli("append", *self.paths[1:3], "--source-root", self.files, "--expected-version", "1",
            "--replica", replica, "--policy", "cold", "--strategy", "patches",
            "--bases", "all", "--checkpoints", "adaptive", "--max-ancestor-bytes", "65536",
            "--max-cache-bytes", "0", "--strategy", "patch-first")
        cli("append", self.paths[3], "--source-root", self.files, "--expected-version", "1",
            success=False)
        self.assertEqual(cli("info")["versions"], 3)
        self.assertEqual(cli("verify")["verified_restores"], 3)
        self.assertTrue(cli("health")["healthy"])
        data = self.paths[2].read_bytes()
        self.files.rename(self.root / "offline")
        cli("restore", "--version", "3", "--output", self.root / "one.ma",
            "--expected-sha256", sha256(data).hexdigest())
        self.assertEqual((self.root / "one.ma").read_bytes(), data)
        cli("restore-all", "--output", self.root / "tree")
        self.assertEqual((self.root / "tree/take 3.ma").read_bytes(), data)
        next(self.folder.glob("v*.bin")).unlink()
        cli("health", success=False)
        self.assertEqual(cli("recover", "--replica", replica, "--output", self.root / "fixed")
                         ["verified_restores"], 3)
