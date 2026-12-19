"""Optional adapter for a pipeline's successful version-up event. No startup hooks."""
from pathlib import Path
import subprocess


def queue_previous(previous, current, *, source_root, ticket, command, submit=subprocess.Popen):
    """Queue only the closed version. The caller owns the returned job and its exit status."""
    from maya import cmds

    active = cmds.file(query=True, sceneName=True)
    if not active or not Path(active).is_file() or not Path(active).samefile(current):
        raise ValueError("The expected new version is not the active saved scene")
    root = Path(source_root).resolve(strict=True)
    previous = Path(previous)
    if (previous.suffix.lower() != ".ma" or previous.is_symlink()
            or not previous.is_file() or previous.samefile(active)):
        raise ValueError("Expected a closed, distinct Maya ASCII version")
    previous = previous.resolve(strict=True)
    previous.relative_to(root)
    Path(active).resolve(strict=True).relative_to(root)
    if not isinstance(command, (tuple, list)) or not command or not Path(command[0]).is_absolute():
        raise ValueError("Use an absolute command supplied by your pipeline")
    return submit([*map(str, command), "adaptive", "enqueue", str(previous),
                   "--source-root", str(root), "--ticket", str(Path(ticket).absolute())])
