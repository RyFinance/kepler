"""Lossless macOS filesystem compression for immutable, checksummed TESS files."""

import fcntl
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import store as s

COMPRESSED = getattr(stat, "UF_COMPRESSED", 0x20)


def size(info):
    # APFS exposes the uncompressed byte length even after space is reclaimed.
    if getattr(info, "st_flags", 0) & COMPRESSED:
        return min(info.st_size, info.st_blocks * 512)
    return info.st_size


def compress(path, digest):
    """Replace a blob atomically only if both copies verify and disk use falls."""
    if sys.platform != "darwin" or not re.fullmatch("[0-9a-f]{64}", digest):
        return 0
    before = path.lstat()
    if (
        not stat.S_ISREG(before.st_mode)
        or before.st_nlink != 1
        or before.st_flags & COMPRESSED
        or before.st_size < 256 * 1024
        or before.st_mode & 0o222
    ):
        return 0
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".compress-") as tmp:
        target = Path(tmp) / "copy"
        subprocess.run(
            ["/usr/bin/ditto", "--hfsCompression", str(path), str(target)],
            check=True,
            timeout=45,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        after = target.stat()
        saving = (before.st_blocks - after.st_blocks) * 512
        if saving <= 0 or not after.st_flags & COMPRESSED:
            return 0
        if (
            before.st_size != after.st_size
            or before.st_mode != after.st_mode
            or s.sha(target) != digest
            or s.sha(path) != digest
        ):
            raise ValueError("File verification failed. Original retained.")
        current = path.lstat()
        if (current.st_ino, current.st_mtime_ns) != (before.st_ino, before.st_mtime_ns):
            return 0
        target.replace(path)
        return saving


def on_download(record):
    """Optional disk optimization. A failed attempt leaves the verified FITS intact."""
    if sys.platform != "darwin":
        return
    from . import autonomy as a

    try:
        delay, reason = a.pace()
        if (
            not reason
            and delay <= 3
            and shutil.disk_usage(s.ROOT).free
            > (max(2, a.get("reserve_gib", 10)) * a.GIB + 128 * 1024**2)
        ):
            compress(s.ROOT / record["sha256"], record["sha256"])
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print("Skipped TESS compression", str(exc)[:160], file=sys.stderr)


def main():
    from . import autonomy as a

    if sys.platform != "darwin":
        return
    os.nice(12)
    with (s.ROOT / "compression.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with a.db() as db:
            digests = db.execute("""SELECT DISTINCT json_extract(data,'$.files[0].sha256')
              FROM records WHERE kind='dataset' AND json_extract(data,'$.key') GLOB 'tic-*-s*'
              AND json_extract(data,'$.files[0].role')='lc'""").fetchall()
        saved = done = errors = 0
        for i, (digest,) in enumerate(digests):
            if i % 25 == 0:
                delay, reason = a.pace()
                if not a.get("enabled") or reason or delay > 3:
                    break
                if (
                    shutil.disk_usage(s.ROOT).free
                    < max(2, a.get("reserve_gib", 10)) * a.GIB + 128 * 1024**2
                ):
                    break
                print(i, done, errors, round(saved / a.GIB, 3), flush=True)
            benefit = 0
            try:
                benefit = compress(s.ROOT / digest, digest)
                saved += benefit
                done += int(benefit > 0)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                print(digest, str(exc)[:150], flush=True)
                errors += 1
                if errors >= 5:
                    break
            if benefit:
                time.sleep(0.01)
        print("Finished", done, errors, round(saved / a.GIB, 3), flush=True)


if __name__ == "__main__":
    main()
