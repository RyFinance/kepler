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


def test_perspective_and_occlusion():
    from kepler import scene

    cam = scene.Camera(201, 201, 1, 0, 0, np.zeros(3), np.zeros(2))
    xy = cam.pixel(np.array([[0.2, 0, 1], [0.2, 0, 2]]))
    assert xy[0, 0] - 100.5 == pytest.approx(2 * (xy[1, 0] - 100.5))

    def sphere(z, color):
        return np.r_[0.0, 0.0, z, 0.25, 1, color, 0.0, 0.0, -1.0, np.eye(3).ravel()]

    front = sphere(2.0, [240.0, 10.0, 10.0])
    rear = sphere(3.0, [10.0, 10.0, 240.0])
    for bodies in [[front, rear], [rear, front]]:
        image = scene.render(cam, [], [], bodies)
        center = image.pixelColor(100, 100)
        assert center.red() > 200 and center.blue() < 20


def test_galaxy_depth():
    from kepler import scene

    xyz, rgb = scene.galaxy()
    assert xyz.shape == rgb.shape
    assert np.std(xyz[:, 2]) > 0.02
    cam = scene.Camera(370, 270, 63000 * c.LY, 25, 90, c.GAL[0] * c.CENTER, np.zeros(2))
    points, core = scene.volume(cam)
    assert cam.visible(core)
    projected = cam.pixel(points[:, :3])
    sx, sy = np.std(projected, axis=0)
    assert 1 < sy < sx / 4
    assert np.ptp(points[:, 2]) > 1


def test_tracking_and_tour():
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    from kepler import scene
    from kepler.desktop import app
    from kepler.universe import PRESETS, Universe

    a = app()
    win = Universe()
    win.show()
    a.processEvents()
    view = win.space
    win.follow_box.activated.emit(7)
    assert view.follow == 6
    start = view.zoom
    assert 10**start == pytest.approx(scene.RADII[6] * 3.45)
    before = view.grab().toImage()
    QTest.mousePress(view, Qt.LeftButton, pos=QPoint(320, 260))
    QTest.mouseMove(view, QPoint(500, 412))
    QTest.mouseRelease(view, Qt.LeftButton, pos=QPoint(500, 412))
    assert view.tilt > 80 and view.grab().toImage() != before
    win.tour.click()
    assert view.zoom == start
    for _ in range(230):
        view.last -= 0.12
        view.step()
        if not view.touring:
            break
    assert view.follow is None and not view.touring
    assert view.zoom == pytest.approx(np.log10(PRESETS[-1][1]))
    win.close()
