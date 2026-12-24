"""Adaptive choices must preserve the series format and bounded parent order."""
from hashlib import shake_256
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from chimera_storage import adaptive, series
from chimera_storage.series import ledger, payload, selection


def scene(take, value):
    shared = shake_256(b"shared").hexdigest(3072)
    variant = shake_256(bytes([take])).hexdigest(1024)
    return (f'//Maya ASCII 2025 scene\nsetAttr ".label" -type "string" "{shared}{variant}";\n'
            f'createNode animCurveTL -n "x";\nsetAttr ".ktv[0:1]" 1 {value} 2 0;\n').encode()


@unittest.skipUnless(shutil.which("zstd"), "series encoding requires zstd")
class CheckpointTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.paths = []
        for i, pair in enumerate([(0, 0), (1, 0), (0, 1), (1, 1), (0, 0), (1, 0), (0, 2), (1, 2)]):
            path = self.root / f"{i}.ma"
            path.write_bytes(scene(*pair))
            self.paths.append(path)

    def run_history(self, name, batches, spacing=8, **options):
        store, pins = self.root / name, self.root / (name + "-pins")
        info = series.init(store, ledger=pins, spacing=spacing)
        decisions = []
        for batch in batches:
            info = series.append(store, batch, ledger=pins, expected_head=info["head"],
                                 expected_version=info["versions"], **options)
            decisions.extend(info["decisions"])
        records = series.info(store, ledger=pins)["records"]
        for item, record in zip(decisions, records):
            for key in ("depth", "ancestor_bytes", "kind", "parent", "payload_bytes"):
                self.assertEqual(item[key], record[key])
        self.assertEqual(series.verify(store, ledger=pins)["verified_restores"], len(decisions))
        return decisions

    def test_independent_of_batch_boundaries_and_compatible_controls(self):
        a = self.run_history("one", [self.paths])
        b = self.run_history("many", [[p] for p in self.paths])
        self.assertEqual(a, b)
        fixed = self.run_history("fixed", [self.paths], bases="previous", checkpoints="fixed")
        self.assertEqual([r["parent"] for r in fixed], [None, 1, 2, 3, 4, 5, 6, 7])
        for auto, prior in zip(a, fixed):
            self.assertLessEqual(auto["payload_bytes"], prior["payload_bytes"])
            self.assertLessEqual(auto["bases_encoded"], 2)
        self.assertEqual(a[2]["parent"], 1)
        self.assertEqual(a[4]["reason"], "repeat")
        self.assertEqual(a[4]["payload_bytes"], 0)
        self.assertEqual(a[4]["parent"], 1)

    def test_nonadjacent_parent_skips_a_damaged_intermediate(self):
        self.run_history("a", [[p] for p in self.paths[:5]], checkpoints="fixed")
        store, pins = self.root / "a", self.root / "a-pins"
        next((store / "series").glob("v0000000002-*.bin")).write_bytes(b"corrupt")
        result = series.health(store, ledger=pins)
        self.assertEqual(result["damaged"], [2])
        self.assertIn(4, result["blocked"])
        for n in (1, 3, 5):
            self.assertNotIn(n, result["affected_versions"])
            out = series.restore(store, self.root / f"out{n}", ledger=pins, version=n)
            self.assertEqual(out.read_bytes(), self.paths[n-1].read_bytes())

    def test_mandatory_intervals_prevent_reuse_even_for_identical_inputs(self):
        paths = [self.paths[0]] * 8
        result = self.run_history("same", [paths[:2], paths[2:5], paths[5:]], spacing=3)
        self.assertEqual([r["parent"] for r in result], [None, 1, 1, None, 4, 4, None, 7])
        self.assertEqual([r["kind"] for r in result[::3]], ["full"] * 3)
        self.assertEqual(sum(r["payload_bytes"] > 0 for r in result), 3)

    def test_budget_counts_decoded_ancestors_and_restarts_at_hard_intervals(self):
        size = self.paths[0].stat().st_size
        decisions = self.run_history("budget", [[p] for p in self.paths[:6]],
                                     bases="previous", max_ancestor_bytes=size, spacing=5)
        self.assertEqual([r["reason"] for r in decisions],
                         ["interval", "previous", "replay_limit", "previous", "replay_limit", "interval"])
        for d in decisions:
            self.assertLessEqual(d["ancestor_bytes"], size)
        direct = self.run_history("direct", [self.paths], max_ancestor_bytes=0)
        self.assertTrue(all(r["parent"] is None for r in direct))

    def test_budget_can_choose_a_cheaper_ancestor(self):
        size = self.paths[0].stat().st_size
        for bases in ("auto", "all"):
            rows = self.run_history(bases, [self.paths[:2], self.paths[2:3]],
                                    bases=bases, max_ancestor_bytes=size)
            self.assertEqual(rows[-1]["parent"], 1)
            self.assertEqual(rows[-1]["ancestor_bytes"], size)

    def test_sealed_prefix_counts_toward_budget(self):
        store, pins = self.root / "old", self.root / "pins"
        pin = adaptive.pack(self.paths[:2], store, spacing=4)["catalog_sha256"]
        series.init(store, ledger=pins, catalog_sha256=pin)
        size = self.paths[0].stat().st_size
        row, = series.append(store, self.paths[2:3], expected_version=2, ledger=pins,
                             bases="previous", max_ancestor_bytes=size)["decisions"]
        self.assertEqual(row["reason"], "replay_limit")
        self.assertEqual([r["ancestor_bytes"] for r in series.info(store, ledger=pins)["records"]],
                         [0, size, 0])

    def test_invalid_policy_never_creates_receipts(self):
        store, pins = self.root / "a", self.root / "ledger"
        series.init(store, ledger=pins)
        for invalid in (dict(max_ancestor_bytes=-1), dict(max_ancestor_bytes=True),
                        dict(max_ancestor_bytes=100, checkpoints="fixed"), dict(checkpoints="bad"),
                        dict(bases="bad"), dict(strategy="bad"), dict(policy="bad"),
                        dict(max_cache_bytes=-1), dict(max_cache_bytes=True), dict(max_cache_bytes=0.1)):
            with self.assertRaises(ValueError):
                series.append(store, self.paths[:1], ledger=pins, expected_version=0, **invalid)
        self.assertEqual(len(ledger.read_pins(pins)), 1)

    def test_controlled_cost_tie_resets_and_drops_earlier_bases(self):
        store, pins = self.root / "a", self.root / "pins"
        series.init(store, ledger=pins, spacing=4)
        state = ledger.load(store, pins)
        choose = selection.Selector(state, "numeric", "auto", "all", "adaptive", None)
        full = payload.Candidate(payload.RAW, b"x" * 20)
        patch_frame = payload.Candidate(payload.PATCH, b"x" * 20)
        tiny = payload.Candidate(payload.PATCH, b"x" * 5)
        with patch.object(payload, "independent", return_value=full), \
                patch.object(payload, "dependent", side_effect=[patch_frame, tiny]):
            self.assertEqual(choose.add(b"A")[0], 0)
            parent, _, data = choose.add(b"B")
            self.assertEqual((parent, data["reason"]), (0, "full_cost"))
            # The discarded A cannot become an alias through the reset.
            self.assertEqual(choose.add(b"A")[0], 2)

    def test_exhaustive_mode_prices_all_eligible_bases(self):
        rows = self.run_history("all", [self.paths[:4]], bases="all", checkpoints="fixed")
        self.assertEqual([r["bases_encoded"] for r in rows], [0, 1, 2, 3])
        self.assertEqual(rows[-1]["parent"], 2)

    def test_auto_uses_distinct_bases_after_an_exact_repeat(self):
        a, b, changed = self.paths[:3]
        result = self.run_history("distinct", [[a, b], [b], [changed]], checkpoints="fixed")
        self.assertEqual(result[2]["kind"], "alias")
        self.assertEqual(result[3]["parent"], 1)
        self.assertEqual(result[3]["bases_encoded"], 2)

    def test_ranking_distinguishes_recent_content_from_a_costly_duplicate(self):
        one = selection.Base(1, b"a"*512, 0, 0)
        two = selection.Base(2, b"b"*512, 1, 512)
        three = selection.Base(3, one.data, 1, 512)
        self.assertEqual(selection._similar(b"c"*512, [one, two]), two)
        self.assertEqual(selection._similar(b"c"*512, [one, two, three]), one)

    def test_tiny_delta_trials_use_the_same_patch_layout(self):
        store, pins = self.root / "a", self.root / "pins"
        series.init(store, ledger=pins)
        choose = selection.Selector(ledger.load(store, pins), "numeric", "auto", "auto",
                                    "adaptive", None)
        full = payload.Candidate(payload.RAW, b"f"*1024)
        small = payload.Candidate(payload.PATCH+1, b"p"*16)
        with patch.object(payload, "independent", return_value=full), \
                patch.object(payload, "dependent", return_value=small), \
                patch.object(payload, "same_layout", return_value=small) as single:
            choose.add(b"x")
            choose.add(b"y")
            parent, _, _ = choose.add(b"z")
            single.assert_called_once_with(b"z", b"x", payload.PATCH+1)
            self.assertEqual(parent, 1)

    def test_tiny_patch_gate_fallback_and_ties(self):
        store, pins = self.root / "a", self.root / "pins"
        series.init(store, ledger=pins)
        full = payload.Candidate(payload.RAW, b"x"*1024)
        for length in (16, 17):
            choose = selection.Selector(ledger.load(store, pins), "numeric", "patch-first",
                                        "auto", "adaptive", None)
            choices = [payload.Candidate(payload.PATCH, b"p"*length),
                       payload.Candidate(0, b"c"*length)]
            with patch.object(payload, "independent", return_value=full), \
                    patch.object(payload, "dependent", side_effect=choices) as dependent:
                choose.add(b"x"*1024)
                _, selected, info = choose.add(b"x"*1023 + b"y")
                if length == 16:
                    self.assertEqual(selected, choices[0])
                    self.assertEqual(info["chunk_trials_skipped"], 1)
                    self.assertEqual(dependent.call_count, 1)
                else:
                    self.assertEqual(selected, choices[1])
                    self.assertEqual(info["chunk_trials_skipped"], 0)
                    self.assertEqual([c.args[-1] for c in dependent.call_args_list], ["patches", "chunks"])

    def test_patch_first_prices_chunks_for_reordered_blocks(self):
        blocks = [shake_256(bytes([i])).digest(256) for i in range(12)]
        a, b = b"".join(blocks), b"".join(reversed(blocks))
        self.assertTrue(selection._stable_order(a, a[:-3]+b"123"))
        self.assertFalse(selection._stable_order(a, b))
        self.assertFalse(selection._stable_order(a, b"0"*len(a)))
        self.assertFalse(selection._stable_order(b"hi", b"hi"))
        store, pins = self.root / "a", self.root / "pins"
        series.init(store, ledger=pins)
        choose = selection.Selector(ledger.load(store, pins), "numeric", "patch-first",
                                    "auto", "adaptive", None)
        full = payload.Candidate(payload.RAW, b"f"*2048)
        patch_frame = payload.Candidate(payload.PATCH, b"p"*30)
        chunks = payload.Candidate(0, b"c"*16)
        with patch.object(payload, "independent", return_value=full), \
                patch.object(payload, "dependent", side_effect=[patch_frame, chunks]):
            choose.add(a)
            _, selected, info = choose.add(b)
        self.assertEqual(info["chunk_trials_skipped"], 0)
        self.assertEqual(info["order_fallbacks"], 1)
        self.assertEqual(selected, chunks)

    def test_patch_first_defers_to_full_comparisons_in_other_policies(self):
        for i, options in enumerate((dict(checkpoints="fixed"), dict(policy="cold"), dict(bases="all"))):
            auto = self.run_history(f"auto{i}", [self.paths[:3]], **options)
            short = self.run_history(f"short{i}", [self.paths[:3]], strategy="patch-first", **options)
            for row in short:
                self.assertEqual(row.pop("chunk_trials_skipped"), 0)
                self.assertEqual(row.pop("order_fallbacks"), 0)
            self.assertEqual(auto, short)

    def test_evicted_repeats_only_replay_the_best_exact_parent(self):
        # Different save paths, identical scene bytes. With no resident
        # parents every byte comparison must read the archive again.
        for path in self.paths[1:]:
            path.write_bytes(self.paths[0].read_bytes())
        with patch.object(selection.reader, "one", wraps=selection.reader.one) as replay:
            decisions = self.run_history("repeat", [self.paths], max_cache_bytes=0)
        self.assertEqual([row["parent"] for row in decisions[1:]], [1] * 7)
        self.assertEqual([row["kind"] for row in decisions[1:]], ["alias"] * 7)
        self.assertEqual(replay.call_count, 7)

    def test_eviction_preserves_decisions_across_batches(self):
        for i, bases in enumerate(("auto", "all", "previous")):
            expected = self.run_history(f"a{i}", [self.paths], bases=bases)
            for j, budget in enumerate((0, self.paths[0].stat().st_size)):
                actual = self.run_history(f"b{i}{j}", [self.paths[:3], self.paths[3:]],
                                          bases=bases, max_cache_bytes=budget)
                self.assertEqual(actual, expected)

    def test_evicted_sealed_prefix_and_repeat(self):
        store, pins = self.root / "mixed", self.root / "pins"
        digest = adaptive.pack(self.paths[:2], store, spacing=8)["catalog_sha256"]
        series.init(store, ledger=pins, catalog_sha256=digest)
        out = series.append(store, self.paths[2:5], ledger=pins, expected_version=2, max_cache_bytes=0)
        self.assertEqual(out["decisions"][-1]["kind"], "alias")
        self.assertEqual(out["decisions"][-1]["parent"], 1)
        self.assertEqual(series.verify(store, ledger=pins)["verified_restores"], 5)

    def test_no_receipt_if_evicted_staged_parent_is_damaged(self):
        store, pins = self.root / "evicted", self.root / "pins"
        series.init(store, ledger=pins)
        original = selection.Selector.staged

        def damage(chooser, row):
            original(chooser, row)
            self.assertEqual(chooser.cached_bytes, 0)
            self.assertTrue(all(base.data is None for base in chooser.window))
            if chooser.count == 1:
                (store / "series" / row.filename(1)).write_bytes(b"damaged")

        with patch.object(selection.Selector, "staged", damage), self.assertRaises(ValueError):
            series.append(store, self.paths[:2], expected_version=0, ledger=pins, max_cache_bytes=0)
        self.assertEqual(series.info(store, ledger=pins)["versions"], 0)
