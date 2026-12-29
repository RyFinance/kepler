"""Paired, offline transit injection trials with a held-out sector."""

from itertools import permutations
from time import process_time

import numpy as np

from kepler import recurrence, vetting

ARMS = ("single", "joint", "fast")
GRID_ORDERS = tuple(permutations(("joint", "fast", "adaptive")))


def inject(t, y, truth):
    p, mid, d, depth = truth
    distance = abs((t - mid + p / 2) % p - p / 2)
    return y * (1 - depth * np.clip((d / 2 - distance) / (0.15 * d), 0, 1))


def assess(fit, t, y, truth):
    p, mid, d, _ = truth
    delta = (fit["epoch_bjd_tdb"] - mid + p / 2) % p - p / 2
    drift = (
        max(
            abs(delta + round((edge - mid) / p) * (fit["period_d"] - p))
            for edge in [t[0], t[-1]]
        )
        / d
    )
    matched = abs(fit["period_d"] / p - 1) < 0.005
    check = recurrence.check(t, y, fit)
    repeated = check["state"] == "Repeat to inspect"
    return dict(
        period=fit["period_d"],
        matched=bool(matched),
        drift=float(drift),
        repeat=repeated,
        state=check["state"],
        correct=bool(matched and drift < 0.5 and repeated),
    )


def replay(row, i, *, stress=False, long_period=False, adaptive_stride=None):
    if adaptive_stride is not None and not stress:
        raise ValueError("The adaptive experiment requires both controls")
    if (
        len(set(row["sectors"])) != 3
        or len(set(row["hashes"])) != 3
        or not (len(row["sectors"]) == len(row["hashes"]) == 3)
    ):
        raise ValueError("Require three distinct sectors and checksums")
    curves = []
    for n, digest in zip(row["sectors"], row["hashes"]):
        t, y, _, rec = vetting.curve(row["tic"], n)
        if rec["sha256"] != digest or (curves and curves[-1][0][-1] >= t[0]):
            raise ValueError("Changed or overlapping input")
        curves.append((t, y))
    rng = np.random.default_rng([102, row["tic"]])
    p = float(rng.uniform(3, 9.7) if long_period else rng.uniform(1.1, 2.85))
    depth = float(
        rng.choice(
            [0.0015, 0.003, 0.006]
            if row["family"] == "rapid"
            else [0.00025, 0.0005, 0.001]
        )
    )
    truth = (
        p,
        float(curves[0][0][0] + rng.uniform(0.1, 0.9) * p),
        float(
            rng.uniform(0.025, 0.045)
            if stress and i % 4 < 2
            else rng.uniform(0.045, 0.095)
        ),
        depth,
    )
    result = dict(**row, truth=truth)
    kinds = ("injected", "original", "inverted") if stress else ("injected", "original")
    for j, kind in enumerate(kinds):
        inputs = [
            (
                t,
                inject(t, y, truth)
                if kind == "injected"
                else 2 * np.median(y) - y
                if kind == "inverted"
                else y,
            )
            for t, y in curves
        ]
        parts = [vetting.prepare(t, y) for t, y in inputs[:2]]
        scores = {}
        if adaptive_stride is not None:
            # Each family and duration stratum sees all six execution orders.
            arms = GRID_ORDERS[(i // 4 + i % 4 + j) % len(GRID_ORDERS)]
        elif stress:
            arms = ("joint", "fast") if (i // 2 + i) % 2 else ("fast", "joint")
        else:
            arms = ARMS[i % 3 :] + ARMS[: i % 3]
        for arm in arms:
            start = process_time()
            model = vetting.fit_parts(
                parts[1:] if arm == "single" else parts,
                1.0,
                10.0,
                coarse_stride=4 if arm == "fast" else 1,
                adaptive_stride=adaptive_stride if arm == "adaptive" else None,
            )
            elapsed = process_time() - start
            if arm == "adaptive":
                from .timing import refine

                start = process_time()
                # Only the two source sectors enter the optional timing fit.
                correction = refine(*np.hstack(inputs[:2]), model["fit"])
                timing_cpu = process_time() - start
                revised = {**model["fit"], **(correction or {})}
                scores["timed"] = dict(
                    assess(revised, *inputs[2], truth),
                    cpu=elapsed + timing_cpu,
                    adjusted=bool(correction),
                )
                scores["timed"]["fit"] = revised
            scores[arm] = dict(assess(model["fit"], *inputs[2], truth), cpu=elapsed)
            if adaptive_stride is not None:
                scores[arm]["fit"] = model["fit"]
        result[kind] = scores
    return result


def paired(group, reference, challenger, kinds):
    """Preserve both directions of disagreement even when totals match."""
    comparison = {}
    for kind in kinds:
        pairs = [(r[kind][reference], r[kind][challenger]) for r in group]
        comparison[kind] = dict(
            period=sum(abs(b["period"] / a["period"] - 1) >= 0.005 for a, b in pairs),
            recurrence=sum(a["repeat"] != b["repeat"] for a, b in pairs),
            gained=sum(b["repeat"] and not a["repeat"] for a, b in pairs),
            lost=sum(a["repeat"] and not b["repeat"] for a, b in pairs),
        )
        if pairs and all("state" in a and "state" in b for a, b in pairs):
            comparison[kind]["state"] = sum(a["state"] != b["state"] for a, b in pairs)
        if kind == "injected":
            comparison.update(
                wins=sum(b["correct"] and not a["correct"] for a, b in pairs),
                losses=sum(a["correct"] and not b["correct"] for a, b in pairs),
            )
    return comparison


def summarize(rows, stress, *, adaptive=False):
    if len({r["tic"] for r in rows}) != len(rows):
        raise ValueError("Duplicate subjects")
    arms = ("joint", "fast") if stress else ARMS
    if adaptive:
        if not stress:
            raise ValueError("The adaptive experiment requires both controls")
        arms += ("adaptive", "timed")
    kinds = ("injected", "original", "inverted") if stress else ("injected", "original")
    valid = [r for r in rows if "error" not in r]
    groups = {"all": valid}
    for family in ("rapid", "slow"):
        groups[family] = [r for r in valid if r["family"] == family]
    if stress:
        groups["short"] = [r for r in valid if r["truth"][2] < 0.045]
        groups["long"] = [r for r in valid if r["truth"][2] >= 0.045]
    result = {"attempted": len(rows), "errors": len(rows) - len(valid)}
    for name, group in groups.items():
        metrics = dict(n=len(group))
        for arm in arms:
            trial = [r["injected"][arm] for r in group]
            metrics[arm] = dict(
                matched=sum(x["matched"] for x in trial),
                on_time=sum(x["matched"] and x["drift"] < 0.5 for x in trial),
                correct=sum(x["correct"] for x in trial),
                wrong_repeat=sum(x["repeat"] and not x["correct"] for x in trial),
                cpu=sum(r[k][arm]["cpu"] for r in group for k in kinds),
                **{
                    k: sum(r[k][arm]["repeat"] for r in group)
                    for k in kinds
                    if k != "injected"
                },
            )
            if adaptive:
                metrics[arm]["insufficient"] = sum(
                    x["state"] == "Insufficient coverage" for x in trial
                )
        comparisons = {}
        for arm in arms:
            if arm == "joint":
                continue
            stats = paired(group, "joint", arm, kinds)
            if metrics[arm]["cpu"] > 0:
                stats["speedup"] = metrics["joint"]["cpu"] / metrics[arm]["cpu"]
            comparisons[arm] = stats
        if adaptive:
            metrics["timed"]["adjusted"] = sum(
                r["injected"]["timed"]["adjusted"] for r in group
            )
            metrics["timing_effect"] = paired(group, "adaptive", "timed", kinds)
        metrics["vs_full"] = comparisons
        # Retain the original joint trial report keys for existing notebooks.
        fast = comparisons["fast"]
        metrics.update(fast_wins=fast["wins"], fast_losses=fast["losses"])
        for k in kinds:
            metrics[k + "_disagreement"] = {
                key: fast[k][key] for key in ("period", "recurrence")
            }
        if "speedup" in fast:
            metrics["speedup"] = fast["speedup"]
        result[name] = metrics
    return result
