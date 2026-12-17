"""Test a frozen ephemeris on another sector without refitting period or epoch."""

import numpy as np
from scipy.ndimage import median_filter


def check(time, flux, fit):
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

    def depth(center):
        inside = abs((t - center + p / 2) % p - p / 2) < d / 2
        if inside.sum() < 12:
            return None
        return float(np.median(1 - y[inside]))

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
    controls = [
        depth(epoch + shift * p / 200)
        for shift in range(1, 200)
        if min(shift, 200 - shift) * p / 200 > d
    ]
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
