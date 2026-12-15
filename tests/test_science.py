"""Independent limiting cases and injection tests. No network access."""

import numpy as np
import pytest
from astropy.io import fits
from astropy.time import Time
from astropy.wcs import WCS

from kepler import parallax as p
from kepler import stellar, track


def test_clocks_coordinates():
    t = Time("2020-01-01T00:00:00", scale="utc")
    assert t.mjd == 58849
    assert (t.tt.jd - t.jd) * 86400 == pytest.approx(69.184, abs=0.0001)
    assert t.tdb.jd != t.tt.jd
    assert track.midpoint({"DATE-OBS": t.isot, "EXPTIME": 90}) == pytest.approx(
        t.jd + 45 / 86400, abs=1e-9, rel=0
    )
    np.testing.assert_allclose(p.basis(np.pi / 2, 0)[:, 2], [0, 1, 0], atol=1e-14)
    w = wcs()
    np.testing.assert_allclose(w.pixel_to_world_values(40, 40), [160, 12], atol=1e-10)


def wcs():
    w = WCS(naxis=2)
    w.wcs.crpix = [41, 41]
    w.wcs.crval = [160, 12]
    w.wcs.cdelt = [-1 / 3600, 1 / 3600]
    w.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    return w


def test_facet_visibility():
    n = np.eye(3)
    area = [1, 2, 3]
    assert p.flux([[1, 0, 0]], [[0, 1, 0]], n, area)[0] == 0
    assert p.flux([[1, 0, 0]], [[-1, 0, 0]], n, area)[0] == 0
    assert p.flux([[0, 1, 0]], [[0, 1, 0]], n, area, 0)[0] == 1


@pytest.mark.parametrize("ratio", [1, 1.75])
def test_area_law(ratio):
    m = p.surface([ratio, 1, 0, 0, 0, 1], 3)
    # Pure Lommel-Seeliger at opposition gives half the projected disk area.
    phi = np.linspace(0, 2 * np.pi, 80)
    v = np.c_[np.cos(phi), np.sin(phi), 0 * phi]
    y = p.flux(v, v, m.face_normals, m.area_faces, 0)
    expected = np.pi / 2 * np.hypot(v[:, 0], ratio * v[:, 1])
    np.testing.assert_allclose(y, expected, rtol=0.006)
    np.testing.assert_allclose(p.flux(v, v, m.face_normals, m.area_faces * 4, 0) / 4, y)
    assert m.is_watertight and m.is_volume


def test_irregular_inversion():
    # Analytic area at opposition, no facets in the generator.
    rng = np.random.default_rng(127)
    rows = []
    for j in range(20):
        t = j * 6.34 + np.sort(rng.uniform(0, 0.28, 40))
        angle = j * 0.64
        v = p.unit(np.array([np.cos(angle), np.sin(angle), 0.35 * np.sin(2 * angle)]))
        e = np.tile(v, (len(t), 1))
        x, y, z = (e @ p.basis(1.0, 0.7)).T
        theta = 2 * np.pi * 4 * t + 0.32
        b = np.sqrt(
            ((x * np.cos(theta) + y * np.sin(theta)) / 1.5) ** 2
            + (y * np.cos(theta) - x * np.sin(theta)) ** 2
            + (z / 0.74) ** 2
        )
        rows.append(np.c_[t, b + rng.normal(0, 0.001, len(t)), e, e])
    d = p.Curves(np.vstack(rows), np.repeat(np.arange(len(rows)), 40), 0.0)
    r = p.solve(d, starts=12, boot=1, low=4, high=8, lambert=0)
    assert r["period_h"] == pytest.approx(6, abs=0.002)
    assert r["parameters"][0] == pytest.approx(1.5, abs=0.05)
    assert r["parameters"][1] == pytest.approx(0.74, abs=0.1)
    assert r["held_rms"] < 0.015
    assert (
        len(r["alternatives"]) >= 2 and len(r["periods"][0]["daily_alias_hours"]) == 2
    )


def test_reject_underconstrained(tmp_path):
    path = tmp_path / "lc"
    path.write_text("1\n1 0\n1 1 1 0 0 1 0 0\n")
    with pytest.raises(ValueError):
        p.read(path)


def star():
    t = np.arange(0, 25, 0.015)
    t = t[(t < 8) | (t > 10)]
    y = 1 + np.random.default_rng(1).normal(0, 0.0004, len(t))
    return t, y, np.full_like(t, 0.0004)


def test_gapped_signal():
    t, y, e = star()
    y[abs((t + 0.5) % 2 - 1) < 0.05] -= 0.012
    for window in [0, 1.2]:
        r = stellar.analyze(t, y, e, window=window)
        assert abs(r["period_d"] - 2) < 0.006
        assert abs(r["depth"] - 0.012) < 0.002 and r["events_sampled"] >= 10


def test_secondary():
    t, y, e = star()
    y[abs((t + 0.5) % 2 - 1) < 0.05] -= 0.012
    y[abs((t - 0.5) % 2 - 1) < 0.05] -= 0.003
    assert stellar.analyze(t, y, e)["secondary_z"] > 5


def test_odd_even():
    t, y, e = star()
    y[abs((t + 0.5) % 2 - 1) < 0.06] -= 0.012
    y[abs((t + 0.5) % 4 - 1) < 0.06] -= 0.003
    assert stellar.analyze(t, y, e, low=1.6, high=2.5)["odd_even_z"] > 5


def test_anomaly():
    t, y, e = star()
    y[32] += 0.04
    r = stellar.analyze(t, y, e, "anomaly")
    assert r["events"][0]["time"] == t[32]


def test_quality(tmp_path):
    f = tmp_path / "test.csv"
    f.write_text(
        "bjd_tdb,flux,error,quality\n"
        + "".join(f"{i},1,0.01,{int(i == 2)}\n" for i in range(45))
        + "45,nan,1,0\n"
    )
    assert stellar.photometry(f)[3]["rejected"] == 2


def test_track(tmp_path):
    paths = []
    rng = np.random.default_rng(42)
    y, x = np.indices((81, 81))
    for i in range(4):
        a = rng.normal(size=x.shape)
        for cx, cy in [(12, 15), (20 + i * 6, 40 + i * 2)]:
            a += 100 * np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / 3)
        a[65, 15 + i] = 4000
        h = wcs().to_header()
        h["DATE-OBS"] = f"2020-01-01T00:0{i}:00"
        h["EXPTIME"] = 10.0
        f = tmp_path / f"{i}.fits"
        fits.writeto(f, a, h)
        paths.append(f)
    r = track.detect(paths)
    assert len(r["tracks"]) == 1
    np.testing.assert_allclose(r["tracks"][0]["rate_arcsec_h"], [-360, 120], atol=1)


def test_elliptic_orbit():
    from kepler.atlas import orbit

    elements = dict(a=2, e=0.2, ma=0, i=0, om=90, w=0)
    r = orbit(
        {
            "orbit": {
                "epoch": 2451545,
                "equinox": "J2000",
                "elements": [dict(name=k, value=v) for k, v in elements.items()],
            }
        }
    )
    np.testing.assert_allclose(r["position_au"], [0, 1.6, 0], atol=1e-12)
    np.testing.assert_allclose(r["path_au"][180], [0, -2.4, 0], atol=1e-12)


def test_mask():
    t, y, e = star()
    y[abs((t + 0.5) % 2 - 1) < 0.05] -= 0.015
    y[abs((t + 0.2) % 3.2 - 1.6) < 0.05] -= 0.004
    assert stellar.analyze(t, y, e, mask=[2, 0.5, 0.14])["period_d"] == pytest.approx(
        3.2, abs=0.005
    )
