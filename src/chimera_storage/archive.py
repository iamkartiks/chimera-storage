"""Loose BLAKE3 objects and an ordered JSON manifest per revision."""
import json
import re
import stat
from pathlib import Path

from blake3 import blake3

from .cdc import DEFAULT_SIZES
from .files import new_output, payloads


def _put(path: Path, data: bytes) -> bool:
    try:
        with new_output(path) as staged:
            staged.write(data)
    except FileExistsError:
        if path.is_symlink() or path.read_bytes() != data:
            raise ValueError(f"Conflicting archive entry: {path}")
        return False
    return True


def archive(source, chunks, manifest, *, mode="auto", sizes=DEFAULT_SIZES) -> dict:
    """Store one revision. Repeating a successful request adds zero bytes."""
    source, chunks, manifest = map(Path, (source, chunks, manifest))
    if (chunks.resolve() in manifest.resolve().parents or chunks.resolve() == manifest.resolve()
            or source.resolve() == manifest.resolve() or chunks.resolve() in source.resolve().parents):
        raise ValueError("Keep inputs and manifests separate from chunk objects")
    entries = []
    whole = blake3()
    offset = added = 0
    for data in payloads(source, mode, sizes):
        digest = blake3(data).hexdigest()
        if _put(chunks / digest, data):
            added += len(data)
        entries.append({"offset": offset, "size": len(data), "content_hash": digest})
        whole.update(data)
        offset += len(data)
    recipe = {"format": 1, "total_size": offset, "whole_file_hash": whole.hexdigest(),
              "chunks": entries}
    encoded = json.dumps(recipe, separators=(",", ":")).encode()
    new_manifest = _put(manifest, encoded)
    return {"source_bytes": offset, "chunk_count": len(entries), "new_chunk_bytes": added,
            "manifest_bytes": len(encoded), "archive_growth_bytes": added + len(encoded) * new_manifest}


def _is_digest(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) is not None


def _recipe(manifest):
    if not stat.S_ISREG(manifest.lstat().st_mode):
        raise ValueError("Expected a regular manifest")
    recipe = json.loads(manifest.read_text(encoding="utf-8"))
    if (not isinstance(recipe, dict) or type(recipe.get("format", 1)) is not int
            or recipe.get("format", 1) != 1
            or not _is_digest(recipe.get("whole_file_hash"))
            or type(recipe.get("total_size")) is not int or recipe["total_size"] < 0
            or not isinstance(recipe.get("chunks"), list) or not recipe["chunks"]):
        raise ValueError("Invalid manifest")
    offset = 0
    for entry in recipe["chunks"]:
        if (not isinstance(entry, dict) or not _is_digest(entry.get("content_hash"))
                or type(entry.get("offset")) is not int or entry["offset"] != offset
                or type(entry.get("size")) is not int or entry["size"] < 0):
            raise ValueError(f"Invalid chunk metadata at offset {offset}")
        if entry["size"] == 0 and (recipe["total_size"] or len(recipe["chunks"]) != 1):
            raise ValueError("Unexpected empty chunk")
        offset += entry["size"]
    if offset != recipe["total_size"]:
        raise ValueError("Invalid manifest size")
    return recipe


def _object(chunks, entry):
    digest = entry["content_hash"]
    path = chunks / digest
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != entry["size"]:
        raise ValueError("Expected a regular chunk object of the recorded size")
    data = path.read_bytes()
    if len(data) != entry["size"] or blake3(data).hexdigest() != digest:
        raise ValueError(f"Chunk verification failed at offset {entry['offset']}")
    return data


def loose_health(manifests, chunks):
    """Map failed object checks to all affected one-based manifest positions."""
    affected, failed, invalid = [], {}, []
    chunks = Path(chunks)
    count = 0
    for count, path in enumerate(manifests, 1):
        try:
            recipe = _recipe(Path(path))
        except (OSError, ValueError):
            invalid.append(count)
            affected.append(count)
            continue
        whole = blake3()
        bad = set()
        for entry in recipe["chunks"]:
            try:
                whole.update(_object(chunks, entry))
            except (OSError, ValueError):
                bad.add(entry["content_hash"])
        for digest in sorted(bad):
            failed.setdefault(digest, []).append(count)
        if bad or whole.hexdigest() != recipe["whole_file_hash"]:
            affected.append(count)
            if not bad:
                invalid.append(count)
    if not count:
        raise ValueError("Supply at least one manifest")
    return dict(healthy=not affected, versions=count, affected_versions=affected,
                failed_objects=failed, invalid_manifests=invalid)


def restore(manifest, chunks, output) -> Path:
    """Verify an ordered recipe without trusting any embedded filename."""
    manifest, chunks, output = map(Path, (manifest, chunks, output))
    if chunks.resolve() in output.resolve().parents or output.resolve() == manifest.resolve():
        raise ValueError("Choose a separate output path")
    recipe = _recipe(manifest)
    with new_output(output) as temp:
        whole = blake3()
        for entry in recipe["chunks"]:
            data = _object(chunks, entry)
            temp.write(data)
            whole.update(data)
        if whole.hexdigest() != recipe["whole_file_hash"]:
            raise ValueError("Restored bytes differ from the manifest")
    return output
