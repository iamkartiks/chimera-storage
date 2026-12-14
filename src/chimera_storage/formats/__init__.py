"""Format adapters only suggest offsets. They never rewrite a workfile."""
from pathlib import Path
from typing import BinaryIO

from .maya_ascii import maya_anchors

MODES = ("auto", "raw", "maya")


def boundaries(stream: BinaryIO, path: Path, mode: str) -> list[int]:
    if mode not in MODES:
        raise ValueError(f"Unknown boundary mode: {mode}")
    if mode == "raw":
        return []
    if path.suffix.lower() != ".ma":
        if mode == "maya":
            raise ValueError("Maya mode requires an ASCII .ma file")
        return []
    return maya_anchors(stream)
