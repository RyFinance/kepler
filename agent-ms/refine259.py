"""Refine and independently validate TIC 259019958's ~10.603 d signal."""

import glob
import math
from pathlib import Path

import numpy as np
from astropy.timeseries import BoxLeastSquares
from scipy.ndimage import median_filter

from kepler import stellar
from kepler import store as s

HERE = Path(__file__).resolve().parent
TIC = 259019958
TRAIN = [38, 39, 65, 99, 102]
HOLDOUT = [100, 101]


def load(sec):
    fs = glob.glob(str(HERE / f"holdout/{TIC}/*-s{sec:04d}-*_lc.fits"))
    path = (
        Path(fs[0]) if fs else Path(s.blob(s.dataset(f"tic-{TIC}-s{sec}")["files"][0]))
    )
    t, f, _, meta = stellar.photometry(path)
    cad = np.median(np.diff(t))
    y = np.empty_like(f)
    for part in np.split(np.arange(len(t)), np.flatnonzero(np.diff(t) > 10 * cad) + 1):
        w = min(int(1.2 / cad / 2), len(part) // 2, 1500)
        y[part] = f[part] / (
            median_filter(f[part], 2 * w + 1, mode="reflect")
            if w >= 3
            else np.median(f[part])
        )
    ids = np.floor((t - t[0]) * 240).astype(int)
    n = np.bincount(ids)
    good = n >= 2
    tb = np.bincount(ids, weights=t)[good] / n[good]
    yb = np.bincount(ids, weights=y)[good] / n[good]
    sc = np.full(len(tb), 1.4826 * np.median(np.abs(y - 1)))
    return dict(sec=sec, t=t, y=y, tb=tb, yb=yb, sc=sc, path=path, meta=meta)


def bls(parts, lo=10.585, hi=10.620):
    t = np.concatenate([p["tb"] for p in parts])
    y = np.concatenate([p["yb"] - 1 for p in parts])
    e = np.concatenate([p["sc"] for p in parts])
    order = np.argsort(t)
    t, y, e = t[order], y[order], e[order]
    periods = np.arange(lo, hi, 2.5e-5)
    durs = np.array([0.06, 0.075, 0.09, 0.105, 0.12])

    def peak(sign):
        m = BoxLeastSquares(t, 1 + sign * y, e)
        r = m.power(periods, durs, oversample=7, objective="snr")
        k = int(np.argmax(r.power))
        return dict(
            P=float(r.period[k]),
            E=float(r.transit_time[k]),
            D=float(r.duration[k]),
            dep=float(r.depth[k]),
            snr=float(r.depth_snr[k]),
            stats=m.compute_stats(
                float(r.period[k]), float(r.duration[k]), float(r.transit_time[k])
            ),
        )

    return peak(1), peak(-1)


def events(p, P, E, D):
    t, y = p["tb"], p["yb"]
    out = []
    for k in range(math.floor((t[0] - E) / P), math.ceil((t[-1] - E) / P) + 1):
        mid = E + k * P
        if mid < t[0] + 0.15 or mid > t[-1] - 0.15:
            continue
        ins = np.abs(t - mid) < D / 2
        fl = (np.abs(t - mid) > 1.2 * D) & (np.abs(t - mid) < 3 * D)
        if ins.sum() < 4 or fl.sum() < 10:
            continue
        depth = float(np.median(y[fl]) - np.mean(y[ins]))
        sc = 1.4826 * np.median(np.abs(y[fl] - np.median(y[fl])))
        out.append(
            (
                k,
                round(mid, 3),
                round(depth * 1e6),
                round(sc / math.sqrt(ins.sum()) * 1e6),
            )
        )
    return out


def main():
    parts = {sec: load(sec) for sec in sorted(set(TRAIN + HOLDOUT))}
    for sec, p in sorted(parts.items()):
        h = p["meta"]
        print(
            f"S{sec} {p['path'].name[:40]} cam{h.get('CAMERA')}-{h.get('CCD')} Tmag={h.get('TESSMAG')} "
            f"Teff={h.get('TEFF')} R={h.get('RADIUS')} span={p['t'][0]:.2f}-{p['t'][-1]:.2f}",
            flush=True,
        )
    pos, inv = bls([parts[x] for x in TRAIN])
    print(
        f"\nTRAIN {TRAIN}: P={pos['P']:.6f} E={pos['E']:.4f} dur={pos['D'] * 24:.2f}h depth={pos['dep'] * 1e6:.0f}ppm snr={pos['snr']:.1f}",
        flush=True,
    )
    print(
        f"INVERTED: P={inv['P']:.6f} depth={inv['dep'] * 1e6:.0f}ppm snr={inv['snr']:.1f} ratio={pos['snr'] / inv['snr']:.2f}",
        flush=True,
    )
    st = pos["stats"]
    print(
        f"odd={st.get('depth_odd')} even={st.get('depth_even')} phased={st.get('depth_phased')}",
        flush=True,
    )
    for label, secs in [("train", TRAIN), ("HOLDOUT", HOLDOUT)]:
        for sec in secs:
            print(
                f"  {label} S{sec}: events {events(parts[sec], pos['P'], pos['E'], pos['D'])}",
                flush=True,
            )
    # refine from per-sector best BLS epochs (integer cycle alignment) and search a wider period range jointly
    pos2, inv2 = bls(
        [parts[x] for x in sorted(parts)], lo=pos["P"] - 0.001, hi=pos["P"] + 0.001
    )
    print(
        f"\nALL SECTORS: P={pos2['P']:.6f} E={pos2['E']:.4f} dur={pos2['D'] * 24:.2f}h dep={pos2['dep'] * 1e6:.0f}ppm snr={pos2['snr']:.1f}",
        flush=True,
    )
    print(
        f"  odd={pos2['stats'].get('depth_odd')} even={pos2['stats'].get('depth_even')} phased={pos2['stats'].get('depth_phased')}",
        flush=True,
    )
    for sec in sorted(parts):
        print(
            f"  ALL S{sec}: events {events(parts[sec], pos2['P'], pos2['E'], pos2['D'])}",
            flush=True,
        )


if __name__ == "__main__":
    main()
