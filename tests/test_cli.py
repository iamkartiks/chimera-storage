import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class CommandTests(unittest.TestCase):
    def test_offline_restore_in_new_processes(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)

            def cli(*args):
                result = subprocess.run([sys.executable, "-m", "chimera_storage", *args],
                                        cwd=work, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                return json.loads(result.stdout)

            expected = []
            for number in (1, 2):
                scene = work / f"{number}.ma"
                data = (b'// example\r\ncreateNode animCurveTL;\r\n' +
                        f'    setAttr ".ktv[0:0]" 1 {number};\r\n'.encode())
                scene.write_bytes(data)
                expected.append(hashlib.sha256(data).digest())
                cli("chunk", scene.name, "--chunks", "cas", "--manifest", f"{number}.json")
            cli("pack", "1.ma", "2.ma", "--output", "history.chs")
            for scene in work.glob("*.ma"):
                scene.unlink()
            stats = cli("compact", "history.chs", "--maya-keys", "--refine", "--output", "compact.chs")
            self.assertEqual(stats["verified_restores"], 2)
            self.assertEqual(cli("verify", "history.chs")["verified_restores"], 2)
            for number, digest in enumerate(expected, 1):
                cli("restore", "compact.chs", "--version", str(number), "--output", "packed.ma")
                cli("restore", f"{number}.json", "--chunks", "cas", "--output", "loose.ma")
                for name in ("packed.ma", "loose.ma"):
                    path = work / name
                    self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), digest)
                    path.unlink()
