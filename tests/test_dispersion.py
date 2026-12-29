import numpy as np
import pytest

from kepler import deep_review, vetting


def test_zero_scatter_search_preserves_holdout(monkeypatch):
    t = np.arange(720 * 10) / 720
    y = 1 + t * 0.002 + 0.00002 * t**2
    with pytest.raises(ValueError, match="Insufficient dispersion"):
        vetting.prepare(t, y)
    monkeypatch.setattr(
        vetting, "curve", lambda tic, n: (t, y, {}, {"sha256": "source"})
    )
    monkeypatch.setattr(
        vetting,
        "check",
        lambda tic, n, fit, controls: dict(
            sector=n, state="Weak at fixed times", warnings=[]
        ),
    )
    out = vetting.search(123, [1], 1.0, 3.0, 2)
    assert out["biweight_sectors"] == [1]
    assert out["holdout"]["sector"] == 2
    assert out["holdout"]["warnings"]
    assert deep_review.classify(out) == "inconclusive"
    out["holdout"]["state"] = "Repeat to inspect"
    assert deep_review.classify(out) == "caution"


def test_flat_curve_cannot_manufacture_a_fit(monkeypatch):
    t = np.arange(720 * 10) / 720
    monkeypatch.setattr(vetting, "curve", lambda tic, n: (t, np.ones_like(t), {}, {}))
    with pytest.raises(ValueError, match="Biweight fallback failed"):
        vetting.search(123, [1], 1.0, 3.0, 2)


def test_sparse_training_diagnostic(monkeypatch):
    t = np.repeat(np.arange(80) * 0.1, 2) + np.tile([0.0002, 0.001], 80)
    monkeypatch.setattr(vetting, "curve", lambda tic, n: (t, np.ones_like(t), {}, {}))
    with pytest.raises(vetting.SparseTraining) as error:
        vetting.search(123, [1], 1.0, 3.0, 2)
    assert error.value.coverage == dict(
        sector=1, bins=80, short_bins=80, segments=80, longest=1
    )
