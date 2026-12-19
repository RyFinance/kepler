"""Stage verified TESS observations and spread downloads over an unattended run."""

import json
import math
import random
import re
import time
from collections import defaultdict

from . import store as s

WEEK = 7 * 86400
# Includes photometry and both analysis products. Recalculate from free space as we go.
BYTES_PER_TARGET = 8.5 * 1024**2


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
    ) in db.execute("""SELECT tic,sector,json_extract(target,'$.pc'),
         json_extract(result,'$.review') OR coalesce(json_extract(result,'$.unmatched'),0)>0
         FROM auto_queue"""):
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
    available = defaultdict(list)
    for sector, text in manifests.items():
        pattern = rf"tess\d{{13}}-s{sector:04d}-(\d{{16}})-\d{{4}}-s_lc\.fits"
        for tic in sorted(set(map(int, re.findall(pattern, text)))):
            if tic not in catalog and sector not in queued.get(tic, ()):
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


def stage(catalog, refs, limit=6000):
    from . import autonomy as a

    if not catalog or len(refs) != 2 or not 1 <= limit <= 15000:
        raise ValueError("Require both planet catalogs and a bounded batch")
    for ref in refs:
        s.blob(ref)
    sources = {}
    for rec in s.listing("tess-index"):
        m = re.search(r"tesscurl_sector_(\d+)_lc\.sh$", rec["source"])
        if m:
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


def interval(plan, now):
    """Bound total throughput across all processes, including after a restart."""
    if not plan or plan["until"] <= now:
        return 0
    return max(0, min(plan["until"], plan["next"]) - now)


def reserve(db, now):
    """Only call inside the transaction claiming a nonempty queue row."""
    row = db.execute("SELECT value FROM auto_settings WHERE key='runway'").fetchone()
    if not row:
        return True
    plan = json.loads(row[0])
    if plan["until"] <= now:
        return True
    if interval(plan, now):
        return False
    plan["next"] = now + plan["seconds"]
    db.execute("UPDATE auto_settings SET value=? WHERE key='runway'", (s.dumps(plan),))
    return True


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


def configure(*, start=False):
    from . import autonomy as a

    now = time.time()
    plan = a.get("runway")
    with a.db() as db:
        prioritize(db)
    if not start and (not plan or plan["until"] <= now):
        return
    until = now + WEEK if start else plan["until"]
    status = a.storage_status()
    room = min(status["disk_headroom_gib"], status["growth_headroom_gib"])
    queued = (
        a.reader()
        .execute("SELECT count(*) FROM auto_queue WHERE state IN ('waiting','retry')")
        .fetchone()[0]
    )
    budget = min(queued, int(max(0, room - 1) * a.GIB / BYTES_PER_TARGET))
    if start and budget < 1:
        raise ValueError("Insufficient storage or no queued observations")
    seconds = max(1, math.ceil((until - now) / max(1, budget)))
    with a.db() as db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute(
            "SELECT value FROM auto_settings WHERE key='runway'"
        ).fetchone()
        if not start and (not current or json.loads(current[0])["until"] != until):
            return
        result = dict(
            until=until,
            seconds=seconds,
            budget=budget,
            next=now if start else json.loads(current[0])["next"],
        )
        db.execute(
            "INSERT OR REPLACE INTO auto_settings VALUES('runway',?)",
            (s.dumps(result),),
        )
    return result
