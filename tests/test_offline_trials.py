from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from kepler import autonomy as a
from kepler import offline_trials as trials
from kepler import store


def test_offline_admission(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "ROOT", tmp_path)
    monkeypatch.setattr(
        a.shutil, "disk_usage", lambda _: SimpleNamespace(free=20 * a.GIB)
    )
    monkeypatch.setattr(a, "notify", lambda msg: None)
    a.put(downloads_paused=True)
    assert a.admission() == 0
    assert not a.storage_limit()
    assert a.storage_status()["download_wait"] == "downloads paused"
    a.put(downloads_paused=False)
    assert a.admission() is None


def test_pressure_setting(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "ROOT", tmp_path)
    monkeypatch.setattr(a.sys, "platform", "darwin")
    level = "2"
    monkeypatch.setattr(
        a.subprocess,
        "check_output",
        lambda args, **kw: level if "sysctl" in args[0] else "",
    )
    assert a.pace()[1] == "memory pressure"
    a.put(allow_pressure_two=True)
    assert a.pace()[1] is None
    level = "4"
    assert a.pace()[1] == "memory pressure"


def test_claims(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "ROOT", tmp_path)
    with trials.ledger() as db:
        db.executemany(
            "INSERT INTO trials(tic,spec) VALUES(?, '{}')", [(i,) for i in range(13)]
        )
    with ThreadPoolExecutor(13) as pool:
        jobs = list(pool.map(trials.claim, range(13)))
    assert len({j[0] for j in jobs}) == 13
    assert trials.claim(14) is None
    with trials.ledger() as db:
        db.execute("UPDATE trials SET started=0 WHERE id=1")
    assert trials.claim(14)[0] == 1


def test_progress_and_literature(tmp_path, monkeypatch):
    from kepler import evidence

    monkeypatch.setattr(store, "ROOT", tmp_path)
    assert "waiting" in trials.progress()
    assert not list(tmp_path.iterdir())
    with trials.ledger() as db:
        db.execute("""INSERT INTO trials(tic,result) VALUES(1,'{"error":"test"}')""")
    assert "1 / 1 finished · 1 errors" in trials.progress()
    assert evidence.prior_report(180997904, 4.9338)
    assert evidence.prior_report(275548876, 9.0644)
    assert not evidence.prior_report(180997904, 7)
    assert not evidence.prior_report(12345, 5.0)


def test_cleanup_while_offline(tmp_path, monkeypatch):
    from kepler import cycle

    monkeypatch.setattr(store, "ROOT", tmp_path)
    monkeypatch.setattr(a, "pace", lambda: (2, None))
    a.put(enabled=True, recycle_enabled=True, downloads_paused=True)
    assert cycle.active()
    assert cycle.lane_allowed("recent") and cycle.lane_allowed("plots")
    for lane in ("archive", "curves", "ready"):
        assert not cycle.lane_allowed(lane)
    a.put(downloads_paused=False)
    assert cycle.lane_allowed("archive")


def test_offline_usage_cache(tmp_path, monkeypatch):
    import time

    monkeypatch.setattr(store, "ROOT", tmp_path)
    a.put(
        downloads_paused=True,
        offline_trials=True,
        usage_sample=dict(at=time.time() - 30, free=10 * a.GIB, size=a.GIB),
    )
    monkeypatch.setattr(a, "usage", lambda: 3 * a.GIB)
    assert a.measured_usage(9 * a.GIB, 5 * a.GIB) == 2 * a.GIB
    a.put(downloads_paused=False)
    assert a.measured_usage(9 * a.GIB, 5 * a.GIB) == 3 * a.GIB


def test_idle_guard(monkeypatch, tmp_path):
    from kepler import instances

    monkeypatch.setattr(store, "ROOT", tmp_path)
    a.put(enabled=True)
    monkeypatch.setattr(instances, "active", lambda _: True)
    monkeypatch.setattr(a, "pace", lambda: (2, None))
    state = dict(storage_limit=False, disk_headroom_gib=0.2, growth_headroom_gib=0.1)
    monkeypatch.setattr(a, "storage_status", lambda: state)
    monkeypatch.setattr(trials, "step", lambda w: w == 2)
    assert instances.idle_trial(2)
    state["growth_headroom_gib"] = 0.03
    assert not instances.idle_trial(2)
    state["growth_headroom_gib"] = 0.2
    monkeypatch.setattr(a, "pace", lambda: (0, "memory pressure"))
    assert not instances.idle_trial(2)


def test_missing_inputs_deferred(monkeypatch, tmp_path):
    from kepler import instances

    monkeypatch.setattr(store, "ROOT", tmp_path)
    monkeypatch.setattr(instances, "status", lambda *args: None)
    with trials.ledger() as c:
        c.execute(
            """INSERT INTO trials(tic,spec) VALUES(1,'{"tic":1,"hashes":["absent"]}')"""
        )
    assert trials.step(1)
    assert not trials.step(2)
    with trials.ledger() as c:
        assert c.execute("select result from trials").fetchone() == (None,)


def test_offline_cap(tmp_path, monkeypatch):
    import pytest

    from kepler import triage

    monkeypatch.setattr(store, "ROOT", tmp_path)
    a.put(
        survey_cap_bytes=28_000_000_000,
        baseline=45 * a.GIB,
        cache_sweep=True,
        downloads_paused=False,
    )
    monkeypatch.setattr(a, "measured_usage", lambda *_: 28_000_000_000)
    calls = []
    monkeypatch.setattr(triage, "plan", lambda: calls.append(True))
    assert a.storage_status()["storage_limit"]
    assert triage.requested() and triage.requested() and calls == [True]
    assert a.get("downloads_paused")
    with pytest.raises(OSError, match="blocked"):
        store.fetch("https://example.invalid", tmp_path / "missing")
