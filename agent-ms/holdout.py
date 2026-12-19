"""Independent held-sector test for one ephemeris (agent's own stable copy).

Usage: python agent-ms/holdout.py TIC P E DUR_H DEPTH_PPM [--max 4] [--nulls 500]
Cached sectors are read from the survey store; non-cached sectors are downloaded
from MAST to agent-ms/holdout/<tic>/. Reports per-sector red-noise null, predicted
event depths, blind local positive/inverted BLS.
"""

import argparse
import json
import math
import re
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
from astropy.io import fits
from astropy.timeseries import BoxLeastSquares
from scipy.ndimage import median_filter

from kepler import stellar
from kepler import store as s

HERE = Path(__file__).resolve().parent


def mast_lcs(tic):
    req = {
        "service": "Mast.Caom.Filtered",
        "format": "json",
        "params": {
            "columns": "obs_id,target_name,t_min,t_max,dataURL,t_exptime",
            "filters": [
                {"paramName": "target_name", "values": [str(tic)]},
                {"paramName": "obs_collection", "values": ["TESS"]},
            ],
        },
    }
    data = urllib.parse.urlencode({"request": json.dumps(req)}).encode()
    d = json.loads(
        urllib.request.urlopen(
            urllib.request.Request("https://mast.stsci.edu/api/v0/invoke", data=data),
            timeout=40,
        ).read()
    )["data"]
    out = {}
    for x in d:
        u = x.get("dataURL") or ""
        m = re.search(r"-s(\d{4})-", u)
        if u.endswith("_lc.fits") and m:
            out[int(m.group(1))] = u
    return out


def cached_lcs(tic):
    pre = f"tic-{tic}-s"
    return {
        int(k[len(pre) :]): k
        for k in (r["key"] for r in s.listing("dataset"))
        if k.startswith(pre) and k[len(pre) :].isdigit()
    }


def detrend(t, flux, window=1.2):
    cad = np.median(np.diff(t))
    trend = np.full(len(flux), np.median(flux))
    for ids in np.split(np.arange(len(t)), np.flatnonzero(np.diff(t) > 10 * cad) + 1):
        w = min(int(window / cad / 2), len(ids) // 2, 1500)
        if w >= 3:
            trend[ids] = median_filter(flux[ids], 2 * w + 1, mode="reflect")
        else:
            trend[ids] = np.median(flux[ids])
    return flux / trend


def measure(t, y, mid, D):
    x = t - mid
    ins = np.abs(x) < D / 2
    if ins.sum() < 10:
        return None
    fl = (np.abs(x) > 1.2 * D) & (np.abs(x) < 3.0 * D)
    if fl.sum() < 20:
        return None
    A = np.stack([np.ones(fl.sum()), x[fl]], 1)
    coef = np.linalg.lstsq(A, y[fl], rcond=None)[0]
    pred = coef[0] + coef[1] * x[ins]
    dd = float(np.median(pred - y[ins]))
    res = y[fl] - (coef[0] + coef[1] * x[fl])
    sc = 1.4826 * np.median(np.abs(res - np.median(res)))
    return dd, sc * math.sqrt(1 / ins.sum() + 1 / fl.sum())


def binned(t, y, dt=1 / 144):
    b = np.floor((t - t[0]) / dt).astype(int)
    n = np.bincount(b)
    v = n >= 2
    tb = np.bincount(b, weights=t)[v] / n[v]
    yb = np.bincount(b, weights=y)[v] / n[v]
    sc = 1.4826 * np.median(np.abs(y - 1))
    return tb, yb, np.full(len(tb), sc / np.sqrt(np.maximum(n[v], 1)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tic", type=int)
    ap.add_argument("p", type=float)
    ap.add_argument("e", type=float)
    ap.add_argument("dur_h", type=float)
    ap.add_argument("depth_ppm", type=float)
    ap.add_argument("--max", type=int, default=4)
    ap.add_argument("--nulls", type=int, default=500)
    a = ap.parse_args()
    P, E, D = a.p, a.e, a.dur_h / 24
    cached, mast = cached_lcs(a.tic), mast_lcs(a.tic)
    un_cached = sorted(set(mast) - set(cached))
    in_cached = sorted(set(cached))
    pick = (un_cached + in_cached)[: a.max]
    print(
        f"TIC {a.tic} P={P:.6f} E={E:.5f} dur={a.dur_h:.2f}h depth={a.depth_ppm:.0f}ppm",
        flush=True,
    )
    print(f"  cached={sorted(cached)} MAST={sorted(mast)} testing={pick}", flush=True)
    rng = np.random.default_rng(123)
    summary = []
    for sec in pick:
        try:
            if sec in cached:
                path = Path(s.blob(s.dataset(cached[sec])["files"][0]))
                tag = "cached"
            else:
                d = HERE / "holdout" / str(a.tic)
                d.mkdir(parents=True, exist_ok=True)
                path = d / mast[sec].split("/")[-1]
                if not path.exists():
                    path.write_bytes(
                        urllib.request.urlopen(
                            f"https://mast.stsci.edu/api/v0.1/Download/file?uri={mast[sec]}",
                            timeout=120,
                        ).read()
                    )
                tag = "MAST-heldout"
            t, f, _, _ = stellar.photometry(path)
            y = detrend(t, f)
            h = fits.getheader(str(path))
        except Exception as exc:
            print(f"  S{sec}: ERROR {str(exc)[:120]}", flush=True)
            continue
        null = []
        for _ in range(a.nulls):
            m = measure(t, y, rng.uniform(t[0] + 0.5, t[-1] - 0.5), D)
            if m:
                null.append(m[0] * 1e6)
        null = np.asarray(null)
        print(
            f"  S{sec:3d} [{tag}] cam{h.get('CAMERA')}-{h.get('CCD')} span={t[-1] - t[0]:.1f}d "
            f"rawsc={1.4826 * np.median(abs(y - 1)) * 1e6:.0f}ppm null_std={null.std():.0f}ppm "
            f"frac>0.8depth={np.mean(null > 0.8 * a.depth_ppm) * 100:.0f}%",
            flush=True,
        )
        evs = []
        for k in range(math.floor((t[0] - E) / P), math.ceil((t[-1] - E) / P) + 1):
            mid = E + k * P
            if abs(mid - t[0]) <= 0.25 * D or abs(mid - t[-1]) <= 0.25 * D:
                continue
            m = measure(t, y, mid, D)
            if not m:
                continue
            evs.append((k, m[0] * 1e6, m[1] * 1e6, float(np.mean(null >= m[0] * 1e6))))
        if evs:
            print(
                "     events: "
                + " | ".join(
                    f"k={k} {d:+.0f}±{e:.0f}ppm p={p:.2f}" for k, d, e, p in evs
                ),
                flush=True,
            )
            pos = sum(1 for x in evs if x[1] > 0.5 * a.depth_ppm)
            sig = sum(1 for x in evs if x[3] < 0.05)
            summary.append((sec, tag, len(evs), pos, sig, float(null.std())))
        bt, by, be = binned(t, y)
        bm = BoxLeastSquares(bt, by, be)
        per = np.linspace(P * 0.99, P * 1.01, 801)
        durs = np.array([0.05, 0.07, 0.09, 0.11, 0.13])
        r = bm.power(per, durs)
        ri = BoxLeastSquares(bt, 2 - by, be).power(per, durs)
        kk, ki = int(np.argmax(r.power)), int(np.argmax(ri.power))
        print(
            f"     blind local BLS: P={r.period[kk]:.5f} dur={r.duration[kk] * 24:.2f}h depth={r.depth[kk] * 1e6:.0f}ppm "
            f"snr={r.depth_snr[kk]:.2f} inv={ri.depth_snr[ki]:.2f} ratio={r.depth_snr[kk] / max(ri.depth_snr[ki], 1e-9):.2f}",
            flush=True,
        )
    print("  SUMMARY (sec, tag, events, positive, p<0.05, null_std)", flush=True)
    for x in summary:
        print("   ", x, flush=True)
    nt, np_, ns = (
        sum(x[2] for x in summary),
        sum(x[3] for x in summary),
        sum(x[4] for x in summary),
    )
    print(f"  TOTAL events={nt} positive={np_} p<0.05={ns}", flush=True)
    supportive = bool(nt) and np_ / nt > 0.6 and ns / nt > 0.4
    print(
        "  VERDICT: "
        + (
            "held-out supportive -> keep as preliminary candidate"
            if supportive
            else "held-out fails -> reject as red noise / non-repeating"
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
