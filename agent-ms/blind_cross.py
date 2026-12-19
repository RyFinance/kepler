"""Blind per-sector BLS near a candidate period, across MAST + cached sectors.

Catches cases where a single-sector fit's period is imprecise and fixed-epoch
held-out tests produce false negatives (e.g. TIC 259019958).
"""

import argparse
import json
import time
from pathlib import Path

import numpy as np
from astropy.timeseries import BoxLeastSquares
from holdout import binned, cached_lcs, detrend, mast_lcs

from kepler import stellar
from kepler import store as s

HERE = Path(__file__).resolve().parent
D = HERE / "holdout"


def load(tic, sec, cached, mast):
    if sec in cached:
        path = Path(s.blob(s.dataset(cached[sec])["files"][0]))
    else:
        (D / str(tic)).mkdir(parents=True, exist_ok=True)
        path = D / str(tic) / mast[sec].split("/")[-1]
        if not path.exists():
            import urllib.request

            path.write_bytes(
                urllib.request.urlopen(
                    f"https://mast.stsci.edu/api/v0.1/Download/file?uri={mast[sec]}",
                    timeout=120,
                ).read()
            )
    t, f, _, meta = stellar.photometry(path)
    y = detrend(t, f)
    tb, yb, eb = binned(t, y, 1 / 144)
    return tb, yb - 1, eb, meta


def sector_fit(t, y, e, p, dur_h, depth):
    low, high = p * 0.97, p * 1.03
    step = max(5e-6, (dur_h / 24) / (t[-1] - t[0]) / 3)
    periods = np.arange(low, high, step)
    d = dur_h / 24
    durs = np.array([max(0.02, d * 0.6), d, min(0.3, d * 1.5)])

    def peak(sign):
        m = BoxLeastSquares(t, 1 + sign * y, e)
        r = m.power(periods, durs, oversample=5, objective="snr")
        k = int(np.argmax(r.power))
        return dict(
            P=float(r.period[k]),
            E=float(r.transit_time[k]),
            D=float(r.duration[k]),
            dep=float(r.depth[k]),
            snr=float(r.depth_snr[k]),
            power=float(r.power[k]),
        )

    a, b = peak(1), peak(-1)
    a["ratio"] = a["snr"] / max(b["snr"], 1e-9)
    return a, b


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("params", type=Path)
    ap.add_argument("--max", type=int, default=6)
    args = ap.parse_args()
    items = json.loads(args.params.read_text())
    out = []
    t0 = time.time()
    for item in items:
        tic, P, dur, dep = item["tic"], item["P"], item["dur_h"], item["depth_ppm"]
        cached, mast = cached_lcs(tic), mast_lcs(tic)
        pick = sorted(set(mast))[: args.max]
        print(
            f"\nTIC {tic} P={P:.5f} dur={dur:.2f}h dep={dep:.0f}ppm cached={sorted(cached)} MAST={sorted(mast)} testing={pick}",
            flush=True,
        )
        rec = dict(tic=tic, P=P, dur_h=dur, depth_ppm=dep, sectors=[])
        for sec in pick:
            try:
                t, y, e, meta = load(tic, sec, cached, mast)
                a, b = sector_fit(t, y, e, P, dur, dep)
                agree = (
                    abs(a["P"] - P) / P < 0.005 and 0.4 <= a["dep"] * 1e6 / dep <= 2.5
                )
                rec["sectors"].append(
                    dict(
                        sector=sec,
                        tag="cached" if sec in cached else "MAST",
                        P=round(a["P"], 5),
                        E=round(a["E"], 4),
                        dur_h=round(a["D"] * 24, 2),
                        dep_ppm=round(a["dep"] * 1e6),
                        snr=round(a["snr"], 1),
                        inv_snr=round(b["snr"], 1),
                        ratio=round(a["ratio"], 2),
                        agree=bool(agree),
                    )
                )
                print(
                    f"  S{sec:3d} [{'cached' if sec in cached else 'MAST'}] P={a['P']:.5f} E={a['E']:.3f} "
                    f"dur={a['D'] * 24:.2f}h dep={a['dep'] * 1e6:.0f}ppm snr={a['snr']:.1f} inv={b['snr']:.1f} "
                    f"ratio={a['ratio']:.2f} agree={agree}",
                    flush=True,
                )
            except Exception as exc:
                rec["sectors"].append(dict(sector=sec, error=str(exc)[:140]))
                print(f"  S{sec}: ERROR {str(exc)[:140]}", flush=True)
        good = [x for x in rec["sectors"] if x.get("agree") and x.get("ratio", 0) > 1.5]
        rec["supportive"] = len(good) >= 2
        print(
            f"  ==> supportive sectors {len(good)}/{len(rec['sectors'])} "
            f"{'KEEP AS CANDIDATE' if rec['supportive'] else 'reject'}",
            flush=True,
        )
        out.append(rec)
        (HERE / "blind_cross.json").write_text(
            json.dumps(dict(at=time.strftime("%Y-%m-%d %H:%M:%S"), items=out), indent=1)
        )
    print(f"DONE {len(out)} TICs in {time.time() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
