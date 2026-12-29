import io
import json
from contextlib import nullcontext

import numpy as np
import pytest
from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.wcs import WCS

from kepler import autonomy, pipeline, store
from kepler import distant as d
from kepler import distant_worker as worker
from kepler import sky_planner as p


def frames(mode="real"):
    w = WCS(naxis=2)
    w.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    w.wcs.crval = [78, 25]
    w.wcs.crpix = [51, 51]
    w.wcs.cdelt = [-1 / 3600, 1 / 3600]
    jd = 2460229.0 + np.arange(8)
    path = d.reflex(SkyCoord(78, 25, unit="deg"), jd) * d.ARCSEC / 500 * [-1, 1]
    rng = np.random.default_rng(1234)
    y, x = np.indices((101, 101))
    for i, (px, py) in enumerate(path):
        a = rng.normal(0, 1, x.shape)
        a += 40 * np.exp(-((x - 20) ** 2 + (y - 30) ** 2) / 2.5)
        if mode != "empty" and (mode != "drop" or i < 6):
            sign = -1 if mode == "reverse" else 1
            a += 8 * np.exp(
                -((x - 40 - sign * px) ** 2 + (y - 50 - sign * py) ** 2) / 2.5
            )
        h = w.to_header()
        h["OBSJD"] = jd[i]
        h["TELESCOP"] = "Palomar 48-inch"
        h["EXPTIME"] = 30
        f = io.BytesIO()
        fits.writeto(f, a, h)
        f.seek(0)
        yield f


@pytest.mark.parametrize(
    "mode,expected,reverse",
    [("real", 1, 0), ("empty", 0, 0), ("drop", 0, 0), ("reverse", 0, 1)],
)
def test_digital_tracking(mode, expected, reverse):
    report = d.search(list(frames(mode)))
    assert report["forward"]["passed"] == expected
    assert report["reverse"]["passed"] == reverse
    assert 0 < report["searchable_deg2"] <= report["field_deg2"]
    if mode == "real":
        observations = report["tracks"][0]["observations"]
        assert [x["held"] for x in observations] == [False] * 6 + [True] * 2
        assert abs(report["tracks"][0]["trial_au"] - 500) < 60
    if mode == "drop":
        assert report["forward"]["proposals"] > 0
    store.dumps(report)


def test_season_link():
    origin = SkyCoord(359.999, 25, unit="deg")
    jd = 2460229 + np.r_[np.arange(8), 375 + np.arange(8)]
    xy = d.reflex(origin, jd) * d.ARCSEC / 500 + np.outer(jd - jd[0], [0.14, 0.02])
    sky = origin.spherical_offsets_by(*xy.T * u.arcsec)
    rows = [dict(jd_utc=t, ra_deg=q.ra.deg, dec_deg=q.dec.deg) for t, q in zip(jd, sky)]
    first, second = dict(observations=rows[:8]), dict(observations=rows[8:])
    good = d.link(first, second)
    assert good["consistent"]
    second["observations"][-1]["ra_deg"] += 0.01
    bad = d.link(first, second)
    assert not bad["consistent"]
    assert bad["trial_au"] == good["trial_au"]


def test_selection_and_control():
    csv = p.COLUMNS + "\n"
    for day, jd in [("202109", 2459465), ("202310", 2460229), ("202210", 2459864)]:
        for i in range(8):
            csv += f"{day}{8 + i:02}492269,610,zr,6,4,{jd + i},2,{22 if day == '202109' else 20}\n"
    groups = [p.select(csv.encode(), 78, 25, n) for n in range(2)]
    assert all(len(g) == 8 for g in groups)
    assert {g[0]["filefracday"][:4] for g in groups} == {"2022", "2023"}
    assert "ztf_" in p.cutout(groups[0][0], 78, 25)
    assert not p.select(csv.encode(), 78, 25, 2)
    with pytest.raises(ValueError):
        p.query(360, 0)


def test_catalogue_states(monkeypatch):
    track = dict(observations=[dict(jd_utc=2460229, ra_deg=78, dec_deg=25)])
    for raw, expected in [
        (b"[]", "no positional overlap"),
        (b"{}", "unchecked"),
        (
            json.dumps([{"Name": "Test", "d (arcsec)": 2, "Err (arcsec)": 0.1}]),
            "possible overlap",
        ),
    ]:
        monkeypatch.setattr(p, "read", lambda url: raw)
        assert p.crossmatch(track)["state"] == expected


def test_worker_guard_retries_and_resume(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "ROOT", tmp_path)
    monkeypatch.setattr(autonomy, "pace", lambda: (2, None))
    monkeypatch.setattr(
        autonomy, "storage_status", lambda: dict(download_wait="automatic cleanup")
    )
    assert worker.tick()["state"] == "paused"
    autonomy.put(distant_enabled=True, enabled=True)
    job = worker.next_job()
    assert worker.tick()["state"] == "waiting"
    assert not worker.result_path(job).exists()
    monkeypatch.setattr(autonomy, "storage_status", lambda: dict(download_wait=""))
    monkeypatch.setattr(pipeline, "reserve", lambda *_: nullcontext())

    def fail(*_):
        raise OSError("test offline")

    monkeypatch.setattr(p, "observe", fail)
    assert worker.tick()["state"] == "retry"
    assert worker.next_job() != job
    monkeypatch.setattr(p, "observe", lambda *_: ([], {}))
    assert worker.tick(job)["state"] == "no coverage"
    assert worker.status()["completed"] == 0
    assert worker.next_job() != job
    with worker.instances.lock("distant/patrol"):
        assert worker.tick()["state"] == "busy"


def test_injection_cannot_change_real_results():
    base = d.search(list(frames("empty")))
    calibrated = d.search(list(frames("empty")), calibrate=True)
    assert calibrated["injections"]
    for field in ("forward", "reverse", "tracks"):
        assert calibrated[field] == base[field]


def test_selection_ui(tmp_path, monkeypatch):
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from kepler.distant_panel import OuterSky

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(store, "ROOT", tmp_path)
    result = d.search(list(frames("drop")), calibrate=True)
    worker.save(
        worker.result_path((78, 25, 0)),
        dict(
            ra=78,
            dec=25,
            season=0,
            created=store.now(),
            state="searched",
            result=result,
        ),
    )
    page = OuterSky()
    page.show()
    app.processEvents()
    assert page.tracks.currentText().startswith("Rejected")
    assert page.tiles.count() == 8
    assert "Test nights" in page.evidence.text()
    assert not page.run.isEnabled()
    page.toggle.click()
    assert page.run.isEnabled()
    page.close()
