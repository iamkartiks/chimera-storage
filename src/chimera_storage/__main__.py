"""Command line for loose archives and compressed histories."""
import argparse
import json
from pathlib import Path
import sys
import zlib

from . import __version__, adaptive_cli, archive, compact, pack, restore, restore_version, series_cli, verify
from . import benchmark
from .archive import loose_health
from .cdc import DEFAULT_SIZES
from .formats import MODES
from .frames import INDEX_FORMATS


def main(argv=None):
    parser = argparse.ArgumentParser(prog="chimera-storage", description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    history = commands.add_parser("pack", help="pack revisions supplied oldest first")
    history.add_argument("sources", type=Path, nargs="+")
    history.add_argument("--index", choices=tuple(INDEX_FORMATS), default="rebuilt")
    history.add_argument("--output", type=Path, required=True)
    optimize = commands.add_parser("compact", help="try joining inseparable chunks in a completed history")
    optimize.add_argument("source", type=Path)
    optimize.add_argument("--output", type=Path, required=True)
    optimize.add_argument("--maya-keys", action="store_true",
                          help="also test cuts around changed Maya key intervals")
    optimize.add_argument("--refine", action="store_true",
                          help="also test finer Gear CDC within objects larger than 1 KiB")
    loose = commands.add_parser("chunk", help="store loose objects plus a JSON manifest")
    loose.add_argument("source", type=Path)
    loose.add_argument("--chunks", type=Path, required=True)
    loose.add_argument("--manifest", type=Path, required=True)
    for command in (history, loose):
        command.add_argument("--mode", choices=MODES, default="auto")
        command.add_argument("--sizes", nargs=3, type=int, default=DEFAULT_SIZES, metavar=("MIN", "AVG", "MAX"))
    rebuild = commands.add_parser("restore", help="restore to a new file")
    rebuild.add_argument("source", type=Path, help="packed history, or JSON manifest with --chunks")
    rebuild.add_argument("--output", type=Path, required=True)
    options = rebuild.add_mutually_exclusive_group()
    options.add_argument("--version", type=int, help="one-based revision in history (default latest)")
    options.add_argument("--chunks", type=Path, help="loose chunk directory")
    check = commands.add_parser("verify", help="verify every revision in a packed history")
    check.add_argument("source", type=Path)
    scan = commands.add_parser("health", help="map bad loose chunks to affected manifest positions")
    scan.add_argument("manifests", nargs="+", type=Path, help="supply in version order")
    scan.add_argument("--chunks", type=Path, required=True)

    adaptive_cli.register(commands)
    series_cli.register(commands)
    benchmark.register(commands)
    args = parser.parse_args(argv)
    try:
        if args.command == "benchmark":
            result = benchmark.run(args)
        elif args.command == "adaptive":
            result = adaptive_cli.run(args)
        elif args.command == "series":
            result = series_cli.run(args)
        elif args.command == "health":
            result = loose_health(args.manifests, args.chunks)
        elif args.command == "chunk":
            result = archive(args.source, args.chunks, args.manifest, mode=args.mode, sizes=args.sizes)
        elif args.command == "pack":
            result = pack(args.sources, args.output, mode=args.mode, sizes=args.sizes, index=args.index)
        elif args.command == "compact":
            result = compact(args.source, args.output, maya_keys=args.maya_keys, refine=args.refine)
        elif args.command == "verify":
            result = verify(args.source)
        else:
            if args.chunks is None:
                restore_version(args.source, args.output, version=args.version)
            else:
                restore(args.source, args.chunks, args.output)
            result = {"restored": True}
    except (ImportError, OSError, RuntimeError, ValueError, zlib.error) as exc:
        if args.command == "benchmark" and not isinstance(exc, benchmark.BenchmarkError):
            print("chimera-storage: benchmark failed. Check local inputs and permissions", file=sys.stderr)
            return 1
        print(f"chimera-storage: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 1 if result.get("healthy") is False else 0


if __name__ == "__main__":
    sys.exit(main())
