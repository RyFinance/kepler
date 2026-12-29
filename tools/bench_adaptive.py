"""Resumable, local-only comparison of period grids on disjoint cached stars."""

import argparse
import fcntl
import json
import os
import platform
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

import astropy
import numpy as np
import scipy

from kepler import autonomy, fast_bls, store
from kepler.joint_trial import replay, summarize
from kepler.research_report import EXPORTS, PILOT, PROTOCOL
from tools.bench_joint import sample

STRIDES = {PILOT: 7, PROTOCOL: 5}


def select(size, protocol):
    excluded = set()
    for name in ("joint-plan.json", "joint-stress-plan.json"):
        excluded.update(r["tic"] for r in json.loads((EXPORTS / name).read_text()))
    if protocol == PROTOCOL:
        pilot = json.loads((EXPORTS / PILOT / "plan.json").read_text())
        excluded.update(r["tic"] for r in pilot["rows"])
    path = store.ROOT / "joint-long-v1.sqlite"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        excluded.update(t for (t,) in db.execute("SELECT tic FROM trials"))
    return sample(size, exclude=excluded)


def save(path, value):
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        draft = Path(tmp) / "record"
        draft.write_text(store.dumps(value))
        os.replace(draft, path)


def engine(protocol):
    return dict(
        protocol=protocol,
        python=platform.python_version(),
        numpy=np.__version__,
        astropy=astropy.__version__,
        scipy=scipy.__version__,
        machine=platform.machine(),
        bls="native" if fast_bls._native is not None else "astropy",
    )


def run(folder, size, *, protocol=PROTOCOL, report_only=False):
    if report_only:
        return study(folder, size, protocol, True)
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return study(folder, size, protocol, False)


def study(folder, size, protocol, report_only):
    path = folder / "plan.json"
    if not path.exists():
        if report_only:
            raise ValueError("No frozen study in this folder")
        if size < 2 or size % 2:
            raise ValueError("Use a positive even number of stars per family")
        save(path, dict(engine=engine(protocol), rows=select(size, protocol)))
    plan = json.loads(path.read_text())
    if plan["engine"]["protocol"] != protocol or (
        not report_only and engine(protocol) != plan["engine"]
    ):
        raise ValueError("Changed engine or protocol. Use a separate output folder.")
    rows = plan["rows"]
    if len({row["tic"] for row in rows}) != len(rows):
        raise ValueError("Duplicate subjects in plan")
    results = []
    deferred = []
    pause = None

    def summary():
        return dict(
            engine=plan["engine"],
            planned=len(rows),
            pending=len(rows) - len(results),
            deferred=deferred,
            pause=pause,
            **summarize(results, True, adaptive=True),
        )

    for i, row in enumerate(rows):
        file = folder / f"{i:05d}.json"
        saved = file.exists()
        if saved:
            result = json.loads(file.read_text())
            if any(result.get(k) != v for k, v in row.items()):
                raise ValueError(f"Trial {i} does not match its frozen input")
        elif not all(store.present(h) for h in row["hashes"]):
            deferred.append(row["tic"])
            continue
        elif report_only or pause:
            continue
        else:
            pause = autonomy.pace()[1]
            if not pause and not autonomy.get("enabled"):
                pause = "survey paused"
            budget = autonomy.storage_status()
            if min(budget["disk_headroom_gib"], budget["growth_headroom_gib"]) < 0.064:
                pause = "low storage headroom"
            if pause:
                continue
            try:
                result = replay(
                    row,
                    i,
                    stress=True,
                    long_period=True,
                    adaptive_stride=STRIDES[protocol],
                )
            except FileNotFoundError:
                deferred.append(row["tic"])
                continue
            except (ValueError, OSError) as exc:
                result = dict(**row, error=f"{type(exc).__name__}: {exc}")
            save(file, result)
        results.append(result)
        if not saved and len(results) % 12 == 0:
            save(folder / "summary.json", summary())
            print(f"{len(results)} / {len(rows)}", flush=True)
    report = summary()
    if not report_only:
        save(folder / "summary.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    parser.add_argument(
        "--pilot", action="store_true", help="Run the separate stride-seven pilot"
    )
    parser.add_argument("--per-family", type=int)
    parser.add_argument("--report", action="store_true")
    args = parser.parse_args()
    os.nice(12)
    protocol = PILOT if args.pilot else PROTOCOL
    size = (
        args.per_family if args.per_family is not None else (72 if args.pilot else 60)
    )
    folder = args.out or EXPORTS / protocol
    print(
        json.dumps(
            run(folder, size, protocol=protocol, report_only=args.report), indent=2
        )
    )
