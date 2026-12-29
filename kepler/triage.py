"""Offline and streaming cache sweeps. Only raw, recoverable survey copies are expendable."""

import json
import shutil
import sqlite3
import stat

from . import autonomy as a
from . import compact, recycle
from .local_focus import TIC
from . import store as s


def plan():
    with a.db() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS cache_sweep(
          seq INTEGER PRIMARY KEY, tier TEXT, outcome TEXT, worker INTEGER,
          detail TEXT, digest TEXT, saved INTEGER DEFAULT 0);
        CREATE INDEX IF NOT EXISTS sweep_priority ON cache_sweep(tier DESC,seq) WHERE outcome IS NULL;
        CREATE INDEX IF NOT EXISTS sweep_pending ON cache_sweep(seq) WHERE outcome IS NULL;
        CREATE INDEX IF NOT EXISTS sweep_expert ON expert_cases(tic,state);
        CREATE INDEX IF NOT EXISTS sweep_cal ON calibration_rechecks(tic,state);
        CREATE INDEX IF NOT EXISTS sweep_trials ON calibration_trials(tic);
        CREATE INDEX IF NOT EXISTS sweep_rd ON rd_star(tic);
        INSERT OR IGNORE INTO cache_sweep(seq) SELECT seq FROM auto_queue
          WHERE state='done' AND json_extract(result,'$.recycled') IS NULL;
        UPDATE cache_sweep SET tier='priority' WHERE outcome IS NULL AND tier IS NULL AND seq IN (
          SELECT q.seq FROM auto_queue q INDEXED BY cleanup_hot
          WHERE q.state='done' AND json_extract(q.result,'$.recycled') IS NULL
          AND json_extract(q.result,'$.score')<7
          AND NOT EXISTS(SELECT 1 FROM deep_reviews WHERE tic=q.tic AND state!='weak')
          AND NOT EXISTS(SELECT 1 FROM split_reviews WHERE tic=q.tic AND state!='weak')
          AND ((SELECT count(*) FROM split_reviews WHERE run=json_extract(q.result,'$.transit') AND state='weak' AND low IN (0.3,1))=2
            OR (SELECT count(*) FROM deep_reviews WHERE tic=q.tic AND state='weak' AND instr(key,'/'||json_extract(q.result,'$.transit'))>0)>=2));
        """)

    if a.get("pack_kept", False):
        from . import plot_sweep

        with sqlite3.connect(s.ROOT / "plot_sweep.sqlite", timeout=30) as queue:
            plot_sweep.queue(queue, refresh=True)


def protected(tic, r):
    return (
        tic == TIC
        or not r.get("reasons")
        or r.get("matches")
        or r.get("review")
        or r.get("followup")
        or r.get("bursts")
        or r.get("unmatched")
        or (
            r.get("quick_check", {}).get("state") == "Repeat to inspect"
            and r["score"] >= 7
            and r.get("dips", 0) >= 3
        )
    )


def tier(db, row):
    seq, tic, n, raw = row
    r = json.loads(raw)
    quick = r.get("quick_check", {})
    if protected(tic, r):
        return "keep"
    if db.execute(
        """SELECT 1 FROM auto_queue h WHERE tic=?1 AND (
        state NOT IN ('done','waiting') OR json_array_length(target,'$.known') IS NOT 0
        OR (state='done' AND (json_extract(result,'$.review') IS NOT 0
        OR json_extract(result,'$.bursts') IS NOT 0 OR json_extract(result,'$.unmatched')>0
        OR json_extract(result,'$.followup') IS NOT NULL)))
        UNION ALL SELECT 1 FROM expert_cases WHERE tic=?1 AND state NOT IN ('weak','superseded')
        UNION ALL SELECT 1 FROM deep_reviews WHERE tic=?1 AND state IN ('inspect','recheck','error')
        UNION ALL SELECT 1 FROM split_reviews WHERE tic=?1 AND state IN ('inspect','recheck','error')
        UNION ALL SELECT 1 FROM calibration_rechecks WHERE tic=?1 AND state!='weak'
        UNION ALL SELECT 1 FROM calibration_trials WHERE tic=?1 AND result IS NULL
        LIMIT 1""",
        (tic,),
    ).fetchone():
        return "keep"
    # Each injection trial uses exactly one sector. Keep that input until the
    # round concludes. Old or incomplete records retain the wider protection.
    study = db.execute(
        "SELECT rd_star.* FROM rd_star JOIN rd_round USING(family,num) WHERE tic=? AND decision IS NULL",
        (tic,),
    )
    record = study.fetchone()
    if record:
        fields = dict(zip((col[0] for col in study.description), record, strict=True))
        data = json.loads(fields.get("data") or "{}")
        if (
            not quick
            or type(data.get("sector")) is not int
            or data.get("error")
            or not data.get("run")
        ):
            return "keep"
        if data["sector"] == n or data["run"] == r.get("transit"):
            return "study"
    if r.get("strict_check"):
        return "strict"
    if db.execute(
        """SELECT 1 FROM deep_reviews WHERE tic=?1 AND state!='weak'
        UNION ALL SELECT 1 FROM split_reviews WHERE tic=?1 AND state!='weak'""",
        (tic,),
    ).fetchone():
        return "strict"
    # Only a clearly negative, well-sampled pair can bypass the blind refit.
    if (
        quick.get("adequate")
        and quick.get("state") == "Weak at fixed times"
        and quick.get("covered", 0) >= 3
        and quick.get("controls", 0) >= 50
        and 0 < r["score"] < 7
        and r.get("dips", 3) < 2
    ):
        return "negative"
    if (
        r["score"] < 7
        and db.execute(
            """SELECT
       (SELECT count(DISTINCT low) FROM split_reviews WHERE run=?1 AND low IN (0.3,1) AND state='weak')=2
       OR (SELECT count(*) FROM deep_reviews WHERE tic=?2 AND state='weak' AND instr(key,'/'||?1)>0)>=2""",
            (r["transit"], tic),
        ).fetchone()[0]
    ):
        return "negative"
    return "strict"


def alternate(t, f, e):
    """Alternate detrending, time-binned blind BLS, unbinned peak verification."""
    import numpy as np

    from . import fast_bls, stellar

    # Reuse the gap-aware median filter, without computing a second periodogram.
    trend = stellar.detrend(t, f, 0.75)
    y = f / trend
    noise = stellar.median_abs_deviation(y, scale="normal")
    if not np.isfinite(noise) or noise < 1e-12:
        raise ValueError("invalid scatter")
    err = np.maximum(e / trend, noise)
    # Inverse-variance bins of at most 8 min vs minimum box width 65 min.
    group = ((t - t[0]) * 180).astype(int)
    w = 1 / err**2
    total = np.bincount(group, w)
    used = total > 0

    def mean(v):
        return np.bincount(group, v * w)[used] / total[used]

    binned = stellar.BoxLeastSquares(mean(t), mean(y), 1 / np.sqrt(total[used]))
    span = np.ptp(t)
    periods = 1 / np.linspace(
        1 / 0.3,
        1 / min(14, span / 2),
        int(np.ceil((1 / 0.3 - 1 / min(14, span / 2)) * span**2 / 0.045)) + 1,
    )
    durations = np.array([0.045, 0.065, 0.085, 0.105, 0.13, 0.16, 0.2])
    peak = -np.inf
    for start in range(0, len(periods), 60000):
        power = fast_bls.power(
            binned, periods[start : start + 60000], durations, 10, True
        )
        if not np.isfinite(power).all():
            raise ValueError("invalid search power")
        j = power.argmax()
        if power[j] > peak:
            peak = power[j]
            k = start + j
    full = stellar.BoxLeastSquares(t, y, err)
    fit = full.power(
        np.linspace(periods[max(0, k - 1)], periods[min(len(periods) - 1, k + 1)], 51),
        durations,
        oversample=25,
        objective="snr",
    )
    j = fit.power.argmax()
    p, d, epoch = [fit[name][j] for name in ("period", "duration", "transit_time")]
    counts = full.compute_stats(p, d, epoch)["per_transit_count"]
    return dict(
        period_d=p,
        score=np.maximum(peak, fit.power[j]),
        depth=fit.depth[j],
        events_sampled=np.sum(counts >= 2),
        epoch_bjd_tdb=epoch,
    )


def check(path, tic, n):
    from . import stellar

    return evaluate(stellar.photometry(path), tic, n)


def evaluate(curve, tic, n):
    import numpy as np

    t, f, e, m = curve
    if (
        m["TICID"] != tic
        or m["SECTOR"] != n
        or len(t) < 500
        or np.ptp(t) < 10
        or len(t) * np.median(np.diff(t)) < 0.55 * np.ptp(t)
    ):
        return False, "identity or coverage"
    fit = alternate(t, f, e)
    summary = {
        k: float(fit[k])
        for k in ("period_d", "score", "depth", "events_sampled", "epoch_bjd_tdb")
    }
    detail = json.dumps(summary, allow_nan=False)
    return negative(summary), detail


def negative(summary):
    return (
        0 < summary["score"] < 7
        and summary["events_sampled"] >= 3
        and summary["depth"] > 0
    )


def first_pass(ds, tic, n):
    """Reuse the verified photometry that both science engines just read."""
    from . import lab

    (rec,) = ds["files"]
    digest = rec["sha256"]
    path = s.ROOT / digest
    if not recycle.trusted(rec, tic, n) or not path.is_file():
        return None
    try:
        _, detail = evaluate(lab._survey_curve(path, digest), tic, n)
    except (ValueError, ArithmeticError, KeyError, OSError):
        # Keep the scan and let the reviewer retry using the source directly.
        return None
    return dict(sha256=digest, tic=tic, sector=n, detail=detail)


def verdict(r, path, tic, n, digest):
    check_data = r.get("strict_check") or {}
    if (check_data.get("sha256"), check_data.get("tic"), check_data.get("sector")) != (
        digest,
        tic,
        n,
    ):
        return check(path, tic, n)
    detail = check_data["detail"]
    if detail == "identity or coverage":
        return False, detail
    return negative(json.loads(detail)), detail


def outputs(db, ds, ids):
    runs = {
        x[0]
        for x in db.execute(
            "SELECT id FROM records WHERE kind='run' AND json_extract(data,'$.dataset')=?",
            (ds["id"],),
        )
    }
    if (
        len(runs) != 2
        or runs != set(ids)
        or db.execute(
            """SELECT 1 FROM records WHERE kind='review' AND json_extract(data,'$.run') IN (?,?)
        UNION ALL SELECT 1 FROM tasks WHERE run IN (?,?)""",
            ids + ids,
        ).fetchone()
    ):
        return False
    for rid in ids:
        meta = s.get(rid, "run")
        if meta["manifest"] != ds["files"]:
            return False
        p = s.ROOT / (rid + ".json.gz")
        if p.is_file():
            if s.sha(p) != meta["sha256"]:
                return False
        elif meta.get("compact_plots"):
            from . import result_archive

            if result_archive.read(rid, meta["sha256"]) is None:
                return False
        elif not db.execute(
            "SELECT 1 FROM retired_plots WHERE run=? AND original_sha=? AND length(body)>0",
            (rid, meta["sha256"]),
        ).fetchone():
            return False
    return True


def enabled(db):
    return bool(
        db.execute("""SELECT count(*)=3 AND EXISTS(
        SELECT 1 FROM auto_settings WHERE key IN ('downloads_paused','stream_pipeline') AND value='true')
        FROM auto_settings WHERE key IN ('enabled','recycle_enabled','cache_sweep') AND value='true'""").fetchone()[
            0
        ]
    )


def process(row, i, *, cold=False):
    seq, tic, n, raw = row
    db = a.reader()
    level = tier(db, row)

    def finish(reason):
        if cold:
            return
        with a.db() as c:
            c.execute(
                "UPDATE cache_sweep SET worker=?,tier=?,outcome='kept',detail=? WHERE seq=?",
                (i, level, reason, seq),
            )

    if level in ("keep", "study"):
        return finish("protected")
    r = json.loads(raw)
    ids = r["transit"], r["stellar"]
    key = f"tic-{tic}-s{n}"
    ds = s.cached_dataset(key)
    if not ds or len(ds["files"]) != 1 or not recycle.trusted(ds["files"][0], tic, n):
        return finish("source")
    rec = ds["files"][0]
    digest = rec["sha256"]
    path = s.ROOT / digest
    packed = False
    if not path.exists() and (cold or r.get("quick_check")):
        from . import lcpack

        path = lcpack.archive(digest)
        packed = True
    before = path.lstat()
    if (
        not stat.S_ISREG(before.st_mode)
        or before.st_nlink != 1
        or before.st_mode & 0o222
        or (not packed and s.sha(path) != digest)
    ):
        return finish("shared or unverifiable")
    if not outputs(db, ds, ids):
        return finish("references or missing output")
    # open_local verifies the decoded bytes against the original FITS digest.
    source = lcpack.open_local(digest) if packed else path
    detail = "weak repeat checks"
    if cold:
        from .cold_cache import eligible

        if level != "strict" or not eligible(db, row):
            return
    elif level == "strict" or packed:
        clear, detail = verdict(r, source, tic, n, digest)
        if not clear:
            return finish(detail)
    with a.db() as c:
        c.execute("BEGIN IMMEDIATE")
        if (
            not enabled(c)
            or (cold and not eligible(c, row))
            or (
                not cold
                and not c.execute(
                    "SELECT 1 FROM cache_sweep WHERE seq=? AND outcome IS NULL", (seq,)
                ).fetchone()
            )
        ):
            return
        if (
            c.execute(
                "SELECT seq,tic,sector,result FROM auto_queue WHERE seq=? AND state='done' AND json_extract(result,'$.recycled') IS NULL",
                (seq,),
            ).fetchone()
            != row
            or tier(c, row) != level
            or s.cached_dataset(key, connection=c) != ds
            or not outputs(c, ds, ids)
        ):
            if cold:
                return
            c.execute(
                "UPDATE cache_sweep SET tier=?,worker=?,outcome='kept',detail='changed' WHERE seq=?",
                (level, i, seq),
            )
            return
        size = compact.size(before)
        c.execute(
            "INSERT OR REPLACE INTO recycled_curves VALUES(?,?,?,?,?,unixepoch(),NULL)",
            (digest, tic, n, rec["source"], size),
        )
        c.execute(
            "UPDATE auto_queue SET result=json_set(result,'$.recycled',unixepoch()) WHERE seq=?",
            (seq,),
        )
        c.execute(
            "UPDATE cache_sweep SET tier=?,worker=?,outcome='recorded',detail=CASE WHEN ? THEN detail ELSE ? END,digest=? WHERE seq=?",
            ("cold" if cold else level, i, cold, detail, digest, seq),
        )
    now = path.lstat()
    if (now.st_ino, now.st_ctime_ns, now.st_nlink) == (
        before.st_ino,
        before.st_ctime_ns,
        1,
    ):
        path.unlink()
        with a.db() as c:
            c.execute(
                "UPDATE cache_sweep SET outcome='removed',saved=? WHERE seq=?",
                (size, seq),
            )


def requested():
    if a.get("stream_pipeline", False) or not a.get("cache_sweep", False):
        return False
    if a.get("downloads_paused", False):
        return True
    if not a.get("survey_cap_bytes", 0) or not a.storage_status().get("cap_cleanup"):
        return False
    from .instances import lock

    with lock("sweep-plan") as held:
        if held and not a.get("downloads_paused", False):
            plan()
            a.put(downloads_paused=True, message="Cache ceiling · offline cleanup")
    return True


def step(i, only=None):
    from . import instances

    db = a.reader()
    if not enabled(db) or shutil.disk_usage(s.ROOT).free < 2 * a.GIB:
        return False
    rows = db.execute(
        """SELECT q.seq,q.tic,q.sector,q.result FROM cache_sweep w CROSS JOIN auto_queue q ON q.seq=w.seq
       WHERE w.outcome IS NULL AND (?1 IS NULL OR w.seq=?1) AND (w.tier IS NOT 'live' OR
           NOT EXISTS(SELECT 1 FROM auto_queue other WHERE other.tic=q.tic AND other.state='running'))
       ORDER BY w.tier DESC,w.seq LIMIT 32""",
        (only,),
    ).fetchall()
    offset = (i - 1) % len(rows) if rows else 0
    for row in rows[offset:] + rows[:offset]:
        seq, tic, n, raw = row
        with instances.lock(f"claims/tic-{tic}") as held:
            if not held or db.execute(
                "SELECT outcome FROM cache_sweep WHERE seq=?", (seq,)
            ).fetchone() != (None,):
                continue
            live = a.get("stream_pipeline", False)
            instances.status(
                i,
                f"Checking signal · TIC {tic}"
                if live
                else f"Offline triage · TIC {tic}",
            )
            try:
                process(row, i)
            except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
                with a.db() as c:
                    c.execute(
                        "UPDATE cache_sweep SET worker=?,outcome='error',detail=? WHERE seq=? AND outcome IS NULL",
                        (i, str(exc)[:160], seq),
                    )
            if live:
                with a.db() as c:
                    c.execute(
                        """UPDATE search_instances SET last=(SELECT 'TIC '||?||' · '||tier||' · '||outcome
                        FROM cache_sweep WHERE seq=?) WHERE id=? AND EXISTS(
                        SELECT 1 FROM cache_sweep WHERE seq=? AND outcome IS NOT NULL)""",
                        (tic, seq, i, seq),
                    )
            return True
    if a.get("stream_pipeline", False):
        return False
    if a.get("pack_kept", False) and (s.ROOT / "plot_sweep.sqlite").is_file():
        from . import plot_sweep

        with sqlite3.connect(s.ROOT / "plot_sweep.sqlite", timeout=30) as queue:
            if queue.execute(
                "SELECT 1 FROM plots WHERE amount IS NULL LIMIT 1"
            ).fetchone():
                instances.status(i, "Offline triage · verifying plots")
                return plot_sweep.one(queue, i)
    return False


def savings():
    packed = archives = plots = verified = todo = errors = 0
    if a.get("pack_kept", False):
        with sqlite3.connect(
            f"file:{s.ROOT}/pack_sweep.sqlite?mode=ro", uri=True
        ) as cache:
            packed, archives, remaining, errors = (
                cache.execute("""SELECT count(*),coalesce(sum(saved),0),
            count(*) FILTER(WHERE state='packed'),count(*) FILTER(WHERE state LIKE 'error%') FROM packed""").fetchone()
            )
        with sqlite3.connect(
            f"file:{s.ROOT}/plot_sweep.sqlite?mode=ro", uri=True
        ) as cache:
            verified, plots, todo = (
                cache.execute("""SELECT count(*) FILTER(WHERE amount>0),coalesce(sum(amount),0),
                count(*) FILTER(WHERE amount IS NULL) FROM plots""").fetchone()
            )
        todo += remaining
    return packed, archives, plots, verified, todo, errors


def progress(db):
    total, done, removed, saved, errors = db.execute("""SELECT count(*),count(outcome),
      count(*) FILTER(WHERE outcome='removed'),coalesce(sum(saved),0),
      count(*) FILTER(WHERE outcome IN ('error','recorded')) FROM cache_sweep""").fetchone()
    _, archives, plots, _, _, extra = savings()
    saved += archives + plots + a.get("sweep_filesystem_saved", 0)
    errors += extra
    return (
        f"Offline cleanup · {done:,}/{total:,} checked · {removed:,} removed · "
        f"{saved / 1e9:.2f} GB reclaimed · {errors:,} held for review · downloads paused"
    )


def monitor(report):
    """Local progress report. One notification when the current pass drains."""
    import time

    from .instances import lock

    with lock("sweep-progress") as held:
        if not held:
            return
        db = a.reader()
        measured = 0
        while enabled(db):
            rows = db.execute("""SELECT tier,outcome,count(*),sum(saved)
                FROM cache_sweep GROUP BY 1,2""").fetchall()
            pending = sum(n for _, state, n, _ in rows if state is None)
            saved = sum(amount for *_, amount in rows)
            packed, archives, plots, verified, todo, _ = savings()
            if a.get("pack_kept", False):
                kept = sum(n for _, state, n, _ in rows if state == "kept")
                pending += todo + max(0, kept - packed)
            saved += archives + plots + a.get("sweep_filesystem_saved", 0)
            message = progress(db)
            free = shutil.disk_usage(s.ROOT).free
            if not pending or time.monotonic() >= measured:
                size = a.usage(allocated=True)
                stamp = time.strftime("%H:%M:%S %Z")
                a.put(usage_sample=dict(at=time.time(), size=size, free=free))
                measured = time.monotonic() + 90
            lines = [
                "# Kepler offline cleanup",
                time.strftime("%Y-%m-%d %H:%M:%S %Z"),
                "",
                message,
                "",
                f"Survey storage {size / 1e9:.2f} GB at {stamp}. Mac free space {free / 1e9:.2f} GB. Survey limit {a.get('survey_cap_bytes', 0) / 1e9:g} GB.",
                "",
                f"FITS compression saved {archives / 1e9:.2f} GB. Verified reconstruction of {verified:,} plots saved {plots / 1e9:.2f} GB.",
                "",
                "| Tier | Result | Observations | GB reclaimed |",
                "|---|---|---:|---:|",
            ]
            for tier, state, n, amount in rows:
                lines.append(
                    f"| {tier or 'Unclassified'} | {state or 'pending'} | {n:,} | {amount / 1e9:.3f} |"
                )
            if not pending:
                lines.extend(
                    [
                        "",
                        f"Pass complete. Kepler occupies {size / 1e9:.2f} GB. Downloads remain paused.",
                    ]
                )
                if size > a.get("survey_cap_bytes", 0):
                    lines.append(
                        "Kepler remains over budget. Protected files were retained."
                    )
            tmp = report.with_suffix(".md.tmp")
            tmp.write_text("\n".join(lines) + "\n")
            tmp.replace(report)
            if not pending:
                a.note(message)
                a.notify(
                    f"Offline cleanup complete · {saved / 1e9:.2f} GB reclaimed · {size / 1e9:.2f} GB remaining"
                )
                return
            time.sleep(30)


if __name__ == "__main__":
    import sys
    from pathlib import Path

    monitor(Path(sys.argv[1]))
