"""Experimental source-only timing fit for projecting to unseen sectors."""

import numpy as np
from scipy.optimize import least_squares


def refine(t, flux, fit):
    """Return timing corrections only. Keep original depth and duration for verification."""
    p, d, epoch = fit["period_d"], fit["duration_h"] / 24, fit["epoch_bjd_tdb"]
    if not 0 < d < p / 4 or not fit["depth"] > 0 or len(t) < 40:
        return None
    if not np.all(np.diff(t) > 0) or not np.isfinite(flux).all():
        raise ValueError("Invalid source series")
    blocks = []
    for k in range(
        int(np.ceil((t[0] - epoch) / p)), int(np.floor((t[-1] - epoch) / p)) + 1
    ):
        center = epoch + k * p
        lo, hi = np.searchsorted(t, [center - 1.9 * d, center + 1.9 * d])
        x = (t[lo:hi] - center) / d
        y = flux[lo:hi]
        left, right = x < -1, x > 1
        if min(left.sum(), right.sum(), (abs(x) < 0.5).sum()) < 6:
            continue
        base = np.interp(
            x,
            [np.median(x[left]), np.median(x[right])],
            [np.median(y[left]), np.median(y[right])],
        )
        if np.min(base) <= 0:
            continue
        blocks.append((k, x, (1 - y / base) / fit["depth"]))
    if len(blocks) < 4:
        return None
    first, last = blocks[0][0], blocks[-1][0]
    x = np.concatenate([b[1] for b in blocks])
    y = np.concatenate([b[2] for b in blocks])
    frac = np.concatenate(
        [np.full_like(b[1], (b[0] - first) / (last - first)) for b in blocks]
    )
    outside = y[abs(x) > 1]
    scale = max(0.05, 1.4826 * np.median(abs(outside - np.median(outside))))

    def residual(params):
        a, b, width, depth = params
        distance = abs(x - ((1 - frac) * a + frac * b))
        return y - depth * np.clip((0.5 - distance / width) / 0.2, 0, 1)

    result = least_squares(
        residual,
        [0, 0, 1.2, 1],
        bounds=([-0.6, -0.6, 0.6, 0.25], [0.6, 0.6, 1.8, 2.5]),
        loss="soft_l1",
        f_scale=scale,
        max_nfev=40,
    )
    if not result.success or np.any(result.active_mask):
        return None
    a, b, _, _ = result.x
    change = (b - a) * d / (last - first)
    return dict(
        period_d=float(p + change), epoch_bjd_tdb=float(epoch + a * d - first * change)
    )


def compare(tic, source, other, info, digest):
    """Freeze correction on the source before loading any comparison data."""
    from . import recurrence, vetting

    if source == other or info["sha256"] == digest:
        raise ValueError("Duplicate sector")
    t, y, _, rec = vetting.curve(tic, source)
    if rec["sha256"] != info["sha256"]:
        raise ValueError("Changed source")
    fit = info["fit"]
    correction = refine(t, y, fit)
    u, f, _, ref = vetting.curve(tic, other)
    if ref["sha256"] != digest or not (u[-1] < t[0] or u[0] > t[-1]):
        raise ValueError("Changed or overlapping comparison")
    original = recurrence.check(u, f, fit)["state"]
    revised = (
        recurrence.check(u, f, {**fit, **correction})["state"]
        if correction
        else original
    )
    return dict(correction=correction, original=original, revised=revised)


def run(limit=12):
    """Bounded diagnostic on completed split followups. Never updates survey flags."""
    import json

    from . import autonomy as a
    from . import instances, store

    if not a.get("specialists_enabled"):
        return
    with a.db() as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='split_followups'"
        ).fetchone():
            return
        db.execute("""CREATE TABLE IF NOT EXISTS timing_audit(
            run TEXT,low REAL,sector INTEGER,source_updated INTEGER,follow_updated INTEGER,
            data TEXT,PRIMARY KEY(run,low,sector))""")
        tasks = db.execute("""SELECT r.run,r.low,r.tic,r.sector,r.data,r.updated,
            f.sector,json_extract(f.data,'$.sha256'),f.updated,json_extract(f.data,'$.state')
            FROM split_reviews r JOIN split_followups f USING(run,low)
            LEFT JOIN timing_audit t ON t.run=f.run AND t.low=f.low AND t.sector=f.sector
            WHERE r.state='recheck' AND json_extract(f.data,'$.state') IS NOT NULL
            AND (t.run IS NULL OR t.source_updated!=r.updated OR t.follow_updated!=f.updated)
            ORDER BY f.updated DESC,r.run,f.sector""").fetchall()
    for run, low, tic, n, raw, start, other, digest, end, state in tasks:
        if limit <= 0 or not a.get("enabled") or a.pace()[1] or a.storage_limit():
            break
        with instances.lock(f"claims/tic-{tic}") as held:
            if not held:
                continue
            info = json.loads(raw)
            if not all(store.present(h) for h in (info["sha256"], digest)):
                continue
            limit -= 1
            try:
                result = compare(tic, n, other, info, digest)
                if result["original"] != state:
                    raise ValueError("Reference did not reproduce")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                print("Timing comparison deferred", str(exc)[:120])
                continue
            with a.db() as db:
                db.execute(
                    "INSERT OR REPLACE INTO timing_audit VALUES(?,?,?,?,?,?)",
                    (
                        run,
                        low,
                        other,
                        start,
                        end,
                        store.dumps(
                            dict(result, source_sha=info["sha256"], other_sha=digest)
                        ),
                    ),
                )


def summary(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='timing_audit'"
    ).fetchone():
        return []
    count, adjusted, changes = (
        db.execute("""SELECT count(*),count(json_extract(t.data,'$.correction')),
        sum(json_extract(t.data,'$.original')!=json_extract(t.data,'$.revised'))
        FROM timing_audit t JOIN split_reviews r USING(run,low)
        JOIN split_followups f ON t.run=f.run AND t.low=f.low AND t.sector=f.sector
        WHERE r.state='recheck' AND r.updated=t.source_updated AND f.updated=t.follow_updated""").fetchone()
    )
    return (
        [
            f"Timing experiment · {adjusted}/{count} predictions adjusted · {changes or 0} changed recurrence outcomes · advisory only"
        ]
        if count
        else []
    )
