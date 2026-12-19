"""Generated checkpoint archives, offline checkout and failure injection."""
from hashlib import sha256, shake_256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from chimera_storage import adaptive
from chimera_storage.adaptive import catalog, history, trees, workflow


def snapshot(path):
    return {p.relative_to(path).as_posix(): p.read_bytes()
            for p in path.rglob("*") if p.is_file()}


@unittest.skipUnless(shutil.which("zstd"), "adaptive encoding requires zstd")
class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "scenes"
        self.store = self.root / "store"
        self.copy = self.root / "copy"
        self.out = self.root / "out"
        self.inputs = []
        for i, seed in enumerate((0, 1, 0, 1, 1)):
            path = self.source / f"v{i + 1:03d}" / "Café scene.ma"
            path.parent.mkdir(parents=True)
            data = shake_256(bytes([seed])).hexdigest(4096)
            path.write_bytes(f'//Maya ASCII 2025 scene\nsetAttr ".foo" -type "string" "{data}";\n'.encode())
            self.inputs.append(path)
        self.originals = snapshot(self.source)

    def pack(self, named=True):
        info = adaptive.pack(self.inputs, self.store, spacing=3,
                             source_root=self.source if named else None)
        self.assertEqual(info["archive_bytes"], sum(map(len, snapshot(self.store).values())) + 64)
        self.assertEqual([g["choice"] for g in info["groups"]], ["chunks", "patches"])
        self.pin = info["catalog_sha256"]

    def test_mixed_single_pass_and_named_checkout_without_sources(self):
        self.pack()
        table = (self.store / "catalog.bin").read_bytes()
        self.assertNotIn(str(self.root).encode(), table)
        self.assertTrue(table.startswith(b"HC02"))
        self.source.rename(self.root / "offline")
        with patch.object(history, "_record", wraps=history._record) as record:
            result = adaptive.restore_all(self.store, self.out, catalog_sha256=self.pin)
            self.assertEqual(record.call_count, 5)
        self.assertEqual(result, dict(parts=2, verified_restores=5, named=True))
        self.assertEqual(snapshot(self.out), self.originals)
        path = adaptive.restore(self.store, self.root / "one", version=4, original_path=True,
                                catalog_sha256=self.pin)
        self.assertEqual(path.relative_to(self.root / "one"), self.inputs[3].relative_to(self.source))
        self.assertEqual(path.read_bytes(), self.originals[path.relative_to(self.root / "one").as_posix()])

    def test_anonymous_catalog_keeps_numbered_output(self):
        self.pack(named=False)
        self.assertTrue((self.store / "catalog.bin").read_bytes().startswith(b"HC01"))
        result = adaptive.restore_all(self.store, self.out, catalog_sha256=self.pin)
        self.assertFalse(result["named"])
        self.assertEqual(snapshot(self.out),
                         {f"v{i:04d}.ma": p.read_bytes() for i, p in enumerate(self.inputs, 1)})

    def test_unsafe_names_and_conflicts_rejected_even_with_matching_pin(self):
        self.pack()
        original = (self.store / "catalog.bin").read_bytes()
        prefix = original[:catalog.HEADER.size + 7 * catalog.ENTRY.size]
        names = catalog.paths(original)
        for name in ("../escape.ma", "/tmp/file.ma", "x/./file.ma", "a//b.ma", "X:\\a.ma",
                     "NUL.ma", "x\0y.ma", names[1], names[1].upper(), names[1]+"/child.ma",
                     "folder/other.txt", "folder/../a.ma"):
            with self.subTest(name=name):
                table = prefix + "\0".join([name] + names[1:]).encode()
                (self.store / "catalog.bin").write_bytes(table)
                with self.assertRaises(ValueError):
                    adaptive.restore_all(self.store, self.out, catalog_sha256=sha256(table).hexdigest())
                self.assertFalse(self.out.exists())

    def test_wrong_pin_catalog_and_name_change(self):
        self.pack()
        table = self.store / "catalog.bin"
        table.write_bytes(table.read_bytes().replace(b"v001", b"v997"))
        status = adaptive.health(self.store, catalog_sha256=self.pin)
        self.assertFalse(status["catalog_ok"])
        self.assertIsNone(status["affected_ranges"])
        with self.assertRaises(ValueError):
            adaptive.restore_all(self.store, self.out, catalog_sha256=self.pin)
        self.assertFalse(self.out.exists())

    def test_late_failure_interrupt_and_bad_readback_publish_nothing(self):
        self.pack()
        for fault in (OSError("disk full"), KeyboardInterrupt()):
            with patch.object(catalog, "entry", side_effect=fault):
                with self.assertRaises(type(fault)):
                    adaptive.restore_all(self.store, self.out, catalog_sha256=self.pin)
            self.assertFalse(self.out.exists())
            self.assertFalse(list(self.root.glob(".chimera-*")))
        with patch.object(catalog, "entry", return_value=(0, bytes(32))):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                adaptive.restore_all(self.store, self.out, catalog_sha256=self.pin)
        (self.store / catalog.name(2)).write_bytes(b"broken")
        with self.assertRaises(ValueError):
            adaptive.restore_all(self.store, self.out, catalog_sha256=self.pin)
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.root.glob(".chimera-*")))
        self.assertEqual(snapshot(self.source), self.originals)

    def test_no_overwrite_existing_links_or_simultaneous_creator(self):
        self.pack()
        with self.assertRaises(ValueError):
            adaptive.restore_all(self.store, self.store / "out", catalog_sha256=self.pin)
        self.out.symlink_to(self.root / "missing", target_is_directory=True)
        with self.assertRaises(FileExistsError):
            adaptive.restore_all(self.store, self.out, catalog_sha256=self.pin)
        other = self.root / "other"
        with self.assertRaises(FileExistsError):
            with trees.new_tree(other) as stage:
                (stage / "file").write_bytes(b"test")
                other.mkdir()
        self.assertEqual(list(other.iterdir()), [])

    def test_all_bad_parts_reported_and_healthy_ranges_still_readable(self):
        self.pack()
        (self.store / catalog.name(1)).unlink()
        status = adaptive.health(self.store, catalog_sha256=self.pin)
        self.assertFalse(status["healthy"])
        self.assertNotIn(str(self.root), json.dumps(status))
        self.assertEqual(status["verified_restores"], 2)
        adaptive.restore(self.store, self.out, version=5, catalog_sha256=self.pin)
        self.assertEqual(self.out.read_bytes(), self.inputs[4].read_bytes())
        (self.store / catalog.name(2)).write_bytes(b"")
        status = adaptive.health(self.store, catalog_sha256=self.pin)
        self.assertEqual([(r["part"], r["first"], r["last"]) for r in status["affected_ranges"]],
                         [(1, 1, 3), (2, 4, 5)])

    def test_recover_complementary_parts_and_lost_primary_catalog(self):
        self.pack()
        expected = snapshot(self.store)
        adaptive.replicate(self.store, self.copy, catalog_sha256=self.pin)
        for name in expected:
            self.assertFalse((self.store / name).samefile(self.copy / name))
        (self.store / "catalog.bin").unlink()
        (self.store / catalog.name(1)).write_bytes(b"damaged")
        (self.copy / catalog.name(2)).unlink()
        before = snapshot(self.store), snapshot(self.copy)
        result = adaptive.recover(self.store, self.copy, self.out, catalog_sha256=self.pin)
        self.assertTrue(result["catalog_from_replica"])
        self.assertEqual(result["parts_from_replica"], [1])
        self.assertEqual(result["verified_restores"], len(self.inputs))
        self.assertEqual(snapshot(self.out), expected)
        self.assertEqual((snapshot(self.store), snapshot(self.copy)), before)

    def test_missing_primary_and_no_good_copy(self):
        self.pack()
        self.store.rename(self.copy)
        adaptive.recover(self.store, self.copy, self.out, catalog_sha256=self.pin)
        self.assertEqual(snapshot(self.out), snapshot(self.copy))
        self.out.rename(self.store)
        for root in (self.store, self.copy):
            (root / catalog.name(2)).write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "part 2"):
            adaptive.recover(self.store, self.copy, self.out, catalog_sha256=self.pin)
        with self.assertRaisesRegex(ValueError, "catalog"):
            adaptive.recover(self.store, self.copy, self.out, catalog_sha256="0"*64)
        self.assertFalse(self.out.exists())

    def test_wrong_replica_and_symlinked_part(self):
        self.pack()
        adaptive.pack(self.inputs[::-1], self.copy, spacing=3, source_root=self.source)
        part = self.store / catalog.name(1)
        part.rename(self.root / "valid")
        part.symlink_to(self.root / "valid")
        self.assertFalse(adaptive.health(self.store, catalog_sha256=self.pin)["healthy"])
        with self.assertRaises(ValueError):
            adaptive.recover(self.store, self.copy, self.out, catalog_sha256=self.pin)
        self.assertFalse(self.out.exists())

    def tickets(self):
        tickets = [self.root / "queue" / f"{i}.json" for i in range(len(self.inputs))]
        for scene, ticket in zip(self.inputs, tickets):
            workflow.enqueue(scene, ticket, source_root=self.source)
        self.receipt = self.root / "trusted" / "catalog.pin"
        self.jobs = tickets

    def run_worker(self):
        return workflow.worker(self.jobs, self.store, replica=self.copy, receipt=self.receipt, spacing=3)

    def test_ticket_and_worker_retries_verify_both_copies(self):
        self.tickets()
        result = workflow.enqueue(self.inputs[0], self.jobs[0], source_root=self.source)
        self.assertEqual(result["status"], "already_queued")
        self.assertEqual(self.run_worker()["status"], "archived")
        self.assertEqual(self.run_worker()["status"], "verified_retry")
        self.assertEqual(snapshot(self.source), self.originals)
        self.assertEqual(snapshot(self.copy), snapshot(self.store))
        self.assertEqual(len(self.receipt.read_bytes()), 64)
        self.jobs.reverse()
        with self.assertRaisesRegex(ValueError, "order"):
            self.run_worker()
        self.jobs.reverse()
        (self.copy / catalog.name(1)).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.run_worker()

    def test_worker_retry_after_replica_failure_and_source_change(self):
        self.tickets()
        with patch("chimera_storage.adaptive.recovery.replicate", side_effect=OSError("offline")):
            with self.assertRaises(OSError):
                self.run_worker()
        self.assertTrue(self.store.exists())
        self.assertFalse(self.receipt.exists())
        self.assertEqual(self.run_worker()["copies_verified"], 2)
        self.inputs[0].write_bytes(b"//Maya ASCII changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.run_worker()

    def test_ticket_changed_before_archive_and_unrelated_roots(self):
        self.tickets()
        with self.assertRaises(ValueError):
            workflow.enqueue(self.inputs[0], self.source / "ticket", source_root=self.source)
        with self.assertRaises(ValueError):
            workflow.enqueue(self.inputs[0], self.out, source_root=self.inputs[1].parent)
        with self.assertRaises(ValueError):
            workflow.worker(self.jobs, self.store, replica=self.store / "copy", receipt=self.receipt)
        self.inputs[-1].write_bytes(b"//Maya ASCII a different version")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.run_worker()
        self.assertFalse(self.store.exists())
        self.assertFalse(self.receipt.exists())

    def test_symlinked_source_and_hard_linked_replica_are_refused(self):
        alias = self.source / "alias"
        alias.symlink_to(self.inputs[0].parent, target_is_directory=True)
        with self.assertRaises(ValueError):
            workflow.enqueue(alias / self.inputs[0].name, self.out, source_root=self.source)
        self.tickets()
        self.pack()
        shutil.copytree(self.store, self.copy, copy_function=os.link)
        with self.assertRaisesRegex(ValueError, "share a file"):
            self.run_worker()
        self.assertFalse(self.receipt.exists())

    def test_worker_does_not_commit_if_source_changes_during_replication(self):
        self.tickets()
        original = adaptive.replicate

        def change(*args, **kwargs):
            original(*args, **kwargs)
            self.inputs[0].write_bytes(b"//Maya ASCII replacement")

        with patch("chimera_storage.adaptive.recovery.replicate", side_effect=change):
            with self.assertRaisesRegex(ValueError, "changed"):
                self.run_worker()
        self.assertFalse(self.receipt.exists())
        self.assertEqual(self.inputs[0].read_bytes(), b"//Maya ASCII replacement")

    def test_worker_never_adopts_other_bytes_on_retry(self):
        self.pack()
        self.inputs[1].write_bytes(b"//Maya ASCII changed before enqueue")
        self.tickets()
        with self.assertRaisesRegex(ValueError, "source bytes"):
            self.run_worker()
        self.assertFalse(self.copy.exists())
        self.assertFalse(self.receipt.exists())

    def test_cli_post_save_to_disaster_recovery(self):
        def cli(*args, status=0):
            proc = subprocess.run([sys.executable, "-m", "chimera_storage", "adaptive", *args],
                                  text=True, capture_output=True, cwd=self.root)
            self.assertEqual(proc.returncode, status, proc.stderr)
            return json.loads(proc.stdout)

        scene = self.inputs[0]
        cli("enqueue", scene, "--source-root", self.source, "--ticket", "job.json")
        cli("worker", "job.json", "--replica", self.copy, "--output", self.store, "--receipt", "pin")
        scene.rename(self.root / "offline")
        args = ["--receipt", "pin"]
        self.assertTrue(cli("health", self.store, *args)["healthy"])
        (self.store / catalog.name(1)).unlink()
        self.assertFalse(cli("health", self.store, *args, status=1)["healthy"])
        cli("recover", self.store, "--replica", self.copy, "--output", "recovered", *args)
        cli("restore-all", "recovered", "--output", self.out, *args)
        cli("restore", "recovered", "--version", "1", "--original-path", "--output", "one", *args)
        self.assertEqual(snapshot(self.out), snapshot(self.root / "one"))
        self.assertEqual((self.out / scene.relative_to(self.source)).read_bytes(),
                         (self.root / "offline").read_bytes())


class PathGuardTests(unittest.TestCase):
    def test_invalid_tree_path_is_rejected_before_staging(self):
        with TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "destination"):
                with trees.new_tree(Path(tmp) / "checkout\0other"):
                    self.fail("an invalid destination must never be staged")
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_separate_includes_case_and_normalization_aliases(self):
        with TemporaryDirectory() as tmp:
            archive = Path(tmp) / "Café"
            archive.mkdir()
            for alias in ("CAFÉ", "Cafe\u0301"):
                with self.assertRaises(ValueError):
                    trees.separate(archive, Path(tmp) / alias / "copy.ma")
            trees.separate(archive, Path(tmp) / "checkouts")


class IntegrationExamples(unittest.TestCase):
    def test_maya_adapter_only_queues_closed_path(self):
        import runpy
        from types import SimpleNamespace
        from unittest.mock import Mock

        script = Path(__file__).resolve().parents[1] / "examples" / "maya_version_up.py"
        enqueue = runpy.run_path(str(script))["queue_previous"]
        submit = Mock()
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            current = root / "work/new.ma"
            current.parent.mkdir()
            current.touch()
            previous = current.with_name("prior.ma")
            previous.touch()
            query = Mock(return_value=str(current))
            settings = dict(command=["/example/chimera-storage"], submit=submit,
                            ticket=root / "queue/job.json", source_root=current.parent)
            with patch.dict(sys.modules, {"maya": SimpleNamespace(cmds=SimpleNamespace(file=query))}):
                with self.assertRaises(ValueError):
                    enqueue(current, current, **settings)
                with self.assertRaises(ValueError):
                    enqueue(current, previous, **settings)
                submit.assert_not_called()
                enqueue(previous, current, **settings)
                query.assert_called_with(query=True, sceneName=True)
                submit.assert_called_once()
                self.assertIn(str(previous.resolve()), submit.call_args.args[0])
                self.assertNotIn(str(current), submit.call_args.args[0])
