"""Optional Rust periodogram. Astropy always performs the final parameter fit."""

import ctypes as ct
import os
from pathlib import Path

import numpy as np


def _load():
    if os.getenv("KEPLER_BLS", "auto") not in ("auto", "rust"):
        return None
    try:
        fn = ct.CDLL(str(Path(__file__).with_name("_bls_native.so"))).kepler_power_v1
    except (OSError, AttributeError):
        return None
    arr = np.ctypeslib.ndpointer(
        dtype=np.float64, ndim=1, flags=("C_CONTIGUOUS", "ALIGNED")
    )
    fn.argtypes = [
        arr,
        arr,
        arr,
        ct.c_size_t,
        arr,
        ct.c_size_t,
        arr,
        ct.c_size_t,
        ct.c_size_t,
        ct.c_bool,
        arr,
    ]
    fn.restype = ct.c_bool
    # Different compilers can fuse products and sums differently. Require
    # bitwise identity against the installed Astropy before using the library.
    import astropy
    from astropy.timeseries import BoxLeastSquares

    if astropy.__version__ != "8.0.3":
        return None
    rng = np.random.default_rng(341)
    t = np.sort(rng.random(640)) * 20
    y = rng.normal(1, 0.002, t.size)
    dy = rng.uniform(0.001, 0.01, t.size)
    m = BoxLeastSquares(t, y, dy)
    p = np.geomspace(0.4, 8, 64)
    d = np.array([0.025, 0.04, 0.065, 0.1])
    for snr, pad in [(True, 5), (False, 10)]:
        ref = m.power(
            p, d, oversample=pad, objective="snr" if snr else "likelihood"
        ).power
        out = np.empty_like(ref)
        if not fn(
            t - t.min(),
            y - np.median(y),
            1.0 / dy**2,
            len(t),
            p,
            len(p),
            d,
            len(d),
            pad,
            snr,
            out,
        ) or not np.array_equal(ref, out):
            return None
    return fn


_native = _load()


def power(model, periods, durations, oversample, snr=False):
    if _native is not None and type(model.t) is np.ndarray and model.dy is not None:
        t, y, w, p, d = [
            np.require(v, dtype=np.float64, requirements=["A", "C"])
            for v in (model.t, model.y, model.dy, periods, durations)
        ]
        if (
            t.ndim == 1
            and t.size
            and t.shape == y.shape == w.shape
            and p.ndim == d.ndim == 1
            and p.size
            and d.size
            and all(np.isfinite(v).all() for v in (t, y, w, p, d))
            and np.all(w > 0)
            and d.min() > 0
            and d.max() < p.min()
        ):
            out = np.empty_like(p)
            if _native(
                t - t.min(),
                y - np.median(y),
                1.0 / w**2,
                len(t),
                p,
                len(p),
                d,
                len(d),
                oversample,
                snr,
                out,
            ):
                return out
    return model.power(
        periods,
        durations,
        oversample=oversample,
        objective="snr" if snr else "likelihood",
    ).power


def adaptive_peak(model, periods, durations, stride):
    """Experimental SNR search on a subset of the original log grid.

    Revisit the gaps on both sides of the 24 strongest samples. Only the
    training periodogram chooses these intervals. Keep original grid indices
    so the final fit has the same spacing and tie break as the full search.
    """
    if stride not in (5, 7):
        raise ValueError("Unsupported adaptive stride")
    keep = 24
    if len(periods) < 500:
        return int(np.argmax(power(model, periods, durations, 5, snr=True)))
    last = len(periods) - 1
    anchors = np.unique(np.r_[0:last:stride, last])
    scores = power(model, periods[anchors], durations, 5, snr=True)
    if not np.isfinite(scores).all():
        return int(np.argmax(power(model, periods, durations, 5, snr=True)))
    best = np.argsort(-scores, kind="stable")[:keep]
    # Adjacent high scores often share an interval. Evaluate it just once.
    mask = np.zeros(len(periods), dtype=bool)
    offsets = np.arange(1 - stride, stride)
    mask[np.clip(anchors[best, None] + offsets, 0, last)] = True
    mask[anchors] = False
    extra = np.flatnonzero(mask)
    if not len(extra):
        return int(anchors[best[0]])
    values = np.full(len(periods), -np.inf)
    values[anchors] = scores
    values[extra] = power(model, periods[extra], durations, 5, snr=True)
    if not np.isfinite(values[extra]).all():
        return int(np.argmax(power(model, periods, durations, 5, snr=True)))
    return int(np.argmax(values))
