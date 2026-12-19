import numpy as np
import pytest

from kepler import vetting as v


def test_joint_recovery_and_detector_warning(monkeypatch):
    calls = []

    def data(tic, n):
        calls.append(n)
        t = 2460000 + 12 * n + np.arange(0, 10, 1 / 720)
        flux = 1 + np.random.default_rng(n).normal(0, 0.001, len(t))
        flux[np.abs((t - 2460000.3 + 1) % 2 - 1) < 0.032] -= 0.004
        return t, flux, {"RADIUS": 0.5}, {"sha256": str(n)}

    monkeypatch.setattr(v, "curve", data)
    monkeypatch.setattr(
        v,
        "field_controls",
        lambda *args: [dict(tic=i, state="Repeat to inspect") for i in range(3)],
    )
    result = v.search(12, [2, 1], 1.5, 2.5, 3)
    assert calls == [1, 2, 3]
    assert abs(result["fit"]["period_d"] - 2) < 0.002
    assert result["ratio"] > 1 and result["holdout"]["state"] == "Repeat to inspect"
    assert result["holdout"]["warnings"] == ["Timing also matches a comparison star"]
    assert not v.screen(12, 1, result["fit"], None)["warnings"]
    with pytest.raises(ValueError, match="distinct"):
        v.search(12, [1, 2], 1, 3, 2)


def test_smooth_variability_and_host_warning(monkeypatch):
    t = np.arange(0, 12, 1 / 720)
    y = 1 - 0.01 * np.cos(np.pi * t)
    monkeypatch.setattr(
        v, "curve", lambda *args: (t, y, {"RADIUS": 7}, {"sha256": "a"})
    )
    fit = dict(period_d=2, duration_h=2, epoch_bjd_tdb=0, depth=0.01)
    r = v.screen(12, 2, fit, 2.01)
    assert abs(r["residual_depth"]) < 0.0002
    assert "Close to stellar period" in r["warnings"]
    assert r["rough_radius_earth"] > 22


def test_position_followup_distinguishes_no_coverage():
    import asyncio

    from kepler.mcp_review import compare_fields

    async def call(method, **args):
        if method == "target_history":
            return dict(observations=[dict(sector=n, unmatched=0) for n in range(1, 5)])
        if args["sector"] == 1:
            return dict(peaks=[dict(unmatched=True, ra=234, dec=-10)])
        assert args["ra_deg"] == 234 and args["dec_deg"] == -10
        n = args["sector"]
        return dict(probe=dict(inside=n != 2, local_maximum=n == 4, contrast=5))

    line = asyncio.run(compare_fields(call, dict(tic=123, sector=1)))[0]
    assert "S2 outside image" in line and "S3 no clear peak" in line
    assert "S4 local peak to inspect" in line


def test_split_is_blind_to_late_flux(monkeypatch):
    from kepler import deep_review

    t = 2460000 + np.arange(0, 26, 1 / 720)
    f = 1 + np.random.default_rng(43).normal(0, 0.001, len(t))
    f[np.abs((t - 2460000.31 + 1) % 2 - 1) < 0.032] -= 0.003
    monkeypatch.setattr(v, "curve", lambda *args: (t, f, {}, dict(sha256="a")))
    first = v.split_search(12, 98, 1, 10)
    assert abs(first["fit"]["period_d"] - 2) < 0.002
    assert first["training_end"] + 0.25 <= first["test_start"]
    assert deep_review.classify(first, same_sector=True) == "recheck"
    f[t > first["split_bjd"]] = 1
    second = v.split_search(12, 98, 1, 10)
    assert second["fit"] == first["fit"]
    assert deep_review.classify(second, same_sector=True) != "recheck"


def test_cycle_groups_keep_missing_orbits():
    fit = dict(epoch_bjd_tdb=15, period_d=1, depth=0.005)
    events = [
        dict(mid=15 + k, depth=0.014 if k % 3 == 2 else 0.0005)
        for k in range(24)
        if k not in {0, 2, 7, 11, 13}
    ]
    assert v.cycle_warnings(events, fit) == [
        "Dips concentrated every 3 cycles · check 3× period"
    ]
    assert not v.cycle_warnings([dict(e, depth=0.005) for e in events], fit)
    assert v.source_warnings(dict(crowdsap=0.35), fit)
    assert not v.source_warnings({}, fit)
