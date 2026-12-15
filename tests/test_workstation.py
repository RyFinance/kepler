import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import json

import numpy as np
import pytest
import requests
from astropy.io import fits
from astropy.table import Table

from kepler import lab, reports
from kepler import store as s


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "ROOT", tmp_path / "library")
    f = tmp_path / "synth.csv"
    t = np.arange(0, 16, 0.02)
    y = 1 + np.random.default_rng(314).normal(0, 0.0003, len(t))
    y[abs((t + 0.5) % 2 - 1) < 0.05] -= 0.01
    Table(
        dict(
            bjd_tdb=t + 2457000,
            flux=y,
            error=np.full(len(y), 0.0003),
            quality=np.zeros(len(t), int),
        )
    ).write(f, format="ascii.csv")
    return s.imported("csv", [f])


def test_checksum(cache):
    rec = cache["files"][0]
    p = s.blob(rec)
    p.chmod(0o600)
    p.write_text("damaged")
    with pytest.raises(ValueError, match="Corrupt"):
        s.dataset(cache["id"])


def test_fits(tmp_path):
    f = tmp_path / "image.fits"
    fits.writeto(f, np.ones((12, 12)), checksum=True)
    s.validate_fits(f)
    with open(f, "r+b") as out:
        out.seek(2890)
        out.write(b"x")
    with pytest.raises(ValueError, match="checksum"):
        s.validate_fits(f)


def test_failure_retry(tmp_path, monkeypatch):
    calls = []

    def broken(*a, **kw):
        calls.append(kw)
        raise requests.Timeout()

    monkeypatch.setattr(s.requests, "get", broken)
    monkeypatch.setattr(s.time, "sleep", lambda _: None)
    with pytest.raises(requests.Timeout):
        s.fetch("https://example.invalid", tmp_path / "part")
    assert len(calls) == 4


def test_budget(cache, tmp_path, monkeypatch):
    monkeypatch.setattr(s, "LIMIT", 10)
    with pytest.raises(ValueError):
        s.acquire("csv", local=tmp_path / "synth.csv")


def test_campaign_restart(cache, monkeypatch):
    job = lab.create(
        dict(tasks=[dict(key=cache["id"], engine=k) for k in ["transit", "anomaly"]])
    )
    original = lab.run

    def suspend(**kw):
        result = original(**kw)
        lab.control(job, "paused")
        return result

    monkeypatch.setattr(lab, "run", suspend)
    lab.worker(job)
    first = lab.status(job)
    assert [r[1] for r in first["tasks"]] == ["done", "waiting"]
    monkeypatch.setattr(lab, "run", original)
    lab.worker(job)
    assert lab.status(job)["state"] == "complete"
    assert len(s.listing("run")) == 2
    rid = first["tasks"][0][2]
    lab.review(rid, "Insufficient evidence", "Synthetic")
    assert any(r["reviews"] for r in lab.status(job)["candidates"])


def test_cancel(cache):
    job = lab.create(dict(tasks=[dict(key=cache["key"], engine="anomaly")]))
    lab.control(job, "cancelled")
    with pytest.raises(ValueError):
        lab.worker(job)
    assert not s.listing("run")


def test_export(cache, tmp_path):
    rid = lab.run("transit", cache["id"])["id"]
    reports.export(rid, tmp_path)
    folder = tmp_path / rid
    doc = json.loads((folder / "evidence.json").read_text())
    assert doc["result"]["period_d"] == pytest.approx(2, abs=0.01)
    for ext, fmt in [
        ("ecsv", "ascii.ecsv"),
        ("fits", "fits"),
        ("xml", "votable"),
        ("csv", "ascii.csv"),
    ]:
        a = Table.read(folder / ("samples." + ext), format=fmt)
        np.testing.assert_allclose(
            a["residual"], a["observed"] - a["predicted"], atol=1e-14
        )
    assert (folder / "report.pdf").read_bytes().startswith(b"%PDF")
    assert (folder / "sources" / cache["files"][0]["sha256"]).is_file()


def test_desktop(cache):
    from kepler.desktop import Workstation, app

    a = app()
    m = lab.run("transit", cache["id"])
    w = Workstation()
    w.show()
    w.open_run(m["id"])
    a.processEvents()
    assert w.doc["engine"] == "transit"
    assert len(w.lower.listDataItems()) == 1
    assert not w.grab().isNull()
    w.hide()


def test_evolution(cache):
    from kepler import evolution

    with pytest.raises(ValueError, match="disjoint"):
        evolution.evaluate(dict(development=["tres2"], validation=["tres2"], window=0))
    s.save("failed", "evaluation", dict(can_promote=False))
    with pytest.raises(ValueError):
        evolution.promote("failed")
    assert evolution.active()["id"] == "baseline"


def test_campaign_negative(cache):
    job = lab.create(
        dict(tasks=[dict(key=cache["id"], engine="anomaly")], threshold=1e10)
    )
    lab.worker(job)
    assert lab.status(job)["candidates"] == []
    assert lab.status(job)["state"] == "complete"


def test_interrupted_storage(cache):
    job = lab.create(dict(tasks=[dict(key=cache["id"], engine="transit")]))
    rid = lab.status(job)["tasks"][0][2]
    lab.run("transit", cache["id"], run_id=rid)
    with s.db() as db:
        db.execute("update tasks set state='running' where run=?", (rid,))
    lab.worker(job)
    assert lab.status(job)["tasks"][0][1] == "done"
    assert len(s.listing("run")) == 1
