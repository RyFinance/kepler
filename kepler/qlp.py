"""Bounded TESS full-frame follow-up for shortlist entries without SPOC coverage."""

import json
import time

import numpy as np
from astropy.io import fits

from . import autonomy as a
from . import recurrence, stellar
from . import store as s


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS qlp_checks(
        run TEXT,low REAL,sector INTEGER,updated INTEGER,data TEXT,
        PRIMARY KEY(run,low,sector))""")


def product(tic, sector):
    tid = f"{int(tic):016d}"
    n = f"s{int(sector):04d}"
    folders = "/".join(tid[i : i + 4] for i in range(0, 16, 4))
    return f"https://archive.stsci.edu/hlsps/qlp/{n}/{folders}/hlsp_qlp_tess_ffi_{n}-{tid}_tess_v01_llc.fits?download=1"


def read(record, tic, sector):
    with fits.open(s.blob(record)) as hd:
        h = hd[1].header
        if (int(hd[0].header["TICID"]), int(hd[0].header["SECTOR"])) != (tic, sector):
            raise ValueError("QLP observation identity mismatch")
        if h["TIMESYS"] != "TDB" or h["TIMEUNIT"] != "d":
            raise ValueError("Expected TDB days")
        z = hd[1].data
        col = "DET_FLUX" if "DET_FLUX" in z.names else "KSPSAP_FLUX"
        t = np.array(z["TIME"], float) + h["BJDREFI"] + h.get("BJDREFF", 0)
        columns = [col, col + "_ERR", col + "_SML", col + "_LAG"]
        flux = np.array([z[k] for k in columns], float)
        # All apertures must measure the same exposures for a fair comparison.
        ok = (
            (z["QUALITY"] == 0)
            & np.isfinite(t)
            & np.all(np.isfinite(flux) & (flux > 0), axis=0)
        )
        if ok.sum() < 100 or not np.all(np.diff(t[ok]) > 0):
            raise ValueError("Insufficient ordered QLP exposures")
        return t[ok], flux[:, ok]


def bridge(first, second):
    """Build a testable prediction only when both sector fits agree on a cycle count."""
    p, q = first["period_d"], second["period_d"]
    delta = first["epoch_bjd_tdb"] - second["epoch_bjd_tdb"]
    cycles = round(delta / p)
    if (
        not cycles
        or abs(q / p - 1) > 0.005
        or max(abs(delta / x - cycles) for x in (p, q)) > 0.35
        or second["events_sampled"] < 3
        or second["score"] < 7
        or first["score"] < 7
    ):
        return None
    return dict(
        period_d=delta / cycles,
        epoch_bjd_tdb=first["epoch_bjd_tdb"],
        duration_h=min(first["duration_h"], second["duration_h"]),
        depth=first["depth"],
        cycles=cycles,
    )


def check(tic, n, record, source, forecast=None):
    t, (flux, err, small, large) = read(record, tic, n)
    # Predictions are fixed before the new sector's independent fit.
    prediction = forecast or source
    frozen = recurrence.check(t, flux, prediction)
    frozen.pop("events")
    fit = stellar.analyze(t, flux, err, low=0.3 if source["period_d"] < 0.5 else 0.5)
    independent = {
        k: fit[k]
        for k in (
            "period_d",
            "epoch_bjd_tdb",
            "score",
            "events_sampled",
            "odd_even_z",
            "secondary_z",
            "depth",
            "duration_h",
            "flags",
        )
    }
    result = dict(
        tic=tic,
        sector=n,
        record=record,
        prediction=prediction,
        frozen=frozen,
        independent=independent,
        role="test" if forecast else "initial",
    )
    if not forecast and (new := bridge(source, independent)):
        result.update(role="timing fit", forecast=dict(new, anchor=n))
    if frozen["state"] == "Repeat to inspect":
        lo = recurrence.check(t, small, prediction)["depth"]
        hi = recurrence.check(t, large, prediction)["depth"]
        depth = frozen["depth"]
        result.update(
            small=lo,
            large=hi,
            blend=bool(
                lo is not None
                and hi is not None
                and 0 < lo < depth < hi
                and hi > 1.15 * lo
            ),
        )
    return result


def allowed():
    return (
        a.get("enabled") and not a.pace()[1] and not a.storage_status()["download_wait"]
    )


def attempt(run, low, tic, source_sector, split, prior):
    # A double-period search has its own key. Use its last training run for
    # coordinates only and preserve the multi-sector prediction unchanged.
    doubled = run.startswith("double/")
    meta = s.get(run.split("/")[-2] if doubled else run, "run")
    info = meta["summary"]
    if meta["key"] != f"tic-{tic}-s{source_sector}":
        raise ValueError("Wrong source run")
    source = dict(split)
    if not doubled and abs(info["period_d"] / split["period_d"] - 1) < 0.005:
        source.update(
            {
                k: info[k]
                for k in ("period_d", "epoch_bjd_tdb", "score", "duration_h", "depth")
            }
        )
    if not prior.get(0, {}).get("sectors"):
        url = s.query(
            "https://mast.stsci.edu/tesscut/api/v0.1/sector",
            ra=info["RA_OBJ"],
            dec=info["DEC_OBJ"],
        )
        rec = s.acquire("survey", url)
        sectors = coverage(rec, source_sector)
        return 0, dict(sectors=sectors, record=rec)
    used = {
        data["record"]["sha256"] for n, data in prior.items() if n and "record" in data
    }
    forecast = next(
        (data["forecast"] for data in prior.values() if data.get("forecast")), None
    )
    for n in prior[0]["sectors"]:
        if n in prior or n == source_sector:
            continue
        if (
            a.reader()
            .execute("SELECT 1 FROM auto_queue WHERE tic=? AND sector=?", (tic, n))
            .fetchone()
        ):
            continue
        if s.cached_dataset(f"tic-{tic}-s{n}"):
            continue
        try:
            rec = s.acquire("lc", product(tic, n))
            if rec["sha256"] in used or rec["sha256"] == meta["manifest"][0]["sha256"]:
                raise ValueError("Duplicate exposure product")
            return n, check(tic, n, rec, source, forecast)
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            return n, dict(error=str(exc)[:180])
    return None


def coverage(record, source):
    result = json.loads(s.blob(record).read_text())["results"]
    # Sector 94 switched to TGLC. Only earlier aperture products are comparable here.
    ids = {int(row["sector"]) for row in result}
    return sorted(
        (n for n in ids if 1 <= n < 94 and n != source),
        key=lambda n: (abs(n - source), n),
    )[:6]


def follow_one():
    """One request per existing report cycle, honoring pause, per-star locks and retries."""
    from . import deep_review, instances

    if not allowed():
        return
    with a.db() as db:
        initialize(db)
        deep_review.initialize(db)
        leads = db.execute("""SELECT r.key,json_extract(r.data,'$.request.minimum_days'),
            r.tic,json_extract(r.data,'$.training[#-1]'),r.data FROM deep_reviews r
          JOIN binary_checks b ON r.tic=b.tic WHERE r.key GLOB 'double/*' AND r.state='caution'
          AND json_array_length(r.data,'$.cautions')=1
          AND b.updated>=unixepoch()-2592000 AND json_array_length(b.data,'$.periods')=0
          ORDER BY r.updated DESC""").fetchall()
        leads += db.execute("""SELECT r.run,r.low,r.tic,r.sector,r.data FROM split_reviews r
          JOIN binary_checks b ON r.tic=b.tic WHERE r.state='recheck'
          AND b.updated>=unixepoch()-2592000 AND json_array_length(b.data,'$.periods')=0
          AND NOT EXISTS (SELECT 1 FROM split_followups f WHERE f.run=r.run AND f.low=r.low
              AND json_extract(f.data,'$.error') IS NULL)
          ORDER BY coalesce((SELECT max(updated) FROM qlp_checks q WHERE q.run=r.run AND q.low=r.low),0),r.tic""").fetchall()
    for run, low, tic, n, raw in leads:
        with instances.lock(f"claims/tic-{tic}") as owned:
            if not owned:
                continue
            prior = {
                k: json.loads(v)
                for k, v in a.reader().execute(
                    """SELECT sector,data FROM qlp_checks
                WHERE run=? AND low=? AND (json_extract(data,'$.error') IS NULL OR updated>unixepoch()-86400)
                ORDER BY updated,sector""",
                    (run, low),
                )
            }
            if (0 in prior and not prior[0].get("sectors")) or sum(
                "frozen" in x for x in prior.values()
            ) >= 3:
                continue
            if not allowed():
                return
            try:
                outcome = attempt(run, low, tic, n, json.loads(raw)["fit"], prior)
            except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
                outcome = 0, dict(error=str(exc)[:180])
            if outcome:
                sector, result = outcome
                with a.db() as db:
                    db.execute(
                        "INSERT OR REPLACE INTO qlp_checks VALUES(?,?,?,?,?)",
                        (
                            run,
                            low,
                            sector,
                            int(time.time()),
                            s.dumps(dict(result, tic=tic)),
                        ),
                    )
                return result


def summary(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='qlp_checks'").fetchone():
        return []
    lines = []
    for (
        tic,
        n,
        raw,
    ) in db.execute("""SELECT coalesce(r.tic,json_extract(q.data,'$.tic')),q.sector,q.data
          FROM qlp_checks q LEFT JOIN split_reviews r
          ON q.run=r.run AND q.low=r.low WHERE q.sector>0 OR json_type(q.data,'$.error') IS NOT NULL
          ORDER BY q.updated DESC LIMIT 10"""):
        row = json.loads(raw)
        label = f"TIC {tic} · QLP S{n}" if n else f"TIC {tic} · coverage lookup"
        if "error" in row:
            lines.append(f"{label} · unavailable, retry later")
            continue
        frozen = row["frozen"]
        text = f"{label} · {row['role']} · {frozen['state']} · independent fit {row['independent']['period_d']:.6f} d"
        if row.get("role") == "timing fit":
            text += (
                f" · prediction for later checks {row['forecast']['period_d']:.6f} d"
            )
        elif row.get("role") == "test":
            text += f" · {frozen['covered']} events covered"
        if row.get("blend"):
            text += " · deeper in larger aperture, check nearby stars"
        lines.append(text)
    return lines
