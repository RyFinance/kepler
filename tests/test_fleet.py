import json
import time

import numpy as np
import pytest

from kepler import autonomy as a
from kepler import fleet, instances, pipeline, stellar
from kepler import stellar_checks as checks
from kepler import store as s


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "ROOT", tmp_path)
    monkeypatch.setattr(a, "pace", lambda: (2, None))
    a.put(enabled=True)
    return tmp_path


def test_recover_only_abandoned(local):
    a.enqueue(dict(sector=1, targets=[dict(tic=1, pc=None)]))
    row = a.claim()
    with a.db() as db:
        db.execute(
            "UPDATE auto_queue SET attempted=datetime('now','-1 day'),result='{\"transit\":\"kept\"}'"
        )
    with instances.lock("workers/scan-1"):
        assert a.recover_scans() == 0
    assert a.recover_scans() == 1
    assert a.scan_row(row) == "waiting"
    assert json.loads(a.claim()[3]) == dict(transit="kept")


def test_retry_delay_and_priority(local):
    a.enqueue(dict(sector=7, targets=[dict(tic=n, pc=None) for n in range(1, 5)]))
    with a.db() as db:
        db.execute(
            "UPDATE auto_queue SET state='retry',tries=2,attempted=datetime('now') WHERE seq<=2"
        )
        db.execute(
            "UPDATE auto_queue SET attempted=datetime('now','-5 minutes') WHERE seq=2"
        )
    assert [a.claim()[0] for _ in range(3)] == [2, 3, 4]
    assert a.claim() is None


def test_extended_budget_and_pressure(local, monkeypatch):
    a.put(
        stream_pipeline=True,
        cache_sweep=True,
        recycle_enabled=True,
        emergency_cap_bytes=40_000_000_000,
        survey_cap_bytes=35_000_000_000,
        stream_workspace=str(local),
        growth_limit_gib=40,
        adaptive_workers=True,
    )
    monkeypatch.setattr(pipeline, "workspace_bytes", lambda root: 6_000_000_000)
    monkeypatch.setattr(
        a.shutil, "disk_usage", lambda root: type("Disk", (), dict(free=80 * a.GIB))
    )
    monkeypatch.setattr(a, "measured_usage", lambda *_: 33_900_000_000)
    pipeline.refresh_budget()
    assert a.admission() == 0
    monkeypatch.setattr(a, "measured_usage", lambda *_: 30_000_000_000)
    monkeypatch.setattr(a.os, "cpu_count", lambda: 10)
    assert a.admission() == 9
    monkeypatch.setattr(fleet, "pace", lambda: (6, None))
    assert a.admission() == 3
    a.put(pack_stats=dict(at=time.time(), backlog=200))
    assert a.admission() == 2
    monkeypatch.setattr(fleet, "pace", lambda: (0, "thermal throttling"))
    assert a.admission() == 0


def test_power_sampling_and_expiry(local, monkeypatch):
    calls = []
    monkeypatch.setattr(a, "pace", lambda: calls.append(1) or (2, None))
    assert fleet.pace() == fleet.pace() == (2, None)
    assert len(calls) == 1
    monkeypatch.setattr(fleet.sys, "platform", "darwin")
    monkeypatch.setattr(fleet.subprocess, "Popen", lambda cmd, **kw: calls.append(cmd))
    a.put(awake_until=time.time() + 3600)
    fleet.overnight(6)
    fleet.overnight(2)
    a.put(awake_until=time.time() - 10)
    fleet.overnight(2)
    assert calls == [1, ["/usr/bin/caffeinate", "-i", "-t", "140"]]


def synthetic(seed=0):
    t = 2459000 + np.arange(12 * 360) / 360
    y = np.random.default_rng(seed).normal(1, 0.00025, len(t))
    fit = dict(period_d=2.0, duration_h=2.4, epoch_bjd_tdb=2459000.5, depth=0.004)
    return t, y, fit


def test_controlled_recurrence():
    t, y, fit = synthetic()
    assert checks.fixed_test(t, y, fit)[0] == "weak"
    y[abs((t + 0.5) % 2 - 1) < 0.05] -= 0.004
    state, details = checks.fixed_test(t, y, fit)
    assert state == "repeat" and details["test"]["covered"] == 6
    y[abs((t - 0.5) % 2 - 1) < 0.05] -= 0.003
    state, details = checks.fixed_test(t, y, fit)
    assert state == "caution" and "Opposite-phase dips" in details["cautions"]
    assert checks.fixed_test(t[:360], y[:360], fit)[0] == "inconclusive"


def test_anomalies_and_spikes():
    t, y, _ = synthetic()
    e = np.full_like(y, 0.00025)
    y[800] += 0.2
    assert not checks.excursions(t, y, e)
    y[100:110] += 0.01
    y[410:420] -= 0.01
    got = checks.excursions(t, y, e)
    assert got["dip"]["fraction"] < 0 < got["brightening"]["fraction"]
    assert t[99] < got["brightening"]["bjd_tdb"] < t[111]


def test_locked_offline_work_and_frozen_plan(local, monkeypatch):
    t, y, fit = synthetic()
    monkeypatch.setattr(checks.recycle, "trusted", lambda *args: True)
    s.save(
        "r",
        "run",
        dict(
            key="tic-3-s8", engine="transit", manifest=[dict(sha256="a")], summary=fit
        ),
    )
    with a.db() as db:
        instances.initialize(db)
        db.executemany(
            "INSERT INTO auto_queue(tic,sector,state,result,target) VALUES(3,?,?,?,'{}')",
            [
                (8, "done", '{"transit":"r","review":true}'),
                (9, "done", "{}"),
                (10, "waiting", "{}"),
            ],
        )
    assert checks.plan() == 2 and checks.plan() == 0
    db = a.reader()
    assert db.execute(
        "SELECT sector FROM stellar_checks WHERE prospective"
    ).fetchone() == (10,)
    assert db.execute(
        "SELECT json_extract(target,'$.priority') FROM auto_queue WHERE sector=10"
    ).fetchone() == (1,)
    monkeypatch.setattr(checks, "local_curve", lambda tic, n: ("b", t, y, y))
    with instances.lock("claims/tic-3"):
        assert not checks.run_one(1, False)
    assert checks.run_one(1, False) and not checks.run_one(2, False)
    assert db.execute("SELECT state FROM stellar_checks WHERE sector=9").fetchone() == (
        "weak",
    )
    with a.db() as c:
        c.execute("UPDATE auto_queue SET state='done' WHERE sector=10")
    monkeypatch.setattr(checks, "local_curve", lambda tic, n: ("a", t, y, y))
    assert checks.run_one(2, False)
    assert db.execute(
        "SELECT state FROM stellar_checks WHERE sector=10"
    ).fetchone() == ("error",)


def test_missing_trial_is_not_fabricated(monkeypatch):
    from kepler import fast_bls

    t, y, _ = synthetic()

    def grid(model, periods, *args):
        power = np.ones(len(periods))
        power[len(periods) // 2] = 10
        power[2] = -np.inf
        return power

    monkeypatch.setattr(fast_bls, "power", grid)
    r = stellar.analyze(t, y, np.full_like(y, 0.00025))
    assert len(r["periodogram"]["unscored"]) == 1
    assert s.dumps(r)


def test_archive_backoff_switches_to_local_research(local, monkeypatch):
    import requests

    with a.db() as db:
        instances.initialize(db)
        db.execute("CREATE TABLE cache_sweep(seq INTEGER PRIMARY KEY,outcome TEXT)")
    a.put(stellar_followup=True)
    assert not fleet.network_failure(ValueError("science input"))
    assert not fleet.network_failure(requests.Timeout())
    assert not fleet.network_failure(requests.Timeout())
    assert fleet.network_failure(requests.ConnectionError())
    monkeypatch.setattr(a, "storage_status", lambda: dict(download_wait=""))
    monkeypatch.setattr(
        instances, "scan_one", lambda i: pytest.fail("cooldown ignored")
    )
    monkeypatch.setattr(checks, "step", lambda i: True)
    assert pipeline.step(3)


def test_offline_census_is_idempotent(local, monkeypatch):
    with a.db() as db:
        db.execute("CREATE TABLE cache_sweep(seq INTEGER PRIMARY KEY,outcome TEXT)")
        db.execute("INSERT INTO cache_sweep VALUES(1,'kept')")
        db.execute(
            "INSERT INTO auto_queue(seq,tic,sector,state,result,target) VALUES (1,3,2,'done','{}','{}')"
        )
        instances.initialize(db)
    i = instances.create("All periods")
    checks.plan()
    t, y, _ = synthetic()
    monkeypatch.setattr(
        checks, "local_curve", lambda tic, n: ("hash", t, y, np.full_like(y, 0.00025))
    )
    monkeypatch.setattr(
        a,
        "storage_status",
        lambda: dict(
            download_wait="automatic cleanup",
            growth_headroom_gib=0.35,
            disk_headroom_gib=5,
        ),
    )
    assert checks.step(i)
    checks.plan()
    assert not checks.step(i)
    assert a.reader().execute("SELECT digest FROM stellar_anomalies").fetchall() == [
        ("hash",)
    ]


def test_stalled_worker_exits_only_itself(local, monkeypatch):
    m = fleet.Monitor(1)
    m.last -= fleet.STALL_SECONDS + 1
    monkeypatch.setattr(m.finished, "wait", lambda seconds: False)
    monkeypatch.setattr(
        fleet.os, "_exit", lambda code: (_ for _ in ()).throw(SystemExit(code))
    )
    with pytest.raises(SystemExit, match="75"):
        m.watch()


def test_streaming_status_tracks_worker_lease(local):
    a.put(stream_pipeline=True)
    i = instances.create("All periods")
    with a.db() as db:
        db.execute("UPDATE search_instances SET pid=123 WHERE id=?", (i,))
    assert not a.active()
    with instances.lock(f"workers/search-{i}"):
        assert a.active()
    assert not a.active()


def test_variability_caution_preserves_initial_repeat(local, monkeypatch):
    from kepler import vetting

    t, y, fit = synthetic()
    y[abs((t + 0.5) % 2 - 1) < 0.05] -= 0.004
    state, evidence = checks.fixed_test(t, y, fit)
    assert state == "repeat"
    with a.db() as db:
        checks.initialize(db)
        db.execute(
            """INSERT INTO stellar_checks(tic,sector,source,fit,prospective,state,evidence)
                      VALUES(1,4,2,?,1,?,?)""",
            (s.dumps(fit), state, s.dumps(dict(evidence, sha256="test"))),
        )
    monkeypatch.setattr(
        a, "storage_status", lambda: dict(disk_headroom_gib=2, growth_headroom_gib=2)
    )
    monkeypatch.setattr(vetting, "curve", lambda *args: (t, y, {}, dict(sha256="test")))
    monkeypatch.setattr(
        vetting, "variability", lambda *args: dict(residual_depth=0.0001)
    )
    monkeypatch.setattr(vetting, "source_warnings", lambda *args: [])
    monkeypatch.setattr(vetting, "field_controls", lambda *args: [])
    assert checks.validate_repeats() == 1 and checks.validate_repeats() == 0
    row = (
        a.reader()
        .execute(
            "SELECT state,json_extract(evidence,'$.validation.state') FROM stellar_checks"
        )
        .fetchone()
    )
    assert row == ("repeat", "caution")


def test_scans_share_tight_storage_with_field_followups(local, monkeypatch):
    a.put(stream_pipeline=True, adaptive_workers=True)
    monkeypatch.setattr(fleet, "pace", lambda: (2, None))
    monkeypatch.setattr(a.os, "cpu_count", lambda: 10)
    for slots, expected in [(0, 0), (1, 1), (2, 1), (3, 1), (6, 4)]:
        room = (pipeline.RESERVE + slots * pipeline.SLOT) / a.GIB
        monkeypatch.setattr(
            a,
            "storage_status",
            lambda room=room: dict(
                download_wait="", disk_headroom_gib=3, growth_headroom_gib=room
            ),
        )
        assert a.admission() == expected
