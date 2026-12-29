import json

import pytest

from kepler import autonomy as a
from kepler import calibration, deep_review, recycle, split_review
from kepler import store as s


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "ROOT", tmp_path)
    a.put(enabled=True, recycle_enabled=True)
    monkeypatch.setattr(a, "pace", lambda: (2, None))
    monkeypatch.setattr(a, "storage_status", lambda: dict(storage_limit=False))
    file = tmp_path / "input"
    file.write_bytes(b"TESS observation")
    digest = s.sha(file)
    path = tmp_path / digest
    file.rename(path)
    path.chmod(0o444)
    rec = dict(
        sha256=digest,
        source=recycle.PREFIX
        + "s0005/0000/0000/0000/0012/tess1234567890123-s0005-0000000000000012-0001-s_lc.fits",
        role="lc",
    )
    ds = s.register("tic-12-s5", "star", [rec])
    with a.db() as db:
        for mod in (deep_review, split_review, calibration, recycle):
            mod.initialize(db)
        for rid in ("fit", "flare"):
            output = tmp_path / (rid + ".json.gz")
            output.write_bytes(b"compact")
            db.execute(
                "INSERT INTO records VALUES(?,'run','',?)",
                (
                    rid,
                    json.dumps(
                        dict(dataset=ds["id"], compact_plots=True, sha256=s.sha(output))
                    ),
                ),
            )
        db.execute("""INSERT INTO auto_queue(seq,tic,sector,state,target,attempted,result)
            VALUES(1,12,5,'done','{"known":[]}',datetime('now','-2 hours'),
            '{"transit":"fit","stellar":"flare","review":false,"bursts":0}')""")
        for lo in (0.3, 1):
            db.execute(
                "INSERT INTO split_reviews VALUES('fit',?,12,5,0,1,'weak','{}')", (lo,)
            )
    return path, rec


def test_restore_original_and_keep_results(sample, monkeypatch):
    from kepler import compact

    compressed = []
    monkeypatch.setattr(compact, "on_download", compressed.append)
    path, rec = sample
    assert recycle.batch() == len(b"TESS observation") and not path.exists()
    assert not recycle.batch()
    assert (
        json.loads(a.reader().execute("SELECT result FROM auto_queue").fetchone()[0])[
            "transit"
        ]
        == "fit"
    )
    monkeypatch.setattr(s, "acquire", lambda *args: dict(sha256="0" * 64))
    with pytest.raises(ValueError, match="Archive changed"):
        s.dataset("tic-12-s5")

    def download(role, url):
        assert role == "lc" and url == rec["source"]
        path.write_bytes(b"TESS observation")
        return rec

    monkeypatch.setattr(s, "acquire", download)
    assert s.dataset("tic-12-s5")["files"] == [rec]
    assert s.sha(path) == rec["sha256"]
    assert compressed == [rec]


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE auto_queue SET result=json_set(result,'$.review',1)",
        "UPDATE auto_queue SET result=json_set(result,'$.bursts',1)",
        "UPDATE split_reviews SET state='caution'",
        "INSERT INTO auto_queue(tic,sector,target) VALUES(12,6,'{}')",
        "INSERT INTO tasks(job,idx,run) VALUES('manual',0,'fit')",
        "INSERT INTO calibration_trials VALUES(12,1,'development','[]',NULL)",
        "UPDATE auto_settings SET value='false' WHERE key='enabled'",
        "UPDATE auto_settings SET value='false' WHERE key='recycle_enabled'",
    ],
)
def test_keeps_protected(sample, sql):
    with a.db() as db:
        db.execute(sql)
    assert not recycle.batch()
    assert sample[0].exists()


def test_future_reopens_before_analysis(sample, monkeypatch):
    path, rec = sample
    a.put(cold_future=True)
    with a.db() as db:
        db.execute("""INSERT INTO auto_queue(tic,sector,target) VALUES(12,6,
            '{"tic":12,"batch":"new","known":[],"priority":false}')""")
    assert recycle.batch() and not path.exists()

    def download(*args):
        path.write_bytes(b"TESS observation")
        path.chmod(0o444)
        return rec

    monkeypatch.setattr(s, "acquire", download)
    recycle.reactivate(12)
    assert s.blob(rec) == path
    assert not recycle.batch()
    with a.db() as db:
        assert db.execute(
            "select json_extract(result,'$.recycled') from auto_queue where seq=1"
        ).fetchone() == (None,)


def test_stale_eligibility_and_missing_output(sample):
    with a.db() as db:
        row = recycle.eligible(db, 1)[0]
        db.execute("UPDATE split_reviews SET state='caution'")
    assert recycle.release(row) == 0
    with a.db() as db:
        db.execute("UPDATE split_reviews SET state='weak'")
    (s.ROOT / "fit.json.gz").unlink()
    assert recycle.batch() == 0
    assert sample[0].exists()


def test_continuous_without_disk_pressure(sample, monkeypatch):
    from kepler import cycle

    monkeypatch.setattr(
        a,
        "storage_status",
        lambda: {"disk_headroom_gib": 50, "growth_headroom_gib": 50},
    )
    assert cycle.active()
    assert recycle.batch(1) > 0
    cycle.stats()
    assert a.get("cleanup_stats")["released"] > 0


def test_ready_lane_skips_replay(sample):
    with a.db() as db:
        db.execute(
            "UPDATE records SET data=json_set(data,'$.compact_plots',0) WHERE id='fit'"
        )
    assert not recycle.batch(ready=True)
    with a.db() as db:
        db.execute(
            "UPDATE records SET data=json_set(data,'$.compact_plots',1) WHERE id='fit'"
        )
    assert recycle.batch(ready=True) > 0


def test_backpressure_only_if_growing_near_floor(sample, monkeypatch):
    import time

    with a.db() as db:
        for i in range(3):
            db.execute(
                "INSERT INTO auto_queue(tic,sector,target,state) VALUES(?,2,'{}','running')",
                (i,),
            )
    state = dict(download_wait="", disk_headroom_gib=0.6, growth_headroom_gib=2)
    monkeypatch.setattr(a, "storage_status", lambda: state)
    a.put(cleanup_stats=dict(at=time.time(), net=0.1))
    assert a.rest_downloads()
    state["disk_headroom_gib"] = 3
    assert not a.rest_downloads()
    state["disk_headroom_gib"] = 0.6
    a.put(cleanup_stats=dict(at=time.time(), net=-0.2))
    assert not a.rest_downloads()


def test_concurrent_restores_share_one_download(sample, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    path, rec = sample
    assert recycle.batch() > 0
    calls = []
    started = threading.Event()
    release = threading.Event()

    def download(role, url):
        calls.append(url)
        started.set()
        assert release.wait(5)
        path.write_bytes(b"TESS observation")
        return rec

    monkeypatch.setattr(s, "acquire", download)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(recycle.restore, rec)
        assert started.wait(5)
        second = pool.submit(recycle.restore, rec)
        try:
            with pytest.raises(TimeoutError):
                second.result(timeout=0.1)
        finally:
            release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert calls == [rec["source"]]
    assert s.blob(rec) == path


def test_catchup_skips_missing_and_respects_reserve(sample, monkeypatch):
    from kepler import compact

    path, rec = sample
    with a.db() as db:
        db.execute(
            "INSERT INTO recycled_curves(digest,tic,sector,source,bytes,restored) VALUES(?,12,5,?,16,unixepoch())",
            (rec["sha256"], rec["source"]),
        )
    monkeypatch.setattr(compact.sys, "platform", "darwin")
    monkeypatch.setattr(
        compact.shutil, "disk_usage", lambda p: type("Usage", (), {"free": 1})()
    )
    assert compact.catch_up()["checked"] == 0
    path.unlink()
    assert compact.compress(path, rec["sha256"]) == 0
    assert compact.catch_up()["errors"] == 0


def test_recent_stops_and_skips_no_gain(sample, monkeypatch):
    from kepler import compact

    path, rec = sample
    monkeypatch.setattr(compact.sys, "platform", "darwin")
    monkeypatch.setattr(a, "storage_status", lambda: dict(disk_headroom_gib=0.4))
    monkeypatch.setattr(
        compact.shutil,
        "disk_usage",
        lambda p: type("Usage", (), {"free": int(10.5 * a.GIB)})(),
    )
    monkeypatch.setattr(compact, "compress", lambda *args: 0)
    monkeypatch.setattr(a, "pace", lambda: (0, "memory pressure"))
    assert compact.recent() is None
    monkeypatch.setattr(a, "pace", lambda: (6, None))
    assert compact.recent()["checked"] == 1
    assert a.get("compression_no_gain") == [rec["sha256"]]
    assert compact.recent()["checked"] == 0
    assert s.sha(path) == rec["sha256"]


@pytest.mark.parametrize(
    "mode", ["negative", "weak", "signal", "flag", "paused", "corrupt"]
)
def test_cache_sweep(sample, mode, monkeypatch):
    from kepler import instances, triage

    path, rec = sample
    a.put(cache_sweep=True, downloads_paused=mode != "paused")
    with a.db() as db:
        instances.initialize(db)
        db.executescript("""
        CREATE TABLE expert_cases(tic,state);
        CREATE TABLE rd_star(tic,family,num);
        CREATE TABLE rd_round(family,num,decision);
        UPDATE auto_queue SET result=json_set(result,'$.score',4,'$.reasons',json('["weak"]'));
        """)
        db.execute(
            "UPDATE records SET data=json_set(data,'$.manifest',json(?)) WHERE kind='run'",
            (json.dumps([rec]),),
        )
        if mode in ("weak", "signal"):
            db.execute("UPDATE split_reviews SET state='caution'")
        if mode == "flag":
            db.execute("UPDATE auto_queue SET result=json_set(result,'$.review',1)")
    triage.plan()
    calls = []

    def check(*args):
        calls.append(args)
        return mode == "weak", "test"

    monkeypatch.setattr(triage, "check", check)
    if mode == "corrupt":
        path.chmod(0o644)
        path.write_bytes(b"bad")
        path.chmod(0o444)
    triage.step(1)
    triage.step(2)
    assert len(calls) == int(mode in ("weak", "signal"))
    assert path.exists() == (mode not in ("weak", "negative"))
    assert (
        bool(a.reader().execute("SELECT 1 FROM recycled_curves").fetchone())
        != path.exists()
    )
    assert (s.ROOT / "fit.json.gz").exists()


def test_sweep_signal():
    import numpy as np

    from kepler import triage

    t = np.arange(0, 13, 2 / 1440)
    f = np.random.default_rng(5).normal(1, 0.001, len(t))
    f[(t % 2.1) < 0.09] -= 0.008
    fit = triage.alternate(t, f, np.full(len(t), 0.001))
    assert fit["score"] > 7 and abs(fit["period_d"] - 2.1) < 0.02


@pytest.mark.parametrize("signal", ["none", "weak", "survives", "flag", "insufficient"])
def test_stream_reviewer(sample, monkeypatch, signal):
    from kepler import instances, triage

    path, rec = sample
    a.put(cache_sweep=True, stream_pipeline=True, downloads_paused=False)
    with a.db() as db:
        instances.initialize(db)
        db.executescript("""
        CREATE TABLE expert_cases(tic,state);
        CREATE TABLE rd_star(tic,family,num);
        CREATE TABLE rd_round(family,num,decision);
        DELETE FROM split_reviews;
        UPDATE auto_queue SET result=json_set(result,'$.score',4,'$.reasons',json('["weak"]'));
        INSERT INTO auto_queue(seq,tic,sector,state,target) VALUES(2,12,6,'running','{"known":[]}');
        """)
        db.execute(
            "UPDATE records SET data=json_set(data,'$.manifest',json(?)) WHERE kind='run'",
            (json.dumps([rec]),),
        )
        quick = dict(
            adequate=signal != "insufficient",
            state="Weak at fixed times",
            covered=5,
            controls=100,
        )
        db.execute(
            """UPDATE auto_queue SET result=json_set(result,'$.quick_check',json(?),'$.dips',?,'$.review',?) WHERE seq=1""",
            (
                json.dumps(quick),
                1 if signal in ("none", "insufficient") else 4,
                int(signal == "flag"),
            ),
        )
    triage.plan()
    with a.db() as db:
        db.execute("UPDATE cache_sweep SET tier='live'")
    assert not triage.step(10) and path.exists()
    with a.db() as db:
        db.execute("UPDATE auto_queue SET state='waiting' WHERE seq=2")
    calls = []

    def check(*args):
        calls.append(args)
        return signal == "weak", "strict test"

    monkeypatch.setattr(triage, "check", check)
    assert triage.step(11)
    assert len(calls) == int(signal in ("weak", "survives", "insufficient"))
    assert path.exists() == (signal not in ("none", "weak"))
    assert not triage.step(12)


@pytest.mark.parametrize("sector", [5, 6, None])
def test_study_uses_only_its_sector(sample, monkeypatch, sector):
    from kepler import instances, pipeline, triage

    path, rec = sample
    a.put(cache_sweep=True, stream_pipeline=True, downloads_paused=False)
    with a.db() as db:
        instances.initialize(db)
        db.executescript("""
        CREATE TABLE expert_cases(tic,state);
        CREATE TABLE rd_star(tic,family,num,data);
        CREATE TABLE rd_round(family,num,decision);
        INSERT INTO rd_round VALUES('fast',1,NULL);
        DELETE FROM split_reviews;
        UPDATE auto_queue SET result=json_set(result,'$.score',4,'$.reasons',json('["weak"]'),'$.quick_check',json('{"adequate":true}'));
        """)
        db.execute(
            "INSERT INTO rd_star VALUES(12,'fast',1,?)",
            (
                json.dumps(
                    dict(sector=sector, run="fit" if sector == 5 else "different")
                ),
            ),
        )
        db.execute(
            "UPDATE records SET data=json_set(data,'$.manifest',json(?)) WHERE kind='run'",
            (json.dumps([rec]),),
        )
    triage.plan()
    monkeypatch.setattr(triage, "check", lambda *args: (True, "test"))
    assert triage.step(3, only=1)
    assert path.exists() == (sector != 6)
    with a.db() as db:
        assert not pipeline.release_studies(db)
        db.execute("UPDATE rd_round SET decision='{}'")
        assert pipeline.release_studies(db) == int(sector == 5)
    if sector == 5:
        assert triage.step(1)
        assert not path.exists()


def test_cached_strict_is_bound_to_source(monkeypatch):
    from kepler import triage

    monkeypatch.setattr(triage, "check", lambda *args: (False, "recomputed"))
    row = dict(
        strict_check=dict(
            tic=1,
            sector=2,
            sha256="abc",
            detail=json.dumps(dict(score=5, events_sampled=4, depth=0.001)),
        )
    )
    assert triage.verdict(row, None, 1, 2, "abc")[0]
    for args in [(1, 3, "abc"), (2, 2, "abc"), (1, 2, "different")]:
        assert triage.verdict(row, None, *args) == (False, "recomputed")
    row["strict_check"]["detail"] = "identity or coverage"
    assert not triage.verdict(row, None, 1, 2, "abc")[0]


@pytest.mark.parametrize("result", ["reject", "uncertain", "corrupt"])
def test_reconsider_packed_source(sample, monkeypatch, result):
    from kepler import instances, lcpack, triage

    path, rec = sample
    a.put(cache_sweep=True, stream_pipeline=True, downloads_paused=False)
    with a.db() as db:
        instances.initialize(db)
        db.executescript("""
        CREATE TABLE expert_cases(tic,state);
        CREATE TABLE rd_star(tic,family,num);
        CREATE TABLE rd_round(family,num,decision);
        DELETE FROM split_reviews;
        UPDATE auto_queue SET result=json_set(result,'$.score',4,'$.reasons',json('["weak"]'),'$.quick_check',json('{"adequate":true}'));
        """)
        db.execute(
            "UPDATE records SET data=json_set(data,'$.manifest',json(?)) WHERE kind='run'",
            (json.dumps([rec]),),
        )
    triage.plan()
    archive = lcpack.archive(rec["sha256"])
    archive.parent.mkdir(parents=True)
    archive.write_bytes(b"packed test input")
    archive.chmod(0o444)
    path.unlink()

    def unpack(digest):
        assert digest == rec["sha256"]
        if result == "corrupt":
            raise ValueError("damaged input")
        return s.ROOT / "temporary"

    monkeypatch.setattr(lcpack, "open_local", unpack)
    monkeypatch.setattr(
        triage, "check", lambda *args: (result == "reject", "strict test")
    )
    assert triage.step(10)
    assert archive.exists() == (result != "reject")
    assert bool(a.reader().execute("select 1 from recycled_curves").fetchone()) == (
        result == "reject"
    )


@pytest.mark.parametrize(
    "block",
    ["disabled", "flag", "study", "recent", "pause", "excursion", "none", "disk", "ample", "full"],
)
def test_cold_cache(sample, monkeypatch, block):
    from kepler import cold_cache, stellar_checks, triage

    path, rec = sample
    a.put(
        cache_sweep=True,
        stream_pipeline=True,
        downloads_paused=block == "pause",
        cold_unflagged=block != "disabled",
    )
    with a.db() as db:
        stellar_checks.initialize(db)
        db.executescript("""
        CREATE TABLE expert_cases(tic,state);
        CREATE TABLE rd_star(tic,family,num,data);
        CREATE TABLE rd_round(family,num,decision);
        DELETE FROM split_reviews;
        UPDATE auto_queue SET result=json_set(result,'$.score',4,'$.reasons',json('["weak"]'),'$.strict_check',json('{}'));
        """)
        db.execute(
            "UPDATE records SET data=json_set(data,'$.manifest',json(?)) WHERE kind='run'",
            (json.dumps([rec]),),
        )
        if block != "recent":
            db.execute("UPDATE auto_queue SET attempted=datetime('now','-2 days')")
        if block == "flag":
            db.execute("UPDATE auto_queue SET result=json_set(result,'$.review',1)")
        if block == "study":
            db.executescript(
                "INSERT INTO rd_star VALUES(12,1,1,'{}'); INSERT INTO rd_round VALUES(1,1,NULL);"
            )
        db.execute(
            "INSERT INTO stellar_anomalies(seq,evidence) VALUES(1,?)",
            (json.dumps(dict(excursions={"dip": 1} if block == "excursion" else {})),),
        )
    triage.plan()
    with a.db() as db:
        db.execute(
            "UPDATE cache_sweep SET tier='strict',outcome='kept',detail='original'"
        )
    monkeypatch.setattr(
        a,
        "storage_status",
        lambda: dict(
            growth_headroom_gib=3 if block in ("disk", "ample") else 0.3,
            disk_headroom_gib={"disk": -0.2, "full": -14}.get(block, 2),
            reserve_gib=15,
        ),
    )
    cold_cache.step()
    assert path.exists() == (block not in ("none", "disk"))
    assert a.reader().execute("SELECT detail FROM cache_sweep").fetchone() == (
        "original",
    )
