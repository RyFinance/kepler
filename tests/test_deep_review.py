import asyncio
import json

import pytest

from kepler import autonomy as a
from kepler import deep_review as d
from kepler import store as s
from kepler import survey_reports as reports


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "ROOT", tmp_path)
    monkeypatch.setattr(a, "pace", lambda: (0, None))
    monkeypatch.setattr(a, "storage_limit", lambda: False)
    a.put(enabled=True)
    with a.db() as db:
        for tic, sectors in [
            (20, [98, 99, 101]),
            (42, [1, 31]),
            (61, [102, 103]),
            (82, [105, 106]),
        ]:
            for n in sectors:
                target = dict(known=[] if tic != 82 else [["known", 3]], pc=10)
                data = dict(
                    transit=f"{tic}-{n}",
                    image=dict(pixels=dict(sha256=str(n)), gaia=dict(sha256="abc")),
                )
                db.execute(
                    "INSERT INTO auto_queue(sector,tic,target,result,state) VALUES(?,?,?,?,'done')",
                    (n, tic, s.dumps(target), s.dumps(data)),
                )
    return tmp_path


def result():
    return dict(
        tic=20,
        training=[98, 99],
        ratio=1.6,
        fit=dict(period_d=2.2, duration_h=1.1, score=10, events=7, depth=0.002),
        holdout=dict(
            sector=101,
            state="Repeat to inspect",
            warnings=[],
            depth=0.002,
            residual_depth=0.002,
            field_controls=[{}, {}, {}],
        ),
    )


def test_plan_and_resume(home, monkeypatch):
    with a.db() as db:
        total, jobs = d.queue(db)
        assert total == 10
        assert [v[2]["tic"] for v in jobs[:3]] == [20, 20, 20]
        assert jobs[0][2]["sectors"] == [98, 99] and jobs[0][2]["holdout"] == 101
        assert [v[2]["minimum_days"] for v in jobs[:2]] == [1, 0.3]
        assert sum(v[2]["tic"] == 61 for v in jobs) == 2
    called = []

    async def call(name, **kwargs):
        assert name == "fit_transits"
        called.append(kwargs)
        return result()

    messages = []
    monkeypatch.setattr(a, "notify", messages.append)
    a.put(enabled=False)
    asyncio.run(d.advance(call))
    assert not called
    a.put(enabled=True)
    assert asyncio.run(d.advance(call)) == 9
    assert len(messages) == 1
    with a.db() as db:
        assert len(d.queue(db)[1]) == 9
        assert "TIC 20" in reports.search_log(db, True)
        assert jobs[0] not in d.queue(db)[1]
    monkeypatch.setattr(a, "storage_limit", lambda: True)
    asyncio.run(d.advance(call))
    assert len(called) == 1


def test_failed_job_does_not_block_others(home):
    async def call(*args, **kwargs):
        raise ValueError("fixture error")

    asyncio.run(d.advance(call))
    with a.db() as db:
        _, jobs = d.queue(db)
        assert len(jobs) == 9 and jobs[0][2]["minimum_days"] == 0.3
        assert "fixture error" in reports.search_log(db, True)
        db.execute("UPDATE deep_reviews SET updated=0")
        assert len(d.queue(db)[1]) == 10
        db.execute("UPDATE deep_reviews SET attempts=3")
        assert len(d.queue(db)[1]) == 9


def test_nonfinite_result_is_sanitized(home, monkeypatch):
    async def call(*args, **kwargs):
        r = result()
        r["fit"]["odd_even_z"] = float("nan")
        return r

    monkeypatch.setattr(a, "notify", lambda text: None)
    asyncio.run(d.advance(call))
    with a.db() as db:
        raw = db.execute("SELECT data FROM deep_reviews").fetchone()[0]
        assert "NaN" not in raw and "Infinity" not in raw
        assert json.loads(raw)["fit"]["odd_even_z"] is None


def test_classify():
    r = result()
    assert d.classify(r) == "inspect"
    assert d.classify(result(), [1.1]) == "caution"
    r["ratio"] = 1.01
    assert d.classify(r) == "caution"
    r = result()
    r["holdout"]["warnings"] = ["Comparison timing"]
    assert d.classify(r) == "caution"
    r["holdout"]["state"] = "Insufficient coverage"
    assert d.classify(r) == "inconclusive"
    r["holdout"]["state"] = "Weak at fixed times"
    assert d.classify(r) == "weak"


def test_faint_round_trip_and_same_sector_exclusion(home):
    async def call(name, tic, sector, faint):
        assert name == "inspect_field" and faint
        peak = dict(ra=359.999 if sector % 2 else 0.001, dec=0)
        return dict(faint=dict(pixels=str(sector), gaia="abc", peaks=[peak, peak]))

    asyncio.run(d.advance_fields(call))
    with a.db() as db:
        assert db.execute("select count(*) from faint_checks").fetchone()[0] == 3
        assert len(d.field_summary(db)) == 2
        assert "TIC 20" in d.field_summary(db)[1]
        assert all(tic != 20 for tic, *_ in d.field_queue(db))
        db.execute(
            "UPDATE auto_queue SET result=json_set(result,'$.image.gaia.sha256','changed') WHERE tic=20 AND sector=98"
        )
        assert d.field_queue(db)[0][:2] == (20, 98)
    assert not d.repeated_positions(
        [(1, 2, json.dumps(dict(peaks=[dict(ra=1, dec=1)] * 2)))]
    )


def test_report_timer_preserves_manual_note(home, monkeypatch):
    from kepler import mcp_review

    state = dict(
        download_wait="low free space",
        disk_headroom_gib=0.17,
        growth_headroom_gib=2,
        storage_limit=False,
    )
    monkeypatch.setattr(a, "storage_status", lambda: state)
    calls = []

    async def run():
        calls.append(1)

    monkeypatch.setattr(mcp_review, "run", run)
    reports.save_followup("Preserve this evidence")
    reports.run_timer()
    reports.run_timer()
    assert calls == [1, 1]
    with a.db() as db:
        text = db.execute("SELECT body FROM survey_reports").fetchone()[0]
        assert (
            text.count("SURVEY WATCH") == 1
            and "Cached review only" in text
            and "Preserve this evidence" in text
        )
    a.put(enabled=False)
    reports.run_timer()
    assert calls == [1, 1]


def test_priority_and_retry_cooldown(home):
    from kepler import mcp_review as m

    with a.db() as db:
        db.execute(
            """UPDATE auto_queue SET result=json_set(result,'$.depth',0.001,'$.review',tic=82 AND sector=105)"""
        )
        first = m.pending(db)[0]
        count = m.pending(db, count=True)
        assert first[:3] == (82, 105, 106)
    m.defer(f"{first[3]}/{first[4]}", ValueError("bad input"))
    with a.db() as db:
        assert first not in m.pending(db)
        assert m.pending(db, count=True) == count - 1
        db.execute("UPDATE review_delays SET retry=0")
        assert first == m.pending(db)[0]


def test_retry_exhausted_field_keeps_catalog_checkpoint(home, monkeypatch):
    monkeypatch.setattr(a, "active", lambda: True)
    with a.db() as db:
        db.execute("""UPDATE auto_queue SET result=json_object('pixel_attempts',3,
             'pixel_error','503','pending_catalog',json_object('positions',json('[]')),'transit','saved')
             WHERE tic=42 AND sector=1""")
    assert a.overview()["field_failures"] == 1
    a.command("retry")
    assert a.overview()["field_failures"] == 0
    with a.db() as db:
        row = db.execute(
            "select result from auto_queue where tic=42 and sector=1"
        ).fetchone()[0]
        assert json.loads(row) == dict(
            transit="saved", pending_catalog={"positions": []}
        )


def test_parallel_instances_and_report_timer(home, monkeypatch):
    from kepler import instances as workers

    monkeypatch.setattr(a, "notify", lambda text: None)
    one, two = [workers.create("All periods") for _ in range(2)]
    seen = []

    async def intercept(name, **args):
        seen.append(args["tic"])
        if len(seen) == 1:
            assert (await workers.dispatch(intercept, two))[1]
        else:
            with a.db() as db:
                live = workers.rows(db)
                assert [json.loads(row[3])["tic"] for row in live] == [20, 61]
            # Both stars are occupied. A report must skip even the other band.
            assert await d.advance(intercept) == 10
            workers.change(one, "closed")
            workers.change(two, "paused")
        r = result()
        r.update(tic=args["tic"], training=args["sectors"])
        r["holdout"]["sector"] = args["holdout"]
        return r

    asyncio.run(workers.dispatch(intercept, one))
    assert seen == [20, 61]
    with a.db() as db:
        assert len(d.queue(db)[1]) == 8
        assert workers.rows(db) == [
            (
                two,
                "All periods",
                "paused",
                None,
                None,
                "Cooling",
                "TIC 61 · inspect\n1–10 d · test S103",
                1,
            )
        ]
    workers.change(one, "active")
    assert not workers.active(one)
    assert not asyncio.run(workers.dispatch(intercept, two))[1]
    workers.change(two, "active")
    assert workers.active(two)


def test_no_repeat_after_stale_snapshot(home, monkeypatch):
    from kepler import instances as workers

    with a.db() as db:
        snapshot = d.queue(db)
    monkeypatch.setattr(d, "queue", lambda db: snapshot)
    monkeypatch.setattr(a, "notify", lambda text: None)
    calls = []

    async def fit(name, **args):
        calls.append(args["minimum_days"])
        return result()

    asyncio.run(d.advance(fit))
    asyncio.run(workers.dispatch(fit, workers.create("All periods")))
    assert calls == [1, 0.3]


def test_worker_lock_and_band(home, monkeypatch):
    from kepler import instances as workers

    i = workers.create("Short · 0.3–1 d")
    monkeypatch.setattr(a, "notify", lambda text: None)

    async def fit(name, **args):
        assert args["minimum_days"] == 0.3
        return result()

    with workers.lock(f"workers/search-{i}"):
        monkeypatch.setattr(
            workers.subprocess,
            "Popen",
            lambda *args, **kwargs: pytest.fail("second worker"),
        )
        workers.ensure_running()
        assert asyncio.run(workers.dispatch(fit, i))[1]
    assert not workers.busy(f"workers/search-{i}")


def test_viewer_rejects_recycled_pid(home, monkeypatch):
    from kepler import viewers

    (home / "desktop-viewers.json").write_text(
        json.dumps([dict(pid=43, identity="old", name="Research")])
    )
    monkeypatch.setattr(viewers.sys, "platform", "darwin")
    monkeypatch.setattr(viewers, "identities", lambda pids: {43: "other"})
    with pytest.raises(ValueError):
        viewers.control([43], "close")


def test_single_sector_fallback(home, monkeypatch):
    from kepler import instances, split_review, vetting

    with a.db() as db:
        db.execute("DELETE FROM auto_queue WHERE tic!=42 OR sector!=1")
    i = instances.create("Short · 0.3–1 d")

    def fake(tic, n, low, high):
        assert (tic, n, low, high) == (42, 1, 0.3, 1)
        return dict(result(), maximum_days=high)

    monkeypatch.setattr(vetting, "split_search", fake)
    assert asyncio.run(instances.dispatch(None, i)) == (0, True)
    assert asyncio.run(instances.dispatch(None, i)) == (0, False)
    with a.db() as db:
        assert db.execute("SELECT state FROM split_reviews").fetchone() == ("recheck",)
        assert not db.execute("SELECT * FROM deep_reviews").fetchall()
        assert "TIC 42" in split_review.summary(db)[1]
        db.execute(
            "INSERT INTO auto_queue(sector,tic,target,result,state) SELECT 2,tic,target,result,state FROM auto_queue"
        )
        assert split_review.pending(db) == []
        assert len(d.queue(db)[1]) == 2


def test_conflicting_evidence_downgrades_repeat():
    r = result()
    r["holdout"]["depth"] = 0.005
    r["fit"].update(odd_even_z=6, secondary_z=7)
    assert d.classify(r, [2.2 / 3]) == "caution"
    assert len(r["cautions"]) == 4


def test_binary_catalog_and_archive_followup(home, monkeypatch):
    from kepler import binaries, split_review, vetting

    html = """<title>TIC 20 details</title><table><thead>In catalog? Orbital period in days</thead>
    <tr><td><a>1</a></td><td>True</td><td>3</td><td>0.02</td><td>2.202</td><td>0.1</td><td>0.4</td><td>June</td></tr></table>"""
    assert binaries.periods(20, html) == [2.202]
    empty = "<title>TIC 20 details</title> This TESS ID is not in the catalog."
    assert binaries.periods(20, empty) == []
    with pytest.raises(ValueError):
        binaries.periods(21, empty)
    assert binaries.match(1.101, [2.202]) == 2.202
    with pytest.raises(ValueError):
        binaries.periods(22, html)
    monkeypatch.setattr(a, "storage_status", lambda: dict(download_wait=""))
    monkeypatch.setattr(binaries.survey, "snapshot", lambda url: ({}, html))
    with a.db() as db:
        split_review.initialize(db)
        for tic in (20, 61):
            db.execute(
                "INSERT INTO split_reviews VALUES(?,1,?,98,0,1,'recheck',?)",
                (
                    str(tic),
                    tic,
                    json.dumps(dict(result(), tic=tic, instance=1, sha256="first")),
                ),
            )
        binaries.advance(db)
        binaries.apply(db)
        assert db.execute(
            "select state from split_reviews where tic=20"
        ).fetchone() == ("caution",)
        db.execute(
            """INSERT INTO binary_checks VALUES(61,unixepoch(),'{"periods":[]}')"""
        )
    monkeypatch.setattr(
        s,
        "listing",
        lambda kind: [dict(source=f"tesscurl_sector_{n}_lc.sh") for n in (98, 99)],
    )
    monkeypatch.setattr(
        s, "cached_dataset", lambda key: dict(files=[dict(sha256="second")])
    )
    monkeypatch.setattr(s, "dataset", s.cached_dataset)
    called = []

    def check(tic, n, fit, controls):
        called.append((tic, n, fit["period_d"]))
        return dict(state="Repeat to inspect")

    monkeypatch.setattr(vetting, "check", check)
    split_review.follow_one()
    split_review.follow_one()
    assert called == [(61, 99, 2.2)]


def test_training_parity_refit_is_bounded_and_never_alerts(home, monkeypatch):
    messages = []
    monkeypatch.setattr(a, "notify", messages.append)

    async def original(*args, **kw):
        r = result()
        r["fit"].update(period_d=5.3, odd_even_z=12)
        r["training"] = [98, 99]
        return r

    async def doubled(*args, **kw):
        r = result()
        r["fit"].update(period_d=10.6, odd_even_z=0.1)
        r["training"] = [98, 99]
        return r

    with a.db() as db:
        _, jobs = d.queue(db)
    assert asyncio.run(d.run_job(original, jobs[0])) == "caution"
    with a.db() as db:
        total, jobs = d.queue(db)
        assert total == 11
        refit = jobs[-1]
        assert refit[1].startswith("double/v1/")
        assert refit[2]["minimum_days"] == pytest.approx(10.494)
        assert refit[2]["maximum_days"] == pytest.approx(10.706)
        assert refit[2]["holdout"] == 101
    assert asyncio.run(d.run_job(doubled, refit)) == "caution"
    assert not messages
    with a.db() as db:
        assert d.queue(db)[0] == 11
        assert refit not in d.queue(db)[1]
        assert "Double-period match · TIC 20" in reports.search_log(db, True)
        assert "previously tested sector" in reports.search_log(db, True)


def test_old_span_errors_eligible_once(home):
    with a.db() as db:
        _, jobs = d.queue(db)
        key = jobs[0][1]
        msg = "Use non-overlapping sectors spanning up to 125 days. Test distant sectors as holdouts."
        db.execute(
            "INSERT INTO deep_reviews VALUES(?,20,unixepoch(),3,'error',?)",
            (key, json.dumps(dict(error=msg))),
        )
        assert any(job[1] == key and job[0] == 3 for job in d.queue(db)[1])
        db.execute(
            "UPDATE deep_reviews SET data=?",
            (json.dumps(dict(error=msg.replace("125", "150"))),),
        )
        assert all(job[1] != key for job in d.queue(db)[1])


def test_queue_slice_rechecks_stale_claims(home, monkeypatch):
    from kepler import instances

    ident = instances.create("All periods")
    with a.db() as db:
        _, jobs = d.queue(db)
        db.execute(
            "INSERT INTO deep_reviews VALUES(?,20,0,1,'weak','{}')", (jobs[0][1],)
        )
    seen = []

    async def work(call, job, identifier):
        seen.append(job[1])
        return "weak"

    monkeypatch.setattr(d, "run_job", work)
    snapshot = jobs.copy()
    _, worked = asyncio.run(instances.dispatch(None, ident, snapshot=snapshot))
    assert worked and seen == [jobs[1][1]]
    assert snapshot == jobs[2:]


def test_pressure_leases_hold_and_release(home):
    import time

    from kepler import instances as workers

    ids = [workers.create("All periods") for _ in range(7)]
    leases = {}
    a.put(memory_pressure_at=time.time())
    workers.reserve_idle(leases)
    assert set(leases) == set(ids)
    assert all(workers.busy(f"workers/search-{i}") for i in ids)
    a.put(memory_pressure_at=time.time() - 45)
    workers.reserve_idle(leases)
    assert set(leases) == set(ids[5:])
    workers.change(ids[-1], "paused")
    workers.reserve_idle(leases)
    assert set(leases) == {ids[5]}
    a.put(memory_pressure_at=0)
    workers.reserve_idle(leases)
    assert not leases
    assert not any(workers.busy(f"workers/search-{i}") for i in ids)
