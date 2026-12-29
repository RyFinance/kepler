import numpy as np
from kepler import repeat_review as review


def test_binary_and_missing_are_distinct():
    local = dict(
        centroid=dict(state="no shift flag"),
        ratios=[1, 1],
        offset_state="Weak at fixed times",
        injected_fraction=1,
        injected_state="Repeat to inspect",
    )
    fit = dict(period_d=0.52)
    assert review.assess(fit, local, {})["state"] == "pending"
    catalogs = {"gaia": {"nearby": []}, "villanova": {"periods": []}}
    assert review.assess(fit, local, catalogs)["state"] == "inspect"
    assert (
        review.assess(fit, dict(local, ratios=[1, 0.2]), catalogs)["state"] == "caution"
    )
    catalogs["villanova"]["periods"] = [1.04041]
    assert review.assess(fit, local, catalogs)["state"] == "caution"
    catalogs["gaia"]["nearby"] = [dict(period=0.26)]
    assert review.assess(fit, local, catalogs)["nearby_matches"]


def test_staged_catalog_entry_never_counts_as_clear_or_period_match():
    import pytest

    html = ("<title> TIC 20 details </title> This system is currently staged for "
            "inclusion in the TESS EB catalog.")
    rec = review.villanova_record(20, {"id": 4}, html)
    assert rec == {"source": {"id": 4}, "staged": True}
    result = review.assess({"period_d": 2}, {}, {"villanova": rec})
    assert result["state"] == "caution"
    assert "villanova" in result["missing"]
    assert "Staged" in result["reasons"][0]
    with pytest.raises(ValueError):
        review.villanova_record(21, {}, html)
    with pytest.raises(ValueError):
        review.villanova_record(20, {}, "<title>TIC 20 details</title>unknown")


def test_recover_known_depth_without_editing_data():
    t = np.linspace(0, 25, 12500)
    f = 1 + 0.001 * np.sin(np.pi * t) - 0.01 * (abs((t + 1) % 2 - 1) < 0.05)
    before = f.copy()
    result = review.challenge(
        t, f, dict(period_d=2.0, duration_h=2.4, epoch_bjd_tdb=0, depth=0.01)
    )
    assert min(result["ratios"]) > 0.95
    assert 0.95 < result["injected_fraction"] < 1.05
    assert np.array_equal(f, before)
