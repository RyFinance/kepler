"""Measure and recover space on previously missed immutable survey files."""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from kepler import autonomy as a
from kepler import compact, instances, recycle, store


def sweep(limit):
    with instances.lock("compression") as owner:
        if not owner or sys.platform != "darwin":
            return
        rows = (
            a.reader()
            .execute("""SELECT q.tic,q.sector FROM auto_queue q
           WHERE state='done' AND json_extract(result,'$.recycled') IS NULL
           ORDER BY (q.seq*7919)%1000003""")
            .fetchall()
        )
        report = dict(saved=0, attempted=0, changed=0, errors=0)
        for i, (tic, n) in enumerate(rows):
            if i % 25 == 0:
                delay, reason = a.pace()
                if (
                    reason
                    or delay > 3
                    or not a.get("enabled")
                    or not a.get("recycle_enabled")
                ):
                    break
                reserve = max(2, a.get("reserve_gib", 10)) * a.GIB
            ds = store.cached_dataset(f"tic-{tic}-s{n}", connection=a.reader())
            if (
                not ds
                or len(ds["files"]) != 1
                or not recycle.trusted(ds["files"][0], tic, n)
            ):
                continue
            digest = ds["files"][0]["sha256"]
            path = store.ROOT / digest
            try:
                info = path.lstat()
                if (
                    info.st_nlink != 1
                    or info.st_flags & compact.COMPRESSED
                    or info.st_mode & 0o222
                ):
                    continue
                with instances.lock(f"claims/tic-{tic}") as held:
                    if not held:
                        continue
                    if (
                        shutil.disk_usage(store.ROOT).free
                        < reserve + 128 * 1024**2 + info.st_size
                    ):
                        break
                    report["attempted"] += 1
                    saved = compact.compress(path, digest)
                    if saved:
                        if store.sha(path) != digest:
                            raise RuntimeError("Verification failed")
                        report["saved"] += saved
                        report["changed"] += 1
                if report["attempted"] % 100 == 0:
                    print(report, flush=True)
                if report["attempted"] >= limit:
                    break
                time.sleep(0.02)
            except FileNotFoundError:
                continue
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                print(str(exc)[:150])
                report["errors"] += 1
                if report["errors"] >= 5:
                    break
        print(report, flush=True)
        Path(f"exports/compression-sweep-{int(time.time())}.json").write_text(
            json.dumps(report)
        )


if __name__ == "__main__":
    os.nice(12)
    sweep(int(sys.argv[1]))
