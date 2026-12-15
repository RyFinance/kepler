import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import numpy as np
import pytest

from kepler import cosmos as c


def test_heliocentric_geometry():
    x, v = c.positions(2451545.0)
    assert len(x) == 9 and np.linalg.norm(x[0]) == 0
    assert np.linalg.norm(x[3]) == pytest.approx(0.9833, abs=0.001)
    assert np.linalg.norm(x[-1]) == pytest.approx(30, abs=0.5)
    paths = c.conics(x[1:], v[1:])
    np.testing.assert_allclose(paths[:, 0], paths[:, -1], atol=1e-12)
    # The fitted orbit should pass through each instantaneous planet position.
    assert (
        np.max(
            np.min(np.linalg.norm(paths - x[1:, None, :], axis=2), axis=1)
            / np.linalg.norm(x[1:], axis=1)
        )
        < 0.01
    )
    for r in np.geomspace(0.25, c.DISK * 3, 32):
        rot = c.plane(r)
        np.testing.assert_allclose(rot @ rot.T, np.eye(3), atol=1e-12)


def test_stellar_distances():
    xyz, d, _, _, names, _ = c.stars()
    assert len(xyz) == 11805
    assert d[names.index("Proxima Centauri")] / c.LY == pytest.approx(4.23, abs=0.02)
    assert c.CENTER / c.LY == pytest.approx(26093, abs=4)
    assert c.disk_rgb(128).shape == (128, 128, 3)


def test_scale_explorer():
    from kepler.desktop import app
    from kepler.universe import PRESETS, Universe

    a = app()
    win = Universe()
    win.show()
    a.processEvents()
    view = win.space
    for name, radius in PRESETS:
        view.jump(radius)
        view.zoom_to(np.log10(radius), True)
        a.processEvents()
        assert not win.grab().isNull()
        if name == "Solar System":
            assert set(c.NAMES).issubset({h[1] for h in view.hits})
        if name == "Milky Way":
            assert "Galactic centre" in [h[1] for h in view.hits]
    win.tour.click()
    assert view.touring
    view.last -= 0.08
    view.step()
    assert view.zoom > np.log10(PRESETS[0][1])
    win.slider.setValue(0)
    assert not view.touring
    win.play.click()
    jd = view.jd
    view.last -= 0.08
    view.step()
    assert view.jd > jd
    win.play.click()
    win.close()
