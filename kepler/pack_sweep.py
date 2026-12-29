"""Lower-priority local compression behind the completed observation queue."""

import os
import shutil
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from . import autonomy as a
from . import instances, lcpack, recycle, triage
from . import store as s


def work(row):
    seq, tic, n, upgrade = row
    with instances.lock(f"claims/tic-{tic}") as held:
        if not held:
            return
        try:
            db = a.reader()
            ds = s.cached_dataset(f"tic-{tic}-s{n}", connection=db)
            if (
                not ds
                or len(ds["files"]) != 1
                or not recycle.trusted(ds["files"][0], tic, n)
            ):
                return seq, None, 0, "other"
            digest = ds["files"][0]["sha256"]
            if not db.execute(
                """SELECT 1 FROM cache_sweep w JOIN auto_queue q USING(seq)
                WHERE w.seq=? AND q.tic=? AND q.sector=? AND w.outcome='kept' AND q.state='done'
                AND json_extract(q.result,'$.recycled') IS NULL""",
                (seq, tic, n),
            ).fetchone():
                return seq, digest, 0, "changed"
            saved = lcpack.upgrade(digest) if upgrade else lcpack.pack(digest)
            return (
                seq,
                digest,
                saved,
                "verified" if lcpack.archive(digest).is_file() else "original",
            )
        except Exception as e:
            return seq, None, 0, "error " + str(e)[:130]


def ready():
    return (
        triage.enabled(a.reader())
        and (
            not a.pace()[1]
            if a.get("stream_pipeline", False)
            else a.pace() == (2, None)
        )
        and shutil.disk_usage(s.ROOT).free
        > max(2, a.get("reserve_gib", 10)) * a.GIB + 128 * 1024**2
        and a.storage_status()["growth_headroom_gib"] > 0.08
    )


def main(until=float("inf")):
    with (
        instances.lock("pack-sweep") as held,
        closing(sqlite3.connect(s.ROOT / "pack_sweep.sqlite", timeout=30)) as db,
    ):
        if not held:
            return
        db.execute(
            "CREATE TABLE IF NOT EXISTS packed(seq INTEGER PRIMARY KEY,digest TEXT,saved INTEGER,state TEXT)"
        )
        db.execute(
            "ATTACH DATABASE ? AS survey", (f"file:{s.ROOT}/index.sqlite3?mode=ro",)
        )
        with ThreadPoolExecutor(3) as workers:
            stats = a.get("pack_stats", {})
            stats.setdefault("verified", 0)
            stats.setdefault("saved_bytes", 0)
            stats.setdefault("errors", 0)
            while time.monotonic() < until and triage.enabled(a.reader()):
                if not ready():
                    time.sleep(15)
                    continue
                rows = db.execute("""SELECT p.seq,q.tic,q.sector,1 FROM packed p CROSS JOIN survey.auto_queue q ON q.seq=p.seq
                    WHERE p.state='packed' LIMIT 64""").fetchall()
                if not rows:
                    rows = db.execute("""SELECT w.seq,q.tic,q.sector,0 FROM survey.cache_sweep w CROSS JOIN survey.auto_queue q ON q.seq=w.seq
                  WHERE w.outcome='kept' AND NOT EXISTS (SELECT 1 FROM packed p WHERE p.seq=w.seq) LIMIT 64""").fetchall()
                if not rows:
                    if stats.get("backlog") != 0:
                        stats.update(at=time.time(), backlog=0)
                        a.put(pack_stats=stats)
                    if not db.execute(
                        "select 1 from survey.cache_sweep where outcome IS NULL limit 1"
                    ).fetchone():
                        break
                    time.sleep(5)
                    continue
                backlog = len(rows)
                if backlog == 64:
                    backlog = db.execute("""SELECT count(*) FROM (SELECT w.seq FROM survey.cache_sweep w
                        WHERE w.outcome='kept' AND NOT EXISTS (SELECT 1 FROM packed p WHERE p.seq=w.seq)
                        LIMIT 256)""").fetchone()[0]
                # Bound the number of simultaneous buffers on battery.
                if a.pace()[0] > 3:
                    rows = rows[:8]
                    results = [r for r in map(work, rows) if r]
                else:
                    results = [r for r in workers.map(work, rows) if r]
                if not results:
                    time.sleep(1)
                    continue
                with db:
                    db.executemany(
                        """INSERT INTO packed VALUES (?,?,?,?) ON CONFLICT(seq) DO UPDATE SET saved=packed.saved+excluded.saved,state=excluded.state""",
                        results,
                    )
                errors = sum(r[-1].startswith("error") for r in results)
                stats["verified"] += sum(r[-1] == "verified" for r in results)
                stats["saved_bytes"] += sum(r[2] for r in results)
                stats["errors"] += errors
                stats.update(at=time.time(), backlog=max(0, backlog - len(results)))
                a.put(pack_stats=stats)
                if errors >= 5:
                    break


if __name__ == "__main__":
    os.nice(12)
    main()
