import numpy as np
import pytest

from kepler import timing


def test_timing_source_only():
    t = 2458000 + np.arange(20 * 720) / 720
    t = t[(t < t[0] + 9) | (t > t[0] + 11)]
    mid = t[0] + 0.4
    x = abs((t - mid + 1) % 2 - 1)
    y = 1 - 0.002 * np.clip((0.04 - x) / 0.012, 0, 1)
    y += np.random.default_rng(19).normal(0, 0.0003, len(y))
    y[250] = 0.8
    fit = dict(period_d=2.002, epoch_bjd_tdb=mid - 0.008, duration_h=1.7, depth=0.002)
    original = fit.copy()
    correction = timing.refine(t, y, fit)
    assert fit == original
    assert set(correction) == {"period_d", "epoch_bjd_tdb"}
    assert abs(correction["period_d"] - 2) < 0.0002
    assert abs(correction["epoch_bjd_tdb"] - mid) < 0.001
    assert timing.refine(t[:3500], y[:3500], fit) is None
    assert timing.refine(t, y, dict(fit, depth=0)) is None
    with pytest.raises(ValueError):
        timing.refine(t[::-1], y, fit)


def test_timing_freeze(monkeypatch):
    from kepler import recurrence, vetting

    order = []

    def curve(tic, n):
        order.append(n)
        return np.arange(50) + n * 100, np.ones(50), {}, dict(sha256=str(n))

    def frozen(t, y, fit):
        order.append("freeze")
        return dict(period_d=2.01)

    monkeypatch.setattr(vetting, "curve", curve)
    monkeypatch.setattr(timing, "refine", frozen)
    monkeypatch.setattr(
        recurrence, "check", lambda t, y, fit: dict(state=str(fit["period_d"]))
    )
    info = dict(sha256="1", fit=dict(period_d=2))
    pair = timing.compare(123, 1, 2, info, "2")
    assert order == [1, "freeze", 2]
    assert pair["original"] == "2" and pair["revised"] == "2.01"
    assert info["fit"]["period_d"] == 2
    with pytest.raises(ValueError):
        timing.compare(123, 1, 1, info, "1")
    with pytest.raises(ValueError):
        timing.compare(123, 1, 2, info, "stale")
