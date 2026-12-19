from array import array
import gzip
from importlib import import_module
import io
from pathlib import Path
import random
import runpy
import tempfile
import unittest
from unittest.mock import patch
import zlib

from chimera_storage import compact, pack, restore_version, verify
from chimera_storage.compact import _expanded, _key_parts, _links, _pieces
from chimera_storage.formats.maya_ascii import maya_anchors
from chimera_storage.formats.maya_keys import _assignment, key_intervals
from chimera_storage.frames import encode


class BoundaryTests(unittest.TestCase):
    def test_gzip_even_with_normal_extension(self):
        self.assertEqual(maya_anchors(io.BytesIO(gzip.compress(b'createNode animCurveTL;\n'))), [])
        self.assertEqual(maya_anchors(io.BytesIO(b'\x1f\x8b\ncreateNode animCurveTL;\n')), [])

    def test_grammar(self):
        header = b' setAttr -s 200 ".ktv[5:6]" '
        for tail in (b'1 2;', b'1 2 3 4 5 6;', b'1 2 3 NaN;', b'1 2 3 4', b'1 2 "3 4";'):
            self.assertIsNone(_assignment(header + tail))
        data = header + b'-type "double2" -1.0 2e-4\r\n 3 +.4; // end'
        _, (a, b, c) = _assignment(data)
        self.assertEqual(data[a:b], b'-1.0 2e-4\r\n ')
        self.assertEqual(data[b:c], b'3 +.4')

    def test_key_window_excludes_all_unchanged_pairs(self):
        base = b'setAttr ".ktv[0:3]" 1 2 2 4 3 6 4 8;\n'
        objects = [b'createNode animCurveTL -n "x";\n', base,
                   base.replace(b'2 4', b'2 42'), base.replace(b'3 6', b'3 .1')]
        sequences = [[0, 1], [0, 2], [0, 3]]
        splits = key_intervals(sequences, objects)
        expanded, pieces = _expanded(sequences, objects, _key_parts(objects, splits))
        self.assertEqual([pieces[ids[2]] for ids in expanded], [b'2 4 3 6 ', b'2 42 3 6 ', b'2 4 3 .1 '])
        for old, new in zip(sequences, expanded):
            self.assertEqual(b''.join(map(objects.__getitem__, old)), b''.join(map(pieces.__getitem__, new)))
        objects[0] = b'createNode transform;\n'
        self.assertIsNone(key_intervals(sequences, objects))

    def test_ambiguous_neighbors_and_file_edges(self):
        for seqs in ([[0, 1], [0, 2]], [[0, 1], [2, 1]], [[0, 1], [1]], [[0, 1], [0]],
                     [[0, 0]], [[0, 1], [], [1, 0]]):
            self.assertFalse(_links(seqs, 3)[0])
        self.assertEqual(list(_links([[0, 1, 0, 1], [], [0, 1]], 2)), [1, 0])

    def test_join_cap(self):
        ids = array("I", [0, 1, 2])
        objects = [b'a' * 65535, b'b', b'c']
        self.assertEqual([len(p) for p in _pieces(ids, objects, _links([ids], 3))], [65536, 1])


class CompactTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.history, self.copy = self.root / "h.chs", self.root / "c.chs"

    def create(self, revisions, **opts):
        paths = []
        for i, data in enumerate(revisions):
            path = self.root / f"{i}.ma"
            path.write_bytes(data)
            paths.append(path)
        stats = pack(paths, self.history, **opts)
        for path in paths:
            path.unlink()
        return stats

    def check(self, revisions, refine=False):
        old = self.history.read_bytes()
        result = compact(self.history, self.copy, maya_keys=True, refine=refine)
        self.assertEqual(old, self.history.read_bytes())
        self.assertEqual(result["archive_bytes"], self.copy.stat().st_size)
        self.assertEqual(len(revisions), verify(self.copy)["verified_restores"])
        for i, data in enumerate(revisions):
            self.assertLessEqual(result["growth_bytes"][i], result["input_growth_bytes"][i])
            out = restore_version(self.copy, self.root / f"out-{i}", version=i + 1)
            self.assertEqual(out.read_bytes(), data)
        if not result["saved_bytes"]:
            self.assertEqual(old, self.copy.read_bytes())
        return result

    def test_exact_reuse(self):
        demo = Path(__file__).resolve().parents[1] / "benchmarks" / "demo.py"
        report = runpy.run_path(str(demo))["run"](self.root)
        self.assertEqual(report["sha256_matches_after_removing_fixtures"], 4)
        self.assertEqual(report["loose_object_counts"], [100, 120])

    def test_repeat_accounting(self):
        stats = self.create([b"AABB", b"ABACCC"], sizes=(1, 1, 1))
        row = stats["revisions"][1]
        self.assertEqual([row[k] for k in ("prior_references", "prior_bytes", "new_objects",
                                           "repeat_references", "new_payload_bytes")], [3, 3, 1, 2, 1])

    def test_sparse_history(self):
        bench = Path(__file__).resolve().parents[1] / "benchmarks" / "run.py"
        revisions = list(runpy.run_path(str(bench))["revisions"]("sparse", 5))
        self.create(revisions)
        result = self.check(revisions)
        self.assertGreater(result["saved_bytes"], 0)
        self.assertIn("maya_keys", result["trials"])

    def test_refinement_on_repeated_geometry(self):
        bench = Path(__file__).resolve().parents[1] / "benchmarks" / "run.py"
        revisions = list(runpy.run_path(str(bench))["revisions"]("duplicate", 5))
        self.create(revisions)
        result = self.check(revisions, refine=True)
        self.assertEqual(result["strategy"], "refine")
        self.assertGreater(result["saved_bytes"], 0)

    def test_empty(self):
        self.create([b'', b''])
        self.assertEqual(self.check([b'', b''])["decision"], "no_joins")

    def test_repeat_reorder_and_stored_index(self):
        randomizer = random.Random(17)
        values = [randomizer.randbytes(32) for _ in range(8)]
        data = [b"".join(values[i] for i in row) for row in
                ([0, 1, 2, 3], [0, 1, 2, 3], [2, 3, 0, 1, 4, 5], [], [2, 3, 4, 5, 4, 5])]
        self.create(data, index="stored", mode="raw", sizes=(32, 32, 32))
        self.check(data)
        self.assertEqual(zlib.decompress(self.copy.read_bytes()[16:-32])[:4], b"MP01")

    def test_late_growth_discards_entire_candidate(self):
        data = [bytes(range(150)), bytes(range(151))]
        self.create(data, mode="raw", sizes=(1, 1, 1))
        calls = 0

        def inflate_second(*args):
            nonlocal calls
            calls += 1
            frame, stats, digest = encode(*args)
            return frame + (b'x' * 500 if calls == 2 else b''), stats, digest

        with patch.object(import_module("chimera_storage.compact"), "encode", side_effect=inflate_second):
            self.assertEqual(self.check(data)["decision"], "larger_revision")
        self.assertEqual(calls, 2)
        self.assertEqual(self.history.read_bytes(), self.copy.read_bytes())

    def test_corruption_and_no_overwrite(self):
        self.create([b"abc", b"def"])
        original = self.history.read_bytes()
        with self.assertRaises(FileExistsError):
            compact(self.history, self.history)
        self.assertEqual(self.history.read_bytes(), original)
        for damaged in (original[:-1], original + b"x", original[:26] + bytes([original[26] ^ 1]) + original[27:]):
            self.history.write_bytes(damaged)
            with self.assertRaises(ValueError):
                compact(self.history, self.copy, maya_keys=True)
            self.assertFalse(self.copy.exists())
            self.assertEqual(list(self.root.glob(".chimera-*")), [])
