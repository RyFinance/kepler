"""Exploratory, cadence-aware positive transient screen and matched negative control."""

import numpy as np
from scipy.stats import median_abs_deviation


def screen(t, flux, error, window=0.35, peak=8.0, minimum=3):
    from .stellar import analyze

    if (
        not np.isfinite(window)
        or window <= 0
        or not np.isfinite(peak)
        or peak < 3
        or not 3 <= minimum <= 100
        or int(minimum) != minimum
    ):
        raise ValueError(
            "Use a positive baseline window, peak ≥ 3 and 3–100 consecutive samples"
        )
    result = analyze(t, flux, error, "anomaly", window=window)
    table = result["table"]
    events, negative = triggers(t, table["observed"], table["error"], peak, minimum)
    result.update(
        events=events,
        negative_events=negative,
        flags=sorted({flag for e in events for flag in e["flags"]}),
        score=events[0]["robust_z"] if events else 0.0,
        limitations="Flare-like morphology only. Noise units are robust deviations, not detection significance. Selection favours rapid rises and resolved tails. Threshold duration excludes faint wings. Check background, blends, target pixels and independent epochs. The negative control is a diagnostic, not a calibrated false discovery rate.",
    )
    return result


def triggers(t, y, error, peak=8.0, minimum=3):
    cadence = np.median(np.diff(t))
    center = np.median(y)
    # Require a run relative to both the scatter and quoted errors.
    scatter = median_abs_deviation(y, scale="normal")
    z = (y - center) / np.maximum(scatter, error)
    results = []
    for sign in (1, -1):
        signal = sign * z
        ids = np.flatnonzero(signal >= 3)
        groups = np.split(
            ids,
            1 + np.flatnonzero((np.diff(ids) != 1) | (np.diff(t[ids]) > 1.5 * cadence)),
        )
        events = []
        for g in groups:
            if len(g) < minimum:
                continue
            i = g[signal[g].argmax()]
            a, b = g[0], g[-1]
            # Reject edge/gap artefacts. Require a resolved decline and a sharp onset.
            if (
                a < 1
                or b + 1 >= len(t)
                or np.any(np.diff(t[a - 1 : b + 2]) > 1.5 * cadence)
            ):
                continue
            if signal[i] < peak or b - i < 2 or i - a > b - i:
                continue
            if np.max(np.diff(signal[a - 1 : i + 1])) < max(3.0, 0.15 * signal[i]):
                continue
            if np.median(signal[i + 1 : i + 3]) < 0.10 * signal[i]:
                continue
            flags = []
            if (
                a < 3
                or b + 3 >= len(t)
                or np.any(np.diff(t[a - 3 : b + 4]) > 1.5 * cadence)
            ):
                flags.append("Gap near baseline")
            vicinity = slice(*np.searchsorted(t, [t[i] - 2 / 24, t[i] + 2 / 24]))
            if signal[vicinity].min() < -peak:
                flags.append("Opposite excursion within 2 h")
            events.append(
                dict(
                    time=t[i],
                    flags=flags,
                    index=int(i),
                    start=t[a],
                    end=t[b],
                    points=len(g),
                    robust_z=signal[i],
                    excess_pct=100 * (y[i] / center - 1),
                    span_min=(t[b] - t[a]) * 1440,
                )
            )
        results.append(sorted(events, key=lambda event: -event["robust_z"]))
    return tuple(results)
