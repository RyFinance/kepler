import json

import pytest

from kepler import autonomy as a
from kepler import calibration as c
from kepler import (
    deep_review,
    instances,
    split_review,
)
from kepler import research as r
from kepler import specialists as x
from kepler import store as s


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "ROOT", tmp_path)
    a.put(enabled=True, calibration_enabled=True, adaptive_research=True)
    with a.db() as d:
        deep_review.initialize(d)
        split_review.initialize(d)
        instances.initialize(d)
        r.initialize(d)
        d.commit()
        x.initialize(d)
        yield d


def trial(i, arms, win="97"):
    return dict(
        tic=i,
        injected=dict(depth=0.003),
        scores={
            w: dict(
                recovered=w == win,
                review=w == win,
                wrong=False,
                control=False,
                unmodified=False,
                cpu=0.2,
                failure="passed" if w == win else "period",
            )
            for w in arms
        },
    )


def test_rollout_rollback(db, monkeypatch):
    monkeypatch.setattr(r, "N", 16)
    monkeypatch.setattr(r, "AUDIT", 8)
    for j, (size, rollout, win) in enumerate(
        [(16, 0, "97"), (8, 10, "97"), (16, 100, "241")]
    ):
        num, spec = r.advance(db, "rapid")
        assert spec["rollout"] == rollout
        for i in range(size):
            decision = r.record(
                db, "rapid", num, trial(1000 + j * 100 + i, spec["arms"], win)
            )
            if i < size - 1:
                assert decision is None
    assert r.current(db, "rapid")[1]["rollout"] == 0
    assert not r.eligible(db, 1000)
    assert not db.execute("select * from auto_queue").fetchall()
    assert not db.execute("select * from calibration_rechecks").fetchall()


@pytest.mark.parametrize("metric", ["control", "wrong", "unmodified", "cpu"])
def test_safety_gate(db, metric):
    _, spec = r.advance(db, "slow")
    rows = [trial(i, spec["arms"]) for i in range(spec["size"])]
    rows[0]["scores"]["97"][metric] = 1000 if metric == "cpu" else True
    assert r.assess(spec, rows)["winner"] == "241"
    rows[0] = dict(tic=0, error="bad")
    assert r.assess(spec, rows)["winner"] == "241"
    with pytest.raises(ValueError):
        r.assess(spec, rows[:-1])


def test_study_pause_and_resume(db, monkeypatch):
    db.commit()
    monkeypatch.setattr(a, "pace", lambda: (2, None))
    r.run(seconds=0)
    assert a.get("research_progress")["studies"]["rapid"]["count"] == 0
    assert not c.idle(1, 2)
    a.put(enabled=False)
    assert not r.enabled()


def evidence():
    return dict(
        Timing=dict(checks=[dict(state="Repeat to inspect", sector=2)], warnings=[]),
        Variability=dict(warnings=[]),
        Aliases=dict(covered=5, warnings=[]),
        Detector=dict(usable=4, warnings=[]),
    )


def test_synthesis_and_mixed_results():
    data = evidence()
    assert x.decide({})[0] == "pending"
    assert x.decide(data)[0] == "inspect"
    data["Timing"]["checks"].append(dict(state="Weak at fixed times", sector=3))
    assert x.decide(data)[0] == "mixed"
    data["Detector"]["warnings"] = ["shared signal"]
    assert x.decide(data)[0] == "caution"
    data["Detector"] = dict(error="not available")
    assert x.decide(data)[0] == "incomplete"


def test_new_sector_reopens_and_stale_work_fails(db, monkeypatch):
    fit = dict(period_d=1.1, epoch_bjd_tdb=2458000, duration_h=1, depth=0.002)
    monkeypatch.setattr(x, "sources", lambda db: [("survey/a", 45, [1], fit, None)])
    x.plan(db)
    spec = db.execute("select spec from expert_cases").fetchone()[0]
    db.commit()
    for role, result in evidence().items():
        x.finish(db, "survey/a", spec, role, 1, result)
        db.commit()
    assert db.execute("select state from expert_cases").fetchone()[0] == "pending"
    assert (
        db.execute(
            "select count(*) from expert_tasks where role='Recovery'"
        ).fetchone()[0]
        == 1
    )
    x.finish(db, "survey/a", spec, "Recovery", 1, dict(warnings=[]))
    db.commit()
    assert db.execute("select state from expert_cases").fetchone()[0] == "inspect"
    db.execute(
        "insert into auto_queue(tic,sector,state,target) values(45,2,'done','{}')"
    )
    db.commit()
    x.plan(db)
    db.commit()
    x.finish(db, "survey/a", spec, "Timing", 1, evidence()["Timing"])
    assert db.execute("select count(data) from expert_tasks").fetchone()[0] == 0
    assert json.loads(db.execute("select spec from expert_cases").fetchone()[0])[
        "others"
    ] == [2]


def test_holds_out_training_sectors():
    with pytest.raises(ValueError, match="Training"):
        x.assess("Timing", 3, 1, dict(fit={}, others=[1], train=[1]))


def test_recovery_blind_fit_and_five_cycle_alias(monkeypatch):
    fit = dict(period_d=1, epoch_bjd_tdb=100, duration_h=1, depth=0.001)
    found = dict(fit, period_d=5, score=9, events=4, odd_even_z=1, secondary_z=1)
    calls = []

    def curve(tic, n):
        assert (tic, n) == (42, 9)
        return [100, 120], [], {}, {"sha256": "hash"}

    def search(parts, low, high):
        calls.append((parts, low, high))
        return dict(fit=found, ratio=2)

    monkeypatch.setattr(x.vetting, "curve", curve)
    monkeypatch.setattr(x.vetting, "prepare", lambda t, y: "prepared")
    monkeypatch.setattr(x.vetting, "fit_parts", search)
    monkeypatch.setattr(
        x.recurrence,
        "check",
        lambda t, y, f: dict(
            events=[
                dict(mid=100 + i, depth=0.001 if i % 5 == 0 else 0) for i in range(20)
            ]
        ),
    )
    result = x.assess("Recovery", 42, 8, dict(train=[8], others=[12, 9], fit=fit))
    assert calls == [(["prepared"], 0.3, 10.0)]
    assert result["harmonic"]["medians_ppm"] == [1000, 0, 0, 0, 0]
    assert x.decide(dict(evidence(), Recovery=result))[0] == "caution"


def test_worker_uses_shared_queue(db, monkeypatch):
    db.commit()
    a.put(specialists_enabled=True)
    calls = []

    async def dispatch(fn, identifier, snapshot):
        calls.append(snapshot)
        return 0, True

    monkeypatch.setattr(instances.os, "nice", lambda n: None)
    monkeypatch.setattr(instances, "active", lambda i: not calls)
    monkeypatch.setattr(instances, "status", lambda i, msg: pytest.fail(msg))
    monkeypatch.setattr(a, "pace", lambda: (2, None))
    monkeypatch.setattr(a, "storage_limit", lambda: False)
    monkeypatch.setattr(x, "dispatch", lambda i: False)
    monkeypatch.setattr(x, "snapshot", lambda: ["job"])
    monkeypatch.setattr(instances, "dispatch", dispatch)
    instances.worker(1)
    assert calls == [["job"]]


def test_supplement_execution_failure_halts_rollout(db, monkeypatch):
    r.advance(db, "rapid")
    db.execute("update rd_round set spec=json_set(spec,'$.rollout',10)")
    db.commit()

    def fail(tic, n):
        raise ValueError("bad input")

    monkeypatch.setattr(r.vetting, "curve", fail)
    r.supplement(500, 2, "run1", 2)
    assert r.current(db, "rapid")[1]["rollout"] == 0
    assert r.current(db, "rapid")[1]["halt"] == 1
    r.supplement(600, 2, "run2", 2)
    assert db.execute("select state from rd_real").fetchall() == [("error",)]


def test_highlights_are_distinct_stars(db):
    for key, tic in enumerate([42, 42, 42, 55]):
        db.execute(
            "insert into expert_cases values(?,?,1,1.2,'{}','inspect','review',?)",
            (str(key), tic, key),
        )
    report = " ".join(x.summary(db))
    assert report.count("TIC 42") == 1 and "TIC 55" in report
