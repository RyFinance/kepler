import json
import sqlite3

import numpy as np

from kepler import centroid


def test_shift_and_sparse_controls():
    t = np.arange(0, 18, 1 / 720)
    fit = dict(period_d=2.0, epoch_bjd_tdb=1.0, duration_h=2.0)
    xy = np.zeros((len(t), 2))
    assert centroid.measure(t, xy, fit)["state"] == "no shift flag"
    xy[abs(t % 2 - 1) < 1 / 24, 1] = 0.002
    result = centroid.measure(t, xy, fit)
    assert result["state"] == "inspect shift"
    assert result["events"] == result["concordant"] == 9
    assert result["shift_pixels"] == 0.002
    assert centroid.measure(t[:3000], xy[:3000], fit)["state"] == "insufficient"
    assert centroid.measure(t, xy, dict(fit, duration_h=10))["state"] == "insufficient"


def test_one_vote_excludes_training_and_invalidates_old_results():
    with sqlite3.connect(":memory:") as db:
        db.executescript("""CREATE TABLE expert_cases(id TEXT,tic INTEGER,spec TEXT,state TEXT);
            CREATE TABLE expert_tasks(id TEXT,role TEXT,data TEXT);
            CREATE TABLE centroid_checks(tic INTEGER,sector INTEGER,signature TEXT,data TEXT);""")
        checks = [
            dict(state="Repeat to inspect", sector=n, sha256=str(n)) for n in (1, 2)
        ]
        for key in ("a", "b"):
            db.execute(
                "insert into expert_cases values(?,55,?,'inspect')",
                (key, json.dumps(dict(train=[1], fit={}))),
            )
            db.execute(
                "insert into expert_tasks values(?,'Timing',?)",
                (key, json.dumps(dict(checks=checks))),
            )
        jobs = list(centroid.pending(db))
        assert len(jobs) == 1 and jobs[0][:3] == (55, 2, "a")
        db.execute(
            "insert into centroid_checks values(55,2,?,?)",
            (jobs[0][3], json.dumps(dict(state="inspect shift", shift_pixels=0.002))),
        )
        assert "1 shifts" in centroid.summary(db)[0]
        db.execute("update expert_cases set state='superseded' where id='a'")
        assert "0 shifts" in centroid.summary(db)[0]


def test_rotation_and_wrap():
    header = dict(
        CTYPE1="RA---TAN",
        CTYPE2="DEC--TAN",
        CTYPE1P="RAWX",
        CTYPE2P="RAWY",
        CDELT1=-0.005,
        CDELT2=0.005,
        CDELT1P=1,
        CDELT2P=1,
        PC1_1=0,
        PC1_2=1,
        PC2_1=-1,
        PC2_2=0,
    )
    np.testing.assert_allclose(
        centroid.orientation(header) @ [0.01, 0.02], [-0.36, -0.18]
    )
    assert centroid.orientation(dict(header, CDELT2P=0)) is None
    assert centroid.orientation(dict(header, CTYPE1="OTHER")) is None
    angles = [dict(angle_deg=x, period_d=1.0) for x in [359, 1, 3]]
    assert centroid.angle_spread(angles) == 4
    assert centroid.angle_spread(angles[:1]) is None
    angles[1]["period_d"] = 2.0
    assert centroid.angle_spread(angles) is None
