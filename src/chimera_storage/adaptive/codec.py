"""Codec selection for one adaptive record. Only patch encoding uses the CLI."""
import ctypes as c
from ctypes.util import find_library
from functools import lru_cache
import lzma
import os
import subprocess
import sys
import zlib

from ..frames import HEADER
from . import numbers
from .catalog import MAX_SOURCE

MAX_FRAME = 512 * 1024**2
METHODS = ("zlib", "zstd", "numeric_zstd", "xz", "numeric_xz")


def _library():
    candidates = (find_library("zstd"), "libzstd.so.1", "libzstd.dylib", "libzstd.dll")
    if sys.platform == "darwin":
        # System Python on Apple silicon can omit Homebrew's library directory.
        candidates += ("/opt/homebrew/lib/libzstd.dylib", "/usr/local/lib/libzstd.dylib")
    for name in candidates:
        if name:
            try:
                return c.CDLL(name)
            except OSError:
                pass
    raise RuntimeError("A shared libzstd is required (tested with 1.5.7)")


class _Zstd:
    """Bind only stable one-shot libzstd functions. No state shared across records."""

    def __init__(self):
        lib = _library()

        def bind(name, result, *args):
            try:
                function = getattr(lib, "ZSTD_" + name)
            except AttributeError as exc:
                raise RuntimeError("Upgrade libzstd (tested with 1.5.7)") from exc
            function.argtypes = args
            function.restype = result
            return function

        ptr, size = c.c_void_p, c.c_size_t
        self.is_error = bind("isError", c.c_uint, size)
        self.error_name = bind("getErrorName", c.c_char_p, size)
        self.bound = bind("compressBound", size, size)
        self.create = bind("createCCtx", ptr)
        self.free = bind("freeCCtx", size, ptr)
        self.parameter = bind("CCtx_setParameter", size, ptr, c.c_int, c.c_int)
        self.compress2 = bind("compress2", size, ptr, ptr, size, ptr, size)
        self.frame_size = bind("findFrameCompressedSize", size, ptr, size)
        self.content_size = bind("getFrameContentSize", c.c_ulonglong, ptr, size)
        self.create_decoder = bind("createDCtx", ptr)
        self.free_decoder = bind("freeDCtx", size, ptr)
        self.prefix = bind("DCtx_refPrefix", size, ptr, ptr, size)
        self.decompress = bind("decompressDCtx", size, ptr, ptr, size, ptr, size)

    def check(self, result):
        if self.is_error(result):
            raise ValueError("Zstandard " + self.error_name(result).decode())
        return result

    def encode(self, data):
        ctx = self.create()
        if not ctx:
            raise MemoryError("Cannot allocate Zstandard context")
        try:
            self.check(self.parameter(ctx, 100, 6))  # ZSTD_c_compressionLevel
            self.check(self.parameter(ctx, 201, 1))  # ZSTD_c_checksumFlag
            buf = c.create_string_buffer(self.check(self.bound(len(data))))
            n = self.check(self.compress2(ctx, buf, len(buf), data, len(data)))
            return buf[:n]
        finally:
            self.free(ctx)

    def decode(self, data, prefix=None, *, limit=MAX_FRAME):
        if len(data) < 5 or data[:4] != b"\x28\xb5\x2f\xfd" or not data[4] & 4:
            raise ValueError("Expected a checksummed Zstandard frame")
        if self.check(self.frame_size(data, len(data))) != len(data):
            raise ValueError("Trailing Zstandard data")
        size = self.content_size(data, len(data))
        # UNKNOWN and ERROR are both huge unsigned sentinel values.
        if not 0 < size <= limit:
            raise ValueError("Invalid or unsupported Zstandard content size")
        ctx = self.create_decoder()
        if not ctx:
            raise MemoryError("Cannot allocate Zstandard decoder")
        try:
            if prefix is not None:
                self.check(self.prefix(ctx, prefix, len(prefix)))
            buf = c.create_string_buffer(size)
            if self.check(self.decompress(ctx, buf, size, data, len(data))) != size:
                raise ValueError("Zstandard content size mismatch")
            return buf.raw
        finally:
            self.free_decoder(ctx)


@lru_cache(maxsize=1)
def _zstd():
    return _Zstd()


def _inflate(frame):
    inflater = zlib.decompressobj()
    try:
        raw = inflater.decompress(frame, MAX_FRAME + 1)
    except zlib.error as exc:
        raise ValueError("Invalid zlib frame") from exc
    if not HEADER.size <= len(raw) <= MAX_FRAME or not inflater.eof or inflater.unused_data:
        raise ValueError("Invalid or oversized zlib frame")
    return raw


def _unxz(data):
    try:
        dec = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=32 * 1024**2)
        raw = dec.decompress(data, max_length=MAX_FRAME + 1)
    except lzma.LZMAError as exc:
        raise ValueError("Invalid XZ stream") from exc
    if not dec.eof or dec.unused_data or not HEADER.size <= len(raw) <= MAX_FRAME:
        raise ValueError("Truncated, trailing or oversized XZ stream")
    return raw


def unpack(tag, data):
    method = METHODS[tag]
    if method == "zlib":
        _inflate(data)
        return data
    raw = _unxz(data) if method.endswith("xz") else _zstd().decode(data)
    if method.startswith("numeric_"):
        raw = numbers.inverse(raw, limit=MAX_FRAME)
    # Preserve the released decoder's index, BLAKE3 and whole-file checks.
    return zlib.compress(raw, 0)


def _choices(frame, cold):
    raw = _inflate(frame)
    yield "zlib", frame
    yield "zstd", _zstd().encode(raw)
    if cold:
        yield "xz", lzma.compress(raw, preset=6)
    for filtered in numbers.variants(raw):
        if len(filtered) <= MAX_FRAME:
            yield "numeric_zstd", _zstd().encode(filtered)
            if cold:
                yield "numeric_xz", lzma.compress(filtered, preset=6)
        del filtered


def smallest(frame, policy):
    method, payload = min(_choices(frame, policy == "cold"), key=lambda pair: len(pair[1]))
    return METHODS.index(method), payload


def patch(source, previous):
    args = ["zstd", "-q", "--single-thread", "-c", "-6"]
    if previous is not None:
        args.append("--patch-from=" + str(previous.resolve()))
    args.append(str(source.resolve()))
    env = {k: v for k, v in os.environ.items() if k not in ("ZSTD_CLEVEL", "ZSTD_NBTHREADS")}
    try:
        return subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=env).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ValueError("Patch encoding needs zstd with --patch-from support on PATH") from exc


def unpatch(frame, prefix):
    return _zstd().decode(frame, prefix, limit=MAX_SOURCE)
