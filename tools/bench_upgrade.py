"""Compare to a pre-upgrade source directory on the same observations."""

import importlib.util
import json
import sys
import time
from pathlib import Path
from statistics import median

from kepler import autonomy as a
from kepler import recycle, split_review, vetting


def previous(name):
    spec = importlib.util.spec_from_file_location(
        "kepler.old_" + name, Path(sys.argv[1]) / (name + ".py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def compare(pairs):
    timings = [[], []]
    for i, (old, new) in enumerate(pairs):
        outputs = [None, None]
        for mode in (0, 1) if i % 2 == 0 else (1, 0):
            start = time.perf_counter()
            outputs[mode] = (old, new)[mode]()
            timings[mode].append(time.perf_counter() - start)
        if outputs[0] != outputs[1]:
            raise AssertionError((i, "output mismatch"))
    x, y = timings
    return dict(
        pairs=len(x),
        median_ratio=median(v / w for v, w in zip(x, y)),
        batch_ratio=sum(x) / sum(y),
        times=timings,
    )


def main():
    old = previous("vetting")
    old.recurrence = previous("recurrence")
    old_split = previous("split_review")
    old_recycle = previous("recycle")
    result = {}
    with a.db() as db:
        db.execute("BEGIN")
        now = int(time.time())
        db.create_function("unixepoch", 0, lambda: now)
        rows = db.execute(
            """SELECT tic,source,spec FROM expert_cases WHERE state!='superseded' ORDER BY (tic*179)%100003,id"""
        ).fetchall()
        for label, ready, limit in [("ready", True, 200), ("normal", False, 32)]:

            def batches():
                for seq in [0, 4000, 8000, 12000, 15000, 18000, 21000, 24000, 27000]:
                    yield (
                        lambda: old_recycle.eligible(db, limit, seq, ready=ready),
                        lambda: recycle.eligible(db, limit, seq, ready=ready),
                    )

            result[label] = compare(batches())
        result["split"] = compare(
            (lambda: old_split.pending(db), lambda: split_review.pending(db))
            for _ in range(9)
        )

    def detector():
        seen = set()
        for tic, n, spec in rows:
            if tic in seen:
                continue
            _, _, meta, _ = vetting.curve(tic, n)
            fit = json.loads(spec)["fit"]
            seen.add(tic)
            yield (
                lambda: old.field_controls(tic, n, fit, meta, 5),
                lambda: vetting.field_controls(tic, n, fit, meta, 5),
            )
            if len(seen) >= 32:
                break

    result["detector"] = compare(detector())
    for k, v in result.items():
        print(k, v["median_ratio"], v["batch_ratio"], flush=True)
    Path("exports/kepler02-operations.json").write_text(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
