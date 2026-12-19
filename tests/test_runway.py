import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from kepler import autonomy as a
from kepler import runway
from kepler import store as s


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "ROOT", tmp_path)
    a.put(enabled=True)
    a.enqueue(
        dict(
            sector=9,
            targets=[
                dict(tic=i, pc=None, known=[], priority=i == 9) for i in range(1, 10)
            ],
        )
    )


def test_concurrent_pacing_and_priority(home):
    a.put(runway=dict(next=0, until=time.time() + 86400, seconds=120))
    with ThreadPoolExecutor(8) as pool:
        claims = list(pool.map(lambda _: a.claim(), range(8)))
    assert [c[0] for c in claims if c] == [9]
    assert not a.claim()
    plan = a.get("runway")
    a.put(runway=dict(plan, until=0))
    assert a.claim()[0] == 1


def test_recalculate_preserves_slot(home, monkeypatch):
    monkeypatch.setattr(
        a, "storage_status", lambda: dict(disk_headroom_gib=20, growth_headroom_gib=16)
    )
    r = runway.configure(start=True)
    assert r["budget"] == 9 and r["seconds"] == 67200
    a.claim()
    next_slot = a.get("runway")["next"]
    assert runway.configure()["next"] == next_slot


def test_exclude_known_duplicates_and_select_pairs(home):
    def manifest(n):
        return "\n".join(
            f"tess1234567890123-s{n:04d}-{tic:016d}-1234-s_lc.fits"
            for tic in [1, 10, 11]
        )

    rows = runway.candidates(a.reader(), {n: manifest(n) for n in [9, 10]}, {11}, 12)
    assert sorted((n, t["tic"]) for n, t in rows) == [(9, 10), (10, 1), (10, 10)]


def test_new_flag_prioritized_without_touching_claimed_work(home):
    with a.db() as db:
        db.execute("""INSERT INTO auto_queue(tic,sector,target,state,result)
            VALUES(7,8,'{}','done','{"review":true}')""")
        db.execute("""INSERT INTO auto_queue(tic,sector,target,state)
            VALUES(7,6,'{}','running')""")
        runway.prioritize(db)
        assert (
            db.execute(
                "SELECT target FROM auto_queue WHERE state='running'"
            ).fetchone()[0]
            == "{}"
        )
    assert a.claim()[0] == 7
