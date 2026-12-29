"""Catch up on survey flags using only verified, resident sector data."""

import json
import shutil
import sqlite3
import time

from . import autonomy as a
from . import instances, mcp_review, vetting
from . import store as s


def ready():
    return (
        a.get("enabled")
        and not a.pace()[1]
        and shutil.disk_usage(s.ROOT).free
        > (max(2, a.get("reserve_gib", 10)) + 0.25) * a.GIB
        and a.storage_status()["growth_headroom_gib"] > 0.12
    )


def sources(db):
    return db.execute("""SELECT q.tic,q.sector,json_extract(q.result,'$.transit'),
        json_extract(q.result,'$.stellar_period'),m.fit IS NOT NULL
        FROM auto_queue q LEFT JOIN mcp_screens m ON m.fit=json_extract(q.result,'$.transit')
        WHERE q.state='done' AND json_extract(q.result,'$.review')=1
        ORDER BY q.seq""").fetchall()


def pairs(db, tic, source, fit_id):
    tested = {
        n
        for (n,) in db.execute(
            "SELECT json_extract(data,'$.sector') FROM mcp_checks WHERE fit=?",
            (fit_id,),
        )
    }
    for n, run in db.execute(
        """SELECT sector,json_extract(result,'$.transit')
        FROM auto_queue WHERE tic=? AND state='done' AND sector!=? ORDER BY sector""",
        (tic, source),
    ).fetchall():
        if run and n not in tested:
            yield n, run


def review(seconds=75, width=1):
    from collections import Counter
    from concurrent.futures import ThreadPoolExecutor

    until = time.monotonic() + seconds
    with instances.lock("flag-review") as owned:
        if not owned or not ready():
            return
        with a.db() as db:
            db.execute(
                "CREATE INDEX IF NOT EXISTS done_sector_tic ON auto_queue(sector,tic) WHERE state='done'"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS flagged_by_seq ON auto_queue(seq) WHERE state='done' AND json_extract(result,'$.review')=1"
            )
            screens = mcp_review.screens(db)
            db.execute("""CREATE TABLE IF NOT EXISTS mcp_checks(
                fit TEXT, test TEXT, created INTEGER, data TEXT, PRIMARY KEY(fit,test))""")
            db.execute("""CREATE TABLE IF NOT EXISTS review_delays(
                key TEXT PRIMARY KEY, message TEXT, retry INTEGER)""")
            delays = {
                key
                for (key,) in db.execute(
                    "SELECT key FROM review_delays WHERE retry>unixepoch()"
                )
            }
            rows = sources(db)

        def process(job):
            tic, n, fit_id, rotation, other, key = job
            if key in delays:
                return "deferred"
            try:
                fit = s.get(fit_id, "run")["summary"]
                sector = other[0] if other else n
                ds = s.cached_dataset(f"tic-{tic}-s{sector}", connection=a.reader())
                if not ds or not s.present(ds["files"][0]["sha256"]):
                    return "unavailable"
                if other:
                    result = vetting.check(tic, sector, fit, 6)
                    result.update(source=n, period=fit["period_d"])
                else:
                    result = dict(
                        fit_id=fit_id, **vetting.screen(tic, n, fit, rotation)
                    )
                data = json.dumps(result, allow_nan=False)
                return fit_id, other, key, data
            except (OSError, ValueError, ArithmeticError, KeyError, TypeError) as exc:
                return key, str(exc)[:160]

        def jobs():
            for tic, n, fit_id, rotation, done in rows:
                if not done:
                    yield tic, n, fit_id, rotation, None, f"flag/{tic}/{n}"
            for tic, n, sector, fit_id, key in mcp_review.extra_sectors(
                a.reader(), screens
            ):
                # Failed survey sectors can also have a FITS file. Leave them
                # in the error log instead of repeatedly retrying sparse data.
                if (
                    not a.reader()
                    .execute(
                        "SELECT 1 FROM auto_queue WHERE tic=? AND sector=?",
                        (tic, sector),
                    )
                    .fetchone()
                ):
                    yield tic, n, fit_id, None, (sector, key), f"{fit_id}/{key}"
            for tic, n, fit_id, rotation, _ in rows:
                for other in pairs(a.reader(), tic, n, fit_id):
                    yield tic, n, fit_id, rotation, other, f"{fit_id}/{other[1]}"

        from itertools import islice

        counts = Counter()
        queue = jobs()
        with ThreadPoolExecutor(width) as pool:
            while time.monotonic() < until and ready():
                batch = list(islice(queue, 24))
                if not batch:
                    break
                results = list(pool.map(process, batch))
                try:
                    with a.db() as db:
                        db.execute("BEGIN IMMEDIATE")
                        for result in results:
                            if isinstance(result, str):
                                counts[result] += 1
                                continue
                            if len(result) == 2:
                                db.execute(
                                    "INSERT OR REPLACE INTO review_delays VALUES(?,?,unixepoch()+1800)",
                                    result,
                                )
                                counts["errors"] += 1
                                continue
                            fit_id, other, key, data = result
                            if other:
                                db.execute(
                                    "INSERT OR IGNORE INTO mcp_checks VALUES(?,?,unixepoch(),?)",
                                    (fit_id, other[1], data),
                                )
                            else:
                                db.execute(
                                    "INSERT OR IGNORE INTO mcp_screens VALUES(?,unixepoch(),?)",
                                    (fit_id, data),
                                )
                            db.execute("DELETE FROM review_delays WHERE key=?", (key,))
                            counts["comparisons" if other else "screened"] += 1
                        db.execute(
                            "INSERT OR REPLACE INTO auto_settings VALUES('flag_review',?)",
                            (
                                json.dumps(
                                    dict(counts, at=int(time.time()), flags=len(rows))
                                ),
                            ),
                        )
                except sqlite3.OperationalError as exc:
                    if exc.sqlite_errorcode & 255 not in (
                        sqlite3.SQLITE_BUSY,
                        sqlite3.SQLITE_LOCKED,
                    ):
                        raise
                    # Another writer held the lock for 10 s. Retry from saved rows next tick.
                    return counts
                if width > 1:
                    print(counts, flush=True)
        return counts
