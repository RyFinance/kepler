"""Small, repeatable transit searches run by the existing local reports timer."""

import json
import math
import subprocess
import time
from collections import defaultdict
from itertools import combinations

from . import autonomy as a

BANDS = ((1.0, 10.0), (0.3, 1.0))


def _finite(value):
    """Replace non-finite floats before strict JSON storage."""
    if isinstance(value, dict):
        return {str(k): _finite(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(v) for v in value]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        try:
            return _finite(value.item())
        except (TypeError, ValueError):
            return value
    return value


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS deep_reviews(
        key TEXT PRIMARY KEY, tic INTEGER, updated INTEGER, attempts INTEGER,
        state TEXT, data TEXT)""")


def plan(db):
    """Use the latest close pair or triple. Never pick a split based on fit quality."""
    groups = defaultdict(list)
    for tic, n, run, pc in db.execute("""
        SELECT tic,sector,json_extract(result,'$.transit'),json_extract(target,'$.pc')
        FROM auto_queue WHERE state='done' AND json_extract(result,'$.transit') IS NOT NULL
        AND json_array_length(target,'$.known')=0 ORDER BY tic,sector
    """):
        groups[tic].append((n, run, pc))
    jobs = []
    for tic, rows in groups.items():
        choices = {}
        # At most four adjacent sector numbers can follow the first.
        # Avoid enumerating millions of distant combinations on long histories.
        for i, first in enumerate(rows):
            neighbors = [obs for obs in rows[i + 1 : i + 5] if obs[0] - first[0] <= 4]
            for size in (1, 2, 3):
                for tail in combinations(neighbors, size):
                    obs = (first, *tail)
                    choices[tuple(r[1] for r in obs)] = obs
        for obs in choices.values():
            priority = (
                -len(obs),
                min((x[2] for x in obs if x[2] is not None), default=float("inf")),
                tic,
                -obs[-1][0],
            )
            jobs.append((priority, tic, obs))
    for _, tic, obs in sorted(jobs):
        for low, high in BANDS:
            args = dict(
                tic=tic,
                sectors=[r[0] for r in obs[:-1]],
                holdout=obs[-1][0],
                minimum_days=low,
                maximum_days=high,
            )
            key = f"v1/{low}/{high}/" + "/".join(r[1] for r in obs)
            yield key, args


def with_double_periods(db):
    """Revisit alternating depths using the training fit alone to set a narrow band."""
    periods = dict(
        db.execute("""SELECT key,json_extract(data,'$.fit.period_d')
        FROM deep_reviews WHERE key GLOB 'v1/1.0/10.0/*' AND state!='error'
        AND json_extract(data,'$.fit.events')>=6
        AND json_extract(data,'$.fit.odd_even_z')>4
        AND json_extract(data,'$.fit.period_d') BETWEEN 1 AND 10""")
    )
    for key, args in plan(db):
        yield key, args
        if key in periods and len(args["sectors"]) >= 2:
            period = 2 * periods[key]
            yield (
                "double/" + key,
                dict(args, minimum_days=0.99 * period, maximum_days=1.01 * period),
            )


def queue(db):
    initialize(db)
    saved = {
        k: (state, attempts, updated)
        for k, state, attempts, updated in db.execute(
            "SELECT key,state,attempts,updated FROM deep_reviews"
        )
    }
    # One extra attempt for fits rejected by the old time-span limit. Keep
    # attempt counts intact. The new error message cannot trigger another retry.
    sparse = {
        key
        for (key,) in db.execute("""SELECT key FROM deep_reviews
        WHERE state='error' AND json_type(data,'$.sparse_training')='object'""")
    }
    retry_span = {
        key
        for (key,) in db.execute("""SELECT key FROM deep_reviews WHERE state='error'
        AND json_extract(data,'$.error') LIKE 'Use non-overlapping sectors spanning up to 125 days.%'""")
    }
    pending = []
    total = 0
    for key, args in with_double_periods(db):
        total += 1
        state, tries, updated = saved.get(key, ("", 0, 0))
        if (
            not state
            or key in retry_span
            or (
                state == "error"
                and key not in sparse
                and tries < 3
                and time.time() - updated >= tries * 1800
            )
        ):
            pending.append((tries, key, args))
    # Interleave the two bands for each star and advance past broken input.
    pending.sort(
        key=lambda row: (
            row[0],
            row[1].startswith("double/"),
            len(row[2]["sectors"]) == 1,
        )
    )
    return total, pending


def classify(result, stellar_periods=(), *, same_sector=False):
    """Only accelerate human review. Preserve negative and ambiguous results."""
    test = result["holdout"]
    fit = result["fit"]
    if test["state"] != "Repeat to inspect":
        if result.get("biweight_sectors"):
            return "inconclusive"
        return "weak" if test["state"] == "Weak at fixed times" else "inconclusive"
    reasons = list(test["warnings"])
    if any(
        p
        and p > 0
        and any(abs(fit["period_d"] / (p * h) - 1) < 0.01 for h in (0.5, 1, 2, 3, 4, 5))
        for p in stellar_periods
    ):
        reasons.append("Near a stellar period or its harmonic")
    if "odd_even_z" in fit and (fit["odd_even_z"] is None or fit["odd_even_z"] > 4):
        reasons.append("Odd/even depth discrepancy or missing parity")
    if "secondary_z" in fit and (
        fit["secondary_z"] is None or abs(fit["secondary_z"]) > 4
    ):
        reasons.append("Opposite-phase signal or insufficient phase coverage")
    if (
        test.get("depth") is not None
        and not 0.5 * fit["depth"] <= test["depth"] <= 2 * fit["depth"]
    ):
        reasons.append("Depth differs by more than a factor of two")
    if fit["events"] < 3 or fit["score"] < 7:
        reasons.append("Limited support in fitted sectors")
    if (result["ratio"] or 0) < 1.2:
        reasons.append(
            "Dimming and brightening scores are too close, or brightening dominates"
        )
    if fit["duration_h"] > fit["period_d"] * 24 * 0.1 or not 0 < fit["depth"] <= 0.05:
        reasons.append("Broad or deep signal")
    if test.get("residual_depth") is None:
        reasons.append("Smooth variability test unavailable")
    if not same_sector and len(test.get("field_controls", [])) < 3:
        reasons.append("Insufficient detector comparisons")
    result["cautions"] = reasons
    if reasons:
        return "caution"
    return "recheck" if same_sector else "inspect"


async def advance(call):
    from . import instances

    if not a.get("enabled") or a.pace()[1] or a.storage_limit():
        with a.db() as db:
            return len(queue(db)[1])
    remaining, _ = await instances.dispatch(call)
    return remaining


async def run_job(call, job, identifier=None):
    tries, key, args = job
    try:
        result = await call("fit_transits", **args)
        if (
            result["tic"] != args["tic"]
            or result["training"] != args["sectors"]
            or result["holdout"]["sector"] != args["holdout"]
        ):
            raise ValueError("Unexpected observation split")
        with a.db() as db:
            periods = {
                n: p
                for n, p in db.execute(
                    """SELECT sector,json_extract(result,'$.stellar_period')
                FROM auto_queue WHERE tic=? AND state='done'""",
                    (args["tic"],),
                )
                if n in args["sectors"] or n == args["holdout"]
            }
        result["stellar_periods"] = periods
        state = classify(result, periods.values())
        if key.startswith("double/"):
            result["parent_search"] = key.removeprefix("double/")
            if state in ("inspect", "caution"):
                result["cautions"].append(
                    "Double-period refit uses a previously tested sector. Check for an eclipsing binary and verify on new data."
                )
                state = "caution"
    except Exception as exc:
        state = "error"
        result = {"error": str(exc)[:200]}
        from .vetting import SparseTraining

        if isinstance(exc, SparseTraining):
            result["sparse_training"] = exc.coverage
    result["request"] = args
    if identifier is not None:
        result["instance"] = identifier
    clean = _finite(result)
    try:
        raw = json.dumps(clean, allow_nan=False)
    except (TypeError, ValueError) as exc:
        state = "error"
        raw = json.dumps(
            {
                "error": f"Unserializable result: {str(exc)[:160]}",
                "request": args,
                "instance": identifier,
            },
            allow_nan=False,
        )
    with a.db() as db:
        saved = db.execute(
            """INSERT INTO deep_reviews VALUES(?,?,?,?,?,?)
        ON CONFLICT(key) DO UPDATE SET updated=excluded.updated,attempts=excluded.attempts,
        state=excluded.state,data=excluded.data WHERE deep_reviews.state='error' AND deep_reviews.attempts=?""",
            (
                key,
                args["tic"],
                int(time.time()),
                tries + 1,
                state,
                raw,
                tries,
            ),
        ).rowcount
    if saved and state == "inspect":
        message = f"Independent timing match · TIC {args['tic']} · inspect in Reports"
        a.put(**{"latest-alert": message})
        try:
            a.notify(message)
        except (OSError, subprocess.SubprocessError):
            a.put(deep_notification_failed=True)
    return state


def summary(db):
    from . import calibration, split_review

    initialize(db)
    groups = dict(db.execute("SELECT state,count(*) FROM deep_reviews GROUP BY state"))
    done = sum(groups.values()) - groups.get("error", 0)
    recent = db.execute(
        "SELECT count(*) FROM deep_reviews WHERE updated>=? AND state!='error'",
        (int(time.time()) - 21600,),
    ).fetchone()[0]
    lines = [
        f"Local period searches · {done} completed · {recent} in six hours · {groups.get('error', 0)} errors",
        f"{groups.get('inspect', 0)} for inspection · {groups.get('caution', 0)} with cautions · {groups.get('weak', 0)} weak · {groups.get('inconclusive', 0)} inconclusive",
    ]
    for tic, data in db.execute(
        "SELECT tic,data FROM deep_reviews WHERE state='inspect' ORDER BY updated DESC LIMIT 5"
    ):
        x = json.loads(data)
        t = x["holdout"]
        sectors = ", ".join(str(n) for n in x["training"])
        lines.append(
            f"TIC {tic} · fitted sectors {sectors} → S{t['sector']} · {x['fit']['period_d']:.6f} days · {t['depth'] * 1e6:.0f} ppm · verify host and catalog"
        )
    for (
        tic,
        period,
        sector,
    ) in db.execute("""SELECT tic,json_extract(data,'$.fit.period_d'),
            json_extract(data,'$.holdout.sector') FROM deep_reviews
            WHERE key GLOB 'double/*' AND state='caution' ORDER BY updated DESC LIMIT 5"""):
        lines.append(
            f"Double-period match · TIC {tic} · {period:.6f} d · S{sector} previously checked · verify host and binary risk"
        )
    lines.extend(split_review.summary(db))
    lines.extend(calibration.summary(db))
    return lines


def field_queue(db):
    db.execute("""CREATE TABLE IF NOT EXISTS faint_checks(
        tic INTEGER, sector INTEGER, pixels TEXT, gaia TEXT, data TEXT,
        updated INTEGER, PRIMARY KEY(tic,sector))""")
    return db.execute("""WITH images AS (
        SELECT tic, sector, json_extract(result,'$.image.pixels.sha256') pixels,
            json_extract(result,'$.image.gaia.sha256') gaia,
            max(json_extract(result,'$.unmatched')) OVER (PARTITION BY tic) flagged,
            count(*) OVER (PARTITION BY tic) sectors
        FROM auto_queue WHERE state='done' AND json_type(result,'$.image')='object')
        SELECT i.tic,i.sector,i.pixels,i.gaia FROM images i
        LEFT JOIN faint_checks f ON i.tic=f.tic AND i.sector=f.sector
        WHERE i.sectors>1 AND (f.pixels IS NOT i.pixels OR f.gaia IS NOT i.gaia
             OR (json_type(f.data,'$.error') IS NOT NULL AND f.updated<unixepoch()-21600))
        ORDER BY flagged DESC,sectors DESC,i.tic,i.sector LIMIT 3""").fetchall()


async def advance_fields(call):
    with a.db() as db:
        jobs = field_queue(db)
    for tic, n, pixels, gaia in jobs:
        if not a.get("enabled") or a.pace()[1] or a.storage_limit():
            break
        try:
            result = (await call("inspect_field", tic=tic, sector=n, faint=True))[
                "faint"
            ]
            if result["pixels"] != pixels or result["gaia"] != gaia:
                raise ValueError("Input changed during comparison")
        except (OSError, KeyError, TypeError, ValueError) as exc:
            result = {"error": str(exc)[:200]}
        with a.db() as db:
            db.execute(
                "INSERT OR REPLACE INTO faint_checks VALUES(?,?,?,?,?,?)",
                (
                    tic,
                    n,
                    pixels,
                    gaia,
                    json.dumps(result, allow_nan=False),
                    int(time.time()),
                ),
            )


def repeated_positions(rows):
    from itertools import combinations
    from math import cos, hypot, radians

    fields = defaultdict(list)
    for tic, n, data in rows:
        for peak in json.loads(data).get("peaks", []):
            fields[tic].append((n, peak))
    matches = []
    for tic, sources in fields.items():
        for (n, p), (other, q) in combinations(sources, 2):
            if n == other:
                continue
            dra = (p["ra"] - q["ra"] + 180) % 360 - 180
            sep = 3600 * hypot(
                dra * cos(radians((p["dec"] + q["dec"]) / 2)), p["dec"] - q["dec"]
            )
            if sep <= 10:
                matches.append((tic, n, other, p["ra"], p["dec"]))
                break
    return matches


def field_summary(db):
    rows = db.execute("""SELECT f.tic,f.sector,f.data FROM faint_checks f
       JOIN auto_queue q ON f.tic=q.tic AND f.sector=q.sector
       WHERE f.pixels=json_extract(q.result,'$.image.pixels.sha256')
         AND f.gaia=json_extract(q.result,'$.image.gaia.sha256') ORDER BY f.tic,f.sector""").fetchall()
    matches = repeated_positions(rows)
    errors = sum("error" in json.loads(row[2]) for row in rows)
    lines = [
        f"Faint sources · {len(rows) - errors} images checked · {len(matches)} fields with repeat peaks · {errors} errors"
    ]
    for tic, n, other, ra, dec in matches[:5]:
        lines.append(
            f"TIC {tic} field · S{n} and S{other} · RA {ra:.5f}°, Dec {dec:.5f}° · check for catalog sources or blends"
        )
    return lines
