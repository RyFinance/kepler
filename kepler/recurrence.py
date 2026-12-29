"""Test a frozen ephemeris on another sector without refitting period or epoch."""

import os

import numpy as np

from .fast_controls import controls as native_controls
from .filters import median_filter

INDEXED = os.getenv("KEPLER_RECURRENCE", "indexed") != "reference"


def phase_candidates(t, centers, p, d, epoch):
    """Conservative superset. Recheck every candidate using the original expression."""
    # Bound rounding in subtracting large absolute dates and reducing modulo p.
    margin = 64 * np.finfo(float).eps * max(abs(epoch), abs(t[0]), abs(t[-1]), p, 1.0)
    if margin >= p / 8 or not np.isfinite(t[[0, -1]]).all():
        return None
    phase = (t - epoch) % p
    order = np.argsort(phase)
    phase = phase[order]
    # Include shifted copies only at the seam, without duplicating any sample
    # within one interval (duration < p/4 and margin < p/8).
    radius = d / 2 + margin
    left = phase.searchsorted(p - radius)
    right = phase.searchsorted(radius, side="right")
    phase = np.concatenate((phase[left:] - p, phase, phase[:right] + p))
    order = np.concatenate((order[left:], order, order[:right]))
    targets = (np.asarray(centers) - epoch) % p
    starts = phase.searchsorted(targets - radius)
    ends = phase.searchsorted(targets + radius, side="right")
    return [order[a:b] for a, b in zip(starts, ends)]


def check(time, flux, fit, *, indexed=INDEXED):
    p, d, epoch = fit["period_d"], fit["duration_h"] / 24, fit["epoch_bjd_tdb"]
    if not 0 < d < p:
        raise ValueError("Invalid duration or period")
    if d >= p / 4:
        return dict(
            state="Too broad for phase controls",
            depth=None,
            covered=None,
            expected=None,
            events=[],
            controls=0,
            higher=None,
        )
    t = np.asarray(time, dtype=float)
    f = np.asarray(flux, dtype=float)
    if len(t) < 40 or not np.all(np.diff(t) > 0):
        raise ValueError("Insufficient ordered photometry")
    cadence = np.median(np.diff(t))
    y = np.empty_like(f)
    for block in np.split(
        np.arange(len(t)), np.flatnonzero(np.diff(t) > 10 * cadence) + 1
    ):
        size = 2 * int(min(750, max(12, 3 * d / cadence))) + 1
        y[block] = f[block] / median_filter(f[block], size)

    def depth(center, ids=None):
        times = t if ids is None else t[ids]
        inside = abs((times - center + p / 2) % p - p / 2) < d / 2
        if inside.sum() < 12:
            return None
        return float(np.median(1 - y[inside if ids is None else ids[inside]]))

    obs = depth(epoch)
    events = []
    for k in range(
        int(np.ceil((t[0] - epoch) / p)), int(np.floor((t[-1] - epoch) / p)) + 1
    ):
        mid = epoch + k * p
        x = t - mid
        inside = y[abs(x) < d / 2]
        before = y[(x < -d) & (x > -2 * d)]
        after = y[(x > d) & (x < 2 * d)]
        valid = len(inside) >= max(3, 0.5 * d / cadence) and min(
            len(before), len(after)
        ) >= max(3, 0.25 * d / cadence)
        diff = (
            float((np.median(before) + np.median(after)) / 2 - np.median(inside))
            if valid
            else None
        )
        events.append(dict(mid=mid, samples=len(inside), depth=diff))
    centers = [
        epoch + shift * p / 200
        for shift in range(1, 200)
        if min(shift, 200 - shift) * p / 200 > d
    ]
    null = (
        native_controls(t, y, centers, p, d)
        if indexed and len(t) >= 512 and os.getenv("KEPLER_RECURRENCE") != "python"
        else None
    )
    if null is None:
        groups = (
            phase_candidates(t, centers, p, d, epoch)
            if indexed and len(t) >= 512
            else None
        )
        controls = (
            [depth(c) for c in centers]
            if groups is None
            else [depth(c, ids) for c, ids in zip(centers, groups)]
        )
        null = [x for x in controls if x is not None]
    measured = [x["depth"] for x in events if x["depth"] is not None]
    rank = sum(x >= obs for x in null) if obs is not None else None
    if len(measured) < 2 or obs is None or len(null) < 50:
        state = "Insufficient coverage"
    elif (
        rank <= len(null) * 0.025
        and sum(x >= 0.4 * fit["depth"] for x in measured) >= 2
    ):
        state = "Repeat to inspect"
    else:
        state = "Weak at fixed times"
    return dict(
        state=state,
        depth=obs,
        covered=len(measured),
        expected=len(events),
        events=events,
        controls=len(null),
        higher=rank,
    )
