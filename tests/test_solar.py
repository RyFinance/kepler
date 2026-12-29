import json
import os

import numpy as np
import pytest
from astropy.wcs import WCS

from kepler import approaches as j
from kepler import asteroid_hunter as hunter
from kepler import solar_archive as ar
from kepler import solar_orbit as orbit
from kepler import solar_worker as worker
from kepler import store as s


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "ROOT", tmp_path)
    monkeypatch.setattr(worker.a, "pace", lambda: (2, None))
    return tmp_path


def field(amplitude=12, trail=False, missing=(), last_offset=0):
    rng = np.random.default_rng(342)
    w = WCS(naxis=2)
    w.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    w.wcs.crval = [359.999, 32]
    w.wcs.crpix = [60, 60]
    w.wcs.cdelt = [-1 / 3600, 1 / 3600]
    y, x = np.indices((120, 120))
    items = []
    for k in range(5):
        image = rng.normal(0, 1, (120, 120))
        for a, b in [(20, 21), (37, 38), (82, 90)]:
            image += 20 * np.exp(-((x - a) ** 2 + (y - b) ** 2) / 2)
        if k not in missing:
            dx = x - (24 + 15 * k + (last_offset if k == 4 else 0))
            image += amplitude * np.exp(
                -(np.maximum(abs(dx) - (3 if trail else 0), 0) ** 2 + (y - 58) ** 2) / 2
            )
        items.append((2458511.8 + k / 24 / (60 if trail else 4), image, w, {}))
    return items


@pytest.mark.parametrize("gap", [0, 1, 2, 3])
def test_gap_wrap_and_holdout(gap):
    result = hunter.search(field(missing=[gap]))
    assert len(result["tracks"]) == 1
    t = result["tracks"][0]
    assert t["validation"] == "recovered"
    assert not t["observations"][gap]["detected"]
    assert abs(t["rate_arcsec_h"][0] + 60) < 1
    assert t["observations"][-1]["ra_deg"] > 359
    assert t["classification"] == "catalogue pending"
    assert t["recovery"]["linear_sigma_arcsec"] > 0


def test_fast_and_faint():
    items = field(amplitude=2.9, trail=True)
    items = [(2458511.8 + i / 24 / 48, *f[1:]) for i, f in enumerate(items)]
    t = hunter.search(items)["tracks"][0]
    assert 680 < t["speed_arcsec_h"] < 760
    assert any(o.get("trail_filter") for o in t["observations"])


def test_no_leak_or_static_sources():
    assert not hunter.search(field(amplitude=0))["tracks"]
    good, bad = [hunter.search(field(last_offset=k))["tracks"][0] for k in (0, 10)]
    assert bad["validation"] == "miss"
    np.testing.assert_equal(good["rate_arcsec_h"], bad["rate_arcsec_h"])
    assert bad["rank"] < good["rank"]
    with pytest.raises(ValueError):
        hunter.search(field()[:1] * 4)


def test_quality_and_duplicates():
    header = ar.COLUMNS
    rows = [
        f"2019012812345{k},522,zg,3,2,{2458511.8 + k / 24},2.1,20.5" for k in range(4)
    ]
    rows.extend([rows[0], rows[-1].replace("2.1,20.5", "8.0,20.5")])
    result = ar.select(("\n".join([header] + rows)).encode())
    assert len(result[0]["rows"]) == 4
    assert "c03_o_q2_sciimg.fits" in ar.cutout(result[0]["rows"][0], 1, 1)
    for bad in [np.nan, 360, -1]:
        with pytest.raises(ValueError):
            ar.plan(bad, 0, "2019-01-01")


def test_catalogue_disagreement_and_failure(monkeypatch):
    t = hunter.search(field())["tracks"][0]
    monkeypatch.setattr(j, "request", lambda url: (b'{"flag":-1}', {}))
    with pytest.raises(ValueError):
        j.catalogue(t)
    assert t["classification"] == "catalogue pending"
    monkeypatch.setattr(j, "request", lambda url: (b"[]", {}))
    j.catalogue(t)
    assert t["classification"] == "unmatched · follow up"
    assert len(t["catalogue"]) == 2
    positions = [{**o, "ra_deg": o["ra_deg"] + 0.01} for o in t["observations"]]
    assert not j.compare(t, dict(name="Wrong", positions=positions))
    positions[0]["jd_utc"] -= 1
    with pytest.raises(ValueError):
        j.compare(t, dict(name="Wrong", positions=positions))


def test_ephemeris_site_and_epoch():
    def data(site):
        return json.dumps(
            dict(
                signature=dict(version="1.2"),
                result=f"Target body name: 108 Hecuba {{a}}\nCenter-site name: {site}\n$$SOE\n2458511.9,,,163,9,0.4,0.2,\n$$EOE",
            )
        )

    raw = data("Palomar Mountain--ZTF")
    assert j.ephemeris(raw, [2458511.9])["name"] == "108 Hecuba"
    for src, t in [(raw, 2458512.0), (data("Geocentric"), 2458511.9)]:
        with pytest.raises(ValueError):
            j.ephemeris(src, [t])


def test_watch_fields(monkeypatch):
    data = dict(
        count="1",
        signature={"version": "1.5"},
        fields=["jd", "des", "dist", "dist_min", "dist_max", "v_rel"],
        data=[["2458000", "abc", ".01", ".009", ".011", "1.2"]],
    )
    monkeypatch.setattr(j, "request", lambda url: (json.dumps(data), dict(url=url)))
    assert j.watch()["rows"][0]["dist_min"] == 0.009
    data["count"] = "2"
    with pytest.raises(ValueError):
        j.watch()


def test_guard_and_recovery(home, monkeypatch):
    key = worker.submit("watch", {})
    assert worker.submit("watch", {}) == key
    monkeypatch.setattr(
        worker.a,
        "storage_status",
        lambda: dict(
            growth_headroom_gib=1,
            disk_headroom_gib=1,
            storage_limit=True,
            download_wait="guard",
        ),
    )
    monkeypatch.setattr(j.requests, "get", lambda *a, **kw: pytest.fail("Guard bypass"))
    assert worker.tick()["state"] == "waiting"
    with worker.db() as c:
        assert c.execute("SELECT tries FROM solar_jobs").fetchone() == (0,)
        c.execute("UPDATE solar_jobs SET state='running',due=0")
    monkeypatch.setattr(j, "guard", lambda *args: 2)
    monkeypatch.setattr(j, "watch", lambda: dict(rows=[]))
    assert worker.tick()["state"] == "done"
    assert worker.tick()["state"] == "idle"
    with worker.instances.lock("solar-step"):
        assert worker.tick()["state"] == "busy"


def test_orbit_holdout():
    dates = np.array([2458511.8 + i + j for i in (0, 3, 8, 11, 14) for j in (0, 0.06)])
    times, sites = orbit.observer(dates)
    state = np.array([-2.6, 0.75, 0.25, -0.003, -0.009, -0.003])
    xyz = orbit.directions(state, times - times[0], sites)
    obs = [
        dict(
            jd_utc=t,
            ra_deg=np.rad2deg(np.arctan2(y, x)) % 360,
            dec_deg=np.rad2deg(np.arcsin(z)),
        )
        for t, (x, y, z) in zip(dates, xyz)
    ]
    with pytest.raises(ValueError):
        orbit.solve(obs[:6])
    obs[-1]["dec_deg"] += 0.01
    fit = orbit.solve(obs)
    assert fit["validation"] == "failed"
    assert fit["predictions"][-1]["error_arcsec"] > 35
    assert fit["predictions"][0]["error_arcsec"] < 0.1
    np.testing.assert_allclose(fit["state_au_au_day"], state, atol=1e-4)
    assert np.linalg.eigvalsh(fit["covariance"]).min() > 0


def test_desktop(home, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from kepler import desktop, solar_panel

    app = desktop.app()
    monkeypatch.setattr(j, "guard", lambda *args: 2)
    monkeypatch.setattr(hunter, "cached", lambda key: hunter.search(field()))
    job = worker.command("cached")
    panel = solar_panel.SolarPanel()
    panel.select(job["id"])
    app.processEvents()
    assert panel.measurements.topLevelItemCount() == 5
    assert "withheld recovered" in panel.quality.text()
    panel.close()


def test_forced_flux_and_saturation():
    items = field()
    ref = dict(positions=[])
    for k, (jd, _, w, h) in enumerate(items):
        x, y = w.pixel_to_world_values(24 + 15 * k, 58)
        ref["positions"].append(dict(jd_utc=jd, ra_deg=x, dec_deg=y))
        if k == 2:
            h["SATURATE"] = 6
    data = hunter.forced_photometry(items, ref)
    assert data["rows"][2]["quality"] == "saturated"
    assert "contrast" not in data["rows"][2]
    assert data["rows"][1]["contrast"] > 5
    assert "classification" not in data


def test_rejected_large_transfer(home, monkeypatch):
    from contextlib import nullcontext

    class Response:
        status_code = 200

        def iter_content(self, _):
            yield bytes(1024**2)
            yield b"x"

        def raise_for_status(self):
            pass

    monkeypatch.setattr(j, "guard", lambda *a: 2)
    monkeypatch.setattr(j.pipeline, "reserve", lambda *a: nullcontext())
    monkeypatch.setattr(j.requests, "get", lambda *a, **kw: nullcontext(Response()))
    with pytest.raises(ValueError, match="1 MiB"):
        j.request("https://example.invalid")
    assert not (home / "solar-memory-only").exists()


def test_archive_and_catalogue_queue(home, monkeypatch):
    import io
    from unittest.mock import Mock

    from astropy.io import fits

    items = field()
    meta = [ar.COLUMNS]
    contents = {}
    for k, (jd, image, w, h) in enumerate(items):
        day = f"2019012800000{k}"
        meta.append(f"{day},522,zg,3,2,{jd},2.1,20.4")
        stream = io.BytesIO()
        hh = w.to_header()
        hh.update(TELESCOP="Palomar 48-inch", OBSJD=jd, EXPTIME=30)
        fits.writeto(stream, image, hh)
        contents[day] = stream.getvalue()

    def fetch(url):
        if "/search/" in url:
            return "\n".join(meta).encode(), dict(url=url)
        if url.startswith(j.SKYBOT):
            return b"[]", dict(url=url)
        return next(data for day, data in contents.items() if day in url), dict(url=url)

    monkeypatch.setattr(j, "guard", lambda *a: 2)
    monkeypatch.setattr(j, "request", Mock(side_effect=fetch))
    params = dict(ra=359.999, dec=32, start="2019-01-28", days=1)
    scan = worker.command("scan", params=params)
    assert scan["state"] == "done", scan["note"]
    assert len(scan["result"]["sources"]) == 5
    assert worker.command("scan", params=params)["id"] == scan["id"]
    assert j.request.call_count == 6
    check = worker.tick()
    assert check["kind"] == "check"
    assert (
        worker.get(scan["id"])["result"]["tracks"][0]["classification"]
        == "unmatched · follow up"
    )
    assert worker.status()["counts"]["queued"] == 2


def test_schedule_is_bounded(home):
    worker.schedule()
    worker.schedule()
    assert worker.status()["counts"] == {"queued": 2}
    assert {j["kind"] for j in worker.status()["jobs"]} == {"watch", "scan"}


def test_integration_with_navigation(home, tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QSettings

    from kepler import desktop

    app = desktop.app()
    window = desktop.Workstation(
        settings=QSettings(str(tmp_path / "desk.ini"), QSettings.IniFormat)
    )
    window.nav["Solar System"].click()
    app.processEvents()
    page = window.sections["Solar System"]
    assert page == window.pages.currentWidget()
    assert page.tabs.count() == 6
    window.close()
