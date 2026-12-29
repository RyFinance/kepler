"""Offline checks on distinct sectors. Existing survey decisions stay immutable."""

import json
import time

import numpy as np

from . import autonomy as a
from . import fleet, instances, recurrence, recycle, stellar
from . import store as s

FIELDS = ("period_d", "epoch_bjd_tdb", "duration_h", "depth")


def initialize(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS stellar_checks(
      tic INTEGER, sector INTEGER, source INTEGER, run TEXT, fit TEXT,
      planned INTEGER, prospective INTEGER, state TEXT DEFAULT 'pending',
      worker INTEGER, updated INTEGER, evidence TEXT, PRIMARY KEY(tic,sector));
    CREATE INDEX IF NOT EXISTS check_wait ON stellar_checks(prospective DESC,planned)
      WHERE state='pending';
    CREATE TABLE IF NOT EXISTS stellar_anomalies(
      seq INTEGER PRIMARY KEY, digest TEXT, worker INTEGER, updated INTEGER, evidence TEXT);
    CREATE INDEX IF NOT EXISTS anomaly_wait ON stellar_anomalies(seq) WHERE evidence IS NULL;
    CREATE INDEX IF NOT EXISTS flagged_observations ON auto_queue(tic,attempted,sector)
      WHERE state='done' AND json_extract(result,'$.review')=1;
    """)


def plan():
    """Freeze the first flagged fit. Select tests by sector distance, never their score."""
    with a.db() as db:
        initialize(db)
        seeds = db.execute("""SELECT tic,sector,json_extract(result,'$.transit')
            FROM auto_queue INDEXED BY flagged_observations
            WHERE state='done' AND json_extract(result,'$.review')=1
            ORDER BY tic,attempted,sector""").fetchall()
        seen = set()
        jobs = []
        for tic, source, run in seeds:
            if tic in seen:
                continue
            seen.add(tic)
            if db.execute(
                "SELECT 1 FROM stellar_checks WHERE tic=? LIMIT 1", (tic,)
            ).fetchone():
                continue
            meta = db.execute(
                "SELECT data FROM records WHERE kind='run' AND id=?", (run,)
            ).fetchone()
            if not meta:
                continue
            m = json.loads(meta[0])
            summary = m.get("summary", {})
            if (
                m.get("key") != f"tic-{tic}-s{source}"
                or m.get("engine") != "transit"
                or not all(summary.get(k) is not None for k in FIELDS)
                or len(m.get("manifest", [])) != 1
                or not recycle.trusted(m["manifest"][0], tic, source)
            ):
                continue
            frozen = {k: summary[k] for k in FIELDS}
            frozen["sha256"] = m["manifest"][0]["sha256"]
            choices = db.execute(
                """SELECT sector,state FROM auto_queue WHERE tic=? AND sector!=?
                AND ((state='done' AND json_extract(result,'$.recycled') IS NULL)
                  OR (state='waiting' AND result='{}' AND attempted IS NULL))
                ORDER BY state DESC,abs(sector-?),sector""",
                (tic, source, source),
            ).fetchall()
            for state in ("waiting", "done"):
                numbers = [n for n, x in choices if x == state]
                for n in numbers[: 1 if state == "waiting" else 2]:
                    jobs.append(
                        (tic, n, source, run, s.dumps(frozen), state == "waiting")
                    )
        # Check that each still-unsurveyed test is unattempted inside the write transaction.
        db.executemany(
            """INSERT OR IGNORE INTO stellar_checks
            (tic,sector,source,run,fit,planned,prospective)
            SELECT ?1,?2,?3,?4,?5,unixepoch(),?6 WHERE NOT ?6 OR EXISTS(
            SELECT 1 FROM auto_queue WHERE tic=?1 AND sector=?2
            AND state='waiting' AND result='{}' AND attempted IS NULL)""",
            jobs,
        )
        db.executemany(
            """UPDATE auto_queue SET target=json_set(target,'$.priority',json('true'))
            WHERE tic=? AND sector=? AND state='waiting' AND coalesce(json_extract(target,'$.priority'),0)=0""",
            [(j[0], j[1]) for j in jobs if j[-1]],
        )
        db.execute("""UPDATE stellar_checks AS c SET state='unavailable',updated=unixepoch()
            WHERE state='pending' AND EXISTS(SELECT 1 FROM auto_queue q WHERE
            q.tic=c.tic AND q.sector=c.sector AND q.state='error')""")
        # Replenish in short batches. No repeated full-cache scans per task.
        if (
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='cache_sweep'"
            ).fetchone()
            and not db.execute(
                "SELECT 1 FROM stellar_anomalies WHERE evidence IS NULL LIMIT 1 OFFSET 255"
            ).fetchone()
        ):
            db.execute("""INSERT OR IGNORE INTO stellar_anomalies(seq)
                SELECT w.seq FROM cache_sweep w CROSS JOIN auto_queue q ON q.seq=w.seq
                WHERE w.outcome='kept' AND q.state='done' AND json_extract(q.result,'$.recycled') IS NULL
                AND NOT EXISTS(SELECT 1 FROM stellar_anomalies x WHERE x.seq=w.seq)
                ORDER BY w.seq LIMIT 2048""")
    return len(jobs)


def fixed_test(t, f, fit):
    """Fixed phase plus controls. A second sector can still share systematics."""
    p, d, epoch = fit["period_d"], fit["duration_h"] / 24, fit["epoch_bjd_tdb"]
    if not (
        np.isfinite(epoch) and 0.3 <= p <= 12 and 0 < d < p / 4 and fit["depth"] > 0
    ):
        raise ValueError("Invalid frozen ephemeris")
    test = recurrence.check(t, f, fit)
    # A primary eclipse can dominate the null distribution of the secondary.
    # Exclude its predicted window before comparing the opposite phase.
    keep = abs((t - epoch + p / 2) % p - p / 2) > 0.65 * d
    opposite = (
        recurrence.check(t[keep], f[keep], dict(fit, epoch_bjd_tdb=epoch + p / 2))
        if keep.sum() >= 40
        else dict(
            state="Insufficient coverage",
            depth=None,
            covered=0,
            higher=None,
            controls=0,
        )
    )
    depths = [[], []]
    for event in test["events"]:
        if event["depth"] is not None:
            depths[round((event["mid"] - epoch) / p) % 2].append(event["depth"])
    parity = [float(np.median(group)) if group else None for group in depths]
    cautions = []
    if opposite["state"] == "Repeat to inspect":
        cautions.append("Opposite-phase dips")
    elif opposite["state"] == "Insufficient coverage":
        cautions.append("Limited opposite-phase coverage")
    if min(map(len, depths)) < 2:
        cautions.append("Limited parity coverage")
    elif min(parity) < 0.4 * max(parity):
        cautions.append("Alternating or inconsistent depths")
    if test["depth"] is not None and test["depth"] < 0.4 * fit["depth"]:
        cautions.append("Shallow relative to training sector")
    state = {
        "Repeat to inspect": "caution" if cautions else "repeat",
        "Weak at fixed times": "weak",
    }.get(test["state"], "inconclusive")
    return state, dict(
        test=test,
        parity=parity,
        cautions=cautions,
        opposite={
            k: opposite[k] for k in ("state", "depth", "covered", "higher", "controls")
        },
    )


def excursions(t, f, e):
    """Symmetric multi-cadence residuals, scaled by empirical scatter at each width."""
    cadence = np.median(np.diff(t))
    trend = stellar.detrend(t, f, 0.35)
    y = f / trend - 1
    err = e / trend
    cuts = np.r_[0, np.cumsum(np.diff(t) > 1.5 * cadence)]
    out = {}
    for width in sorted(
        {max(3, round(minutes / 1440 / cadence)) for minutes in (8, 24, 60)}
    ):
        if width > len(y) // 10:
            continue

        def total(values):
            c = np.r_[0.0, np.cumsum(values)]
            return c[width:] - c[:-width]

        valid = cuts[width - 1 :] == cuts[: len(t) - width + 1]
        if valid.sum() < 100:
            continue
        mean = total(y) / width
        residual = mean - np.median(mean[valid])
        sigma = stellar.median_abs_deviation(residual[valid], scale="normal")
        z = residual / np.maximum(
            sigma, np.sqrt(np.maximum(0, total(err**2))) / width + 1e-15
        )
        for sign, key in ((1, "brightening"), (-1, "dip")):
            # Reject a single extreme cadence as well as windows across missing data.
            coherent = total((sign * y > 0).astype(float)) >= 0.75 * width
            ids = np.flatnonzero(valid & coherent & (sign * z >= 6))
            if not len(ids):
                continue
            for idx in ids[np.argsort(-sign * z[ids])[:12]]:
                block = sign * y[idx : idx + width]
                if np.max(block) > 0.6 * np.sum(block):
                    continue
                if sign * z[idx] > out.get(key, {}).get("contrast", 0):
                    out[key] = dict(
                        bjd_tdb=float((t[idx] + t[idx + width - 1]) / 2),
                        samples=width,
                        contrast=float(sign * z[idx]),
                        fraction=float(mean[idx]),
                    )
                break
    return out


def local_curve(tic, sector):
    ds = s.cached_dataset(f"tic-{tic}-s{sector}")
    if (
        not ds
        or len(ds["files"]) != 1
        or not recycle.trusted(ds["files"][0], tic, sector)
    ):
        raise ValueError("Missing or untrusted observation")
    rec = ds["files"][0]
    # blob() verifies the hash and never triggers a network restore.
    t, f, e, meta = stellar.photometry(s.blob(rec))
    if meta["TICID"] != tic or meta["SECTOR"] != sector:
        raise ValueError("FITS identity mismatch")
    return rec["sha256"], t, f, e


def run_one(i, offline, *, spare=False):
    db = a.reader()
    rows = db.execute("""SELECT c.tic,c.sector,c.fit,q.seq FROM stellar_checks c
        CROSS JOIN auto_queue q ON q.tic=c.tic AND q.sector=c.sector
        WHERE c.state='pending' AND q.state='done'
        ORDER BY c.prospective DESC,c.planned LIMIT 24""").fetchall()
    census = not rows and (offline or spare)
    if census:
        if not offline and time.time() - a.get("last_excursion", 0) < 2:
            return False
        rows = db.execute("""SELECT q.tic,q.sector,NULL,q.seq FROM stellar_anomalies x
            CROSS JOIN auto_queue q ON q.seq=x.seq
            WHERE x.evidence IS NULL AND q.state='done' AND json_extract(q.result,'$.recycled') IS NULL
            ORDER BY x.seq LIMIT 24""").fetchall()
        if not offline and rows:
            a.put(last_excursion=time.time())
    offset = i % len(rows) if rows else 0
    for tic, n, raw, seq in rows[offset:] + rows[:offset]:
        with instances.lock(f"claims/tic-{tic}") as held:
            if not held:
                continue
            if census:
                if db.execute(
                    "SELECT 1 FROM stellar_anomalies WHERE seq=? AND evidence IS NOT NULL",
                    (seq,),
                ).fetchone():
                    continue
            elif not db.execute(
                "SELECT 1 FROM stellar_checks WHERE tic=? AND sector=? AND state='pending'",
                (tic, n),
            ).fetchone():
                continue
            instances.status(
                i,
                f"Cached {'excursions' if census else 'repeat test'} · TIC {tic} · S{n}",
            )
            digest = None
            start = time.monotonic()
            try:
                digest, t, f, e = local_curve(tic, n)
                if census:
                    evidence = dict(excursions=excursions(t, f, e))
                else:
                    fit = json.loads(raw)
                    if digest == fit["sha256"]:
                        raise ValueError("Training and test inputs identical")
                    state, evidence = fixed_test(t, f, fit)
                evidence.update(sha256=digest, points=len(t))
            except (ValueError, OSError, KeyError, TypeError, ArithmeticError) as exc:
                state, evidence = "error", dict(error=str(exc)[:160])
            evidence.update(version=1, seconds=round(time.monotonic() - start, 4))
            with a.db() as c:
                if census:
                    c.execute(
                        "UPDATE stellar_anomalies SET digest=?,worker=?,updated=unixepoch(),evidence=? WHERE seq=? AND evidence IS NULL",
                        (digest, i, s.dumps(evidence), seq),
                    )
                else:
                    c.execute(
                        """UPDATE stellar_checks SET state=?,evidence=?,worker=?,updated=unixepoch()
                    WHERE tic=? AND sector=? AND state='pending'""",
                        (state, s.dumps(evidence), i, tic, n),
                    )
            return True
    return False


def step(i):
    state = a.storage_status()
    if min(state["disk_headroom_gib"], state["growth_headroom_gib"]) < 0.16:
        return False
    if (
        not a.reader()
        .execute("SELECT 1 FROM sqlite_master WHERE name='stellar_checks'")
        .fetchone()
    ):
        return False
    delay, reason = fleet.pace()
    if reason or not a.get("enabled") or not instances.active(i):
        return False
    offline = (
        bool(state["download_wait"])
        or a.get("archive_health", {}).get("until", 0) > time.time()
    )
    width = 1 if delay > 3 else 3 if offline else 2
    for slot in range(width):
        with instances.lock(f"workers/stellar-{slot}") as held:
            if held:
                return run_one(i, offline, spare=slot == 0 and delay <= 3)
    return False


def validate_repeats(limit=6):
    """Annotate repeats without searching the same grid again or rewriting decisions."""
    from . import vetting

    deadline = time.monotonic() + 8
    rows = (
        a.reader()
        .execute(
            """SELECT tic,sector,fit,evidence,prospective FROM stellar_checks
        WHERE state='repeat' AND json_type(evidence,'$.validation') IS NULL
        ORDER BY prospective DESC,planned,tic,sector LIMIT ?""",
            (limit,),
        )
        .fetchall()
    )
    completed = 0
    for tic, n, raw, original, prospective in rows:
        if time.monotonic() >= deadline or not a.get("enabled") or fleet.pace()[1]:
            break
        budget = a.storage_status()
        if min(budget["disk_headroom_gib"], budget["growth_headroom_gib"]) < 0.16:
            break
        with instances.lock(f"claims/tic-{tic}") as held:
            if not held:
                continue
            fit = json.loads(raw)
            prior = json.loads(original)
            try:
                t, f, meta, rec = vetting.curve(tic, n)
                if rec["sha256"] != prior["sha256"]:
                    raise ValueError("Follow-up input changed")
                metrics = vetting.variability(t, f, fit)
                warnings = vetting.source_warnings(meta, fit)
                warnings.extend(vetting.cycle_warnings(prior["test"]["events"], fit))
                if "residual_depth" not in metrics:
                    warnings.append("Insufficient variability coverage")
                elif metrics["residual_depth"] < 0.4 * fit["depth"]:
                    warnings.append("Weak after fitting smooth variability")
                if prospective:
                    peers = vetting.field_controls(tic, n, fit, meta, 6)
                    metrics["field_controls"] = peers
                    if any(p["state"] == "Repeat to inspect" for p in peers):
                        warnings.append("Timing also matches a comparison star")
                    if (
                        sum(
                            p["state"] in ("Repeat to inspect", "Weak at fixed times")
                            for p in peers
                        )
                        < 3
                    ):
                        warnings.append("Few usable comparison stars")
                verdict = dict(
                    metrics,
                    warnings=warnings,
                    state="caution" if warnings else "inspect",
                )
            except (ValueError, OSError, TypeError, KeyError, ArithmeticError) as exc:
                verdict = dict(state="error", error=str(exc)[:160])
            with a.db() as db:
                completed += db.execute(
                    """UPDATE stellar_checks
                    SET evidence=json_set(evidence,'$.validation',json(?))
                    WHERE tic=? AND sector=? AND evidence=?""",
                    (s.dumps(dict(verdict, at=int(time.time()))), tic, n, original),
                ).rowcount
    return completed
