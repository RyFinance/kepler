import numpy as np
import pytest

from kepler import recurrence as r


@pytest.mark.parametrize("seed", range(12))
def test_gapped_curves(seed):
    rng = np.random.default_rng(seed)
    t = 2458000 + np.cumsum(rng.uniform(0.001, 0.003, 3200))
    t[900:] += 1
    y = rng.normal(1, 0.001, t.size)
    p = rng.uniform(0.3, 10)
    fit = dict(
        period_d=p,
        epoch_bjd_tdb=t[0] + rng.uniform(-3000, 3000),
        duration_h=p * rng.uniform(0.001, 0.249) * 24,
        depth=0.002,
    )
    assert r.check(t, y, fit, indexed=True) == r.check(t, y, fit, indexed=False)


@pytest.mark.parametrize("p", [0.3, 0.750001, 2.0, 9.999])
def test_strict_edges_and_wrap(p):
    epoch = 2458000.0
    d = p * 0.083
    centers = epoch + np.arange(200) * p / 200
    edge = np.concatenate(
        [
            centers + offset + cycles * p
            for offset in [-d / 2, 0, d / 2]
            for cycles in (-100, 0, 100)
        ]
    )
    t = np.unique(
        np.concatenate([edge, np.nextafter(edge, np.inf), np.nextafter(edge, -np.inf)])
    )
    for c, ids in zip(centers, r.phase_candidates(t, centers, p, d, epoch)):
        inside = abs((t - c + p / 2) % p - p / 2) < d / 2
        np.testing.assert_array_equal(np.sort(ids[inside[ids]]), np.flatnonzero(inside))


def test_imprecise_dates_fall_back():
    assert r.phase_candidates(np.arange(512.0), [1.0], 1.0, 0.01, 1e16) is None
