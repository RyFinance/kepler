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
    monkeypatch.setattr(s, "ROOT", tmp_path)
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


@pytest.fixture
def desktop(tmp_path):
    from PySide6.QtCore import QSettings

    from kepler.desktop import Workstation, app

    a = app()
    prefs = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    window = Workstation(settings=prefs)
    window.show()
    a.processEvents()
    yield window
    window.close()
    a.processEvents()


def test_unified_workspaces(cache, desktop):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from kepler.desktop import Workstation
    from kepler.workspace import Commands, Preferences

    w = desktop
    assert w.pages.currentWidget() == w.sections["Guide"]
    w.choose(cache["key"], "Anomaly")
    w.knobs["window"][0].setText("0.81")
    w.to_campaign()
    assert w.discover.selected() == [cache["id"]]
    assert w.discover.knobs["window"][0].text() == "0.81"
    w.nav["3D Atlas"].click()
    atlas = w.scale_explorer
    assert atlas.window() == w
    atlas.space.focus(6)
    QTest.keyClick(atlas.space, Qt.Key_Space)
    assert atlas.space.playing
    w.nav["Research"].click()
    assert not atlas.space.tick.isActive()
    assert w.knobs["window"][0].text() == "0.81"
    w.universe()
    assert atlas.space.follow == 6
    d = Preferences(w)
    d.startup.setCurrentText("Discovery")
    d.labels.setChecked(False)
    d.threshold.setValue(9.5)
    d.refresh.setValue(2)
    d.save()
    assert not atlas.space.labels
    w2 = Workstation(settings=w.settings)
    assert w2.pages.currentWidget() == w2.discover
    assert w2.discover.cut.value() == 9.5
    assert w2.discover.timer.interval() == 2000
    w2.close()
    search = Commands(w)
    search.search.setText("target synth")
    assert len(search.matched) == 1
    search.execute()
    assert w.ds["id"] == cache["id"]


def test_review_queue(cache, desktop, monkeypatch, tmp_path):
    import csv

    from kepler.discovery import write_registry

    w = desktop
    w.discovery()
    d = w.discover
    monkeypatch.setattr(lab, "launch", lab.worker)
    d.knobs["window"][0].setText("nan")
    d.start.click()
    assert d.jobs.count() == 0
    d.knobs["window"][0].setText("1.1")
    d.start.click()
    d.poll()
    assert d.state["state"] == "complete"
    assert len(d.visible_candidates()) == 1
    rid = d.visible_candidates()[0]["run"]
    assert len(d.preview.listDataItems()) == 2
    d.inspect()
    assert w.doc["id"] == rid and w.doc["params"]["window"] == 1.1
    w.outside_dips()
    assert w.use_mask.isChecked()
    assert w.mask[2] == pytest.approx(w.doc["result"]["duration_h"] / 24)
    w.discovery()
    d.review_filter.setCurrentText("Unreviewed")
    d.decision.setCurrentText("Follow-up required")
    d.note.setText("=check")
    d.save()
    assert d.results.rowCount() == 0
    d.review_filter.setCurrentIndex(0)
    d.find.setText("does not exist")
    assert not d.visible_candidates()
    d.find.clear()
    path = tmp_path / "queue.csv"
    write_registry(path, d.state["id"], d.visible_candidates())
    with path.open() as f:
        row = next(csv.DictReader(f))
    assert row["note"] == "'=check"
    assert row["decision"] == "Follow-up required" and row["run"] == rid
    assert json.loads(row["review_history_json"])[0]["note"] == "=check"


def test_all_tasks_and_retry(cache, desktop, monkeypatch):
    monkeypatch.setattr(lab, "launch", lab.worker)
    j = lab.create(
        dict(
            tasks=[
                dict(key=cache["id"], engine="anomaly"),
                dict(key=cache["id"], engine="anomaly", params={"window": -1}),
            ],
            threshold=1e8,
        )
    )
    lab.worker(j)
    desktop.discovery()
    d = desktop.discover
    assert d.state["state"] == "finished with errors"
    assert d.results.rowCount() == 0 and d.queue.rowCount() == 2
    d.queue.selectRow(0)
    d.inspect_task()
    assert desktop.doc["engine"] == "anomaly"
    desktop.discovery()
    d.retry_failed()
    d.show_job()
    assert len(d.state["tasks"]) == 1 and d.state["config"]["parent"] == j
    assert d.state["tasks"][0][2] != lab.status(j)["tasks"][1][2]


def test_campaign_lock(cache, monkeypatch):
    j = lab.create(dict(tasks=[dict(key=cache["id"], engine="anomaly")]))
    original = lab.run

    def check(**params):
        assert lab.worker_active(j)
        with pytest.raises(ValueError, match="active"):
            lab.launch(j)
        return original(**params)

    monkeypatch.setattr(lab, "run", check)
    lab.worker(j)
    assert not lab.worker_active(j)
    assert lab.status(j)["state"] == "complete"


def test_orbit_overlay(cache, desktop):
    from kepler import cosmos
    from kepler.atlas import orbit

    desktop.universe()
    v = desktop.scale_explorer
    record = {
        "object": {"fullname": "Test orbit"},
        "orbit": {
            "equinox": "J2000",
            "epoch": 2451545,
            "elements": [
                {"name": k, "value": x}
                for k, x in dict(a=1, e=0, i=0, w=0, om=0, ma=0).items()
            ],
        },
    }
    v.overlay(dict(catalogue=record, geometry=orbit(record)))
    np.testing.assert_allclose(cosmos.ECL @ v.space.body_pos, [1, 0, 0], atol=1e-8)
    v.space.set_time(v.space.jd + np.pi / np.sqrt(cosmos.GM))
    np.testing.assert_allclose(cosmos.ECL @ v.space.body_pos, [-1, 0, 0], atol=1e-8)
    v.remove_body()
    assert v.space.small_body is None


def test_instance_controls(cache, desktop, monkeypatch):
    from PySide6.QtWidgets import QPushButton

    from kepler import instances as workers

    starts = []
    monkeypatch.setattr(workers, "ensure_running", lambda: starts.append(True))
    desktop.nav["Instances"].click()
    page = desktop.sections["Instances"]
    assert page.timer.isActive()
    page.add.click()
    page.band.setCurrentIndex(1)
    page.add.click()
    assert page.table.rowCount() == 2

    def click(action):
        buttons = page.table.cellWidget(0, 5).findChildren(QPushButton)
        next(b for b in buttons if action in b.text()).click()

    click("Pause")
    assert page.table.item(0, 1).text() == "Paused"
    click("Resume")
    click("Close")
    assert len(starts) == 3 and page.table.rowCount() == 1
    assert "Short" in page.table.item(0, 0).text()
    desktop.nav["Research"].click()
    assert not page.timer.isActive()


def test_discovery_large_catalog(cache, desktop, monkeypatch):
    from PySide6.QtCore import Qt

    headers = {
        f"tic-{i}": dict(id=f"id-{i}", name=f"TIC {i}", created="now", role="lc")
        for i in range(70)
    }
    monkeypatch.setattr(desktop.datasets, "refresh", lambda: headers)
    desktop.discovery()
    d = desktop.discover
    assert d.sources.count() == 32 and not d.selected() and not d.start.isEnabled()
    d.select_page.click()
    assert len(d.selected()) == 32 and d.start.isEnabled()
    d.source_next.click()
    assert not d.select_page.isEnabled()
    d.sources.item(0).setCheckState(Qt.Checked)
    assert len(d.selected()) == 32 and d.sources.item(0).checkState() == Qt.Unchecked
    d.check(False)
    d.sources.item(0).setCheckState(Qt.Checked)
    d.source_search.setText("tic-69")
    assert d.sources.count() == 1
    d.sources.item(0).setCheckState(Qt.Checked)
    assert d.selected() == ["id-32", "id-69"]
    headers["tic-69"] = dict(headers["tic-69"], id="replacement")
    d.load_sources()
    assert d.sources.count() == 2
    assert d.selected() == ["id-32", "id-69"]
    d.source_search.clear()
    d.source_next.click()
    assert d.sources.item(0).checkState() == Qt.Checked
    d.method.setCurrentText("Track")
    assert not d.selected() and not d.start.isEnabled()


def test_dataset_index_tracks_new_snapshots(cache):
    index = s.DatasetIndex()
    assert index.refresh()[cache["key"]]["id"] == cache["id"]
    first = index.after
    s.save("unrelated", "review", {})
    index.refresh()
    assert index.after == first
    s.save("new", "dataset", {**cache, "id": "new"})
    assert index.refresh() == s.dataset_headers()
    assert index.headers[cache["key"]]["id"] == "new" and index.after > first
