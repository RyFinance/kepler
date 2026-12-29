import threading
from types import SimpleNamespace

import numpy as np
import pytest

from kepler import lab, stellar, tess, vetting
from kepler import period_rank as rank
from kepler import store as s


def test_consistency():
    t = np.arange(0.0, 10.0, 0.001)
    dips = abs((t - 0.5 + 0.5) % 1 - 0.5) < 0.05
    steady = rank.consistency(t, -dips.astype(float), 1, 0.1, 0.5, 10)
    single = rank.consistency(t, -(dips & (t < 1)).astype(float), 1, 0.1, 0.5, 10)
    assert steady > single > 0
    assert rank.shortlist(
        np.array([1.0, 1.001, 2.0, 3.0]), np.array([5.0, 7.0, 6.0, np.nan])
    ) == [1, 2]


def test_noise_factor_excludes_dips_and_handles_sparse_blocks():
    t = np.arange(2400) / 240
    rng = np.random.default_rng(8)
    white = rng.normal(size=t.size)
    red = np.repeat(rng.normal(size=100), 24)
    assert 1 <= rank.noise_factor(t, white, 2, 0.1, 0.45) < 1.5
    beta = rank.noise_factor(t, red, 2, 0.1, 0.45)
    assert beta > 3
    red[abs((t - 0.45 + 1) % 2 - 1) < 0.05] -= 100
    assert rank.noise_factor(t, red, 2, 0.1, 0.45) == beta
    assert rank.noise_factor(t[::5], red[::5], 2, 0.1, 0.45) == 1
    assert rank.noise_factor(t, np.zeros_like(t), 2, 0.1, 0.45) == 1


@pytest.mark.parametrize("window", ["ranked97", "noise97", "multiscale"])
def test_holdout_cannot_change_ranking(window):
    t = 2458000 + np.arange(16000) / 720
    y = np.random.default_rng(5).normal(1, 0.001, t.size)
    y[abs((t - t[0] + 0.5) % 1.7 - 0.85) < 0.04] -= 0.004

    def fit():
        return vetting.split_fit(
            123, 4, 1.0, 10.0, t, y, {}, dict(sha256="test"), window=window
        )

    first = fit()
    y[t >= first["test_start"]] = np.random.default_rng(9).normal(
        1, 0.01, (t >= first["test_start"]).sum()
    )
    assert first["fit"] == fit()["fit"]
    assert abs(first["fit"]["period_d"] - 1.7) < 0.005


def test_filename_boundaries():
    f = "tess2026277215959-s0109-0000000123456789-0311-s_lc.fits"
    for bad in ["x" + f, f + "x", f[1:], f + ".gz", f.replace("-0311", "-311")]:
        with pytest.raises(ValueError):
            tess.product(bad, 123456789, 109)
    assert tess.product(f + "\n" + f, 123456789, 109).endswith(f)


def test_verified_curve_cache(monkeypatch, tmp_path):
    calls = []

    def photometry(path):
        calls.append(path)
        return np.ones(5), np.ones(5), np.ones(5), {}

    monkeypatch.setattr(stellar, "photometry", photometry)
    for digest in ["abc", "abc", "xyz"]:
        t, *_ = lab._survey_curve(tmp_path, digest)
        assert not t.flags.writeable
    assert len(calls) == 2


def test_archive_session_local(monkeypatch):
    monkeypatch.setattr(s, "_transport", threading.local())
    calls = []

    def session():
        calls.append(1)
        return SimpleNamespace(cookies={}, get=lambda url, **kw: "pooled")

    monkeypatch.setattr(s.requests, "Session", session)
    monkeypatch.setattr(s.requests, "get", lambda url, **kw: "direct")
    url = "https://stpubdata.s3.amazonaws.com/tess/public/tid/test"
    assert s._download(url) == s._download(url) == "pooled"
    assert s._download("https://example.invalid/") == "direct"
    assert len(calls) == 1


def test_nested_timers_and_bounded_storage():
    import sqlite3

    from kepler import stage_metrics as m

    with sqlite3.connect(":memory:") as db:
        assert m.lines(db) == []
        token = m.active.set({})
        try:
            with m.measure("total"), m.measure("intake"):
                with m.measure("transfer"):
                    pass
            assert set(m.active.get()) == {"total", "intake", "transfer"}
        finally:
            m.active.reset(token)
        m.record(db, 0, "done", dict(total=10000, intake=10000))
        m.record(db, 4096, "retry", dict(total=20000))
        for i in range(1, 11):
            m.record(
                db, i, "done", dict(total=i + 3, intake=i, transfer=i - 1, stellar=1)
            )
        assert m.summary(db)["intake"] == dict(n=10, median=5.5, p90=9, total=55)
        assert "most worker time in intake" in m.lines(db)[0]


@pytest.mark.parametrize("sparse", [True, False])
@pytest.mark.parametrize("seed", range(5))
def test_native_dip_support(seed, sparse):
    from kepler import fast_controls as fc

    if fc._support is None:
        pytest.skip("Optional support kernel")
    rng = np.random.default_rng(seed)
    cycles = np.repeat(np.arange(150, dtype=float), rng.integers(4, 140, 150))
    dt = rng.uniform(0, 3, len(cycles))
    f = rng.normal(1, 0.001, len(dt))
    dt[:6] = [0, 0.5, 1.0, 1.5, 2.0, 2.5]
    expected = 0
    for k in np.unique(cycles):
        inside = f[(cycles == k) & (dt < 0.5)]
        outside = f[(cycles == k) & (dt > 1) & (dt < 2)]
        if len(inside) >= (2 if sparse else 3) and len(outside) >= (3 if sparse else 6):
            expected += int(np.median(outside) - np.median(inside) > 0.0002)
    assert fc.support(cycles, dt, f, 1.0, 0.0002, sparse) == expected
    assert fc.support(cycles[::-1], dt, f, 1.0, 0.0002, sparse) == -1
    assert fc.support(cycles, dt, f[:-1], 1.0, 0.0002, sparse) == -1


@pytest.mark.parametrize(("duration", "window"), [(0.04, 61), (0.15, 145)])
def test_duration_bands(duration, window):
    t = np.arange(12 * 720) / 720
    y = np.random.default_rng(71).normal(1, 0.001, t.size)
    y[abs((t - 0.35 + 1) % 2 - 1) < duration / 2] -= 0.003
    short = vetting.prepare(t, y, window=61)
    long = vetting.prepare(t, y, window=145)
    fit = rank.multiscale(short, long, 1, 5)["fit"]
    assert fit["window"] == window
    assert abs(fit["period_d"] - 2) < 0.01
    assert fit["period_d"] in fit["alternatives"]
    assert len(fit["alternatives"]) <= 6
    with pytest.raises(ValueError, match="timestamps"):
        rank.multiscale(short, (long[0] + 1, *long[1:]), 1, 5)


def test_network_timing(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "ROOT", tmp_path)
    from contextlib import nullcontext

    from kepler import stage_metrics

    response = SimpleNamespace(
        status_code=200,
        headers={},
        raise_for_status=lambda: None,
        iter_content=lambda n: [b"data"],
    )
    responses = iter([SimpleNamespace(status_code=429, headers={}), response])
    monkeypatch.setattr(
        s, "_download", lambda *args, **kwargs: nullcontext(next(responses))
    )
    monkeypatch.setattr(s.time, "sleep", lambda n: None)
    metrics = {}
    token = stage_metrics.active.set(metrics)
    try:
        s.fetch("https://example.invalid", tmp_path / "file")
    finally:
        stage_metrics.active.reset(token)
    assert (tmp_path / "file").read_bytes() == b"data"
    assert set(metrics) == {"headers", "backoff", "body"}
