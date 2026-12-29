"""Bounded tests using cached TESS observations, with no downloads or refits on holdouts."""

from functools import lru_cache

import numpy as np
from astropy.io import fits
from astropy.timeseries import BoxLeastSquares

from . import autonomy, recurrence, stellar
from . import store as s
from .filters import median_filter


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
    # Fast path for the standard integer cards in a SPOC primary header.
    # Nonstandard encodings always go through Astropy.
    with path.open("rb") as stream:
        data = stream.read(5760)
    if data.startswith(b"SIMPLE  =") and len(data) == 5760:
        found = {}
        for i in range(0, len(data), 80):
            key = data[i : i + 8]
            if key == b"END     ":
                if len(found) == 2:
                    return found[b"CAMERA  "], found[b"CCD     "]
                break
            if key in (b"CAMERA  ", b"CCD     "):
                raw = data[i + 10 : i + 30].strip()
                if (
                    key in found
                    or data[i + 8 : i + 10] != b"= "
                    or raw not in (b"1", b"2", b"3", b"4")
                    or data[i + 30 : i + 32] != b" /"
                ):
                    break
                found[key] = int(raw)
    header = fits.getheader(path)
    return header["CAMERA"], header["CCD"]


@lru_cache(maxsize=12)
def _comparison(path, stamp, tic, sector):
    # Only reuse decoded immutable data after verifying the hash for this read.
    t, y, _, meta = stellar.photometry(path)
    if (meta["TICID"], meta["SECTOR"]) != (tic, sector):
        raise ValueError("Observation identity mismatch")
    t.flags.writeable = y.flags.writeable = False
    return t, y


@lru_cache(maxsize=16384)
def _packed_detector(digest):
    # Cache only immutable header metadata. A decoded path owns a full FITS copy.
    return detector.__wrapped__(s.blob({"role": "lc", "sha256": digest}))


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
        ds = s.cached_dataset(f"tic-{peer}-s{sector}", connection=autonomy.reader())
        if not ds:
            continue
        rec = ds["files"][0]
        if not s.present(rec["sha256"]):
            continue
        # Decoded paths own a temporary full copy. Never pin these in the
        # 4,096-entry detector cache, or in the per-process comparison cache.
        path = s.ROOT / rec["sha256"]
        if path.is_file():
            if detector(path) != chip:
                continue
            t, y = _comparison(s.blob(rec), rec["sha256"], peer, sector)
        else:
            if _packed_detector(rec["sha256"]) != chip:
                continue
            t, y = _comparison.__wrapped__(s.blob(rec), rec["sha256"], peer, sector)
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


def biweight_trend(values, width=97, step=4):
    """Research option for one gap-free segment of six-minute bins.

    Tukey weights use six local median absolute deviations. Reflect edges as
    for scipy's median_filter. Use the median if there is no local scatter.
    """
    if width < 3 or width % 2 == 0 or step < 1 or not len(values):
        raise ValueError("Expected samples, an odd window and a positive stride")
    anchors = np.unique(np.r_[np.arange(0, len(values), step), len(values) - 1])
    padded = np.pad(values, width // 2, mode="symmetric")
    x = np.lib.stride_tricks.sliding_window_view(padded, width)[anchors]
    center = np.median(x, axis=1)
    scale = 6 * np.median(np.abs(x - center[:, None]), axis=1)
    for _ in range(3):
        residual = x - center[:, None]
        u = residual / np.where(scale > 0, scale, 1)[:, None]
        weights = np.maximum(0, 1 - u * u) ** 2
        weight = weights.sum(axis=1)
        center += np.divide(
            (weights * residual).sum(axis=1),
            weight,
            out=np.zeros_like(center),
            where=(scale > 0) & (weight > 0),
        )
    return np.interp(np.arange(len(values)), anchors, center)


def masked_trend(values):
    """Experimental two-pass local polynomial, symmetric about the baseline."""
    from scipy.signal import savgol_filter

    width = min(145, len(values) - (len(values) + 1) % 2)
    if width < 9:
        return np.full_like(values, np.median(values))
    trend = savgol_filter(values, width, 2, mode="mirror")
    for _ in range(2):
        residual = values - trend
        scale = 1.4826 * np.median(abs(residual - np.median(residual)))
        if scale <= 0:
            break
        keep = abs(residual) <= 2.5 * scale
        if keep.sum() < 4:
            break
        filled = np.interp(np.arange(len(values)), np.flatnonzero(keep), values[keep])
        trend = savgol_filter(filled, width, 2, mode="mirror")
    return trend


def prepare(t, y, *, window=241):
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
        trend = (
            masked_trend(y[part])
            if window == "masked145"
            else biweight_trend(y[part])
            if window == "biweight97"
            else median_filter(y[part], window)
        )
        flux[part] = y[part] / trend
    sigma = float(1.4826 * np.median(abs(flux - np.median(flux))))
    if not sigma > 1e-10:
        raise ValueError("Insufficient dispersion")
    return t, np.clip(flux - 1, -7 * sigma, 7 * sigma), np.full_like(flux, sigma)


class SparseTraining(ValueError):
    """Both baselines failed and most usable bins occur in short segments."""

    def __init__(self, sector, coverage):
        self.coverage = dict(sector=sector, **coverage)
        super().__init__(
            f"S{sector} has zero residual scatter with both filters. "
            f"{coverage['short_bins']} of {coverage['bins']} bins occur in segments under six bins."
        )


def sparse_coverage(t):
    ids = np.floor((t - t[0]) * 240).astype(int)
    counts = np.bincount(ids)
    good = counts >= 2
    times = np.bincount(ids, weights=t)[good] / counts[good]
    lengths = np.diff(np.r_[0, np.flatnonzero(np.diff(times) > 0.04) + 1, len(times)])
    short = int(lengths[lengths < 6].sum())
    if short > len(times) / 2:
        return dict(
            bins=len(times),
            short_bins=short,
            longest=int(max(lengths)),
            segments=len(lengths),
        )
    return None


def search(tic, sectors, low, high, holdout=None, *, grid="full"):
    if grid not in ("full", "adaptive"):
        raise ValueError("Choose full or adaptive grid")
    if len(set(sectors)) != len(sectors) or holdout in sectors:
        raise ValueError("Use distinct training and holdout sectors")
    if not 0.3 <= low < high <= 30:
        raise ValueError("Require 0.3 <= minimum < maximum <= 30 days")
    parts = []
    hashes = []
    fallback = []
    for n in sorted(sectors):
        t, y, _, rec = curve(tic, n)
        try:
            part = prepare(t, y)
        except ValueError as exc:
            if str(exc) != "Insufficient dispersion":
                raise
            # A running median can exactly follow long, monotone stretches.
            # Keep training and holdout independent even on this fallback.
            try:
                part = prepare(t, y, window="biweight97")
            except ValueError as fallback_error:
                if str(fallback_error) == "Insufficient dispersion":
                    coverage = sparse_coverage(t)
                    if coverage:
                        raise SparseTraining(n, coverage) from fallback_error
                raise ValueError(
                    f"Biweight fallback failed: {fallback_error}"
                ) from fallback_error
            fallback.append(n)
        parts.append(part)
        hashes.append(rec["sha256"])
    if grid == "adaptive":
        result = fit_parts(parts, low, high, adaptive_stride=5)
        result["grid"] = dict(method="adaptive", stride=5, peaks=24)
    else:
        result = fit_parts(parts, low, high)
    result.update(
        tic=tic,
        training=sorted(sectors),
        sha256=hashes,
        interpretation="Exploratory search. Scores assume white noise. Only the excluded sector tests recurrence independently.",
    )
    if grid == "adaptive":
        result["interpretation"] += (
            " Experimental sparse grid can miss narrow peaks. Recheck with the full grid before review."
        )
    if fallback:
        result["biweight_sectors"] = fallback
        result["interpretation"] += (
            " Median residual scatter vanished. Biweight fallback requires independent review."
        )
    if holdout is not None:
        result["holdout"] = check(tic, holdout, result["fit"], 6)
        if fallback:
            result["holdout"]["warnings"].append(
                "Training required a biweight fallback after zero median scatter"
            )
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


def fit_parts(parts, low, high, *, coarse_stride=1, adaptive_stride=None):
    t, flux, sigma = np.hstack(parts)
    order = np.argsort(t)
    t, flux, sigma = t[order], flux[order], sigma[order]
    if np.ptp(t) > 150 or np.any(np.diff(t) <= 0):
        raise ValueError(
            "Use non-overlapping sectors spanning up to 150 days. Test distant sectors as holdouts."
        )
    durations = np.array([0.025, 0.04, 0.065, 0.10, 0.15, 0.20])
    durations = durations[durations < low * 0.22]
    # A log grid limits accumulated phase drift to half the shortest duration.
    count = int(np.ceil(np.log(high / low) * np.ptp(t) * 2 / durations.min())) + 1
    if coarse_stride not in (1, 4) or (
        adaptive_stride is not None and coarse_stride != 1
    ):
        raise ValueError("Unsupported grid stride")
    periods = np.geomspace(
        low, high, max(500, (count - 1 + coarse_stride - 1) // coarse_stride + 1)
    )

    def peak(sign):
        model = BoxLeastSquares(t, 1 + sign * flux, sigma)
        from . import fast_bls

        if adaptive_stride is not None:
            i = fast_bls.adaptive_peak(model, periods, durations, adaptive_stride)
        else:
            coarse = fast_bls.power(model, periods, durations, 5, snr=True)
            i = int(np.argmax(coarse))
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
    return split_fit(tic, sector, low, high, *curve(tic, sector))


def split_fit(tic, sector, low, high, t, y, meta, rec, *, window=241):
    """Use the same scoring path for real observations and isolated calibration data."""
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
    if window == "multiscale":
        from . import period_rank

        result = period_rank.multiscale(
            prepare(t[early], y[early], window=61),
            prepare(t[early], y[early], window=145),
            low,
            upper,
        )
    elif window in ("ranked97", "noise97"):
        from . import period_rank

        result = period_rank.search(
            prepare(t[early], y[early], window=97),
            low,
            upper,
            adjust_noise=window == "noise97",
        )
    else:
        result = fit_parts([prepare(t[early], y[early], window=window)], low, upper)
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
