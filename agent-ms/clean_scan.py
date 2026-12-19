"""Scan all non-review survey rows for clean-looking repeat candidates (read-only)."""

import json
import sqlite3
import time
from collections import defaultdict
from pathlib import Path

from kepler import lab, recurrence, vetting
from kepler import store as s

HERE = Path(__file__).resolve().parent
DB = Path.home() / "Library/Application Support/Kepler/index.sqlite3"
BAD = [
    "Strong brightening",
    "Long duty",
    "variability period",
    "Depth outside",
    "secondary eclipse",
    "Odd/even",
    "Possible secondary",
    "Box period near",
]

cached = defaultdict(set)
for rec in s.listing("dataset"):
    k = rec["key"]
    import re

    m = re.fullmatch(r"tic-(\d+)-s(\d+)", k)
    if m:
        cached[int(m.group(1))].add(int(m.group(2)))

with sqlite3.connect(DB) as db:
    rows = db.execute(
        "SELECT sector,tic,result,target FROM auto_queue WHERE state='done'"
    ).fetchall()

out = []
for sector, tic, res, target in rows:
    r = json.loads(res)
    if r.get("review"):
        continue
    if not r.get("transit") or not r.get("depth") or not (1.2e-4 < r["depth"] < 0.03):
        continue
    if (r.get("score") or 0) < 7:
        continue
    reasons = r.get("reasons") or []
    if any(any(b in x for b in BAD) for x in reasons):
        continue
    try:
        fit = lab.load(r["transit"])["result"]
    except Exception:
        continue
    P, dep, dur = r.get("period"), r["depth"], fit.get("duration_h") or 0
    if not P or not dur:
        continue
    duty = dur / 24 / P
    dips = r.get("dips") or 0
    if not (0.6 <= dur <= 5.5 and 0.003 <= duty <= 0.14 and dips >= 3):
        continue
    sp = r.get("stellar_period") or 0
    rat = P / sp if sp else 0
    k = round(rat)
    if k and (
        (2 <= k <= 15 and abs(rat - k) < 0.015 * k) or (k == 1 and abs(rat - 1) < 0.03)
    ):
        continue
    try:
        t, y, _, _ = vetting.curve(tic, sector)
    except Exception:
        continue
    # Edge-ramp veto: first predicted dip within 0.25 d of sector start.
    edge = (
        abs(((fit["epoch_bjd_tdb"] - t[0]) % P)) < 0.25
        or abs(((t[0] - fit["epoch_bjd_tdb"]) % P)) < 0.25
    )
    out.append(
        dict(
            tic=tic,
            sector=sector,
            score=r["score"],
            P=P,
            depth=dep,
            dips=dips,
            dur=dur,
            duty=duty,
            sp=sp,
            rat=rat,
            reasons=reasons,
            edge=bool(edge),
            cached=sorted(cached[tic]),
            fit={
                q: fit.get(q)
                for q in (
                    "period_d",
                    "duration_h",
                    "epoch_bjd_tdb",
                    "depth",
                    "secondary_z",
                )
            },
        )
    )

print(
    f"clean rows={len(out)} stars={len({x['tic'] for x in out})} edge={sum(x['edge'] for x in out)}",
    flush=True,
)
out.sort(key=lambda x: (not x["edge"], -x["score"]))
checks = []
t0 = time.time()
for n, x in enumerate(out):
    if x["edge"] or len(x["cached"]) < 2:
        continue
    x["cross"] = []
    for sec in x["cached"]:
        if sec == x["sector"]:
            continue
        try:
            t, y, _, _ = vetting.curve(x["tic"], sec)
            c = recurrence.check(t, y, x["fit"])
            ev = [e for e in c["events"] if e.get("depth") is not None]
            rec = dict(
                sector=sec,
                state=c["state"],
                depth=c["depth"],
                covered=c["covered"],
                expected=c["expected"],
                higher=c["higher"],
                controls=c["controls"],
                npos=sum(1 for e in ev if e["depth"] >= 0.4 * x["depth"]),
                events=[round(float(e["depth"] * 1e6)) for e in ev],
            )
            x["cross"].append(rec)
            if (
                rec["state"] == "Repeat to inspect"
                and rec["npos"] >= 2
                and (rec["higher"] or 999) <= 0.05 * (rec["controls"] or 1)
            ):
                checks.append((x, rec))
        except Exception as exc:
            x["cross"].append(dict(sector=sec, error=str(exc)[:90]))
    if (n + 1) % 50 == 0:
        print(
            f"  {n + 1}/{len(out)} checked, hits={len(checks)}, elapsed={time.time() - t0:.0f}s",
            flush=True,
        )

(HERE / "clean_scan.json").write_text(
    json.dumps(
        dict(
            at=time.strftime("%Y-%m-%d %H:%M:%S"),
            rows=out,
            hits=[(x["tic"], x["sector"], c) for x, c in checks],
        ),
        indent=1,
        default=str,
    )
)
print(f"DONE hits={len(checks)}", flush=True)
for x, c in checks:
    print(
        f"HIT TIC {x['tic']} S{x['sector']} P={x['P']:.4f} dep={x['depth'] * 100:.3f}% score={x['score']:.1f} "
        f"-> S{c['sector']} {c['state']} dep={c['depth'] and round(c['depth'] * 1e6)}ppm {c['npos']}/{c['covered']} "
        f"higher={c['higher']}/{c['controls']} events={c['events'][:12]}",
        flush=True,
    )
print("TOP clean non-edge rows:", flush=True)
for x in [r for r in out if not r["edge"]][:30]:
    print(
        f" s={x['score']:5.1f} TIC {x['tic']:>10} S{x['sector']:<3} P={x['P']:.4f} dep={x['depth'] * 100:.3f}% "
        f"dips={x['dips']} dur={x['dur']:.2f}h duty={x['duty']:.3f} sp={x['sp'] and round(x['sp'], 3)} rat={x['rat']:.3f} "
        f"cached={x['cached']} reasons={x['reasons']}",
        flush=True,
    )
