import json

import numpy as np
import pytest
from astropy.io import fits

from kepler import qlp
from kepler import store as s


def test_forecast_rejects_ambiguous_cycles():
    first = dict(period_d=2, epoch_bjd_tdb=2400, score=12, depth=0.01, duration_h=2)
    second = dict(first, epoch_bjd_tdb=1400, events_sampled=10)
    assert qlp.bridge(first, second)["cycles"] == 500
    assert qlp.bridge(first, dict(second, period_d=2.003)) is None
    assert qlp.bridge(first, dict(second, events_sampled=2)) is None
    assert qlp.bridge(first, dict(second, epoch_bjd_tdb=1400.9)) is None


def test_coverage_excludes_wrong_products(monkeypatch, tmp_path):
    file = tmp_path / "sectors"
    file.write_text(
        json.dumps(
            dict(results=[dict(sector=f"{i:04}") for i in [11, 37, 37, 64, 94, 100]])
        )
    )
    monkeypatch.setattr(s, "blob", lambda rec: file)
    assert qlp.coverage({}, 64) == [37, 11]
    assert qlp.product(314448972, 65).endswith(
        "s0065/0000/0003/1444/8972/hlsp_qlp_tess_ffi_s0065-0000000314448972_tess_v01_llc.fits?download=1"
    )


@pytest.mark.parametrize("col", ["KSPSAP_FLUX", "DET_FLUX"])
def test_aperture_and_identity(monkeypatch, tmp_path, col):
    monkeypatch.setattr(s, "ROOT", tmp_path)
    h = fits.PrimaryHDU()
    h.header.update(TICID=41, SECTOR=11)
    t = np.arange(0, 12, 1 / 144)
    inside = abs((t - 0.5 + 1) % 2 - 1) < 0.05
    base = np.random.default_rng(712).normal(1, 0.001, len(t))
    quality = np.zeros(len(t))
    quality[12] = 1
    fields = {
        "TIME": t,
        "QUALITY": quality,
        col: base - 0.012 * inside,
        col + "_ERR": np.full_like(t, 0.001),
        col + "_SML": base - 0.009 * inside,
        col + "_LAG": base - 0.016 * inside,
    }
    data = fits.BinTableHDU.from_columns(
        [fits.Column(name=k, array=v, format="D") for k, v in fields.items()]
    )
    data.header.update(BJDREFI=2457000, TIMESYS="TDB", TIMEUNIT="d")
    path = tmp_path / "trial"
    fits.HDUList([h, data]).writeto(path)
    rec = dict(sha256=s.sha(path))
    path.rename(tmp_path / rec["sha256"])
    assert len(qlp.read(rec, 41, 11)[0]) == len(t) - 1
    with pytest.raises(ValueError, match="identity"):
        qlp.read(rec, 42, 11)
    fit = dict(
        period_d=2, epoch_bjd_tdb=2457000.5, score=20, depth=0.012, duration_h=2.4
    )
    first = qlp.check(41, 11, rec, fit)
    assert first["blend"] and first["frozen"]["state"] == "Repeat to inspect"
    wrong = dict(fit, epoch_bjd_tdb=2457001.05)
    other = qlp.check(41, 11, rec, fit, wrong)
    assert other["role"] == "test" and other["frozen"]["state"] != "Repeat to inspect"
    assert "forecast" not in other and other["prediction"] == wrong


def test_paused_no_network(monkeypatch):
    monkeypatch.setattr(qlp.a, "get", lambda key: False)
    monkeypatch.setattr(s, "acquire", lambda *args: pytest.fail("network requested"))
    assert qlp.follow_one() is None


def test_autonomous_followup_preserves_screen_and_does_not_repeat(
    tmp_path, monkeypatch
):
    from kepler import split_review

    monkeypatch.setattr(s, "ROOT", tmp_path)
    monkeypatch.setattr(qlp, "allowed", lambda: True)
    with qlp.a.db() as db:
        split_review.initialize(db)
        db.execute("CREATE TABLE binary_checks(tic INTEGER,updated INTEGER,data TEXT)")
        db.execute("CREATE TABLE split_followups(run TEXT,low REAL,data TEXT)")
        db.execute(
            """INSERT INTO binary_checks VALUES(12,unixepoch(),'{"periods":[]}')"""
        )
        db.execute(
            """INSERT INTO split_reviews VALUES('run',1,12,100,0,1,'recheck','{"fit":{}}')"""
        )
    calls = []

    def fake(run, low, tic, n, fit, prior):
        calls.append(n)
        if not prior:
            return 0, dict(sectors=[65, 64, 38])
        return [65, 64, 38][len(prior) - 1], dict(
            frozen=dict(state="Weak at fixed times"),
            role="initial",
            independent=dict(period_d=2),
        )

    monkeypatch.setattr(qlp, "attempt", fake)
    for _ in range(5):
        qlp.follow_one()
    assert len(calls) == 4
    with qlp.a.db() as db:
        assert db.execute("SELECT state FROM split_reviews").fetchone() == ("recheck",)
        assert len(qlp.summary(db)) == 3


def test_double_period_keeps_joint_prediction(tmp_path, monkeypatch):
    from kepler import deep_review, split_review

    monkeypatch.setattr(s, "ROOT", tmp_path)
    monkeypatch.setattr(qlp, "allowed", lambda: True)
    fit = dict(period_d=10.6, epoch_bjd_tdb=2461111.5)
    key = "double/v1/1.0/10.0/first/second/last"
    data = dict(
        training=[2, 3],
        fit=fit,
        request=dict(minimum_days=10.494),
        cautions=["reused sector"],
    )
    with qlp.a.db() as db:
        deep_review.initialize(db)
        split_review.initialize(db)
        db.execute("CREATE TABLE binary_checks(tic INTEGER,updated INTEGER,data TEXT)")
        db.execute("CREATE TABLE split_followups(run TEXT,low REAL,data TEXT)")
        db.execute(
            """INSERT INTO binary_checks VALUES(71,unixepoch(),'{"periods":[]}')"""
        )
        db.execute(
            "INSERT INTO deep_reviews VALUES(?,71,0,1,'caution',?)",
            (key, json.dumps(data)),
        )

    def get(run, kind):
        assert run == "second" and kind == "run"
        return dict(
            key="tic-71-s3",
            summary=dict(RA_OBJ=2, DEC_OBJ=7, period_d=10.59),
            manifest=[dict(sha256="a")],
        )

    monkeypatch.setattr(s, "get", get)
    monkeypatch.setattr(s, "acquire", lambda *args: dict(sha256="b"))
    monkeypatch.setattr(s, "cached_dataset", lambda *args: None)
    monkeypatch.setattr(qlp, "coverage", lambda *args: [1])

    def check(tic, n, record, source, forecast):
        assert (tic, n, source, forecast) == (71, 1, fit, None)
        return dict(
            frozen=dict(state="Weak at fixed times"),
            role="initial",
            independent=dict(period_d=9),
        )

    monkeypatch.setattr(qlp, "check", check)
    assert qlp.follow_one()["sectors"] == [1]
    assert qlp.follow_one()["role"] == "initial"
    assert qlp.follow_one() is None
    with qlp.a.db() as db:
        assert "TIC 71" in qlp.summary(db)[0]
