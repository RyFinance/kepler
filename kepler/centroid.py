"""Exploratory centroid shifts on frozen, non-training sectors only."""

import hashlib
import json

import numpy as np
from astropy.io import fits

from . import autonomy as a
from . import instances
from . import store as s

VERSION = 2


def measure(t, position, fit):
    p, d, epoch = fit["period_d"], fit["duration_h"] / 24, fit["epoch_bjd_tdb"]
    if not 0 < d < p / 5 or len(t) < 40 or not np.all(np.diff(t) > 0):
        return dict(state="insufficient")
    cadence = np.median(np.diff(t))
    minimum = max(4, int(0.5 * d / cadence))

    def offsets(center):
        first = int(np.ceil((t[0] - center) / p))
        last = int(np.floor((t[-1] - center) / p))
        mids = center + p * np.arange(first, last + 1)
        windows = np.searchsorted(
            t, mids[:, None] + d * np.array([-1.75, -0.75, -0.5, 0.5, 0.75, 1.75])
        )
        shifts = []
        for lo, b, c, e, f, hi in windows:
            if min(b - lo, e - c, hi - f) >= minimum:
                shifts.append(
                    np.median(position[c:e], axis=0)
                    - 0.5
                    * (
                        np.median(position[lo:b], axis=0)
                        + np.median(position[f:hi], axis=0)
                    )
                )
        return np.array(shifts)

    events = offsets(epoch)
    n = len(events)
    if n < 4:
        return dict(state="insufficient", events=n)
    delta = np.median(events, axis=0)
    magnitude = np.linalg.norm(delta)
    control = []
    for j in range(1, 100):
        # Exclude controls whose flanks can touch a predicted event.
        if min(j, 100 - j) * p / 100 <= 2.25 * d:
            continue
        other = offsets(epoch + p * j / 100)
        if abs(len(other) - n) <= max(1, n // 5) and len(other) >= 4:
            control.append(np.linalg.norm(np.median(other, axis=0)))
    if len(control) < 40:
        return dict(state="insufficient", events=n, controls=len(control))
    higher = int(np.sum(np.asarray(control) >= magnitude))
    concordant = int(np.sum(events @ delta > 0))
    strongest = higher == 0 and concordant >= 0.8 * n and magnitude > 0
    return dict(
        state="inspect shift" if strongest else "no shift flag",
        events=n,
        controls=len(control),
        higher=higher,
        concordant=concordant,
        shift_pixels=float(magnitude),
        xy_pixels=delta.tolist(),
    )


def orientation(h):
    """Local tangent-plane matrix in arcseconds per detector pixel."""
    if (h.get("CTYPE1"), h.get("CTYPE2"), h.get("CTYPE1P"), h.get("CTYPE2P")) != (
        "RA---TAN",
        "DEC--TAN",
        "RAWX",
        "RAWY",
    ):
        return None
    try:
        scale = np.array([h["CDELT1"], h["CDELT2"]], float)
        raw = np.array([h["CDELT1P"], h["CDELT2P"]], float)
        pc = np.array([[h[f"PC{i}_{j}"] for j in (1, 2)] for i in (1, 2)], float)
    except (TypeError, KeyError, ValueError):
        return None
    if np.any(raw == 0) or any(h.get(f"CUNIT{i}", "deg") != "deg" for i in (1, 2)):
        return None
    matrix = 3600 * scale[:, None] * pc / raw
    if not np.isfinite(matrix).all() or abs(np.linalg.det(matrix)) < 1e-9:
        return None
    return matrix


def observations(tic, sector, digest, *, include_matrix=False):
    ds = s.cached_dataset(f"tic-{tic}-s{sector}")
    if not ds or ds["files"][0]["sha256"] != digest:
        raise ValueError("Observation changed")
    rec = ds["files"][0]
    if not s.present(digest):
        raise ValueError("Input is offline")
    with fits.open(s.blob(rec)) as h:
        if h[0].header["TICID"] != tic or h[0].header["SECTOR"] != sector:
            raise ValueError("Source identity mismatch")
        table = h[1].data
        z = h[1].header
        if z["TIMESYS"] != "TDB" or z["TIMEUNIT"] != "d":
            raise ValueError("Unsupported time reference")
        t = table["TIME"] + z["BJDREFI"] + z.get("BJDREFF", 0)
        xy = np.column_stack(
            [
                table[f"MOM_CENTR{i}"].astype(float) - table[f"POS_CORR{i}"]
                for i in (1, 2)
            ]
        )
        good = (table["QUALITY"] == 0) & np.isfinite(t) & np.isfinite(xy).all(axis=1)
        if include_matrix:
            matrix = orientation(h["APERTURE"].header) if "APERTURE" in h else None
            return t[good], xy[good], matrix
        return t[good], xy[good]


def inspect(tic, sector, digest, fit):
    t, xy, matrix = observations(tic, sector, digest, include_matrix=True)
    result = measure(t, xy, fit)
    if matrix is not None and result.get("shift_pixels", 0) > 0:
        east, north = matrix @ result["xy_pixels"]
        result.update(
            period_d=fit["period_d"],
            sky_arcsec=[float(east), float(north)],
            angle_deg=float(np.degrees(np.arctan2(east, north)) % 360),
        )
    return result


def pending(db):
    seen = set()
    for (
        key,
        tic,
        raw,
        checks,
    ) in db.execute("""SELECT c.id,c.tic,c.spec,t.data FROM expert_cases c
        JOIN expert_tasks t USING(id) WHERE c.state='inspect' AND t.role='Timing'
        AND t.data IS NOT NULL ORDER BY c.tic,c.id"""):
        spec = json.loads(raw)
        for check in json.loads(checks).get("checks", []):
            n = check["sector"]
            if (
                check["state"] != "Repeat to inspect"
                or n in spec["train"]
                or (tic, n) in seen
            ):
                continue
            seen.add((tic, n))
            signature = hashlib.sha256(
                s.dumps([VERSION, key, raw, check["sha256"]]).encode()
            ).hexdigest()
            yield tic, n, key, signature, check["sha256"], spec["fit"]


def run(limit=12):
    if (
        not a.get("enabled")
        or not a.get("specialists_enabled")
        or a.pace()[1]
        or a.storage_limit()
    ):
        return
    with a.db() as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='expert_cases'"
        ).fetchone():
            return
        db.execute("""CREATE TABLE IF NOT EXISTS centroid_checks(
            tic INTEGER,sector INTEGER,case_id TEXT,signature TEXT,digest TEXT,
            data TEXT,updated INTEGER,PRIMARY KEY(tic,sector))""")
        jobs = list(pending(db))
        done = set(
            db.execute("""SELECT tic,sector,signature FROM centroid_checks
        WHERE json_extract(data,'$.state')!='unavailable' OR updated>unixepoch()-3600""")
        )
    for tic, n, key, sig, digest, fit in jobs:
        if (tic, n, sig) in done:
            continue
        if limit <= 0 or not a.get("enabled") or a.pace()[1] or a.storage_limit():
            break
        with instances.lock(f"claims/tic-{tic}") as held:
            if not held:
                continue
            try:
                result = inspect(tic, n, digest, fit)
            except (KeyError, OSError, ValueError, TypeError) as exc:
                result = dict(state="unavailable", reason=str(exc)[:140])
            with a.db() as db:
                db.execute(
                    "INSERT OR REPLACE INTO centroid_checks VALUES(?,?,?,?,?,?,unixepoch())",
                    (tic, n, key, sig, digest, s.dumps(result)),
                )
            limit -= 1


def angle_spread(items):
    """Largest pairwise angular separation for a single period group."""
    if len(items) < 2 or not all("angle_deg" in item for item in items):
        return None
    periods = [item["period_d"] for item in items]
    if max(periods) > 1.005 * min(periods):
        return None
    return max(
        abs((i["angle_deg"] - j["angle_deg"] + 180) % 360 - 180)
        for i in items
        for j in items
    )


def summary(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='centroid_checks'"
    ).fetchone():
        return []
    saved = {
        (tic, n, sig): json.loads(raw)
        for tic, n, sig, raw in db.execute(
            "SELECT tic,sector,signature,data FROM centroid_checks"
        )
    }
    rows = [
        (tic, n, saved.get((tic, n, sig), {})) for tic, n, _, sig, _, _ in pending(db)
    ]
    usable = sum(
        data.get("state") in ("inspect shift", "no shift flag") for _, _, data in rows
    )
    flags = [
        (tic, n, data) for tic, n, data in rows if data.get("state") == "inspect shift"
    ]
    grouped = {}
    for tic, n, data in flags:
        grouped.setdefault(tic, []).append((n, data))
    lines = [
        f"Centroid pilot · {usable}/{len(rows)} sectors measured · {len(flags)} shifts for review · host unresolved"
    ]
    for tic, items in sorted(grouped.items(), key=lambda x: (-len(x[1]), x[0]))[:8]:
        sectors = ", ".join(f"S{n}" for n, _ in sorted(items))
        angle = angle_spread([data for n, data in items])
        geometry = f" · directions span {angle:.1f}°" if angle is not None else ""
        lines.append(f"TIC {tic} · {sectors}{geometry} · inspect difference images")
    return lines
