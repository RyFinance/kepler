"""Optional local phase controls with a startup comparison and Python fallback."""

import ctypes as ct
from pathlib import Path

import numpy as np


def _run(fn, t, y, centers, p, d):
    c = np.require(centers, dtype=np.float64, requirements=["A", "C"])
    out = np.empty_like(c)
    if c.ndim != 1 or not fn(t, y, len(t), c, len(c), p, d, out):
        return None
    return out[np.isfinite(out)].tolist()


def _load():
    try:
        fn = ct.CDLL(
            str(Path(__file__).with_name("_controls_native.so"))
        ).kepler_controls_v1
    except (OSError, AttributeError):
        return None
    arr = np.ctypeslib.ndpointer(
        dtype=np.float64, ndim=1, flags=("C_CONTIGUOUS", "ALIGNED")
    )
    fn.argtypes = [
        arr,
        arr,
        ct.c_size_t,
        arr,
        ct.c_size_t,
        ct.c_double,
        ct.c_double,
        arr,
    ]
    fn.restype = ct.c_bool
    t = 2458000 + np.arange(2048) / 720
    y = np.random.default_rng(130).normal(1, 0.002, len(t))
    for p, d in [(0.3, 0.04), (2.0, 0.125)]:
        c = 2458001 + np.arange(24) * p / 24
        ref = []
        for center in c:
            inside = abs((t - center + p / 2) % p - p / 2) < d / 2
            if inside.sum() >= 12:
                ref.append(float(np.median(1 - y[inside])))
        if _run(fn, t, y, c, p, d) != ref:
            return None
    return fn


_native = _load()


def controls(t, y, centers, p, d):
    if (
        _native is None
        or t.shape != y.shape
        or not np.isfinite(y).all()
        or not np.isfinite(t[[0, -1]]).all()
    ):
        return None
    t, y = [np.require(x, dtype=np.float64, requirements=["A", "C"]) for x in (t, y)]
    return _run(_native, t, y, centers, p, d)


def _load_support():
    try:
        fn = ct.CDLL(
            str(Path(__file__).with_name("_controls_native.so"))
        ).kepler_support_v1
    except (OSError, AttributeError):
        return None
    arr = np.ctypeslib.ndpointer(
        dtype=np.float64, ndim=1, flags=("C_CONTIGUOUS", "ALIGNED")
    )
    fn.argtypes = [arr, arr, arr, ct.c_size_t, ct.c_double, ct.c_double, ct.c_bool]
    fn.restype = ct.c_int64
    k = np.repeat(np.arange(2, dtype=float), 10)
    x = np.tile(np.array([0.0] * 4 + [1.5] * 6), 2)
    if (
        fn(k, x, x, len(k), 1.0, 0.5, False) != 2
        or fn(k, x, x, len(k), 1.0, 1.5, False) != 0
    ):
        return None
    return fn


_support = _load_support()


def support(cycles, dt, flux, duration, threshold, sparse):
    if (
        _support is None
        or cycles.ndim != 1
        or cycles.shape != dt.shape
        or cycles.shape != flux.shape
        or flux.dtype != np.float64
    ):
        return -1
    args = [
        np.require(v, dtype=np.float64, requirements=["C", "A"])
        for v in (cycles, dt, flux)
    ]
    return _support(*args, len(cycles), duration, threshold, bool(sparse))
