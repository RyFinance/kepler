import json

import pytest

from kepler import autonomy as a
from kepler import instances, pipeline, triage
from kepler import store as s


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "ROOT", tmp_path)
    a.put(
        stream_pipeline=True,
        enabled=True,
        recycle_enabled=True,
        cache_sweep=True,
        downloads_paused=False,
        survey_cap_bytes=25_000_000_000,
        growth_limit_gib=25,
        reserve_gib=2,
        emergency_cap_bytes=30_000_000_000,
    )
    monkeypatch.setattr(
        a.shutil, "disk_usage", lambda p: type("Usage", (), {"free": 80 * a.GIB})()
    )
    with a.db() as db:
        instances.initialize(db)
        db.execute(
            "CREATE TABLE cache_sweep(seq INTEGER PRIMARY KEY, tier TEXT,outcome TEXT)"
        )
    return tmp_path


def test_guards_and_auto_resume(live, monkeypatch):
    monkeypatch.setattr(a, "measured_usage", lambda *_: 24_800_000_000)
    assert a.admission() == 0 and not triage.requested()
    assert triage.enabled(a.reader()) and not a.get("downloads_paused")
    monkeypatch.setattr(a, "measured_usage", lambda *_: 30_000_000_000)
    assert a.storage_status()["download_wait"] == "emergency storage stop"
    monkeypatch.setattr(a, "measured_usage", lambda *_: 23_000_000_000)
    assert a.admission() == 13 and not a.get("download_rest")
    a.put(recycle_enabled=False)
    assert a.storage_status()["download_wait"] == "recycler disabled"
    assert not triage.enabled(a.reader())


def test_shared_transfer_budget(live, monkeypatch):
    monkeypatch.setattr(
        a,
        "measured_usage",
        lambda *_: 25_000_000_000 - pipeline.RESERVE - 2 * pipeline.SLOT - 1000000,
    )
    with pipeline.reserve(pipeline.SLOT, live / "one"):
        with pytest.raises(s.StorageHold):
            with pipeline.reserve(2 * pipeline.SLOT, live / "two"):
                pytest.fail()
        with pipeline.reserve(pipeline.SLOT, live / "two"):
            (live / "two").write_bytes(b"test")
    assert a.get("stream_bytes") == 4
    with pipeline.reserve(2 * pipeline.SLOT, live / "three"):
        pass


def test_claim_and_recover(live, monkeypatch):
    with a.db() as c:
        c.execute(
            "INSERT INTO auto_queue(seq,tic,sector,target) VALUES(1,2,3,?)",
            (json.dumps(dict(tic=2, pc=None)),),
        )

    def hold(*args):
        raise s.StorageHold()

    monkeypatch.setattr(a, "process", hold)
    assert a.scan_row(a.claim()) == "waiting"
    assert a.reader().execute("SELECT state,tries FROM auto_queue").fetchone() == (
        "waiting",
        0,
    )
    assert not a.reader().execute("SELECT * FROM cache_sweep").fetchall()
    monkeypatch.setattr(a, "process", lambda *args: True)
    monkeypatch.setattr(a, "alert", lambda *args: None)
    assert a.scan_row(a.claim()) == "done"
    assert a.reader().execute("SELECT * FROM cache_sweep").fetchall() == [
        (1, "live", None)
    ]


def test_reviewer_steals_work_and_scans_switch_to_review(live, monkeypatch):
    order = []
    monkeypatch.setattr(
        instances, "scan_one", lambda i: order.append(("scan", i)) or True
    )
    monkeypatch.setattr(triage, "step", lambda i: order.append(("review", i)) or True)
    assert pipeline.step(13)
    with a.db() as db:
        db.execute("INSERT INTO cache_sweep(seq) VALUES(1)")
    for i in range(1, 14):
        assert pipeline.step(i)
    assert order == [("scan", 13)] + [
        ("scan" if i <= 9 else "review", i) for i in range(1, 14)
    ]
    a.put(downloads_paused=True)
    assert pipeline.step(1) and order[-1] == ("review", 1)


def test_busy_filesystem_sample_counts_incoming_bytes(live):
    import time

    a.put(
        usage_sample=dict(
            at=time.time() - 18, size=23_000_000_000, free=80 * a.GIB, received=10
        ),
        stream_bytes=100_000_010,
    )
    with instances.lock("usage"):
        assert (
            a.measured_usage(80 * a.GIB, 25_000_000_000)
            == 23_100_000_000 + 128 * 1024**2
        )


def test_combined_guard_counts_shared_files_once(live, monkeypatch):
    root = live / "checkout"
    root.mkdir()
    raw = live / "file"
    raw.write_bytes(b"shared")
    (root / "file").hardlink_to(raw)
    unique = root / "other"
    unique.write_bytes(b"workspace")
    (root / "second").hardlink_to(unique)
    assert pipeline.workspace_bytes(root) == unique.stat().st_blocks * 512
    a.put(stream_workspace=str(root), baseline=5000)
    monkeypatch.setattr(pipeline, "workspace_bytes", lambda _: 6_000_000_000)
    pipeline.refresh_budget()
    assert a.get("growth_limit_gib") * a.GIB + 5000 == 24_000_000_000
    monkeypatch.setattr(a, "measured_usage", lambda *_: 23_900_000_000)
    assert a.admission() == 0
    monkeypatch.setattr(pipeline, "workspace_bytes", lambda _: 2_000_000_000)
    pipeline.refresh_budget()
    assert a.get("growth_limit_gib") == 25 and a.admission() > 0
    a.put(growth_limit_gib=20)
    pipeline.refresh_budget()
    assert a.get("growth_limit_gib") == 20

    def fail(_):
        raise OSError()

    monkeypatch.setattr(pipeline, "workspace_bytes", fail)
    pipeline.refresh_budget()
    assert a.admission() == 0
