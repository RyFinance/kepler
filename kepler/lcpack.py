"""Offline, byte-exact storage for immutable TESS FITS. No network dependency.

KLC1 = magic, big-endian offset/rows/width, then a zlib stream containing
the original prefix, transposed table and suffix. Original digest is the key.
Each 32-bit word is differenced modulo 2**32 down its column before shuffling.
KLC2 uses the same header and zlib, with mixed-width delta zigzag coding.
All transforms are on integer bit patterns, including for NaNs.
"""

import hashlib
import os
import re
import stat
import struct
import tempfile
import zlib
from pathlib import Path

import numpy as np

from . import store as s

HEADER = struct.Struct(">4sIII")
MAX = 64 * 1024**2


def archive(digest):
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("Invalid FITS key")
    return s.ROOT / "lcpack" / digest[:2] / (digest + ".klc")


def encode(raw):
    if not raw.startswith(b"SIMPLE  =") or len(raw) > MAX:
        raise ValueError("Expected TESS FITS")
    offset = raw.index(b"XTENSION= 'BINTABLE")
    if offset % 2880:
        raise ValueError("Unexpected table offset")
    params = {}
    for pos in range(offset, len(raw), 80):
        name = raw[pos : pos + 8].strip()
        if name in (b"NAXIS1", b"NAXIS2"):
            params[name] = int(raw[pos + 10 : pos + 30])
        if name == b"END":
            break
    else:
        raise ValueError("Missing table header")
    start = ((pos + 80 + 2879) // 2880) * 2880
    rows, width = params[b"NAXIS2"], params[b"NAXIS1"]
    end = start + rows * width
    if width % 4 or not rows or not width or end > len(raw):
        raise ValueError("Unsupported light curve dimensions")
    payload = raw[:start] + transpose(raw[start:end], rows, width) + raw[end:]
    return HEADER.pack(b"KLC2", start, rows, width) + zlib.compress(payload, 6)


def transpose(buf, rows, width, reverse=False):
    # Align with the typical 100-byte SPOC row. A differing layout can
    # affect the compression ratio but never changes the reversible mapping.
    if width == 100:
        sizes = [8] + [4] * 9 + [8, 4] * 4 + [4, 4]
    else:
        sizes = [4] * (width // 4)
    if width > 2048 or rows > 200000:
        raise ValueError("Unsupported table dimensions")
    if reverse:
        dst = np.empty((rows, width), dtype="u1")
    else:
        src = np.frombuffer(buf, dtype="u1").reshape(rows, width)
        parts = []
    pos = 0
    for size in sizes:
        dtype = f">u{size}"
        if reverse:
            block = np.frombuffer(buf, dtype="u1", offset=pos * rows, count=size * rows)
            z = block.reshape(size, rows).T.copy().view(dtype).ravel()
            delta = (z >> 1) ^ (-(z & 1))
            col = np.cumsum(delta, dtype=f"u{size}").astype(dtype)
            dst[:, pos : pos + size] = col.view("u1").reshape(rows, size)
        else:
            col = src[:, pos : pos + size].copy().view(dtype).ravel()
            delta = np.empty_like(col)
            delta[0] = col[0]
            np.subtract(col[1:], col[:-1], out=delta[1:])
            z = ((delta << 1) ^ (-(delta >> (8 * size - 1)))).astype(dtype)
            parts.append(z.view("u1").reshape(rows, size).T.tobytes())
        pos += size
    return dst.tobytes() if reverse else b"".join(parts)


def decode(data, digest):
    magic, start, rows, width = HEADER.unpack_from(data)
    stream = zlib.decompressobj()
    raw = stream.decompress(data[HEADER.size :], MAX + 1)
    end = start + rows * width
    if (
        magic not in (b"KLC1", b"KLC2")
        or not rows
        or not width
        or width % 4
        or end > len(raw)
        or len(raw) > MAX
        or not stream.eof
        or stream.unused_data
    ):
        raise ValueError("Invalid light curve archive")
    if magic == b"KLC2":
        table = transpose(raw[start:end], rows, width, reverse=True)
    else:
        delta = (
            np.frombuffer(raw, dtype="u1", offset=start, count=rows * width)
            .reshape(width, rows)
            .T.copy()
            .view(">u4")
        )
        np.cumsum(delta, axis=0, dtype="u4", out=delta)
        table = delta.tobytes()
    original = raw[:start] + table + raw[end:]
    if hashlib.sha256(original).hexdigest() != digest:
        raise ValueError("FITS reconstruction checksum mismatch")
    return original


class DecodedPath(type(Path())):
    """Keep the private scratch directory alive while the caller holds the path."""


def open_local(digest):
    raw = decode(archive(digest).read_bytes(), digest)
    tmp = tempfile.TemporaryDirectory(prefix="read-fits-", dir=s.ROOT)
    path = DecodedPath(tmp.name) / digest
    path._scratch = tmp
    path.write_bytes(raw)
    path.chmod(0o444)
    if s.sha(path) != digest:
        raise ValueError("Scratch checksum mismatch")
    return path


def pack(digest):
    target = archive(digest)
    src = s.ROOT / digest
    if not src.exists() and target.is_file():
        decode(target.read_bytes(), digest)
        return 0
    before = src.lstat()
    if (
        not stat.S_ISREG(before.st_mode)
        or before.st_nlink != 1
        or before.st_mode & 0o222
    ):
        return 0
    raw = src.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Original FITS checksum mismatch")
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=target.parent) as folder:
            tmp = Path(folder) / "candidate"
            with tmp.open("xb") as out:
                out.write(encode(raw))
                out.flush()
                os.fsync(out.fileno())
            if tmp.stat().st_blocks >= before.st_blocks:
                return 0
            if decode(tmp.read_bytes(), digest) != raw:
                raise ValueError("Lossless comparison failed")
            tmp.chmod(0o444)
            os.link(tmp, target)
            fd = os.open(target.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    if target.is_symlink() or decode(target.read_bytes(), digest) != raw:
        raise ValueError("Archive verification failed")
    saved = (before.st_blocks - target.stat().st_blocks) * 512
    current = src.lstat()
    if saved <= 0 or (before.st_ino, before.st_ctime_ns, 1) != (
        current.st_ino,
        current.st_ctime_ns,
        current.st_nlink,
    ):
        return 0
    src.unlink()
    return saved


def upgrade(digest):
    target = archive(digest)
    before = target.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        return 0
    data = target.read_bytes()
    if not data.startswith(b"KLC1"):
        return 0
    original = decode(data, digest)
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        tmp = Path(folder) / "candidate"
        with tmp.open("xb") as out:
            out.write(encode(original))
            out.flush()
            os.fsync(out.fileno())
        benefit = (before.st_blocks - tmp.stat().st_blocks) * 512
        if benefit <= 0:
            return 0
        if decode(tmp.read_bytes(), digest) != original:
            raise ValueError("Recompression verification failed")
        tmp.chmod(0o444)
        current = target.lstat()
        if current.st_ino != before.st_ino or current.st_ctime_ns != before.st_ctime_ns:
            return 0
        tmp.replace(target)
        return benefit


def optimize(digest, *, compressor=zlib.compress):
    """Improve the compression ratio of an existing stream without changing its format."""
    target = archive(digest)
    before = target.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        return 0
    data = target.read_bytes()
    raw = decode(data, digest)
    payload = zlib.decompress(data[HEADER.size :])
    tighter = data[: HEADER.size] + compressor(payload, 6)
    if len(tighter) > before.st_blocks * 512 - 4096:
        return 0
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        tmp = Path(folder) / "candidate"
        with tmp.open("xb") as out:
            out.write(tighter)
            out.flush()
            os.fsync(out.fileno())
        saved = (before.st_blocks - tmp.stat().st_blocks) * 512
        if saved <= 0:
            return 0
        if decode(tmp.read_bytes(), digest) != raw:
            raise ValueError("Recompression checksum mismatch")
        tmp.chmod(0o444)
        current = target.lstat()
        if current.st_ino != before.st_ino or current.st_ctime_ns != before.st_ctime_ns:
            return 0
        tmp.replace(target)
        return saved
