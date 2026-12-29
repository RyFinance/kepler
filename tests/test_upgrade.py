import json

import numpy as np
import pytest

from kepler import autonomy as a
from kepler import (
    deep_review,
    evidence,
    fast_controls,
    specialists,
    split_review,
    vetting,
)
from kepler import store as s


def test_synthesis():
    hit = json.dumps(
        {"checks": [{"state": "Repeat to inspect", "sector": n} for n in [3, 4]]}
    )
    miss = json.dumps({"checks": [{"state": "Weak at fixed times", "sector": 3}]})
    result = evidence.summarize(
        [
            (1, "caution", hit),
            (3, "inspect", hit),
            (3, "inspect", hit),
            (3.001, "mixed", miss),
        ]
    )
    assert result["aliases"] == [3]
    assert result["repeat_sectors"] == [4]
    assert result["conflicting_sectors"] == [3]
    assert result["weak_sectors"] == []
    assert evidence.summarize([(3, "caution", hit)]) is None


def test_stale_plan_and_fair_scheduling(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "ROOT", tmp_path)
    with a.db() as db:
        split_review.initialize(db)
        deep_review.initialize(db)
        specialists.initialize(db)
        db.execute(
            """INSERT INTO auto_queue(tic,sector,state,result,target) VALUES(12,1,'done','{"transit":"run"}','{"known":[]}')"""
        )
        for i in range(32):
            tic = 12 if i < 22 else i
            db.execute(
                "INSERT INTO expert_cases VALUES(?,?,1,1.5,'{}','pending',?,?)",
                (str(i), tic, "started" if i > 22 else "", i),
            )
            db.execute(
                "INSERT INTO expert_tasks(id,role) VALUES(?,'Timing')", (str(i),)
            )
        jobs = specialists.shortlist(db, "Timing", None, oldest=True)
        assert len(jobs) == 11 and len({j[1] for j in jobs}) == 11
        assert jobs[0][1] == 12
        assert specialists.shortlist(db, "Timing", 1)[0][1] == 23
        assert not specialists.shortlist(db, "Timing", 0.3)
        assert split_review.still_single(db, 12, 1, "run")
    assert len(split_review.shared_pending(None)) == 2
    with a.db() as db:
        db.execute(
            """INSERT INTO auto_queue(tic,sector,state,result,target) VALUES(12,2,'done','{"transit":"other"}','{"known":[]}')"""
        )
        assert not split_review.still_single(db, 12, 1, "run")


def test_masked_trend_symmetry():
    y = np.ones(420)
    y[90:99] -= 0.004
    y += np.random.default_rng(537).normal(0, 0.0001, len(y))
    trend = vetting.masked_trend(y)
    assert np.max(abs(trend[90:99] - 1)) < 0.0005
    np.testing.assert_allclose(2 - trend, vetting.masked_trend(2 - y), atol=1e-10)
    assert len(vetting.masked_trend(y[:2])) == 2


@pytest.mark.skipif(fast_controls._native is None, reason="Optional Rust library")
@pytest.mark.parametrize("p", [0.3, 0.9, 2.0, 5.0123])
def test_native_edges(p):
    d = p * 0.083
    c = 2458000 + np.arange(200) * p / 200
    edge = np.concatenate(
        [
            c + offset + cycles * p
            for offset in [-d / 2, 0, d / 2]
            for cycles in (-100, 0, 100)
        ]
    )
    t = np.unique(
        np.concatenate([edge, np.nextafter(edge, np.inf), np.nextafter(edge, -np.inf)])
    )
    y = np.random.default_rng(22).normal(1, 0.002, t.size)
    expected = []
    for center in c:
        inside = abs((t - center + p / 2) % p - p / 2) < d / 2
        if inside.sum() >= 12:
            expected.append(float(np.median(1 - y[inside])))
    assert fast_controls.controls(t, y, c, p, d) == expected


def test_study_result_reports_counterexamples():
    from kepler.survey_reports import study_result

    base = dict(recovered=10, review=8, control=0, wrong=0, unmodified=0)
    row = dict(
        valid=32,
        errors=0,
        winner="241",
        totals={"241": base, "97": dict(base, recovered=22, control=1)},
        tests={"97": dict(efficient=True)},
    )
    lines = study_result(row)
    assert "selected 241" in lines[0]
    assert "+120.0%" in lines[1] and "inverted" in lines[1]


def test_release_watch(tmp_path, monkeypatch):
    from kepler.survey_reports import release_rate

    monkeypatch.setattr(s, "ROOT", tmp_path)
    with a.db() as db:
        db.executemany(
            """INSERT INTO auto_queue(tic,sector,state,target,attempted)
          VALUES(?,1,?,'{}',datetime(?,'unixepoch'))""",
            [
                (1, "done", 900),
                (2, "done", 1000),
                (3, "error", 1100),
                (4, "done", 1200),
            ],
        )
        release = dict(at=1000, baseline=7)
        assert "waiting for a full hour" in release_rate(db, release, 1100)
        line = release_rate(db, release, 4600)
        assert "2 successful starts" in line and "target 15/h" in line
        assert "1 successful starts" in release_rate(db, release, 4601)
