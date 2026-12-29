"""Experimental early-only ranking of distinct period peaks, no holdout input."""

import numpy as np
from astropy.timeseries import BoxLeastSquares

from . import fast_bls


def shortlist(grid, scores, limit=6):
    keep = []
    for i in np.argsort(-scores, kind="stable"):
        if not np.isfinite(scores[i]):
            continue
        if all(abs(grid[i] / grid[j] - 1) > 0.01 for j in keep):
            keep.append(int(i))
            if len(keep) == limit:
                break
    return keep


def consistency(t, y, p, d, epoch, snr):
    """Penalize peaks explained by a single event or inconsistent signs."""
    cycles = np.rint((t - epoch) / p).astype(int)
    phase = abs(t - epoch - cycles * p)
    ids = cycles - cycles.min()

    def mean(mask):
        counts = np.bincount(ids, weights=mask)
        return np.bincount(ids, weights=y * mask) / np.maximum(counts, 1), counts

    inner, n = mean(phase < d / 2)
    outer, m = mean((phase > d * 0.7) & (phase < 1.5 * d))
    valid = (n >= 3) & (m >= 3)
    if valid.sum() < 2:
        return 0.0
    diff = (outer - inner)[valid] * np.sqrt(n[valid])
    norm = np.linalg.norm(diff) * np.sqrt(len(diff))
    return float(snr * max(0.0, diff.sum() / norm)) if norm > 0 else 0.0


def noise_factor(t, y, p, d, epoch):
    """Estimate excess scatter in nonoverlapping, off-event duration bins."""
    block = np.floor((t - t[0]) / d).astype(int)
    phase = abs((t - epoch + p / 2) % p - p / 2)
    counts = np.bincount(block)
    good = (counts >= max(4, 0.75 * d * 240)) & (
        np.bincount(block, weights=phase < 0.75 * d) == 0
    )
    if good.sum() < 12:
        return 1.0
    samples = y[good[block]]
    center = np.median(samples)
    scatter = np.median(abs(samples - center))
    if scatter <= 0:
        return 1.0
    normalized = np.bincount(block, weights=y - center)[good] / np.sqrt(counts[good])
    return max(1.0, float(np.median(abs(normalized - np.median(normalized))) / scatter))


def search(part, low, high, *, adjust_noise=False):
    from .vetting import eclipse_stats

    t, y, sigma = part
    durations = np.array([0.025, 0.04, 0.065, 0.1, 0.15, 0.20])
    durations = durations[durations < low * 0.22]
    size = int(np.ceil(np.log(high / low) * np.ptp(t) * 2 / durations.min())) + 1
    grid = np.geomspace(low, high, max(500, size))

    def ranked(sign):
        model = BoxLeastSquares(t, 1 + sign * y, sigma)
        scores = fast_bls.power(model, grid, durations, 5, snr=True)
        ids = shortlist(grid, scores)
        if not ids:
            raise ValueError("No finite peaks")
        periods = np.array(
            [
                np.linspace(grid[max(i - 1, 0)], grid[min(i + 1, len(grid) - 1)], 31)
                for i in ids
            ]
        )
        fine = model.power(periods.ravel(), durations, oversample=10, objective="snr")
        candidates = []
        for a, i in enumerate(ids):
            k = a * 31 + np.argmax(fine.power[a * 31 : a * 31 + 31])
            p, d, epoch, depth, snr = [
                float(fine[key][k])
                for key in ("period", "duration", "transit_time", "depth", "depth_snr")
            ]
            quality = consistency(t, sign * y, p, d, epoch, snr)
            if adjust_noise:
                quality /= noise_factor(t, y, p, d, epoch)
            candidates.append(
                dict(
                    period_d=p,
                    epoch_bjd_tdb=epoch,
                    duration_h=d * 24,
                    depth=depth,
                    score=snr,
                    quality=quality,
                    rank=a + 1,
                )
            )
        best = max(candidates, key=lambda x: x["quality"])
        stats = model.compute_stats(
            best["period_d"], best["duration_h"] / 24, best["epoch_bjd_tdb"]
        )
        return dict(
            best,
            events=int(sum(stats["per_transit_count"] >= 3)),
            **eclipse_stats(stats),
            alternatives=[c["period_d"] for c in candidates],
        )

    fit = ranked(1)
    inverted = ranked(-1)
    return dict(
        fit=fit,
        inverted=inverted,
        ratio=fit["score"] / inverted["score"] if inverted["score"] else None,
    )


def multiscale(short, long, low, high):
    """Search two duration bands with separate baselines and drift-limited grids."""
    from .vetting import eclipse_stats

    if not np.array_equal(short[0], long[0]):
        raise ValueError("Duration bands require identical timestamps")

    def ranked(sign):
        peaks = []
        models = {}
        for part, widths, window in (
            (short, [0.025, 0.04, 0.065], 61),
            (long, [0.1, 0.15, 0.2], 145),
        ):
            t, y, sigma = part
            durations = np.array([d for d in widths if d < low * 0.22])
            if not len(durations):
                continue
            size = (
                int(np.ceil(np.log(high / low) * np.ptp(t) * 2 / durations.min())) + 1
            )
            grid = np.geomspace(low, high, max(500, size))
            model = BoxLeastSquares(t, 1 + sign * y, sigma)
            models[window] = model
            scores = fast_bls.power(model, grid, durations, 5, snr=True)
            ids = shortlist(grid, scores)
            if not ids:
                continue
            periods = np.concatenate(
                [
                    np.linspace(
                        grid[max(i - 1, 0)], grid[min(i + 1, len(grid) - 1)], 31
                    )
                    for i in ids
                ]
            )
            fine = model.power(periods, durations, oversample=10, objective="snr")
            for j in range(len(ids)):
                k = 31 * j + np.argmax(fine.power[31 * j : 31 * j + 31])
                p, d, epoch, depth, snr = [
                    float(fine[key][k])
                    for key in (
                        "period",
                        "duration",
                        "transit_time",
                        "depth",
                        "depth_snr",
                    )
                ]
                peaks.append(
                    dict(
                        period_d=p,
                        duration_h=24 * d,
                        epoch_bjd_tdb=epoch,
                        depth=depth,
                        score=snr,
                        window=window,
                        quality=consistency(t, sign * y, p, d, epoch, snr),
                    )
                )
        if not peaks:
            raise ValueError("No finite peaks")
        ids = shortlist(
            np.array([v["period_d"] for v in peaks]),
            np.array([v["score"] for v in peaks]),
        )
        best = max((peaks[i] for i in ids), key=lambda v: v["quality"])
        stats = models[best["window"]].compute_stats(
            best["period_d"], best["duration_h"] / 24, best["epoch_bjd_tdb"]
        )
        return dict(
            best,
            events=int(sum(stats["per_transit_count"] >= 3)),
            **eclipse_stats(stats),
            alternatives=[peaks[i]["period_d"] for i in ids],
        )

    fit, inverted = ranked(1), ranked(-1)
    return dict(
        fit=fit,
        inverted=inverted,
        ratio=fit["score"] / inverted["score"] if inverted["score"] else None,
    )
