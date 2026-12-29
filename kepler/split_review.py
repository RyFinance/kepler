"""Backfill for stars with only one sector. Never emits discovery alerts."""

import json
import time

from . import autonomy as a
from . import deep_review as deep


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS split_reviews(
        run TEXT, low REAL, tic INTEGER, sector INTEGER, updated INTEGER,
        attempts INTEGER, state TEXT, data TEXT, PRIMARY KEY(run,low))""")

    db.execute("""CREATE INDEX IF NOT EXISTS split_inputs ON auto_queue(
        tic,sector,json_extract(result,'$.transit'),json_extract(result,'$.stellar_period'),
        json_extract(target,'$.pc')) WHERE state='done' AND json_array_length(target,'$.known')=0""")
    db.execute(
        """CREATE INDEX IF NOT EXISTS split_status ON split_reviews(run,low,state,attempts,updated)"""
    )


def pending(db, band=None):
    initialize(db)
    # Rows disappear once another sector arrives. The multi-sector queue has priority.
    return db.execute(
        """WITH singles AS (
        SELECT tic,sector,json_extract(result,'$.transit') run,
               json_extract(result,'$.stellar_period') rotation,
               json_extract(target,'$.pc') distance
        FROM auto_queue INDEXED BY split_inputs WHERE state='done' AND json_array_length(target,'$.known')=0
        GROUP BY tic HAVING count(*)=1 AND run IS NOT NULL),
        bands(low,high) AS (VALUES(1.0,10.0),(0.3,1.0))
        SELECT s.tic,s.sector,s.run,s.rotation,b.low,b.high,coalesce(r.attempts,0)
        FROM singles s CROSS JOIN bands b
        LEFT JOIN split_reviews r INDEXED BY split_status ON r.run=s.run AND r.low=b.low
        WHERE (? IS NULL OR b.low=?) AND (r.run IS NULL OR
            (r.state='error' AND r.attempts<3 AND unixepoch()-r.updated>=1800*r.attempts))
        ORDER BY coalesce(r.attempts,0),s.distance IS NULL,s.distance,s.tic,b.low DESC
        LIMIT 64""",
        (band, band),
    ).fetchall()


def shared_pending(band):
    """Share one short-lived plan per band. Fresh claims always check the source."""
    from . import instances

    key = f"split_plan_{band}"
    with instances.lock(key) as owner:
        cached = a.get(key, {})
        if 0 <= time.time() - cached.get("at", 0) < 4:
            return cached["jobs"]
        if not owner:
            return []
        with a.db() as db:
            jobs = pending(db, band)
        a.put(**{key: dict(at=time.time(), jobs=jobs)})
        return jobs


def still_single(db, tic, n, run):
    return db.execute(
        """SELECT sector,json_extract(result,'$.transit')
        FROM auto_queue WHERE tic=? AND state='done' AND json_array_length(target,'$.known')=0""",
        (tic,),
    ).fetchall() == [(n, run)]


def dispatch(identifier, band):
    from . import instances, vetting

    jobs = shared_pending(band)
    for tic, n, run, period, low, high, tries in jobs:
        with instances.lock(f"claims/tic-{tic}") as acquired:
            if not acquired:
                continue
            args = dict(
                tic=tic,
                sectors=[f"{n} early"],
                holdout=f"{n} late",
                minimum_days=low,
                maximum_days=high,
            )
            with a.db() as db:
                db.execute("BEGIN IMMEDIATE")
                if not still_single(db, tic, n, run):
                    continue
                saved = db.execute(
                    "SELECT state,attempts FROM split_reviews WHERE run=? AND low=?",
                    (run, low),
                ).fetchone()
                if saved and saved != ("error", tries):
                    continue
                if not db.execute(
                    """UPDATE search_instances SET target=?,status='Split screen'
                    WHERE id=? AND state='active'""",
                    (json.dumps(args), identifier),
                ).rowcount:
                    return False
            try:
                result = vetting.split_search(tic, n, low, high)
                state = deep.classify(result, [period], same_sector=True)
                result["stellar_period"] = period
                detail = f"{low:g}–{result['maximum_days']:.2f} d"
                raw = json.dumps(dict(result, instance=identifier), allow_nan=False)
            except (ValueError, OSError, TypeError, KeyError) as exc:
                state = (
                    "inconclusive" if str(exc).startswith("Insufficient") else "error"
                )
                detail = "coverage" if state == "inconclusive" else "input error"
                raw = json.dumps(dict(error=str(exc)[:200], instance=identifier))
            with a.db() as db:
                db.execute(
                    """INSERT OR REPLACE INTO split_reviews
                    VALUES(?,?,?,?,unixepoch(),?,?,?)""",
                    (run, low, tic, n, tries + 1, state, raw),
                )
                db.execute(
                    """UPDATE search_instances SET target=NULL,status='Cooling',
                    last=?,completed=completed+? WHERE id=?""",
                    (
                        f"TIC {tic} · {state}\nS{n} split · {detail}",
                        state != "error",
                        identifier,
                    ),
                )
            if low == 1 and state == "weak":
                from . import calibration

                calibration.supplement(tic, n, run, period)
            return True
    return False


def summary(db):
    from . import qlp

    initialize(db)
    counts = dict(db.execute("SELECT state,count(*) FROM split_reviews GROUP BY state"))
    done = sum(counts.values()) - counts.get("error", 0)
    lines = [
        f"Single-sector screens · {done} completed · {counts.get('recheck', 0)} shortlisted · {counts.get('error', 0)} errors"
    ]
    for (
        tic,
        n,
        period,
    ) in db.execute("""SELECT tic,sector,json_extract(data,'$.fit.period_d')
        FROM split_reviews WHERE state='recheck' ORDER BY updated DESC LIMIT 5"""):
        lines.append(
            f"TIC {tic} · S{n} · {period:.6f} d · original single-sector fit, see follow-ups below"
        )
    for (
        tic,
        period,
    ) in db.execute("""SELECT tic,json_extract(data,'$.binary_match.period')
        FROM split_reviews WHERE json_extract(data,'$.binary_match.period') IS NOT NULL
        ORDER BY updated DESC LIMIT 3"""):
        lines.append(
            f"TIC {tic} · {period:.6f} d · known eclipsing binary, excluded from the shortlist"
        )
    for (
        tic,
        period,
    ) in db.execute("""SELECT tic,json_extract(data,'$.binary_host.periods[0]')
        FROM split_reviews WHERE json_type(data,'$.binary_host') IS NOT NULL
        ORDER BY updated DESC LIMIT 3"""):
        lines.append(
            f"TIC {tic} · binary catalog lists {period:.6f} d · different timing, verify host"
        )
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='split_followups'"
    ).fetchone():
        for tic, n, other, data in db.execute("""SELECT r.tic,r.sector,f.sector,f.data
            FROM split_followups f JOIN split_reviews r ON f.run=r.run AND f.low=r.low
            ORDER BY f.updated DESC LIMIT 5"""):
            check = json.loads(data)
            status = check.get("state", "Archive unavailable")
            warnings = " · ".join(check.get("warnings", []))
            lines.append(
                f"TIC {tic} · S{n} → S{other} · frozen timing · {status}"
                + (f" · {warnings}" if warnings else "")
            )
            if independent := check.get("independent"):
                other_fit = independent["fit"]
                lines.append(
                    f"Separate search in S{other} · {other_fit['period_d']:.6f} d · {other_fit['events']} events · exploratory only"
                )
    lines.extend(qlp.summary(db))
    return lines


def follow_one():
    """Try at most one external sector per reports cycle, with the original timing."""
    import re

    from . import instances, vetting
    from . import store as store

    if not a.get("enabled") or a.pace()[1] or a.storage_limit():
        return
    with a.db() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS split_followups(
          run TEXT,low REAL,sector INTEGER,updated INTEGER,data TEXT,
          PRIMARY KEY(run,low,sector))""")
        leads = db.execute("""SELECT r.run,r.low,r.tic,r.sector,r.data FROM split_reviews r
            JOIN binary_checks b ON r.tic=b.tic WHERE r.state='recheck'
            AND b.updated>=unixepoch()-2592000 AND json_array_length(b.data,'$.periods')=0
            ORDER BY r.updated,r.tic""").fetchall()
        if not leads:
            return
        previous = {
            (run, low, n)
            for run, low, n in db.execute("""SELECT run,low,sector FROM split_followups
            WHERE json_extract(data,'$.error') IS NULL OR updated>unixepoch()-21600""")
        }
    indexes = {}
    for rec in store.listing("tess-index"):
        match = re.search(r"tesscurl_sector_(\d+)_lc\.sh$", rec["source"])
        if match:
            indexes.setdefault(int(match[1]), rec)
    for run, low, tic, n, raw in leads:
        with instances.lock(f"claims/tic-{tic}") as owned:
            if not owned:
                continue
            info = json.loads(raw)
            for other in sorted(indexes, key=lambda k: (abs(k - n), k)):
                if n == other or (run, low, other) in previous:
                    continue
                key = f"tic-{tic}-s{other}"
                cached = store.cached_dataset(key)
                if not cached:
                    if a.storage_status()["download_wait"]:
                        continue
                    if (
                        a.reader()
                        .execute(
                            "SELECT 1 FROM auto_queue WHERE sector=? AND tic=? AND state!='done'",
                            (other, tic),
                        )
                        .fetchone()
                    ):
                        continue
                    try:
                        manifest = store.blob(indexes[other]).read_bytes()
                    except (OSError, ValueError):
                        continue
                    if f"-s{other:04d}-{tic:016d}-".encode() not in manifest:
                        continue
                if not a.get("enabled") or a.pace()[1] or a.storage_limit():
                    return
                try:
                    ds = store.dataset(key)
                    if ds["files"][0]["sha256"] == info["sha256"]:
                        raise ValueError("Duplicated source observation")
                    check = vetting.check(tic, other, info["fit"], 6)
                    check["source_sector"] = n
                    # Across long gaps the original timing can drift. Never
                    # substitute a refit for the frozen prediction or promote it.
                    if abs(other - n) > 4 and check["state"] == "Weak at fixed times":
                        try:
                            check["independent"] = vetting.search(
                                tic, [other], 0.3, 10.0
                            )
                        except (ValueError, OSError, KeyError) as err:
                            check["independent_error"] = str(err)[:180]
                except (ValueError, OSError, KeyError) as exc:
                    check = dict(error=str(exc)[:180])
                with a.db() as db:
                    db.execute(
                        "INSERT OR REPLACE INTO split_followups VALUES(?,?,?,unixepoch(),?)",
                        (run, low, other, json.dumps(check, allow_nan=False)),
                    )
                return check
