from datetime import datetime

import pytest
from astropy.io import fits
from astropy.utils import iers

from kepler import observing, store

SITE = dict(
    latitude=49.28, longitude=-123.12, zone="America/Vancouver", evening="2026-12-26"
)


def test_local_night_and_constraints():
    before = iers.conf.auto_download
    result = observing.windows(292.24728, 47.969519, **SITE)
    assert iers.conf.auto_download == before
    window = result["windows"][0]
    assert 110 <= window["minutes"] <= 150
    assert window["altitude_deg"] > 45
    assert window["first"].endswith("-08:00")
    assert not observing.windows(12, -76, **SITE)["windows"]
    with pytest.raises(ValueError):
        observing.windows(12, 95, **SITE)


def test_clock_change_night():
    result = observing.windows(
        0,
        89,
        latitude=47.6,
        longitude=-122.33,
        zone="America/Los_Angeles",
        evening="2025-11-01",
        moon_gap=0,
    )
    window = result["windows"][0]
    assert window["first"].endswith("-07:00") and window["last"].endswith("-08:00")
    assert (
        datetime.fromisoformat(window["last"]) - datetime.fromisoformat(window["first"])
    ).total_seconds() == window["minutes"] * 60


def test_cached_position(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "ROOT", tmp_path)
    p = tmp_path / "input.fits"
    fits.PrimaryHDU(header=fits.Header({"RA_OBJ": 42.0, "DEC_OBJ": -3.4})).writeto(p)
    digest = store.sha(p)
    p.rename(tmp_path / digest)
    store.register("mock", "Mock", [dict(role="lc", sha256=digest)])
    assert observing.cached_position("mock") == (42.0, -3.4)
    with pytest.raises(ValueError, match="No cached"):
        observing.cached_position("missing")
