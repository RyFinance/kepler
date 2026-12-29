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


def compress(path, digest, *, peer=None):
    """Replace a blob atomically only if both copies verify and disk use falls."""
    if sys.platform != "darwin" or not re.fullmatch("[0-9a-f]{64}", digest):
        return 0
    try:
        before = path.lstat()
    except FileNotFoundError:
        # Recycled datasets retain their manifests without a resident blob.
        return 0
    links = 1 if peer is None else 2
    if peer is not None and (
        peer.is_symlink()
        or peer.name != digest
        or peer.parent.samefile(path.parent)
        or not peer.samefile(path)
    ):
        return 0
    if (
        not stat.S_ISREG(before.st_mode)
        or before.st_nlink != links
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
        if current.st_nlink != links or (current.st_ino, current.st_mtime_ns) != (
            before.st_ino,
            before.st_mtime_ns,
        ):
            return 0
        if peer is not None:
            if not peer.samefile(path) or peer.is_symlink() or s.sha(peer) != digest:
                return 0
            # Both names point to complete, verified files even between renames.
            alias = Path(tmp) / "peer"
            alias.hardlink_to(target)
            alias.replace(peer)
        target.replace(path)
        if peer is not None and (not peer.samefile(path) or s.sha(path) != digest):
            raise ValueError("Shared file verification failed")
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


def catch_up(*, full=False):
    """Revisit recent restores from older workers and battery-deferred compression."""
    from . import autonomy as a
    from . import instances, recycle

    if sys.platform != "darwin":
        return
    with instances.lock("compression") as owner:
        if not owner:
            return
        rows = (
            a.reader()
            .execute(
                "SELECT tic,sector,digest,source FROM recycled_curves WHERE restored IS NOT NULL ORDER BY restored"
                if full
                else """SELECT tic,sector,digest,source FROM recycled_curves
                   WHERE restored>=unixepoch()-1800 ORDER BY restored DESC LIMIT 64"""
            )
            .fetchall()
        )
        result = dict(checked=0, compressed=0, saved_bytes=0, busy=0, errors=0)
        for i, (tic, n, digest, url) in enumerate(rows):
            if i % 20 == 0:
                delay, reason = a.pace()
                if (
                    reason
                    or delay > 3
                    or not a.get("enabled")
                    or not a.get("recycle_enabled")
                ):
                    break
                reserve = max(2, a.get("reserve_gib", 10)) * a.GIB
            if not recycle.trusted(dict(role="lc", sha256=digest, source=url), tic, n):
                continue
            path = s.ROOT / digest
            with instances.lock(f"claims/tic-{tic}") as held:
                if not held:
                    result["busy"] += 1
                    continue
                try:
                    if (
                        not path.exists()
                        or getattr(path.stat(), "st_flags", 0) & COMPRESSED
                    ):
                        continue
                    if (
                        shutil.disk_usage(s.ROOT).free
                        < reserve + 128 * 1024**2 + path.stat().st_size
                    ):
                        break
                    result["checked"] += 1
                    benefit = compress(path, digest)
                    if benefit:
                        if s.sha(path) != digest:
                            raise RuntimeError("Post-compression verification failed")
                        result["compressed"] += 1
                        result["saved_bytes"] += benefit
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    print(str(exc)[:150], flush=True)
                    result["errors"] += 1
                    if result["errors"] >= 5:
                        break
            if full and i % 100 == 0:
                print(i, result, flush=True)
            time.sleep(0.01)
        return result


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


def recent(limit=64):
    """Serial catch-up on recent uncompressed downloads when disk is tight."""
    from . import autonomy as a
    from . import instances, recycle

    if sys.platform != "darwin" or not a.get("enabled") or not a.get("recycle_enabled"):
        return
    delay, reason = a.pace()
    if reason or a.storage_status()["disk_headroom_gib"] >= 0.75:
        return
    with instances.lock("compression") as held:
        if not held:
            return
        db = a.reader()
        # A failed size comparison on immutable bytes need not be repeated
        # every minute. Bound the cache independently of the survey size.
        skipped = dict.fromkeys(a.get("compression_no_gain", []))
        before = len(skipped)
        jobs = db.execute("""SELECT tic,sector FROM auto_queue WHERE state='done'
          AND unixepoch(attempted)>unixepoch()-21600
          AND json_extract(result,'$.recycled') IS NULL
          ORDER BY attempted DESC LIMIT 2048""").fetchall()
        result = dict(
            at=int(time.time()), checked=0, compressed=0, saved_bytes=0, errors=0
        )
        for tic, n in jobs:
            if result["checked"] >= limit or result["errors"] >= 3:
                break
            ds = s.cached_dataset(f"tic-{tic}-s{n}", connection=db)
            if (
                not ds
                or len(ds["files"]) != 1
                or not recycle.trusted(ds["files"][0], tic, n)
            ):
                continue
            digest = ds["files"][0]["sha256"]
            if digest in skipped:
                continue
            path = s.ROOT / digest
            try:
                info = path.lstat()
                if (
                    getattr(info, "st_flags", 0) & COMPRESSED
                    or info.st_nlink != 1
                    or info.st_mode & 0o222
                ):
                    continue
                if not result["checked"] % 8:
                    delay, reason = a.pace()
                    if reason or not a.get("enabled") or not a.get("recycle_enabled"):
                        break
                margin = (
                    shutil.disk_usage(s.ROOT).free
                    - max(2, a.get("reserve_gib", 10)) * a.GIB
                    - 128 * 1024**2
                )
                if margin < info.st_size or margin >= 0.75 * a.GIB:
                    break
                with instances.lock(f"claims/tic-{tic}") as owned:
                    if not owned:
                        continue
                    result["checked"] += 1
                    saved = compress(path, digest)
                    if saved:
                        if s.sha(path) != digest:
                            raise RuntimeError(
                                "Restored file changed after compression"
                            )
                        result["saved_bytes"] += saved
                        result["compressed"] += 1
                    else:
                        skipped[digest] = None
                time.sleep(0.15 if delay > 3 else 0.02)
            except FileNotFoundError:
                continue
            except (OSError, ValueError, subprocess.SubprocessError):
                result["errors"] += 1
        if len(skipped) != before:
            a.put(compression_no_gain=list(skipped)[-512:])
        return result


if __name__ == "__main__":
    main()
