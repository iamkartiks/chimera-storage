"""Offline comparisons must use isolated disposable histories and keep inputs private."""
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from chimera_storage import benchmark, series
from chimera_storage.__main__ import main


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()
        self.exact, self.review = self.root / "exact.json", self.root / "review.json"
        self.files = [self.root / f"secret animation {i}.ma" for i in (1, 2)]
        for i, p in enumerate(self.files):
            p.write_bytes(b'//Maya ASCII 2025 scene\ncreateNode transform -n "hidden%d";\n' % i)
        self.originals = [p.read_bytes() for p in self.files]
        self.manifest = self.root / "sensitive.json"

    def checked(self, *args, success=False):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = main(list(map(str, ["benchmark", "--scratch", self.scratch, *args])))
        self.assertEqual(result, 0 if success else 1, err.getvalue())
        messages = out.getvalue() + err.getvalue()
        if not success:
            self.assertFalse(out.getvalue())
            self.assertTrue(err.getvalue())
        for token in ["secret", "hidden", "sensitive", str(self.root), "Traceback",
                      *[sha256(raw).hexdigest() for raw in self.originals]]:
            self.assertNotIn(token, messages)
        self.assertFalse(list(self.scratch.iterdir()))
        return json.loads(out.getvalue()) if success else err.getvalue()

    @unittest.skipUnless(shutil.which("zstd"), "series encoding requires zstd")
    def test_history_and_manifest(self):
        self.manifest.write_text(json.dumps({"histories": [
            [p.name for p in self.files], [str(p) for p in reversed(self.files)]]}))
        report = self.checked("--manifest", self.manifest, "--report", self.exact,
                              "--review", self.review, "--max-cache-bytes", "0", success=True)
        self.assertEqual(report, json.loads(self.exact.read_text()))
        self.assertEqual(report["histories"], 2)
        self.assertEqual(report["versions"], 4)
        self.assertEqual(report["original_bytes"], 2 * sum(map(len, self.originals)))
        self.assertEqual(set(report["methods"]), {"independent", "auto", "patch-first"})
        self.assertNotIn("whole_zstd6", report)
        self.assertFalse(report["generated"])
        self.assertFalse(json.loads(self.review.read_text())["default_settings"])
        repeat = self.checked("--history", *self.files, "--history", *reversed(self.files),
                              "--spacing", 4, success=True)
        for method, row in report["methods"].items():
            self.assertEqual(row["verified_restores"], 4)
            self.assertEqual(row["archive_bytes"], repeat["methods"][method]["archive_bytes"])
        self.assertEqual([p.read_bytes() for p in self.files], self.originals)
        self.assertEqual(set(self.root.iterdir()), set(self.files + [
            self.scratch, self.manifest, self.exact, self.review]))
        contents = json.loads(self.review.read_text())
        report.update(generated="secret", extra="hidden")
        report["methods"]["auto"]["source"] = "secret"
        self.assertTrue(benchmark.review(report)["generated"] is True)
        report["generated"] = False
        self.assertEqual(contents, benchmark.review(report))
        self.assertEqual(set(contents), {
            "schema", "version", "generated", "histories", "default_settings",
            "auto_vs_independent", "patch_first_vs_auto", "patch_first_ever_larger",
            "all_restores_verified", "patch_first_skipped_any", "order_guard_triggered"})
        self.assertTrue(contents["all_restores_verified"])
        self.assertEqual(contents["histories"], "1-4")
        self.assertNotIn("secret", self.review.read_text())
        self.assertNotIn(str(self.root), self.review.read_text())

    @unittest.skipUnless(shutil.which("zstd"), "series encoding requires zstd")
    def test_portable_demo_controls(self):
        builder = Path(__file__).resolve().parents[1] / "tools" / "build_zipapp.py"
        bundle = self.root / "tool.pyz"
        subprocess.run([sys.executable, builder, bundle], check=True, capture_output=True)
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        run = subprocess.run([sys.executable, bundle, "benchmark", "--demo", "--controls",
                              "--scratch", self.scratch, "--review", self.review],
                             check=True, capture_output=True, cwd=self.root, env=env)
        self.assertFalse(list(self.scratch.iterdir()))
        report = json.loads(run.stdout)
        self.assertTrue(report["generated"])
        self.assertEqual(report["versions"], 5)
        self.assertEqual(set(report["methods"]), {"auto", "patch-first", "independent", "chunks", "patches"})
        frames = report["whole_zstd6"]
        self.assertEqual(frames["verified_decodes"], 5)
        self.assertEqual(frames["first_bytes"] + frames["later_bytes"], frames["frame_bytes"])
        for row in report["methods"].values():
            self.assertEqual(row["verified_restores"], 5)
            self.assertEqual(sum(row["records"].values()), 5)
            self.assertEqual(row["first_bytes"] + row["later_bytes"], row["archive_bytes"])
            self.assertEqual(row["payload_bytes"] + row["manifest_bytes"] + row["receipt_bytes"],
                             row["archive_bytes"])
            self.assertGreater(row["writer_peak_bytes"], 0)
        self.assertEqual(report["methods"]["independent"]["records"]["full"], 5)
        self.assertTrue(json.loads(self.review.read_text())["all_restores_verified"])

    def test_reject_inputs_and_collisions(self):
        for doc in ["{", "[]", '{"histories":[]}', '{"histories":[{}]}',
                    '{"histories":[["secret"]]}', '{"histories":[[1]]}']:
            self.manifest.write_text(doc)
            self.checked("--manifest", self.manifest, "--report", self.exact)
        self.checked("--history", *self.files, "--spacing", 1)
        self.checked("--history", *self.files, "--max-cache-bytes", -1)
        self.checked("--history", *self.files, "--review", self.review, "--report", self.review)
        self.checked("--demo", "--report", self.exact, "--review", self.files[0])
        self.checked("--history", *self.files, self.root / "secret-missing.ma")
        self.assertEqual([p.read_bytes() for p in self.files], self.originals)
        self.files[0].write_bytes(b"not a scene")
        self.checked("--history", *self.files, "--report", self.exact)
        self.assertFalse(self.exact.exists())
        self.assertFalse(self.review.exists())

    def test_repeated_histories_field_cannot_discard_inputs(self):
        groups = json.dumps([[str(p) for p in self.files]])
        self.manifest.write_text('{"histories": ' + groups + ', "histories": ' + groups + '}')
        with patch.object(benchmark, "_one", side_effect=ValueError("secret")) as worker:
            error = self.checked("--manifest", self.manifest, "--report", self.exact,
                                 "--review", self.review)
        self.assertIn("single histories field", error)
        worker.assert_not_called()
        self.assertFalse(self.exact.exists())
        self.assertFalse(self.review.exists())

    def test_worker_failure_and_mutation_publish_no_results(self):
        options = ["--history", *self.files, "--report", self.exact, "--review", self.review]
        with patch.object(benchmark, "_one", side_effect=ValueError("secret")):
            self.checked(*options)

        def change(*args):
            self.files[0].write_bytes(self.originals[0] + b"\n")
            return dict(archive_bytes=1, verified_restores=2)

        with patch.object(benchmark, "_one", side_effect=change):
            self.assertIn("Source changed", self.checked(*options))
        with patch.object(benchmark, "_one", return_value=dict(archive_bytes=1, verified_restores=1)):
            self.assertIn("Incomplete", self.checked(*options))
        self.assertFalse(self.exact.exists())
        self.assertFalse(self.review.exists())

    @unittest.skipUnless(shutil.which("zstd"), "series encoding requires zstd")
    def test_detect_checkout_mismatch_even_when_worker_count_is_correct(self):
        expected = [(len(raw), sha256(raw).hexdigest()) for raw in self.originals]
        restore = series.restore_all

        def damage(store, out, **kwargs):
            result = restore(store, out, **kwargs)
            (out / "v0001.ma").write_bytes(self.originals[1])
            return result

        cwd = Path.cwd()
        try:
            os.chdir(self.scratch)
            with patch.object(series, "restore_all", side_effect=damage):
                with self.assertRaisesRegex(ValueError, "Checkout differs"):
                    benchmark._measure(self.files, expected, "auto", 8, 0)
        finally:
            os.chdir(cwd)

    @unittest.skipUnless(shutil.which("zstd"), "series encoding requires zstd")
    def test_earlier_history_changes_while_measuring_a_later_one(self):
        other = [self.root / f"other-{i}.ma" for i in (1, 2)]
        for path, raw in zip(other, self.originals):
            path.write_bytes(raw)
        measure = benchmark._one

        def change_earlier(root, paths, *args):
            if paths == other:
                self.files[0].write_bytes(self.originals[0] + b"\n")
            return measure(root, paths, *args)

        with patch.object(benchmark, "_one", side_effect=change_earlier):
            self.assertIn("Source changed", self.checked(
                "--history", *self.files, "--history", *other,
                "--report", self.exact, "--review", self.review))
        self.assertFalse(self.exact.exists())
        self.assertFalse(self.review.exists())

    def test_preflight_includes_the_last_history(self):
        with patch.object(benchmark, "_one", side_effect=ValueError("secret")) as worker:
            self.checked("--history", *self.files, "--history", self.files[1],
                         self.root / "secret-missing.ma", "--report", self.exact)
        worker.assert_not_called()
        self.assertFalse(self.exact.exists())

    @unittest.skipUnless(shutil.which("zstd"), "series encoding requires zstd")
    def test_inaccessible_review_parent_does_not_publish_exact_results(self):
        bad = self.files[0] / "review.json"
        self.checked("--history", *self.files, "--report", self.exact, "--review", bad)
        self.assertFalse(self.exact.exists())
        self.assertFalse(bad.exists())
        self.assertEqual([p.read_bytes() for p in self.files], self.originals)

    @unittest.skipUnless(shutil.which("zstd"), "series encoding requires zstd")
    def test_failure_while_preparing_review_discards_staged_report(self):
        create = benchmark.new_output
        before = set(self.root.iterdir())

        def fail_review(path):
            if path == self.review:
                raise OSError("secret")
            return create(path)

        with patch.object(benchmark, "new_output", side_effect=fail_review) as opened:
            self.checked("--history", *self.files, "--report", self.exact, "--review", self.review)
        self.assertEqual(opened.call_count, 2)
        self.assertEqual(set(self.root.iterdir()), before)

    def test_bands_and_peak_aggregation(self):
        self.assertEqual(benchmark._band(400, 400), "equal")
        self.assertEqual(benchmark._band(399, 400), "smaller_under_1pct")
        self.assertEqual(benchmark._band(105, 100), "larger_under_10pct")
        self.assertEqual(benchmark._band(1, 4), "smaller_at_least_75pct")
        totals = {}
        for n in (4, 9, 2):
            benchmark._add(totals, dict(archive_bytes=n, max_depth=n, writer_peak_bytes=n))
        self.assertEqual(totals, dict(archive_bytes=15, max_depth=9, writer_peak_bytes=9))
