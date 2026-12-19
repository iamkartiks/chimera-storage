"""Generated series records. No scene data, dependency assets or Maya required."""
from hashlib import shake_256
from itertools import accumulate
import lzma
import os
import shutil
import unittest
from unittest.mock import patch
import zlib

from blake3 import blake3

from chimera_storage.adaptive import codec, numbers, schedule
from chimera_storage.frames import encode, HEADER, UINT
from chimera_storage.series import payload


HEADER_LINE = b'//Maya ASCII 2025 scene\n'


def curves(count=100):
    return [('createNode animCurveTL -n "curve%d";\nsetAttr ".ktv[0:1]" 1 %d 2 %d;\n'
             % (i, i*2, i % 7)).encode() for i in range(count)]


def mp02(refs, literals, output):
    """Deliberately noncanonical but checksummed records for negative tests."""
    header = HEADER.pack(b"MP02", len(refs), len(literals), blake3(output).digest())
    index = b"".join(UINT.pack(i) for i in refs + list(map(len, literals)))
    digests = b"".join(blake3(part).digest() for part in literals)
    return zlib.compress(header + index + b"".join(literals) + blake3(header + index + digests).digest())


class PayloadTests(unittest.TestCase):
    def test_v1_parent_boundaries_and_historical_record(self):
        parent = (b'\xef\xbb\xbf//Maya ASCII 2025 scene\r\n'
                  b'createNode transform -n "root";\r\n'
                  b'\tcreateNode animCurveTL -n "x";\r\n'
                  b'    setAttr ".ktv[0:1]" 1 -0 2 .375;\r\n'
                  b'connectAttr "x.o" "root.tx";\r\n')
        for kind in ('pointArray', 'polyFaces', 'nurbsCurve', 'nurbsSurface',
                     'ngst2SkinLayerDataStorage', 'dataPolyComponent'):
            parent += ('setAttr ".a" -type "%s" 0;\r\n' % kind).encode()
        text = shake_256(b"seed-v1").hexdigest(120000).encode()
        parent += b'setAttr ".text" -type "string" "' + text + b'";\r\n'
        anchors = [61, 94, 162, 198, 233, 269, 307, 358]
        gear = [22349, 34796, 49069, 53553, 67456, 72801, 82171,
                104142, 150911, 164900, 201413, 211521]
        self.assertEqual(list(accumulate(map(len, payload._parts(parent)))), anchors + gear + [240437])
        legacy = parent + b"\xff"
        self.assertEqual(list(accumulate(map(len, payload._parts(legacy)))), gear + [240438])
        # Embedded v1 child. Decoding must survive changes to the writer.
        blob = bytes.fromhex(
            "789cf30d3030126560606004e2a995af2dcfcfe6507aefb1e6d2439924a5c7e6da2bde34f0ef3b7165ed"
            "3b2117f56e06a83a907a662066016256206603627620e600624e20e602626e20e601625e20e603627e20"
            "160062412016026261201601623720560082e2d412c79292220525bdec92b268032bc358250543055d03"
            "0523055d533d0303036b5eaee4fcbcbcd464a8ba0abd7c2505a5a2fcfc12bd920a25a06c44c0d3699545"
            "6b3c4ef2363aad9cb52d33f4f0b28abec95f16371d7eb4c5315a650b00d70436c1")
        target = parent.replace(b'.375', b'-5.000')
        self.assertEqual(payload.decode(0, blob, parent, len(target)), target)
        with self.assertRaises(ValueError):
            payload.decode(0, blob, legacy, len(target))

    def test_alias_has_no_body_or_encoder_dependency(self):
        with patch.object(codec, "patch", side_effect=AssertionError), \
                patch.object(codec, "smallest", side_effect=AssertionError):
            for strategy in ("auto", "chunks", "patches"):
                a = payload.dependent(b"same", b"same", "numeric", strategy)
                self.assertEqual(a, payload.Candidate(payload.ALIAS, b"", 4, 0))
                self.assertEqual(payload.decode(a.tag, a.blob, b"same", 4), b"same")
        for blob, parent, size in ((b"x", b"same", 4), (b"", None, 4), (b"", b"same", 3)):
            with self.assertRaises(ValueError):
                payload.decode(payload.ALIAS, blob, parent, size)

    def test_tags_and_input_contract(self):
        expected = ["chunks"]*5 + ["full"]*8 + ["patch"]*3 + ["alias"]
        for tag, name in enumerate(expected):
            self.assertEqual(payload.kind(tag, name != "full"), name)
            with self.assertRaises(ValueError):
                payload.kind(tag, name == "full")
        for tag in (-1, 17, 255, 2.0, True, None):
            for has_parent in (False, True):
                with self.assertRaises(ValueError):
                    payload.kind(tag, has_parent)
        for size in (-1, 0, 1.0, True, payload.MAX_SOURCE + 1):
            with self.assertRaises(ValueError):
                payload.decode(0, b"anything", b"x", size)
        for bad in (b"", "x", None):
            with self.assertRaises(ValueError):
                payload.independent(bad, "numeric")
            with self.assertRaises(ValueError):
                payload.dependent(b"x", bad, "numeric", "auto")
        with self.assertRaises(ValueError):
            payload.independent(b"x", "other")
        with self.assertRaises(ValueError):
            payload.dependent(b"x", b"x", "other", "auto")
        with self.assertRaises(ValueError):
            payload.dependent(b"x", b"x", "cold", "other")

    def test_strict_literal_order_count_and_bounded_references(self):
        cases = [
            (5, encode([b"xy"], {}, "stored")[0], None, 2),
            (5, mp02([0, 1], [b"x", b"y"], b"xy"), None, 2),
            (0, mp02([1, 1], [b"x", b"y"], b"xx"), b"a", 2),  # hidden y
            (0, mp02([2, 1], [b"x", b"y"], b"yx"), b"a", 2),  # out of order
            (0, mp02([1], [b"a"], b"a"), b"a", 1),            # duplicate of parent
            (0, mp02([0, 0], [], b"12345"*2), b"12345", 5),   # oversized output
            (0, mp02([0], [], b"12345"), b"12345", 6),        # undersized output
            (0, zlib.compress(b"x"*100000), b"p", 1),
            (3, lzma.compress(b"x"*100000), b"p", 1),
        ]
        for tag, blob, parent, size in cases:
            with self.subTest(tag=tag, size=size), self.assertRaises(ValueError):
                payload.decode(tag, blob, parent, size)

    def test_temporary_patch_inputs_cleaned_on_failure(self):
        files = []

        def fail(current, previous):
            files.extend((current, previous))
            self.assertEqual(current.read_bytes(), b"child")
            self.assertEqual(previous.read_bytes(), b"parent")
            if os.name == "posix":
                self.assertEqual(current.parent.stat().st_mode & 0o077, 0)
            raise ValueError("unavailable")

        with patch.object(codec, "patch", side_effect=fail), self.assertRaisesRegex(ValueError, "unavailable"):
            payload.dependent(b"child", b"parent", "numeric", "patches")
        self.assertTrue(files)
        self.assertFalse(any(p.parent.exists() for p in files))


@unittest.skipUnless(shutil.which("zstd"), "series encoding requires zstd")
class EncodingTests(unittest.TestCase):
    def check(self, tag, blob, parent, data):
        with patch.object(codec, "patch", side_effect=AssertionError):
            self.assertEqual(payload.decode(tag, blob, parent, len(data)), data)
            for bad in (b"", blob[:-1], blob+b"x", blob[:-1]+bytes([blob[-1] ^ 1])):
                with self.subTest(tag=tag, length=len(bad)), self.assertRaises(ValueError):
                    payload.decode(tag, bad, parent, len(data))
            for size in (len(data)-1, len(data)+1):
                with self.assertRaises(ValueError):
                    payload.decode(tag, blob, parent, size)

    def test_all_mp02_envelopes(self):
        parent = HEADER_LINE + b"".join(curves(5))
        target = HEADER_LINE + b"".join(curves(8))
        for base in (None, parent):
            if base is None:
                frame = encode([target], {}, "rebuilt")[0]
            else:
                frame = encode(payload._parts(target), payload._seed(base), "rebuilt")[0]
            raw = zlib.decompress(frame)
            filtered = next(numbers.variants(raw))
            frames = [frame, codec._zstd().encode(raw), codec._zstd().encode(filtered),
                      lzma.compress(raw), lzma.compress(filtered)]
            for tag, blob in enumerate(frames, 5 if base is None else 0):
                self.check(tag, blob, base, target)

    def test_raw_lanes_and_intern_for_checkpoints_and_patches(self):
        parent = HEADER_LINE + b"".join(curves(5))
        target = parent.replace(b"1 4 2", b"1 -4.0 2")
        for base in (None, parent):
            records = list(payload._zstd(target, base))
            self.assertEqual([c.tag for c in records], [10, 11, 12] if base is None else [13, 14, 15])
            for candidate in records:
                self.check(candidate.tag, candidate.blob, base, target)
        mismatched = codec._zstd().encode(schedule.forward(target, intern=True))
        with self.assertRaises(ValueError):
            payload.decode(11, mismatched, None, len(target))

    def test_auto_measures_both_and_keeps_parent_index_local(self):
        rows = curves()
        parent = HEADER_LINE + b"".join(rows)
        reorder = HEADER_LINE + b"".join(reversed(rows))
        edit = parent.replace(b'1 64 2', b'1 75 2')
        for policy in ("cold", "numeric"):
            checkpoint = payload.independent(parent, policy)
            self.check(checkpoint.tag, checkpoint.blob, None, parent)
            for target in (reorder, edit):
                chunks, patch_record, auto = [
                    payload.dependent(target, parent, policy, strategy)
                    for strategy in ("chunks", "patches", "auto")]
                self.assertEqual(auto, min((chunks, patch_record), key=lambda x: (len(x.blob), x.tag)))
                self.assertEqual(chunks.new_chunks, int(target == edit))
                self.assertIsNone(patch_record.new_chunks)
                self.assertIsNone(patch_record.reused_bytes)
                self.check(chunks.tag, chunks.blob, parent, target)
                self.check(patch_record.tag, patch_record.blob, parent, target)
                other = HEADER_LINE + b"".join(rows[-5:])
                with self.assertRaises(ValueError):
                    payload.decode(chunks.tag, chunks.blob, other, len(target))
                self.assertEqual(payload.dependent(target, parent, policy, "chunks"), chunks)

    def test_twenty_new_literals_and_repeated_ids(self):
        rows = curves()
        parent = HEADER_LINE + b"".join(rows + [rows[1]])
        extra = [r.replace(b"curve", b"new") for r in rows[:20]]
        target = parent + b"".join(extra + [extra[0]])
        with patch.object(codec, "patch", side_effect=AssertionError):
            candidate = payload.dependent(target, parent, "numeric", "chunks")
        self.assertEqual(candidate.new_chunks, 20)
        self.assertEqual(candidate.reused_bytes, len(parent) + sum(
            len(r.splitlines(keepends=True)[1]) for r in extra + [extra[0]]))
        self.check(candidate.tag, candidate.blob, parent, target)
