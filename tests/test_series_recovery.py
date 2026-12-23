"""Recover generated Maya histories without trusting either data location."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from chimera_storage import adaptive, series


def files(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def corrupt(path):
    data = path.read_bytes()
    path.write_bytes(bytes([data[0] ^ 1]) + data[1:])


@unittest.skipUnless(shutil.which("zstd"), "adaptive encoding requires zstd")
class SeriesRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = self.root / "primary"
        self.ledger = self.root / "receipts"
        self.replica = self.root / "replica"
        self.out = self.root / "out"
        self.scenes = []
        for i, value in enumerate((1, 2, 3, 3), 1):
            path = self.root / f"scene{i}.ma"
            path.write_bytes(f'//Maya ASCII 2025 scene\nsetAttr ".tx" {value};\n'.encode())
            self.scenes.append(path)

    def create(self):
        series.init(self.store, ledger=self.ledger, spacing=2)
        for i in (0, 2):
            series.append(self.store, self.scenes[i:i+2], ledger=self.ledger, expected_version=i)

    def test_independent_files_only_for_committed_objects(self):
        self.create()
        committed = files(self.store)
        pins = files(self.ledger)
        (self.store / "series" / "unfinished.bin").write_bytes(b"unused")
        (self.store / "scratch").write_bytes(b"unused")
        head = series.info(self.store, ledger=self.ledger)["head"]
        result = series.replicate(self.store, self.replica, ledger=self.ledger, expected_head=head)
        self.assertEqual(result["verified_restores"], 4)
        self.assertEqual(result["copied_files"], len(committed))
        self.assertEqual(result["files_from_replica"], 0)
        self.assertEqual(files(self.replica), committed)
        self.assertEqual(files(self.ledger), pins)
        for name in committed:
            self.assertFalse((self.replica / name).samefile(self.store / name))

    def test_empty_replica_can_receive_appends_and_advancing_ledger_aborts_copy(self):
        series.init(self.store, ledger=self.ledger)
        empty = series.replicate(self.store, self.replica, ledger=self.ledger)
        self.assertEqual(empty["verified_restores"], 0)

        def append_after_replay(*args, **kwargs):
            result = series.verify(*args, **kwargs)
            series.append(self.store, self.scenes[:1], ledger=self.ledger,
                          expected_version=0, replica=self.replica)
            return result

        with patch("chimera_storage.series.reader.verify", side_effect=append_after_replay):
            with self.assertRaisesRegex(ValueError, "advanced"):
                series.replicate(self.store, self.out, ledger=self.ledger)
        self.assertFalse(self.out.exists())
        self.assertEqual(series.verify(self.replica, ledger=self.ledger)["verified_restores"], 1)

    def test_mix_missing_manifests_and_damaged_objects(self):
        self.create()
        original = files(self.store)
        series.replicate(self.store, self.replica, ledger=self.ledger)
        primary, backup = self.store / "series", self.replica / "series"
        (primary / "root.bin").unlink()
        sorted(primary.glob("batch-*.idx"))[1].unlink()
        sorted(backup.glob("batch-*.idx"))[0].unlink()
        corrupt(sorted(primary.glob("v*.bin"))[0])
        corrupt(sorted(backup.glob("v*.bin"))[1])
        before = files(self.store), files(self.replica), files(self.ledger)
        result = series.recover(self.store, self.replica, self.out, ledger=self.ledger)
        self.assertEqual(result["files_from_replica"], 3)
        self.assertEqual(result["verified_restores"], 4)
        self.assertEqual(files(self.out), original)
        self.assertEqual(before, (files(self.store), files(self.replica), files(self.ledger)))

    def test_salvage_sealed_catalog_and_parts_with_appended_version(self):
        pin = adaptive.pack(self.scenes[:3], self.store, spacing=2)["catalog_sha256"]
        series.init(self.store, ledger=self.ledger, catalog_sha256=pin)
        series.append(self.store, self.scenes[3:], ledger=self.ledger, expected_version=3)
        series.replicate(self.store, self.replica, ledger=self.ledger)
        (self.store / "catalog.bin").unlink()
        corrupt(self.store / "part-000001.chs")
        corrupt(self.replica / "part-000002.chs")
        result = series.recover(self.store, self.replica, self.out, ledger=self.ledger)
        self.assertEqual(result["verified_restores"], 4)
        self.assertEqual(result["files_from_replica"], 2)
        self.assertEqual(adaptive.verify(self.out, catalog_sha256=pin)["verified_restores"], 3)
        path = self.root / "latest.ma"
        series.restore(self.out, path, ledger=self.ledger, version=4)
        self.assertEqual(path.read_bytes(), self.scenes[3].read_bytes())

    def test_last_trusted_head_detects_a_consistent_but_stale_backup(self):
        series.init(self.store, ledger=self.ledger)
        first = series.append(self.store, self.scenes[:2], ledger=self.ledger, expected_version=0)
        frozen = self.root / "frozen-receipts"
        shutil.copytree(self.ledger, frozen)
        series.replicate(self.store, self.replica, ledger=frozen, expected_head=first["head"])
        latest = series.append(self.store, self.scenes[2:], ledger=self.ledger,
                               expected_version=2, expected_head=first["head"])
        for archive in (self.store, self.replica):
            self.assertEqual(series.verify(archive, ledger=frozen)["verified_restores"], 2)
            with self.assertRaises(ValueError):
                series.verify(archive, ledger=frozen, expected_head=latest["head"])
        with self.assertRaises(ValueError):
            series.recover(self.store, self.replica, self.out, ledger=frozen,
                           expected_head=latest["head"])
        self.assertFalse(self.out.exists())

    def test_no_publication_on_wrong_ledger_stale_head_or_missing_object(self):
        self.create()
        series.replicate(self.store, self.replica, ledger=self.ledger)
        other = self.root / "other-ledger"
        series.init(self.root / "other", ledger=other)
        for options in (dict(ledger=other), dict(ledger=self.ledger, expected_head="0" * 64)):
            with self.assertRaises(ValueError):
                series.recover(self.store, self.replica, self.out, **options)
            self.assertFalse(self.out.exists())
        blob = next((self.store / "series").glob("v*.bin"))
        corrupt(blob)
        (self.replica / "series" / blob.name).unlink()
        with self.assertRaises(ValueError):
            series.recover(self.store, self.replica, self.out, ledger=self.ledger)
        self.assertFalse(self.out.exists())

    def test_no_overwrite_overlap_or_publication_without_replay(self):
        self.create()
        self.replica.mkdir()
        with self.assertRaises(FileExistsError):
            series.replicate(self.store, self.replica, ledger=self.ledger)
        for parent in (self.store, self.replica, self.ledger):
            with self.assertRaises(ValueError):
                series.recover(self.store, self.replica, parent / "child", ledger=self.ledger)
            self.assertFalse((parent / "child").exists())
        with patch("chimera_storage.series.reader.verify", side_effect=ValueError("bad replay")):
            with self.assertRaisesRegex(ValueError, "bad replay"):
                series.replicate(self.store, self.out, ledger=self.ledger)
        self.assertFalse(self.out.exists())

    def test_reject_symlinks_at_each_level(self):
        self.create()
        alias = self.root / "alias"
        alias.symlink_to(self.store, target_is_directory=True)
        with self.assertRaises(ValueError):
            series.replicate(alias, self.out, ledger=self.ledger)
        self.replica.mkdir()
        (self.replica / "series").symlink_to(self.store / "series", target_is_directory=True)
        with self.assertRaises(ValueError):
            series.replicate(self.replica, self.out, ledger=self.ledger)
        blob = next((self.store / "series").glob("v*.bin"))
        moved = blob.rename(self.root / "elsewhere")
        blob.symlink_to(moved)
        with self.assertRaises(ValueError):
            series.replicate(self.store, self.out, ledger=self.ledger)
        self.assertFalse(self.out.exists())
