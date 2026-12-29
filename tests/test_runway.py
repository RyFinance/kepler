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


def test_concurrent_priority_without_pacing(home):
    a.put(runway=dict(next=time.time() + 600, until=time.time() + 86400, seconds=120))
    assert a.claim()[0] == 9
    with ThreadPoolExecutor(8) as pool:
        claims = list(pool.map(lambda _: a.claim(), range(8)))
    assert sorted(c[0] for c in claims) == list(range(1, 9))
    assert not a.claim()
    runway.configure()
    assert a.get("runway") is None


def test_rolling_queue_never_changes_claim_rate(home, monkeypatch):
    from kepler import survey

    with a.db() as db:
        db.execute(
            "UPDATE auto_queue SET state='done',attempted=datetime('now') WHERE tic<6"
        )
        assert runway.capacity(db) == (4, 5, 6000)
    a.put(full_speed_refill=True)
    monkeypatch.setattr(
        s, "listing", lambda *_: [dict(source="tesscurl_sector_4_lc.sh")]
    )
    monkeypatch.setattr(runway, "manifests", lambda sectors: None)
    monkeypatch.setattr(a, "pace", lambda: (2, None))
    monkeypatch.setattr(a, "storage_status", lambda: dict(download_wait=""))
    monkeypatch.setattr(survey, "known", lambda: ({1: []}, [{}, {}]))
    monkeypatch.setattr(runway, "stage", lambda *args, **kw: ("a", 11))
    assert runway.replenish() == 11
    assert runway.replenish() == 0
    assert a.claim() and a.claim()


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


def test_atomic_capacity(home):
    with ThreadPoolExecutor(8) as pool:
        rows = list(pool.map(lambda _: a.claim(3), range(8)))
    assert len([r for r in rows if r]) == 3
    assert a.claim(0) is None
    assert a.claim(4) is not None


def test_storage_admission_guard():
    state = dict(disk_headroom_gib=0.64, growth_headroom_gib=1, download_wait="")
    stable = dict(at=time.time(), minutes=60, outflow=4, net=0.02)
    assert a.scan_limit(state, stable) == 6
    assert a.scan_limit(state, dict(stable, net=0.2)) == 3
    assert a.scan_limit(state, dict(stable, minutes=4)) == 3
    assert a.scan_limit(state, dict(stable, at=time.time() - 200)) == 3
    assert a.scan_limit(dict(state, download_wait="disk"), stable) == 0
    assert a.scan_limit(dict(state, storage_limit=True), stable) == 0
    assert a.scan_limit(dict(state, disk_headroom_gib=2), stable) is None


def test_low_headroom_caps_even_while_shrinking():
    state = dict(disk_headroom_gib=0.35, growth_headroom_gib=1)
    assert a.scan_limit(state, dict(at=time.time(), net=-0.1)) == 1
    assert a.scan_limit(state, {}) == 1


def test_expiring_concurrency_trial():
    plan = dict(start=100, seconds=60, caps=[None, 10, 10, None])
    for t in [0, 99.9, 100, 159.99, 280, 340, 1000]:
        assert a.trial_limit(None, plan, t) is None
    for t in [160, 219, 220, 279.99]:
        assert a.trial_limit(None, plan, t) == 10
        assert a.trial_limit(25, plan, t) == 10
        assert a.trial_limit(3, plan, t) == 3
        assert a.trial_limit(0, plan, t) == 0
    for bad in [
        None,
        {},
        dict(plan, seconds=0),
        dict(plan, caps=[False]),
        dict(plan, caps=[0]),
    ]:
        assert a.trial_limit(None, bad, 100) is None


def test_helper_budget():
    assert a.helper_budget(12, None, 3, "memory pressure", 12) == 0
    assert a.helper_budget(12, 0, 3, None, 12) == 0
    assert a.helper_budget(12, 1, 6, None, 12) == 1
    assert a.helper_budget(12, 7, 3, None, 12) == 1
    assert a.helper_budget(12, None, 6, None, 12) == 2
    assert a.helper_budget(12, None, 3, None, 1) == 3
    assert a.helper_budget(12, None, 3, None, 12) == 12


def test_dont_reorder_backlog_during_cleanup(home, monkeypatch):
    a.put(downloads_paused=True, full_speed_refill=True)
    monkeypatch.setattr(runway, "configure", lambda: pytest.fail("should stay offline"))
    runway.schedule()
