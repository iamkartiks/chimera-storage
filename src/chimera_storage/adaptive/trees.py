"""Constrain recorded paths and publish a complete tree without replacing a destination."""
from contextlib import contextmanager
import ctypes
from itertools import combinations
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unicodedata


def separate(*paths):
    # Path.resolve() may retain a caller's spelling on a case-insensitive
    # volume. Include destinations that do not exist at preflight time.
    def key(path):
        return Path(unicodedata.normalize("NFC", str(Path(path).resolve())).casefold())

    for a, b in combinations(map(key, paths), 2):
        if a.is_relative_to(b) or b.is_relative_to(a):
            raise ValueError("Use separate source, archive, backup, receipt and output locations")


def check_names(names):
    """Validate before writing, including aliases on case-insensitive filesystems."""
    tree = {}
    for name in names:
        parts = name.split("/")
        if (not name.lower().endswith(".ma") or len(name.encode("utf-8")) > 4096
                or any(ch in '\\:*?"<>|' or ord(ch) < 32 for ch in name)):
            raise ValueError("Unsafe relative Maya filename")
        node = tree
        for component in parts:
            stem = component.partition(".")[0].upper()
            if (component in ("", ".", "..") or component.endswith((" ", "."))
                    or len(component.encode("utf-8")) > 255
                    or stem in {"AUX", "CON", "NUL", "PRN"}
                    or (len(stem) == 4 and stem[:3] in {"COM", "LPT"} and stem[3].isdigit())):
                raise ValueError("Unsafe relative Maya path")
            key = unicodedata.normalize("NFC", component).casefold()
            original, child = node.setdefault(key, (component, {}))
            if original != component or None in child:
                raise ValueError("Conflicting Maya paths")
            node = child
        if node:
            raise ValueError("Conflicting Maya paths")
        node[None] = True  # A file cannot also be the ancestor of another file.
    return names


def relative_names(sources, root):
    root = Path(root).absolute()
    resolved_root = root.resolve(strict=True)
    if not resolved_root.is_dir():
        raise ValueError("Expected a source directory")
    names = []
    for source in sources:
        relative = source.absolute().relative_to(root)
        if (source.resolve(strict=True) != resolved_root / relative
                or source.is_symlink() or not source.is_file()):
            raise ValueError("Expected a regular scene inside the source root")
        names.append(relative.as_posix())
    return check_names(names)


def _rename_new(source, destination):
    # POSIX rename can silently replace an empty directory created by another
    # process after preflight. Require an exclusive rename on the same volume.
    if os.name == "nt":
        os.rename(source, destination)
        return
    lib = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(source), os.fsencode(destination)
    charp = ctypes.c_char_p
    if sys.platform == "darwin" and hasattr(lib, "renamex_np"):
        lib.renamex_np.argtypes = [charp, charp, ctypes.c_uint]
        rc = lib.renamex_np(src, dst, 4)  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(lib, "renameat2"):
        lib.renameat2.argtypes = [ctypes.c_int, charp, ctypes.c_int, charp, ctypes.c_uint]
        rc = lib.renameat2(-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise OSError("Exclusive directory rename unavailable on this platform")
    if rc:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), destination)


@contextmanager
def new_tree(destination):
    """Stage beside the final location. Only a successful operation publishes."""
    destination = Path(destination)
    # Native rename takes a NUL-terminated path. Do not silently truncate a
    # Python caller's destination or create any staging directories for it.
    if b"\0" in os.fsencode(destination):
        raise ValueError("Invalid destination path")
    if os.path.lexists(destination):
        raise FileExistsError(destination)
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent, prefix=".chimera-") as tmp:
        stage = Path(tmp) / "staged"
        stage.mkdir(mode=0o700)
        yield stage
        _rename_new(stage, destination)
