"""Verify that the release CLI works from a checkout and from a portable zip."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from chimera_storage import __version__


class ReleaseTests(unittest.TestCase):
    def test_version(self):
        result = subprocess.run([sys.executable, "-m", "chimera_storage", "--version"],
                                capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.strip(), f"chimera-storage {__version__}")

    def test_portable_cli(self):
        builder = Path(__file__).resolve().parents[1] / "tools" / "build_zipapp.py"
        with TemporaryDirectory() as tmp:
            first, second = Path(tmp) / "one.pyz", Path(tmp) / "two.pyz"
            for path in (first, second):
                subprocess.run([sys.executable, builder, path], check=True, capture_output=True)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            with ZipFile(first) as bundle:
                self.assertIsNone(bundle.testzip())
                for entry in bundle.namelist():
                    self.assertTrue(entry == "LICENSE" or entry.endswith(".py"))
            run = subprocess.run([sys.executable, first, "--version"], cwd=tmp,
                                 capture_output=True, text=True, check=True)
            self.assertEqual(run.stdout.strip(), f"chimera-storage {__version__}")
