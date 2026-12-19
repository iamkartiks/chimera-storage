"""Opt-in commands for Maya checkpoint archives. Import codecs only when invoked."""
from pathlib import Path


def register(commands):
    parser = commands.add_parser("adaptive", help="experimental Maya ASCII checkpoint archives")
    actions = parser.add_subparsers(dest="action", required=True)
    build = actions.add_parser("pack", help="archive a closed group of ordered .ma workfiles")
    build.add_argument("sources", type=Path, nargs="+", help="oldest first")
    build.add_argument("--source-root", type=Path, help="opt in to storing relative filenames")

    queue = actions.add_parser("enqueue", help="record a completed .ma save without reading its contents")
    queue.add_argument("source", type=Path)
    queue.add_argument("--source-root", type=Path, required=True)
    queue.add_argument("--ticket", type=Path, required=True)
    worker = actions.add_parser("worker", help="seal ordered tickets and verify both archive copies")
    worker.add_argument("tickets", type=Path, nargs="+", help="one immutable batch, oldest first")
    worker.add_argument("--receipt", type=Path, required=True, help="protected catalog digest file")
    for command in (build, worker):
        command.add_argument("--spacing", type=int, default=8, help="maximum revisions per group")
        command.add_argument("--policy", choices=("numeric", "cold"), default="numeric",
                             help="cold also tries XZ for base and chunk frames")

    verify = actions.add_parser("verify", help="verify all parts and versions, stopping on error")
    health = actions.add_parser("health", help="report all affected ranges of revision numbers")
    restore = actions.add_parser("restore", help="restore one verified revision")
    restore.add_argument("--version", type=int, required=True)
    restore.add_argument("--expected-sha256", help="independent SHA-256 of the requested .ma file")
    restore.add_argument("--original-path", action="store_true",
                         help="use the recorded path under a new output directory")
    batch = actions.add_parser("restore-all", help="restore all versions in a single pass")
    copy = actions.add_parser("replicate", help="create a verified, independent archive copy")
    recover = actions.add_parser("recover", help="combine intact primary and replica parts into a new archive")
    for command in (verify, health, restore, batch, copy, recover):
        command.add_argument("source", type=Path)
        check = command.add_mutually_exclusive_group(required=True)
        check.add_argument("--catalog-sha256", help="trusted digest from adaptive pack")
        check.add_argument("--receipt", type=Path, help="protected catalog digest file")
    for command in (build, worker, restore, batch, copy, recover):
        command.add_argument("--output", type=Path, required=True, help="a new destination")
    for command in (worker, recover):
        command.add_argument("--replica", type=Path, required=True)


def run(args):
    from . import adaptive
    from .adaptive import workflow

    if args.action == "enqueue":
        return workflow.enqueue(args.source, args.ticket, source_root=args.source_root)
    if args.action == "worker":
        return workflow.worker(args.tickets, args.output, replica=args.replica, receipt=args.receipt,
                               spacing=args.spacing, policy=args.policy)
    if args.action == "pack":
        return adaptive.pack(args.sources, args.output, spacing=args.spacing, policy=args.policy,
                             source_root=args.source_root)

    pin = workflow.read_pin(args.receipt) if args.receipt else args.catalog_sha256
    if args.action == "verify":
        return adaptive.verify(args.source, catalog_sha256=pin)
    if args.action == "health":
        return adaptive.health(args.source, catalog_sha256=pin)
    if args.action == "replicate":
        return adaptive.replicate(args.source, args.output, catalog_sha256=pin)
    if args.action == "recover":
        return adaptive.recover(args.source, args.replica, args.output, catalog_sha256=pin)
    if args.action == "restore-all":
        return adaptive.restore_all(args.source, args.output, catalog_sha256=pin)
    adaptive.restore(args.source, args.output, version=args.version, catalog_sha256=pin,
                     expected_sha256=args.expected_sha256, original_path=args.original_path)
    return {"restored": True}
