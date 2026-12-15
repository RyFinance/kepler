"""Development benchmarks, separated from numerical regression tests."""

import csv
import json
from pathlib import Path

import numpy as np

from . import lab, stellar

CASES = [
    ("parallax", "eunomia", dict(convex=True, boot=10)),
    ("parallax", "eunomia", dict(boot=6)),
    ("transit", "tres2", {}),
    ("transit", "hatp7", {}),
    ("transit", "wasp18", {}),
    ("anomaly", "tres2", {}),
    ("track", "hecuba", {}),
]


def benchmark(out):
    runs = [
        lab.run(
            eng, key, params, question="Known target recovery • development benchmark"
        )
        for eng, key, params in CASES
    ]
    return publish(out, runs)


def publish(out, runs):
    folder = Path(out)
    folder.mkdir(parents=True, exist_ok=True)
    records = []
    manifest = {}
    for run in runs:
        doc = lab.load(run["id"])
        result = doc["result"]
        key = doc["key"]
        eng = doc["engine"]
        manifest[key] = doc["manifest"]
        row = {k: doc[k] for k in ["key", "engine", "params", "seconds", "id"]}
        row["points"] = result["points"]
        if eng == "parallax":
            row.update(result["comparison"])
            row.update(
                {
                    k: result[k]
                    for k in [
                        "period_h",
                        "train_rms",
                        "held_rms",
                        "constant_held_rms",
                        "pole_deg",
                        "model",
                    ]
                }
            )
            row["ref_period_h"] = result["comparison"]["period_h"]
            row["ref_pole"] = result["comparison"]["pole_deg"]
            row["bootstrap_period_h"] = [x["period_h"] for x in result["bootstrap"]]
            row["bootstrap_scale_c"] = [x["parameters"][1] for x in result["bootstrap"]]
            with (
                folder
                / (
                    "curves-"
                    + ("convex" if doc["params"].get("convex") else "ellipsoid")
                    + ".csv"
                )
            ).open("w") as f:
                writer = csv.writer(f, lineterminator="\n")
                writer.writerow(["group", "held", "samples", "rms", "flat_rms"])
                t = result["table"]
                for g in np.unique(t["group"]):
                    keep = np.array(t["group"]) == g
                    writer.writerow(
                        [
                            g,
                            int(np.array(t["held"])[keep][0]),
                            int(sum(keep)),
                            np.mean(np.array(t["residual"])[keep] ** 2) ** 0.5,
                            np.mean((np.array(t["observed"])[keep] - 1) ** 2) ** 0.5,
                        ]
                    )
        elif eng == "track":
            row.update(tracks=result["tracks"], sources=result["counts"])
        elif eng == "transit":
            row.update(
                {
                    k: result[k]
                    for k in [
                        "period_d",
                        "catalogue",
                        "period_delta_d",
                        "depth",
                        "depth_err",
                        "duration_h",
                        "epoch_bjd_tdb",
                        "events_sampled",
                        "score",
                        "flags",
                    ]
                }
            )
        else:
            row.update(events=len(result["events"]), top=result["events"][:4])
        records.append(row)
    # Synthetic test signals on actual filtered cadence and actual flux residuals.
    d = next(m for m in runs if m["key"] == "tres2" and m["engine"] == "transit")
    r = lab.load(d["id"])["result"]
    tab = r["table"]
    t = np.array(tab["bjd_tdb"])
    err = np.array(tab["error"])
    clean = np.abs(tab["phase"]) * r["period_d"] > 0.12
    t = t[clean]
    y = np.array(tab["observed"])[clean]
    err = err[clean]
    tests = []
    for window in [0, 1.2]:
        for period, depth in [(1.61, 0), (1.61, 0.0005), (3.18, 0.001)]:
            mask = np.abs((t - t[0] - 0.3 + period / 2) % period - period / 2) < 0.055
            fit = stellar.analyze(t, y - depth * mask, err, window=window)
            tests.append(
                dict(
                    window=window,
                    injected_period_d=period if depth else None,
                    injected_depth=depth,
                    period_d=fit["period_d"],
                    depth=fit["depth"],
                    snr=fit["score"],
                    detected=fit["score"] > 7,
                    flags=fit["flags"],
                )
            )
    # Robust-excursion tests. Retain false triggers on real, unclassified baseline.
    injected = y.copy()
    idx = np.arange(80, len(t), 240)
    injected[idx] += 0.001
    ev = stellar.analyze(t, injected, err, mode="anomaly")
    found = {e["time"] for e in ev["events"]}
    tp = len(found.intersection(t[idx]))
    summary = dict(
        versions=doc["versions"],
        platform=doc["hardware"],
        runs=records,
        synthetic_transits=tests,
        synthetic_excursions=dict(
            injected=len(idx),
            recovered=tp,
            other_triggers=len(found) - tp,
            amplitude=0.001,
        ),
        conclusion="Development cases only. No population rates or method promotion established.",
    )
    (folder / "results.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False, default=lambda x: x.tolist())
        + "\n"
    )
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return summary
