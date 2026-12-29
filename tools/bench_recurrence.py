"""Paired recurrence timing on real cached, training-excluded sectors."""

import json
from pathlib import Path
from statistics import median
from time import perf_counter

from kepler import autonomy as a
from kepler import recurrence, vetting


def sample():
    with a.db() as db:
        cases = db.execute("""SELECT tic,spec FROM expert_cases WHERE state!='superseded'
         AND json_array_length(spec,'$.others')>0 ORDER BY (tic*7919)%1000003,tic,id""").fetchall()
    seen = set()
    for tic, spec in cases:
        if tic in seen:
            continue
        s = json.loads(spec)
        n = s["others"][0]
        assert n not in s["train"]
        try:
            t, y, _, rec = vetting.curve(tic, n)
        except (ValueError, OSError):
            continue
        seen.add(tic)
        yield tic, n, rec["sha256"], t, y, s["fit"]


def benchmark(size=96, repeats=3):
    rows = []
    for i, (tic, n, sha, t, y, fit) in enumerate(sample()):
        timings = [[], []]
        expected = None
        for j in range(repeats):
            for mode in (0, 1) if (i + j) % 2 == 0 else (1, 0):
                start = perf_counter()
                result = recurrence.check(t, y, fit, indexed=bool(mode))
                timings[mode].append(perf_counter() - start)
                if expected is not None and result != expected:
                    raise AssertionError((tic, n))
                expected = result
        rows.append(
            dict(
                tic=tic,
                sector=n,
                sha256=sha,
                fit=fit,
                samples=len(t),
                state=expected["state"],
                reference=timings[0],
                indexed=timings[1],
            )
        )
        if len(rows) == size:
            break
    if len(rows) != size:
        raise ValueError("Insufficient distinct targets")
    old, new = [[median(row[k]) for row in rows] for k in ("reference", "indexed")]
    summary = dict(
        stars=size,
        repeats=repeats,
        reference_ms=1000 * median(old),
        indexed_ms=1000 * median(new),
        paired_speedup=median(a / b for a, b in zip(old, new)),
        aggregate_speedup=sum(old) / sum(new),
        faster=sum(b < a for a, b in zip(old, new)),
        target_met=sum(a >= 1.8 * b for a, b in zip(old, new)),
    )
    print(summary)
    out = Path("exports/recurrence-benchmark.json")
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(dict(summary=summary, rows=rows), indent=2))


if __name__ == "__main__":
    benchmark()
