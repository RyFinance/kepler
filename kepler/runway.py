"""Keep a rolling queue of verified TESS observation IDs without rate limiting."""

import math
import os
import random
import re
import subprocess
import sys
import time
from collections import defaultdict

from . import store as s


def candidates(db, manifests, catalog, limit):
    """First unseen sectors of flagged stars, then close pairs and triples for other stars."""
    queued = defaultdict(set)
    flags = set()
    distances = {}
    for (
        tic,
        sector,
        pc,
        flag,
    ) in db.execute(
        """SELECT tic,sector,json_extract(target,'$.pc'),
         json_extract(result,'$.review') OR coalesce(json_extract(result,'$.unmatched'),0)>0
         FROM auto_queue WHERE state='done' OR sector BETWEEN ? AND ?""",
        (min(manifests, default=0), max(manifests, default=0)),
    ):
        queued[tic].add(sector)
        if pc is not None:
            distances[tic] = pc
        if flag:
            flags.add(tic)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='split_reviews'").fetchone():
        flags.update(
            t
            for (t,) in db.execute(
                "SELECT tic FROM split_reviews WHERE state='recheck'"
            )
        )
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='recycled_curves'"
    ).fetchone():
        excluded = {
            t
            for (t,) in db.execute(
                "SELECT DISTINCT tic FROM recycled_curves WHERE restored IS NULL"
            )
        }
    else:
        excluded = set()
    available = defaultdict(list)
    for sector, text in manifests.items():
        pattern = rf"tess\d{{13}}-s{sector:04d}-(\d{{16}})-\d{{4}}-s_lc\.fits"
        for tic in sorted(set(map(int, re.findall(pattern, text)))):
            if (
                tic not in excluded
                and tic not in catalog
                and sector not in queued.get(tic, ())
            ):
                available[tic].append(sector)

    rng = random.Random(1977)

    def priority(tic):
        return (tic not in flags, distances.get(tic, math.inf), rng.random())

    rows = []
    for tic in sorted(available, key=priority):
        old = queued.get(tic, set())
        choices = available[tic]
        if old:
            choices = sorted(choices, key=lambda n: (min(abs(n - m) for m in old), -n))
            if tic not in flags:
                choices = [n for n in choices if min(abs(n - m) for m in old) <= 3]
            choices = choices[:2]
        else:
            # Select the most compact available group without looking at the flux.
            ns = sorted(choices, reverse=True)
            choices = max(([m for m in ns if n - 3 <= m <= n][:3] for n in ns), key=len)
            if len(choices) < 2:
                continue
        for n in choices:
            rows.append(
                (
                    n,
                    dict(
                        tic=tic,
                        pc=distances.get(tic),
                        known=[],
                        field=False,
                        priority=tic in flags,
                    ),
                )
            )
            if len(rows) >= limit:
                return rows
    return rows


def stage(catalog, refs, limit=6000, *, sectors=None):
    from . import autonomy as a

    if not catalog or len(refs) != 2 or not 1 <= limit <= 15000:
        raise ValueError("Require both planet catalogs and a bounded batch")
    for ref in refs:
        s.blob(ref)
    sources = {}
    for rec in s.listing("tess-index"):
        m = re.search(r"tesscurl_sector_(\d+)_lc\.sh$", rec["source"])
        if m and (sectors is None or int(m[1]) in sectors):
            sources.setdefault(int(m[1]), rec)
    manifests = {n: s.blob(rec).read_text() for n, rec in sources.items()}
    rows = candidates(a.reader(), manifests, catalog, limit)
    batch = s.uid()
    with a.db() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS survey_batches(
            id TEXT PRIMARY KEY,created TEXT,sources TEXT,targets INTEGER)""")
        count = db.executemany(
            """INSERT INTO auto_queue(sector,tic,target)
           VALUES(?,?,?) ON CONFLICT(sector,tic) DO NOTHING""",
            [(n, t["tic"], s.dumps(dict(t, batch=batch))) for n, t in rows],
        ).rowcount
        db.execute(
            "INSERT INTO survey_batches VALUES(?,?,?,?)",
            (batch, s.now(), s.dumps(dict(indexes=sources, catalogs=refs)), count),
        )
    return batch, count


def prioritize(db):
    """Move unclaimed observations of newly flagged stars ahead of ordinary work."""
    db.execute("""UPDATE auto_queue AS w SET target=json_set(target,'$.priority',json('true'))
        WHERE w.state IN ('waiting','retry') AND coalesce(json_extract(w.target,'$.priority'),0)=0
        AND w.tic IN (SELECT tic FROM auto_queue WHERE state='done'
          AND (json_extract(result,'$.review')=1 OR json_extract(result,'$.unmatched')>0))""")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='split_reviews'").fetchone():
        db.execute("""UPDATE auto_queue SET target=json_set(target,'$.priority',json('true'))
            WHERE state IN ('waiting','retry') AND coalesce(json_extract(target,'$.priority'),0)=0
            AND tic IN (SELECT tic FROM split_reviews WHERE state='recheck')""")


def capacity(db):
    """Use the busiest observed hour of the last day for queue planning only."""
    hourly = (
        db.execute("""SELECT max(n) FROM (
        SELECT count(*) n FROM auto_queue WHERE state='done'
        AND unixepoch(attempted)>unixepoch()-86400 GROUP BY unixepoch(attempted)/3600)""").fetchone()[
            0
        ]
        or 0
    )
    queued = db.execute(
        "SELECT count(*) FROM auto_queue WHERE state IN ('waiting','retry')"
    ).fetchone()[0]
    return queued, hourly, max(6000, 168 * hourly)


def configure():
    from . import autonomy as a

    with a.db() as db:
        db.execute("DELETE FROM auto_settings WHERE key='runway'")
        prioritize(db)
        return capacity(db)


def manifests(sectors):
    """Fetch only missing SPOC file lists. Treat archive scripts as text."""
    from concurrent.futures import ThreadPoolExecutor

    from . import autonomy as a

    existing = {rec["source"]: rec for rec in s.listing("tess-index")}

    def fetch(n):
        url = f"https://archive.stsci.edu/missions/tess/download_scripts/sector/tesscurl_sector_{n}_lc.sh"
        if url in existing and (s.ROOT / existing[url]["sha256"]).exists():
            return
        if not a.get("enabled") or a.pace()[1] or a.storage_status()["download_wait"]:
            return
        rec = s.acquire("index", url)
        if not re.search(
            rf"tess\d{{13}}-s{n:04d}-\d{{16}}-\d{{4}}-s_lc\.fits",
            s.blob(rec).read_text(),
        ):
            raise ValueError(f"No verified TESS products for sector {n}")
        s.save(s.uid(), "tess-index", rec)

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(fetch, sectors))


def replenish(force=False):
    """Queue a batch from a bounded group of adjacent sectors, resuming after restarts."""
    from . import autonomy as a
    from . import survey

    queued, _, goal = capacity(a.reader())
    if not force and (
        queued >= goal
        or not a.get("full_speed_refill")
        or not a.get("enabled")
        or time.time() < a.get("refill_after", 0)
        or a.pace()[1]
        or a.storage_status()["download_wait"]
    ):
        return 0
    catalog, refs = survey.known()
    return fill(catalog, refs, once=force)


def fill(catalog, refs, once=False):
    from . import autonomy as a

    newest = max(
        (
            int(m[1])
            for rec in s.listing("tess-index")
            if (m := re.search(r"tesscurl_sector_(\d+)_lc\.sh$", rec["source"]))
        ),
        default=0,
    )
    top = a.get("refill_sector", newest)
    if not newest:
        raise ValueError("Fetch a TESS manifest first")
    total = 0
    while top > 0:
        queued, _, goal = capacity(a.reader())
        if not once and (
            queued >= goal
            or not a.get("enabled")
            or not a.get("full_speed_refill")
            or a.pace()[1]
            or a.storage_status()["download_wait"]
        ):
            break
        sectors = list(range(top, max(0, top - 5), -1))
        if not once:
            manifests(sectors)
            if (
                not a.get("enabled")
                or a.pace()[1]
                or a.storage_status()["download_wait"]
            ):
                break
        limit = min(15000, max(6000 if once else 1, goal - queued))
        batch, count = stage(catalog, refs, limit=limit, sectors=sectors)
        total += count
        print(s.now(), batch, count, queued + count, goal, flush=True)
        if count < limit:
            top -= 5
        a.put(
            refill_sector=top if top > 0 else newest,
            refill_after=0 if top > 0 else time.time() + 21600,
        )
        if once:
            break
    return total


def schedule():
    from . import autonomy as a
    from .instances import lock

    if a.get("downloads_paused", False):
        return
    queued, _, goal = configure()
    if (
        not a.get("full_speed_refill")
        or queued >= goal
        or time.time() < a.get("refill_after", 0)
        or a.storage_status()["download_wait"]
    ):
        return
    with lock("manifest-fill") as held:
        if held:
            with (s.ROOT / "refill.log").open("a") as log:
                subprocess.Popen(
                    [sys.executable, "-u", "-m", "kepler.runway"],
                    pass_fds=(held.fileno(),),
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    start_new_session=True,
                )


if __name__ == "__main__":
    os.nice(12)
    replenish()
