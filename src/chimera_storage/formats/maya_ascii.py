"""Locate Maya ASCII animation curves and typed arrays in the original byte stream."""
from typing import BinaryIO


TYPED_PAYLOADS = tuple(f'-type "{kind}"' for kind in (
    "pointArray", "polyFaces", "nurbsCurve", "nurbsSurface",
    "ngst2SkinLayerDataStorage", "dataPolyComponent",
))


def maya_anchors(stream: BinaryIO) -> list[int]:
    # Maya can save gzip data with the regular .ma extension.
    stream.seek(0)
    signature = stream.read(2)
    stream.seek(0)
    if signature == b"\x1f\x8b":
        return []
    anchors = []
    offset = 0
    for raw_line in stream:
        try:
            line = raw_line.decode("utf-8")
        except UnicodeDecodeError:
            # Legacy encodings use raw CDC across the entire file.
            return []
        command = line.lstrip()
        if (command.startswith("createNode animCurve")
                or (command.startswith("setAttr ") and ".ktv[" in line)
                or any(token in line for token in TYPED_PAYLOADS)):
            anchors.append(offset)
        offset += len(raw_line)
    return anchors
