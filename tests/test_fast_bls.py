import numpy as np
import pytest
from astropy.timeseries import BoxLeastSquares

from kepler import fast_bls, filters


@pytest.mark.parametrize(
    "length,width", [(4, 863), (20, 863), (1, 97), (50, 241), (63, 17), (96, 97)]
)
def test_stable_short_segments(length, width):
    x = np.random.default_rng(325).normal(size=length)
    truth = np.median(
        np.lib.stride_tricks.sliding_window_view(
            np.pad(x, width // 2, mode="symmetric"), width
        ),
        axis=1,
    )
    for _ in range(5):
        np.testing.assert_array_equal(filters.median_filter(x, width), truth)


@pytest.mark.parametrize("snr", [False, True])
@pytest.mark.parametrize("seed", range(6))
def test_native_parity(snr, seed, monkeypatch):
    monkeypatch.setenv("KEPLER_BLS", "rust")
    fn = fast_bls._load()
    if fn is None:
        pytest.skip("Optional native kernel unavailable")
    rng = np.random.default_rng(seed)
    t = np.sort(rng.uniform(0, 27, 3000)) + 2458000
    flux = rng.normal(1, 0.005, len(t))
    err = rng.uniform(0.001, 0.01, len(t))
    model = BoxLeastSquares(t, flux, err)
    periods = np.geomspace(0.31, 12, 513)
    widths = np.array([0.025, 0.04, 0.065, 0.10, 0.15, 0.2])
    reference = model.power(
        periods, widths, objective="snr" if snr else "likelihood", oversample=5
    ).power
    called = []

    def check(*args):
        called.append(fn(*args))
        return called[-1]

    monkeypatch.setattr(fast_bls, "_native", check)
    actual = fast_bls.power(model, periods, widths, 5, snr)
    assert called == [True]
    np.testing.assert_array_equal(actual, reference)


def test_fallback(monkeypatch):
    monkeypatch.setattr(fast_bls, "_native", None)
    t = np.arange(1000) * 0.01
    m = BoxLeastSquares(t, 1 + 0.01 * np.cos(t), np.ones_like(t))
    p = np.linspace(0.5, 2, 100)
    widths = np.array([0.05, 0.1])
    np.testing.assert_array_equal(
        fast_bls.power(m, p, widths, 5), m.power(p, widths, oversample=5).power
    )
