import io
import json
from pathlib import Path
import tempfile
import unittest
import zlib

from chimera_storage import archive, pack, restore, restore_version, verify
from chimera_storage.archive import loose_health
from chimera_storage.cdc import iter_payloads
from chimera_storage.formats import boundaries
from chimera_storage.frames import Decoder, encode


class ChunkTests(unittest.TestCase):
    def test_anchors_use_source_byte_offsets(self):
        comment = '// très court\r\n'.encode()
        node = b'createNode animCurveTL -n "move";\r\n'
        keys = b'    setAttr ".ktv[0:1]" 1 2 3 4;\r\n'
        typed = b'setAttr ".points" -type "pointArray" 0;\n'
        stream = io.BytesIO(comment + node + keys + typed)
        anchors = boundaries(stream, Path("test.MA"), "auto")
        self.assertEqual(list(iter_payloads(stream, (4096, 16384, 65536), anchors)),
                         [comment, node, keys, typed])

    def test_raw_and_fallback(self):
        data = b'createNode animCurveTU;\n\xff' * 256
        for name, mode in (("a.ma", "auto"), ("a.ma", "raw"), ("a.bin", "auto")):
            self.assertEqual(boundaries(io.BytesIO(data), Path(name), mode), [])
        with self.assertRaises(ValueError):
            boundaries(io.BytesIO(data), Path("a.mb"), "maya")
        parts = list(iter_payloads(io.BytesIO(data), (128, 256, 512)))
        self.assertTrue(all(128 <= len(block) <= 512 for block in parts[:-1]))
        self.assertEqual(b"".join(parts), data)

    def test_invalid_sizes(self):
        for sizes in ((0, 1, 2), (2, 1, 2), (1, 3, 2)):
            with self.assertRaises(ValueError):
                list(iter_payloads(io.BytesIO(b"abc"), sizes))


class StorageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / "input.ma"
        self.source.write_bytes(b'// test\r\ncreateNode animCurveTU;\r\n')
        self.objects = self.root / "objects"
        self.recipe = self.root / "recipe.json"
        self.history = self.root / "revisions.chs"
        self.output = self.root / "output.ma"

    def test_loose_reuse_and_legacy_recipe(self):
        original = self.source.read_bytes()
        stats = archive(self.source, self.objects, self.recipe)
        self.assertEqual(stats["new_chunk_bytes"], len(original))
        self.assertEqual(stats["manifest_bytes"], self.recipe.stat().st_size)
        again = archive(self.source, self.objects, self.recipe)
        self.assertEqual(again["archive_growth_bytes"], 0)
        recipe = json.loads(self.recipe.read_text())
        self.assertNotIn(self.source.name, self.recipe.read_text())
        recipe.pop("format")
        recipe["filename"] = "ignored.ma"
        self.recipe.write_text(json.dumps(recipe))
        self.source.unlink()
        restore(self.recipe, self.objects, self.output)
        self.assertEqual(self.output.read_bytes(), original)

    def test_loose_shared_objects(self):
        archive(self.source, self.objects, self.recipe)
        changed = b"// changed\n"
        self.source.write_bytes(changed + b'createNode animCurveTU;\r\n')
        second = self.root / "second.json"
        stats = archive(self.source, self.objects, second)
        self.assertEqual(stats["new_chunk_bytes"], len(changed))
        restore(second, self.objects, self.output)
        self.assertEqual(self.output.read_bytes(), self.source.read_bytes())

    def test_health_maps_bad_shared_objects_and_manifest_errors(self):
        archive(self.source, self.objects, self.recipe)
        second = self.root / "other.json"
        self.source.write_bytes(b"// other\n")
        archive(self.source, self.objects, second)
        cases = [self.recipe, second, self.recipe]
        self.assertTrue(loose_health(cases, self.objects)["healthy"])
        a, b = [c["content_hash"] for c in json.loads(self.recipe.read_text())["chunks"]]
        (self.objects / a).unlink()
        (self.objects / b).write_bytes(b"x")
        report = loose_health(cases, self.objects)
        self.assertEqual(report["affected_versions"], [1, 3])
        self.assertEqual(report["failed_objects"], {a: [1, 3], b: [1, 3]})
        second.write_text("{")
        self.assertEqual(loose_health(cases, self.objects)["invalid_manifests"], [2])

    def test_corrupt_and_missing_chunk(self):
        archive(self.source, self.objects, self.recipe)
        obj = self.objects / json.loads(self.recipe.read_text())["chunks"][-1]["content_hash"]
        obj.write_bytes(b"!" * obj.stat().st_size)
        with self.assertRaises(ValueError):
            restore(self.recipe, self.objects, self.output)
        with self.assertRaises(ValueError):
            archive(self.source, self.objects, self.recipe)
        self.assertFalse(self.output.exists())
        obj.unlink()
        with self.assertRaises(FileNotFoundError):
            restore(self.recipe, self.objects, self.output)
        self.assertFalse(self.output.exists())
        self.assertEqual(list(self.root.glob(".chimera-*")), [])

    def test_invalid_recipe(self):
        archive(self.source, self.objects, self.recipe)
        valid = self.recipe.read_text()
        for key, value in (("offset", 12), ("size", -1), ("content_hash", "../input.ma"),
                           ("whole_file_hash", "0" * 64), ("total_size", 7), ("format", 99)):
            recipe = json.loads(valid)
            target = recipe["chunks"][0] if key in recipe["chunks"][0] else recipe
            target[key] = value
            self.recipe.write_text(json.dumps(recipe))
            with self.assertRaises(ValueError):
                restore(self.recipe, self.objects, self.output)
            self.assertFalse(self.output.exists())

    def test_empty_input(self):
        self.source.write_bytes(b"")
        archive(self.source, self.objects, self.recipe)
        restore(self.recipe, self.objects, self.output)
        self.assertEqual(self.output.read_bytes(), b"")
        for policy in ("stored", "rebuilt"):
            history = self.root / policy
            pack([self.source], history, index=policy)
            self.assertEqual(restore_version(history, self.root / (policy + ".ma")).read_bytes(), b"")

    def test_history_reuses_prior_revisions(self):
        second = self.root / "second.ma"
        second.write_bytes(b'createNode animCurveTU;\r\n// extra\n')
        for policy in ("stored", "rebuilt"):
            history = self.root / policy
            result = pack([self.source, second, self.source], history, index=policy)
            self.assertEqual(result["unique_chunks"], 3)
            self.assertEqual(result["archive_bytes"], history.stat().st_size)
            self.assertEqual(sum(r["growth_bytes"] for r in result["revisions"]), history.stat().st_size)
            self.assertTrue(result["verified_index"])
            self.assertEqual(verify(history), {"verified_restores": 3, "unique_chunks": 3})
            output = self.root / (policy + ".ma")
            self.assertEqual(restore_version(history, output).read_bytes(), self.source.read_bytes())

    def test_invalid_revision_and_damaged_history(self):
        pack([self.source, self.source], self.history)
        for number in (0, -1, 3):
            with self.assertRaises(ValueError):
                restore_version(self.history, self.output, version=number)
        good = self.history.read_bytes()
        for damaged in (b"", good[:12], good[:-1], good + b"extra",
                        good[:23] + bytes([good[23] ^ 1]) + good[24:]):
            self.history.write_bytes(damaged)
            with self.assertRaises(ValueError):
                verify(self.history)
            with self.assertRaises(ValueError):
                restore_version(self.history, self.output)
            self.assertFalse(self.output.exists())
        self.history.write_bytes(good[:-1])
        restore_version(self.history, self.output, version=1)
        self.assertEqual(self.output.read_bytes(), self.source.read_bytes())

    def test_no_overwrite_or_partial_output(self):
        with self.assertRaises(FileNotFoundError):
            pack([self.source, self.root / "missing"], self.history)
        self.assertFalse(self.history.exists())
        pack([self.source], self.history)
        archive(self.source, self.objects, self.recipe)
        self.output.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            restore_version(self.history, self.output)
        with self.assertRaises(FileExistsError):
            restore(self.recipe, self.objects, self.output)
        with self.assertRaises(FileExistsError):
            pack([self.source], self.output)
        self.assertEqual(self.output.read_bytes(), b"keep")

    def test_inner_frame_tampering(self):
        for policy in ("stored", "rebuilt"):
            frame, _, _ = encode([b"abc", b"def"], {}, policy)
            for position in (-1, 12, 44):
                raw = bytearray(zlib.decompress(frame))
                raw[position] ^= 128
                decoder = Decoder()
                with self.assertRaises(ValueError):
                    decoder.decode(zlib.compress(raw))
                self.assertEqual(decoder.index, {})
                self.assertEqual(decoder.objects, [])
