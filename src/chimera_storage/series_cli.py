"""Commands for appendable Maya series. Keep optional codecs out of CLI startup."""
from pathlib import Path


def register(commands):
    parser = commands.add_parser("series", help="experimental appendable Maya ASCII histories")
    actions = parser.add_subparsers(dest="action", required=True)
    init = actions.add_parser("init", help="start a series or extend a sealed adaptive archive")
    init.add_argument("--spacing", type=int, help="maximum checkpoint interval (default 8 or inherited)")
    init.add_argument("--named", action="store_true", default=None,
                      help="keep relative filenames (inherited for a sealed prefix)")
    anchor = init.add_mutually_exclusive_group()
    anchor.add_argument("--catalog-sha256", help="trusted digest from adaptive pack")
    anchor.add_argument("--receipt", type=Path, help="existing adaptive worker receipt")
    append = actions.add_parser("append", help="add one or more completed saves atomically")
    append.add_argument("--expected-version", type=int, required=True,
                        help="current committed count, zero for a fresh series")
    append.add_argument("--policy", choices=("numeric", "cold"), default="numeric")
    append.add_argument("--strategy", choices=("auto", "chunks", "patches", "patch-first"), default="auto",
                        help="patch-first can skip chunk trials for tiny numeric patches")
    append.add_argument("--bases", choices=("auto", "previous", "all"), default="auto",
                        help="search verified parents in the current checkpoint")
    append.add_argument("--checkpoints", choices=("adaptive", "fixed"), default="adaptive",
                        help="allow early independent saves, or use only fixed boundaries")
    append.add_argument("--max-ancestor-bytes", type=int,
                        help="limit decoded prior scene bytes for each new checkout")
    append.add_argument("--max-cache-bytes", type=int,
                        help="retained candidate scene bytes (default 64 MiB, zero replays from storage)")
    mode = append.add_mutually_exclusive_group()
    mode.add_argument("--source-root", type=Path, help="required for named scenes")
    mode.add_argument("--tickets", action="store_true", help="inputs are adaptive enqueue tickets")
    append.add_argument("--replica", type=Path, help="update this existing series replica too")

    info = actions.add_parser("info", help="list versions, parents and logical costs")
    verify = actions.add_parser("verify", help="replay the committed history")
    health = actions.add_parser("health", help="report unreadable revisions and affected descendants")
    restore = actions.add_parser("restore", help="check out one version")
    restore.add_argument("--version", type=int, required=True)
    restore.add_argument("--original-path", action="store_true", help="create a new tree with the recorded path")
    restore.add_argument("--expected-sha256", help="check the requested scene digest")
    all_files = actions.add_parser("restore-all", help="check out all versions to a new tree")
    replicate = actions.add_parser("replicate", help="copy and verify the committed archive")
    recover = actions.add_parser("recover", help="combine verified records from two copies")
    recover.add_argument("--replica", type=Path, required=True)
    for command in (init, append, info, verify, health, restore, all_files, replicate, recover):
        command.add_argument("directory", type=Path, help="series archive directory")
        command.add_argument("--ledger", type=Path, required=True, help="protected external receipt directory")
        if command != init:
            command.add_argument("--expected-head", help="require this independently retained head SHA-256")
        if command in (restore, all_files, replicate, recover):
            command.add_argument("--output", type=Path, required=True, help="a new destination")
    append.add_argument("sources", type=Path, nargs="+", help="ordered scenes or save tickets")


def run(args):
    from . import series
    from .adaptive.workflow import read_pin

    src = args.directory
    if args.action == "init":
        pin = read_pin(args.receipt) if args.receipt else args.catalog_sha256
        return series.init(src, ledger=args.ledger, catalog_sha256=pin,
                           spacing=args.spacing, named=args.named)
    check = dict(ledger=args.ledger, expected_head=args.expected_head)
    if args.action == "append":
        if args.max_cache_bytes is not None:
            check["max_cache_bytes"] = args.max_cache_bytes
        return series.append(src, args.sources, expected_version=args.expected_version,
                             replica=args.replica, source_root=args.source_root,
                             bases=args.bases, checkpoints=args.checkpoints,
                             max_ancestor_bytes=args.max_ancestor_bytes,
                             tickets=args.tickets, policy=args.policy, strategy=args.strategy, **check)
    if args.action == "info":
        return series.info(src, **check)
    if args.action == "health":
        return series.health(src, **check)
    if args.action == "verify":
        return series.verify(src, **check)
    if args.action == "replicate":
        return series.replicate(src, args.output, **check)
    if args.action == "recover":
        return series.recover(src, args.replica, args.output, **check)
    if args.action == "restore-all":
        return series.restore_all(src, args.output, **check)
    series.restore(src, args.output, version=args.version, expected_sha256=args.expected_sha256,
                   original_path=args.original_path, **check)
    return dict(restored=True, version=args.version)
