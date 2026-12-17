"""Command line for loose archives and compressed histories."""
import argparse
import json
from pathlib import Path
import sys
import zlib

from . import archive, compact, pack, restore, restore_version, verify
from .cdc import DEFAULT_SIZES
from .formats import MODES
from .frames import INDEX_FORMATS


def main(argv=None):
    parser = argparse.ArgumentParser(prog="chimera-storage", description=__doc__)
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

    adaptive = commands.add_parser("adaptive", help="experimental Maya ASCII checkpoint archives")
    actions = adaptive.add_subparsers(dest="action", required=True)
    build = actions.add_parser("pack", help="choose chunks or patches per group of closed Maya revisions")
    build.add_argument("sources", type=Path, nargs="+", help="ordered .ma files, oldest first")
    build.add_argument("--output", type=Path, required=True, help="new archive directory")
    build.add_argument("--spacing", type=int, default=8, help="maximum revisions per group")
    build.add_argument("--policy", choices=("numeric", "cold"), default="numeric",
                       help="cold also tries XZ for base and chunk frames")
    inspect = actions.add_parser("verify", help="verify all adaptive parts and versions")
    extract = actions.add_parser("restore", help="restore one verified revision")
    for action in (inspect, extract):
        action.add_argument("source", type=Path)
        action.add_argument("--catalog-sha256", required=True, help="trusted digest from adaptive pack")
    extract.add_argument("--version", type=int, required=True)
    extract.add_argument("--output", type=Path, required=True)
    extract.add_argument("--expected-sha256", help="independent SHA-256 of the requested .ma file")

    args = parser.parse_args(argv)
    try:
        if args.command == "adaptive":
            from . import adaptive as checkpoints
            if args.action == "pack":
                result = checkpoints.pack(args.sources, args.output, spacing=args.spacing, policy=args.policy)
            elif args.action == "verify":
                result = checkpoints.verify(args.source, catalog_sha256=args.catalog_sha256)
            else:
                checkpoints.restore(args.source, args.output, version=args.version,
                                    catalog_sha256=args.catalog_sha256, expected_sha256=args.expected_sha256)
                result = {"restored": True}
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
        print(f"chimera-storage: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
