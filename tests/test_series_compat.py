"""Compatibility and publication contracts for generated Maya ASCII histories."""
from hashlib import sha256
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from chimera_storage import adaptive, series


def files(root):
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file()}


def scene(root, name, value):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(f'//Maya ASCII 2025 scene\r\nsetAttr ".tx" {value};\r\n'.encode())
    return path


@unittest.skipUnless(shutil.which("zstd"), "adaptive encoding requires zstd")
class SeriesCompatibilityTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = self.root / "archive"
        self.ledger = self.root / "ledger"
        self.source = self.root / "source-files"
        self.out = self.root / "checkout"
        self.inputs = [scene(self.source, f"take {n}/Sample Rig.ma", n) for n in (1, 2, 3)]

    def state(self):
        info = series.info(self.store, ledger=self.ledger)
        return info["versions"], info["head"]

    def extend(self, named):
        # A partially filled final group must stay readable by both readers.
        saved = [p.read_bytes() for p in self.inputs]
        pin = adaptive.pack(self.inputs, self.store, spacing=2,
                            source_root=self.source if named else None)["catalog_sha256"]
        sealed = files(self.store)
        self.assertEqual(sealed["catalog.bin"][:4], b"HC02" if named else b"HC01")
        self.source.rename(self.root / "offline")
        series.init(self.store, ledger=self.ledger, catalog_sha256=pin)
        info = series.info(self.store, ledger=self.ledger)
        self.assertEqual((info["versions"], info["spacing"], info["named"]), (3, 2, named))

        new = scene(self.source, "take 4/Sample Rig.ma", 4)
        saved.append(new.read_bytes())
        series.append(self.store, [new], ledger=self.ledger, expected_version=3,
                      source_root=self.source if named else None)
        self.assertEqual(new.read_bytes(), saved[-1])
        self.source.rename(self.root / "offline-new")
        self.assertEqual(self.state()[0], 4)
        self.assertEqual(series.verify(self.store, ledger=self.ledger)["verified_restores"], 4)
        for name, data in sealed.items():
            self.assertEqual((self.store / name).read_bytes(), data)
        self.assertEqual(adaptive.verify(self.store, catalog_sha256=pin)["verified_restores"], 3)

        # Never persist the local source root. Anonymous mode also omits scene names.
        for blob in (*files(self.store).values(), *files(self.ledger).values()):
            self.assertNotIn(str(self.source).encode(), blob)
            if not named:
                self.assertNotIn(b"Sample Rig.ma", blob)
        names = [f"take {n}/Sample Rig.ma" if named else f"v{n:04d}.ma" for n in range(1, 5)]
        series.restore_all(self.store, self.out, ledger=self.ledger)
        self.assertEqual(files(self.out), dict(zip(names, saved)))
        for n in (3, 4):
            target = self.root / f"version-{n}"
            series.restore(self.store, target, ledger=self.ledger, version=n, original_path=True,
                           expected_sha256=sha256(saved[n - 1]).hexdigest())
            self.assertEqual(files(target), {names[n - 1]: saved[n - 1]})

    def test_extend_anonymous_hc01(self):
        self.extend(named=False)

    def test_extend_named_hc02(self):
        self.extend(named=True)

    def test_sealed_archive_requires_matching_external_pin_and_settings(self):
        pin = adaptive.pack(self.inputs[:1], self.store, spacing=2)["catalog_sha256"]
        old = files(self.store)
        for options in ({}, {"catalog_sha256": "0" * 64}, {"catalog_sha256": "bad"},
                        {"catalog_sha256": pin, "named": True},
                        {"catalog_sha256": pin, "spacing": 3}):
            with self.subTest(options=options), self.assertRaises((OSError, ValueError)):
                series.init(self.store, ledger=self.ledger, **options)
            self.assertFalse(self.ledger.exists())
            self.assertEqual(files(self.store), old)

    def test_ledger_must_be_new_and_external(self):
        with self.assertRaises((OSError, ValueError)):
            series.init(self.store, ledger=self.store / "ledger")
        self.assertFalse(self.store.exists())
        self.ledger.mkdir()
        marker = self.ledger / "existing"
        marker.write_bytes(b"preserve me")
        with self.assertRaises((OSError, ValueError)):
            series.init(self.store, ledger=self.ledger)
        self.assertEqual(files(self.ledger), {"existing": b"preserve me"})

    def test_rejected_append_never_advances_head_or_edits_sources(self):
        series.init(self.store, ledger=self.ledger)
        empty_head = self.state()[1]
        series.append(self.store, self.inputs[:1], ledger=self.ledger, expected_version=0)
        before = self.state()
        copies = files(self.source)
        for options in (dict(expected_version=0), dict(expected_version=2),
                        dict(expected_version=1, expected_head=empty_head)):
            with self.subTest(options=options), self.assertRaises((OSError, ValueError)):
                series.append(self.store, self.inputs[1:], ledger=self.ledger, **options)
            self.assertEqual(self.state(), before)
        self.assertEqual(files(self.source), copies)

    def test_invalid_second_file_never_commits_a_partial_batch(self):
        series.init(self.store, ledger=self.ledger, spacing=1)
        before = self.state()
        for name, content in (("empty.ma", b""), ("binary.ma", b"FOR4\x00\x00"),
                              ("wrong.mb", self.inputs[0].read_bytes())):
            bad = self.source / name
            bad.write_bytes(content)
            copies = files(self.source)
            with self.subTest(name=name), self.assertRaises((OSError, ValueError)):
                series.append(self.store, [self.inputs[0], bad], ledger=self.ledger,
                              expected_version=0)
            self.assertEqual(self.state(), before)
            self.assertEqual(files(self.source), copies)

    def test_named_append_rejects_duplicates_aliases_and_out_of_root_paths(self):
        pin = adaptive.pack(self.inputs[:1], self.store, source_root=self.source)["catalog_sha256"]
        series.init(self.store, ledger=self.ledger, catalog_sha256=pin)
        before = self.state()
        other = self.root / "other"
        alias = scene(other, "TAKE 1/sample rig.ma", 5)
        second = self.inputs[1]
        link = self.source / "linked.ma"
        link.symlink_to(alias)
        for paths, root in (([second], None), ([second, second], self.source),
                            ([self.inputs[0]], self.source), ([link], self.source),
                            ([alias], other), ([alias], self.source)):
            with self.subTest(paths=paths, root=root), self.assertRaises((OSError, ValueError)):
                series.append(self.store, paths, ledger=self.ledger, expected_version=1,
                              source_root=root)
            self.assertEqual(self.state(), before)

    def test_interrupted_restore_never_publishes_a_partial_tree(self):
        from chimera_storage.series import reader

        series.init(self.store, ledger=self.ledger)
        series.append(self.store, self.inputs[:2], ledger=self.ledger, expected_version=0)
        write = reader._write

        def fault(path, data, row):
            if path.name == "v0002.ma":
                self.assertTrue((path.parent / "v0001.ma").is_file())
                raise OSError("disk full")
            write(path, data, row)

        with patch.object(reader, "_write", side_effect=fault), self.assertRaises(OSError):
            series.restore_all(self.store, self.out, ledger=self.ledger)
        self.assertFalse(self.out.exists())

    def test_no_checkout_on_wrong_revision_or_overlap_and_no_clobber(self):
        series.init(self.store, ledger=self.ledger)
        series.append(self.store, self.inputs[:2], ledger=self.ledger, expected_version=0)
        with self.assertRaises(ValueError):
            series.restore_all(self.store, self.out, ledger=self.ledger, expected_head="0" * 64)
        self.assertFalse(self.out.exists())
        wrong = sha256(self.inputs[0].read_bytes()).hexdigest()
        for version, digest in ((2, wrong), (0, None), (3, None)):
            with self.subTest(version=version), self.assertRaises((OSError, ValueError)):
                series.restore(self.store, self.out, ledger=self.ledger, version=version,
                               expected_sha256=digest, original_path=True)
            self.assertFalse(self.out.exists())

        for target in (self.store / "out", self.root / "ARCHIVE/out", self.ledger / "out"):
            with self.subTest(target=target), self.assertRaises((OSError, ValueError)):
                series.restore_all(self.store, target, ledger=self.ledger)
            self.assertFalse(target.exists())
        before = files(self.source)
        with self.assertRaises((OSError, ValueError)):
            series.restore_all(self.store, self.source, ledger=self.ledger)
        with self.assertRaises((OSError, ValueError)):
            series.restore(self.store, self.inputs[0], ledger=self.ledger, version=2)
        self.assertEqual(files(self.source), before)
