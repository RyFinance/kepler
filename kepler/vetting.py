"""Bounded tests using cached TESS observations, with no downloads or refits on holdouts."""

from functools import lru_cache

import numpy as np
from astropy.io import fits
from astropy.timeseries import BoxLeastSquares
from scipy.ndimage import median_filter

from . import autonomy, recurrence, stellar
from . import store as s


def curve(tic, sector):
    ds = s.cached_dataset(f"tic-{tic}-s{sector}")
    if not ds:
        raise ValueError(f"Missing cached TIC {tic} sector {sector}")
    rec = ds["files"][0]
    t, y, _, meta = stellar.photometry(s.blob(rec))
    if (meta["TICID"], meta["SECTOR"]) != (tic, sector):
        raise ValueError("Observation identity mismatch")
    return t, y, meta, rec


def variability(t, y, fit):
    """Fit two smooth harmonics outside each predicted transit, in phase bins."""
    period = fit["period_d"]
    width = fit["duration_h"] / 24 / period
    phase = ((t - fit["epoch_bjd_tdb"]) / period + 0.5) % 1 - 0.5
    if width >= 0.25:
        return {}
    # Weight occupied phase bins equally and limit the influence of flares.
    bins = np.floor((phase + 0.5) * 120).astype(int)
    flux = y / np.median(y)
    off = abs(phase) > 0.8 * width
    on = abs(phase) < 0.5 * width
    if on.sum() < 12:
        return {}
    ids, counts = np.unique(bins[off], return_counts=True)
    ids = ids[counts >= 4]
    if len(ids) < 45:
        return {}

    def design(x):
        angle = 2 * np.pi * x
        return np.column_stack(
            (
                np.ones_like(x),
                np.cos(angle),
                np.sin(angle),
                np.cos(2 * angle),
                np.sin(2 * angle),
            )
        )

    medians = np.array([np.median(flux[off & (bins == i)]) for i in ids])
    model = design((ids + 0.5) / 120 - 0.5)
    coeff = np.linalg.lstsq(model, medians, rcond=None)[0]
    residual = np.median(design(phase[on]) @ coeff - flux[on])
    return {
        "residual_depth": float(residual),
        "smooth_range": float(np.ptp(model @ coeff)),
    }


@lru_cache(maxsize=4096)
def detector(path):
    header = fits.getheader(path)
    return header["CAMERA"], header["CCD"]


def field_controls(tic, sector, fit, meta, limit):
    """Use a deterministic sample, independent of depth and timing."""
    chip = meta["CAMERA"], meta["CCD"]
    with autonomy.db() as db:
        peers = db.execute(
            """SELECT tic FROM auto_queue
            WHERE state='done' AND sector=? AND tic!=? ORDER BY tic""",
            (sector, tic),
        ).fetchall()
    records = []
    for (peer,) in peers:
        ds = s.cached_dataset(f"tic-{peer}-s{sector}")
        if not ds:
            continue
        rec = ds["files"][0]
        path = s.ROOT / rec["sha256"]
        if not path.exists() or detector(path) != chip:
            continue
        t, y, _, _ = curve(peer, sector)
        check = recurrence.check(t, y, fit)
        records.append(dict(tic=peer, state=check["state"], depth=check["depth"]))
        if len(records) >= limit:
            break
    return records


def cycle_warnings(events, fit):
    """Check whether every second or third cycle alone carries most of the signal."""
    depths = [
        (round((ev["mid"] - fit["epoch_bjd_tdb"]) / fit["period_d"]), ev["depth"])
        for ev in events
        if ev["depth"] is not None
    ]
    warnings = []
    for step in (2, 3):
        groups = [[depth for k, depth in depths if k % step == i] for i in range(step)]
        if min(map(len, groups)) < 3:
            continue
        medians = sorted(float(np.median(group)) for group in groups)
        scatter = max(
            float(1.4826 * np.median(np.abs(np.array(group) - np.median(group))))
            for group in groups
        )
        if (
            medians[-1] > 1.3 * fit["depth"]
            and medians[-2] < 0.5 * medians[-1]
            and medians[-1] - medians[-2] > 3 * scatter
        ):
            warnings.append(
                f"Dips concentrated every {step} cycles · check {step}× period"
            )
    return warnings


def host_radius(meta, fit):
    # Approximate only. Assumes an unblended, uniformly bright stellar disk.
    radius = meta.get("RADIUS")
    if radius and np.isfinite(radius) and radius > 0 and fit["depth"] > 0:
        return float(109.1 * radius * np.sqrt(fit["depth"]))


def source_warnings(meta, fit):
    warnings = []
    fraction = meta.get("crowdsap")
    if fraction is not None and 0 < fraction < 0.5:
        warnings.append("Crowded aperture · verify which star dims")
    estimate = host_radius(meta, fit)
    if estimate and estimate > 22:
        warnings.append("Large implied radius, verify host or blend")
    return warnings


def check(tic, sector, fit, controls=0):
    t, y, meta, rec = curve(tic, sector)
    result = recurrence.check(t, y, fit)
    events = result.pop("events", [])
    result.update(variability(t, y, fit))
    warnings = source_warnings(meta, fit)
    if result["state"] == "Repeat to inspect":
        warnings.extend(cycle_warnings(events, fit))
    if result.get("residual_depth", float("inf")) < 0.4 * fit["depth"]:
        warnings.append("Weak after fitting smooth variability")
    if controls and result["state"] == "Repeat to inspect":
        peers = field_controls(tic, sector, fit, meta, controls)
        result["field_controls"] = peers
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
    return dict(
        tic=tic, sector=sector, sha256=rec["sha256"], warnings=warnings, **result
    )


def prepare(t, y):
    # Six-minute bins and a gap-aware local baseline. Both signs use the same clipping.
    ids = np.floor((t - t[0]) * 240).astype(int)
    if np.ptp(t) > 125 or len(t) < 40 or not np.all(np.diff(t) > 0):
        raise ValueError("Require ordered sector photometry")
    counts = np.bincount(ids)
    good = counts >= 2
    t, y = [np.bincount(ids, weights=v)[good] / counts[good] for v in (t, y)]
    if len(t) < 40:
        raise ValueError("Too few populated six-minute bins")
    flux = np.empty_like(y)
    for part in np.split(np.arange(len(t)), np.flatnonzero(np.diff(t) > 0.04) + 1):
        flux[part] = y[part] / median_filter(y[part], 241)
    sigma = float(1.4826 * np.median(abs(flux - np.median(flux))))
    if not sigma > 1e-10:
        raise ValueError("Insufficient dispersion")
    return t, np.clip(flux - 1, -7 * sigma, 7 * sigma), np.full_like(flux, sigma)


def search(tic, sectors, low, high, holdout=None):
    if len(set(sectors)) != len(sectors) or holdout in sectors:
        raise ValueError("Use distinct training and holdout sectors")
    if not 0.3 <= low < high <= 30:
        raise ValueError("Require 0.3 <= minimum < maximum <= 30 days")
    parts = []
    hashes = []
    for n in sorted(sectors):
        t, y, _, rec = curve(tic, n)
        parts.append(prepare(t, y))
        hashes.append(rec["sha256"])
    result = fit_parts(parts, low, high)
    result.update(
        tic=tic,
        training=sorted(sectors),
        sha256=hashes,
        interpretation="Exploratory search. Scores assume white noise. Only the excluded sector tests recurrence independently.",
    )
    if holdout is not None:
        result["holdout"] = check(tic, holdout, result["fit"], 6)
    return result


def eclipse_stats(stats):
    odd, even, secondary = [
        stats[k] for k in ("depth_odd", "depth_even", "depth_phased")
    ]
    with np.errstate(invalid="ignore", divide="ignore"):
        difference = abs(odd[0] - even[0]) / np.hypot(odd[1], even[1])
        opposite = secondary[0] / secondary[1]
    return dict(
        odd_even_z=float(difference) if np.isfinite(difference) else None,
        secondary_z=float(opposite) if np.isfinite(opposite) else None,
    )


def fit_parts(parts, low, high):
    t, flux, sigma = np.hstack(parts)
    order = np.argsort(t)
    t, flux, sigma = t[order], flux[order], sigma[order]
    if np.ptp(t) > 125 or np.any(np.diff(t) <= 0):
        raise ValueError(
            "Use non-overlapping sectors spanning up to 125 days. Test distant sectors as holdouts."
        )
    durations = np.array([0.025, 0.04, 0.065, 0.10, 0.15, 0.20])
    durations = durations[durations < low * 0.22]
    # A log grid limits accumulated phase drift to half the shortest duration.
    count = int(np.ceil(np.log(high / low) * np.ptp(t) * 2 / durations.min())) + 1
    periods = np.geomspace(low, high, max(500, count))

    def peak(sign):
        model = BoxLeastSquares(t, 1 + sign * flux, sigma)
        coarse = model.power(periods, durations, oversample=5, objective="snr")
        i = int(np.argmax(coarse.power))
        fine = model.power(
            np.linspace(
                periods[max(0, i - 1)], periods[min(len(periods) - 1, i + 1)], 61
            ),
            durations,
            oversample=10,
            objective="snr",
        )
        k = int(np.argmax(fine.power))
        p, d, epoch, depth, snr = [
            float(fine[key][k])
            for key in ("period", "duration", "transit_time", "depth", "depth_snr")
        ]
        stats = model.compute_stats(p, d, epoch)
        return dict(
            period_d=p,
            epoch_bjd_tdb=epoch,
            duration_h=24 * d,
            depth=depth,
            score=snr,
            events=int(sum(stats["per_transit_count"] >= 3)),
            **eclipse_stats(stats),
        )

    fit = peak(1)
    inverted = peak(-1)
    return dict(
        fit=fit,
        inverted=inverted,
        ratio=fit["score"] / inverted["score"] if inverted["score"] else None,
    )


def split_search(tic, sector, low, high):
    """Exploratory within-sector screen. No normalization across the split."""
    t, y, meta, rec = curve(tic, sector)
    cut = t[0] + 0.55 * (t[-1] - t[0])
    early = t < cut
    late = t >= cut + 0.25
    if (
        min(early.sum(), late.sum()) < 120
        or np.ptp(t[early]) < 3 * low
        or np.ptp(t[late]) < 2 * low
    ):
        raise ValueError("Insufficient coverage on both sides of the split")
    # Restrict the fit using time coverage only, never held-out flux.
    upper = min(high, np.ptp(t[early]) / 2, np.ptp(t[late]) / 2)
    if upper <= low:
        raise ValueError("Insufficient time span")
    result = fit_parts([prepare(t[early], y[early])], low, upper)
    fit = result["fit"]
    test = recurrence.check(t[late], y[late], fit)
    events = test.pop("events")
    warnings = source_warnings(meta, fit)
    if test["state"] == "Repeat to inspect":
        # Only used to add cautions after scoring the untouched late segment.
        earlier = recurrence.check(t[early], y[early], fit)["events"]
        warnings.extend(cycle_warnings(earlier + events, fit))
    test.update(variability(t[late], y[late], fit), warnings=warnings)
    if test.get("residual_depth", float("inf")) < 0.4 * fit["depth"]:
        test["warnings"].append("Weak after fitting smooth variability")
    result.update(
        tic=tic,
        sector=sector,
        sha256=rec["sha256"],
        holdout=test,
        split_bjd=float(cut),
        training_end=float(t[early][-1]),
        test_start=float(t[late][0]),
        minimum_days=low,
        maximum_days=float(upper),
    )
    return result


def screen(tic, sector, fit, stellar_period):
    """Triage a discovery sector. No independent recurrence is implied."""
    t, y, meta, rec = curve(tic, sector)
    period = fit["period_d"]
    flags = source_warnings(meta, fit)
    estimate = host_radius(meta, fit)
    smooth = variability(t, y, fit)
    if not smooth:
        flags.append("Insufficient phase coverage")
    elif smooth["residual_depth"] < 0.4 * fit["depth"]:
        flags.append("Weak after smooth variability fit")
    if stellar_period and abs(period / stellar_period - 1) < 0.05:
        flags.append("Close to stellar period")
    # Same period, duration and clipping in both directions. Allow each sign
    # its own best phase, so this only compares the shape of the modulation.
    bt, flux, sigma = prepare(t, y)

    def score(sign):
        bls = BoxLeastSquares(bt, 1 + sign * flux, sigma)
        return float(
            bls.power(
                [period], [fit["duration_h"] / 24], oversample=10, objective="snr"
            ).depth_snr[0]
        )

    dip, bright = score(1), score(-1)
    if bright >= dip:
        flags.append("Brightening at least as strong")
    return dict(
        tic=tic,
        sector=sector,
        sha256=rec["sha256"],
        rough_radius_earth=estimate,
        period=period,
        depth=fit["depth"],
        dip_score=dip,
        bright_score=bright,
        warnings=flags,
        **smooth,
    )
