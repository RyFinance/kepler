import json

import numpy as np
import pytest

from kepler import autonomy as a
from kepler import calibration as c
from kepler import instances, split_review
from kepler import store as s


@pytest.fixture
def survey(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "ROOT", tmp_path)
    a.put(enabled=True)
    c.configure(True)
    with a.db() as db:
        instances.initialize(db)
        db.execute("INSERT INTO search_instances(id,band) VALUES(1,'All periods')")
        split_review.initialize(db)
        db.executemany(
            """INSERT INTO auto_queue(sector,tic,state,target,result)
           VALUES(5,?,'done','{"known":[]}',?)""",
            [
                (i, json.dumps(dict(stellar_period=1.0, transit=str(i))))
                for i in range(1, 180)
            ],
        )


def trial(row, windows=c.WINDOWS):
    tic, n, _, run = row
    return dict(
        tic=tic,
        sector=n,
        run=run,
        scores={
            str(w): dict(recovered=w == 97, review=w == 97, control=False, wrong=False)
            for w in windows
        },
    )


def test_gate():
    data = [trial((i, 1, 1, "r")) for i in range(c.VALIDATE)]
    assert c.compare(data, 241, 97, 1)["passed"]
    for key in ("wrong", "control"):
        data[0]["scores"]["97"][key] = True
        assert not c.compare(data, 241, 97, 1)["passed"]
        data[0]["scores"]["97"][key] = False
    assert not c.compare(data[:-1] + [data[0]], 241, 97, 1)["passed"]
    for r in data[4:]:
        r["scores"]["97"]["recovered"] = False
        r["scores"]["97"]["review"] = False
    decision = c.compare(data, 241, 97, 1)
    assert decision["p"] == 0.0625 and not decision["passed"]


def test_freeze_and_promote(survey):
    with a.db() as db:
        rows = c.target_rows(db)[:88]
        cycle = c.begin(db, rows)
        with pytest.raises(ValueError):
            c.record(db, cycle, trial(rows[-1]))
        for row in rows[:24]:
            c.record(db, cycle, trial(row))
    with a.db() as db:
        assert c.next_trial(db)[2] == (241, 97)
        assert c.incumbent(db) == 241
        for row in rows[24:]:
            c.record(db, cycle, trial(row, (241, 97)))
        assert c.incumbent(db) == 97
        assert "promoted" in c.summary(db)[1]
        assert c.next_trial(db)[1][0] not in {r[0] for r in rows}
        assert db.execute("SELECT count(*) FROM split_reviews").fetchone() == (0,)
        assert db.execute(
            "SELECT count(*) FROM auto_queue WHERE json_extract(result,'$.review')"
        ).fetchone() == (0,)


def test_missing_data_keeps_incumbent(survey):
    with a.db() as db:
        rows = c.target_rows(db)[:88]
        cycle = c.begin(db, rows)
        for i, row in enumerate(rows[:24]):
            item = trial(row)
            if i == 5:
                item["error"] = "missing"
            c.record(db, cycle, item)
        assert c.incumbent(db) == 241
        assert "incomplete" in c.summary(db)[1]
        assert db.execute("SELECT count(*) FROM calibration_trials").fetchone() == (24,)


def test_idle_limits_and_claims(survey, monkeypatch):
    monkeypatch.setattr(c, "run_trial", trial)
    c.configure(False)
    assert not c.idle(1, 6)
    c.configure(True)
    with instances.lock("calibration"):
        assert not c.idle(1, 6)
    with a.db() as db:
        tic = c.next_trial(db)[1][0]
    with instances.lock(f"claims/tic-{tic}"):
        assert not c.idle(1, 6)
    assert c.idle(1, 6)
    assert not c.idle(1, 6)
    with a.db() as db:
        assert db.execute(
            "SELECT count(result) FROM calibration_trials"
        ).fetchone() == (1,)
        assert db.execute(
            "SELECT target,completed FROM search_instances"
        ).fetchone() == (None, 0)
        assert "1/24" in c.summary(db)[1]


def test_real_supplement_is_separate(survey, monkeypatch):
    monkeypatch.setattr(c.vetting, "curve", lambda *_: ())
    monkeypatch.setattr(
        c.vetting,
        "split_fit",
        lambda *args, window: dict(fit=dict(period_d=2), width=window),
    )
    monkeypatch.setattr(c.deep_review, "classify", lambda *args, **kw: "recheck")
    c.supplement(1, 5, "1", 1.0)
    with a.db() as db:
        assert not db.execute("SELECT * FROM calibration_rechecks").fetchall()
        db.execute(
            "INSERT INTO calibration_rounds VALUES(1,?,241,97,'promoted',NULL,0)",
            (c.VERSION,),
        )
    c.supplement(1, 5, "1", 1.0)
    c.configure(False)
    c.supplement(2, 5, "2", 1.0)
    with a.db() as db:
        assert db.execute("SELECT tic,window FROM calibration_rechecks").fetchall() == [
            (1, 97)
        ]
        assert not db.execute("SELECT * FROM split_reviews").fetchall()


def test_injections_reproducible_and_isolated(monkeypatch):
    t = np.arange(0, 26, 1 / 720)
    y = np.random.default_rng(42).normal(1, 0.001, len(t))
    original = y.copy()
    monkeypatch.setattr(c.vetting, "curve", lambda *_: (t, y, {}, {"sha256": "test"}))
    row = (45, 10, 1.8, "r")
    first = c.run_trial(row, (241,))
    assert first == c.run_trial(row, (241,))
    assert first["scores"]["241"]["recovered"]
    assert not first["scores"]["241"]["control"]
    np.testing.assert_array_equal(y, original)


def test_biweight_robust_and_gap_safe():
    trend = c.vetting.biweight_trend
    y = np.ones(196)
    y[98] = 30
    np.testing.assert_allclose(trend(y), 1)
    with pytest.raises(ValueError):
        trend(y, 96)
    t = np.arange(0.0, 1.0, 1 / 720)
    y = 1 + 0.001 * np.sin(40 * t)
    first = c.vetting.prepare(t, y, window="biweight97")[1]
    both = c.vetting.prepare(np.r_[t, t + 2], np.r_[y, 10 * y], window="biweight97")[1]
    np.testing.assert_allclose(first, both[: len(first)], atol=1e-10)


def test_paired_audit_counts_discordant_stars():

    examples = [trial((i, 1, 1, "r")) for i in range(6)]
    assert c.paired(examples, 97) == dict(wins=6, losses=0, p=0.03125)
    assert c.paired(examples, 241) == dict(wins=0, losses=0, p=1)
