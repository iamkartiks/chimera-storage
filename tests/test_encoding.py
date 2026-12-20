"""Check the optimized paths against the original bytes and decision rules."""
from hashlib import shake_256
from random import Random
import unittest
from unittest.mock import patch
import zlib

from chimera_storage import cdc
from chimera_storage.adaptive import numbers, schedule
from chimera_storage.frames import Decoder, HEADER, UINT, encode
from chimera_storage.series import payload


def baseline_cut(data, minimum, maximum, mask):
    middle = min(len(data), (minimum + maximum) // 2)
    value = 0
    for i in range(minimum, len(data)):
        value = ((value << 1) + cdc.GEAR[data[i]]) & ((1 << 64) - 1)
        if value & (mask if i >= middle else 2 * mask + 1) == 0:
            return i + 1
    return len(data)


class EncodingTests(unittest.TestCase):
    def test_gear_boundaries_match_full_word(self):
        data = shake_256(b"generated CDC control").digest(65536)
        for bits in range(8, 25):
            mask = (1 << bits) - 1
            for length in (0, 1, 511, 512, 513, 9785, 65536):
                part = data[:length]
                self.assertEqual(cdc._raw_cut(part, 512, 65536, mask),
                                 baseline_cut(part, 512, 65536, mask))

    def test_preinflated_frame_uses_the_same_integrity_checks(self):
        frame, _, expected = encode([b"one", b"two", b"one"], {}, "rebuilt")
        raw = zlib.decompress(frame)
        seen = []
        decoder = Decoder(on_revision=lambda magic, refs, length: seen.append((magic, length)))
        self.assertEqual(decoder.decode_raw(raw, stored_size=len(frame)), expected)
        self.assertEqual(seen, [(b"MP02", len(frame))])
        for bad in (raw[:8], raw[:-1], raw[:-1]+bytes([raw[-1]^1])):
            with self.assertRaises(ValueError):
                Decoder().decode_raw(bad, stored_size=len(frame))

    def test_block_transform_is_invariant_to_run_length_and_spelling(self):
        rng = Random(124)
        atoms = (b"12", b"-54", b"-0", b"0.1", b"-1e+23", b"-.0", b"-4.2",
                 b"-4294967296", b"4294967295", b"4294967296", b"00.40", b"0.30000001")
        source = b" ".join(rng.choice(atoms) for _ in range(28000))
        data = (b'//Maya ASCII 2025 scene\nsetAttr ".vt[0:9]" ' + source +
                b';\r\nsetAttr ".ed[2:4]" '+source[:750]+b';\n')
        frame = zlib.decompress(encode([data], {}, "rebuilt")[0])
        with patch.object(numbers, "BLOCK", 1):
            expected = list(numbers.variants(frame))
        for block in (1024, 65536, len(data)):
            with patch.object(numbers, "BLOCK", block):
                self.assertEqual(list(numbers.variants(frame)), expected)
                for filtered in expected:
                    self.assertEqual(numbers.inverse(filtered, len(frame)), frame)

    def test_numeric_marker_streams_are_exact(self):
        frame = zlib.decompress(encode([b"A"*512], {}, "rebuilt")[0])
        filtered = next(numbers.variants(frame))
        start = numbers.META.size + HEADER.size + 2*UINT.size
        for key in (numbers.POSITIVE, b"\x04"):
            corrupt = filtered[:start] + key + filtered[start+1:]
            with self.assertRaises(ValueError):
                numbers.inverse(corrupt, len(frame))

    def test_schedule_trials_reuse_only_identical_sides(self):
        raw = b"//Maya ASCII 2025 scene\nsetAttr \".x\" 42;\n"
        keys = raw+b'setAttr ".ktv[0:1]" 1 3.4 5 6;'
        for current, parent in ((raw, None), (raw, raw+b" "), (keys, raw),
                                (raw, keys), (keys, keys), (keys, None)):
            calls = []

            def capture(path, previous):
                calls.append((path.read_bytes(), previous.read_bytes() if previous else None))
                return b"encoded"

            with patch.object(payload.codec, "patch", side_effect=capture):
                list(payload._zstd(current, parent))
            expected = [(current, parent)]
            for intern in (False, True):
                pair = (schedule.forward(current, intern=intern),
                        schedule.forward(parent, intern=intern) if parent else None)
                if pair != expected[-1]:
                    expected.append(pair)
            self.assertEqual(calls, expected)
