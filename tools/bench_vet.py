"""Check event support against the saved full-array implementation."""

import importlib.util
import json
from pathlib import Path

import numpy as np

from kepler import autonomy as a
from kepler import vetting
from tools.bench_upgrade import compare


def pairs():
    with a.db() as db:
        rows = db.execute(
            "select tic,source,spec from expert_cases where state!='superseded' order by (tic*331)%100003,id"
        ).fetchall()
    seen = set()
    for tic, n, raw in rows:
        if tic in seen:
            continue
        try:
            t, y, _, _ = vetting.curve(tic, n)
        except (OSError, ValueError):
            continue
        seen.add(tic)
        r = dict(
            json.loads(raw)["fit"],
            score=10,
            flags=[],
            table=dict(observed=y / np.median(y), bjd_tdb=t),
        )
        yield lambda: old.vet(r), lambda: a.vet(r)
        if len(seen) == 96:
            break


if __name__ == "__main__":
    spec = importlib.util.spec_from_file_location(
        "kepler.previous_vet", "exports/kepler02-baseline/pre-vet.py"
    )
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
    result = compare(pairs())
    print(result["pairs"], result["median_ratio"], result["batch_ratio"])
    Path("exports/kepler02-vet.json").write_text(json.dumps(result))
