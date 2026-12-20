"""Build the portable Python CLI from a clean source distribution or checkout."""
import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = b'''import json
import sys

if sys.argv[1:] == ["demo"]:
    from series_demo import demo
    print(json.dumps(demo(), indent=2))
elif sys.argv[1:] == ["compare"]:
    from checkpoint_demo import demo
    print(json.dumps(demo(), indent=2))
elif sys.argv[1:] == ["recovery-demo"]:
    from recovery_demo import demo
    print(json.dumps(demo(), indent=2))
else:
    from chimera_storage.__main__ import main
    sys.exit(main())
'''


def build():
    files = {"__main__.py": LAUNCHER, "LICENSE": (ROOT / "LICENSE").read_bytes()}
    for module, example in (("series", "series"), ("checkpoint", "checkpoints"),
                            ("recovery", "recovery")):
        files[module + "_demo.py"] = (ROOT / "benchmarks" / (example + ".py")).read_bytes()
    source = ROOT / "src"
    for path in (source / "chimera_storage").rglob("*.py"):
        if path.is_symlink() or not path.is_file():
            raise ValueError("Expected a regular Python source file")
        files[path.relative_to(source).as_posix()] = path.read_bytes()
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, data in sorted(files.items()):
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED)
    return output.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new .pyz file")
    path = parser.parse_args().output
    data = build()
    with path.open("xb") as stream:
        stream.write(data)
    print(sha256(data).hexdigest(), path.name, sep="  ")


if __name__ == "__main__":
    main()
