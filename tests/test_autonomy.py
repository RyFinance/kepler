import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import numpy as np
import pytest

from kepler import autonomy as a
from kepler import field, local_models, survey
from kepler import store as s


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setattr(s, "ROOT", tmp_path)
    monkeypatch.setattr(a, "GIB", 1024 * 1024)
    monkeypatch.setattr(a, "pace", lambda: (0, None))
    return tmp_path


def test_schedule(home, monkeypatch):
    assert survey.sectors(
        "# Sector 110 targets observed\n3,x\n2,x\n# Sector 111 targets observed\n4,x"
    ) == {110: {2, 3}, 111: {4}}
    plan = dict(
        sector=110, targets=[dict(tic=i, pc=d) for i, d in [(1, None), (2, 21), (3, 9)]]
    )
    assert a.enqueue(plan) == 3
    assert a.enqueue(plan) == 0
    a.enqueue(dict(sector=111, targets=[dict(tic=3, pc=9)]))
    log = []

    def process(n, t, r, save):
        log.append((n, t["tic"]))
        r["transit"] = "test"
        save()
        if len(log) == 1:
            a.command("pause")
            return False
        return True

    monkeypatch.setattr(a, "process", process)
    a.put(enabled=True, refresh_after=1e12)
    with a.exclusive():
        a.tick()
        assert not log
    a.tick()
    assert a.status(True)["entries"][0]["result"]["transit"] == "test"
    a.tick()
    assert len(log) == 1
    a.put(enabled=True)
    a.tick()
    assert log[1:] == [(110, 3), (110, 2), (110, 1), (111, 3)]
    assert a.status()["counts"] == {"done": 4}


def test_repeatable_dips_and_aliases():
    t = np.arange(0, 10, 0.02)
    y = np.ones_like(t)
    y[abs((t + 0.5) % 2 - 1) < 0.022] = 0.99
    r = dict(
        period_d=2,
        epoch_bjd_tdb=0.5,
        duration_h=1.08,
        score=33,
        depth=0.01,
        flags=[],
        table=dict(bjd_tdb=t, observed=y),
    )
    result = a.assess(dict(known=[]), r)
    assert result["dips"] == 5 and not result["reasons"]
    assert a.assess(dict(known=[["Existing", 1]]), r)["matches"] == ["Existing"]
    a.check_variability(result, 0.4)
    assert result["reasons"] and not result["review"]
    r["secondary_z"] = -12
    assert "Strong brightening at opposite phase" in a.vet(r)[0]
    y[t > 2] = 1
    assert a.vet(r)[1] == 1


def test_pixels():
    images = np.zeros((100, 11, 11))
    images[:, 3:6, 3:6] = 2
    images[:, 4, 4] = 10
    images[:50, 8, 8] = 20
    images[:, 1, 8] = 100
    pos, _ = field.peaks(images)
    assert pos == [[4.0, 4.0]]


def test_local_text_and_vision(home, monkeypatch):
    sent = []

    class Service(BaseHTTPRequestHandler):
        def send(self, payload):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def do_GET(self):
            assert self.path == "/v1/models"
            self.send(dict(data=[dict(id="fixture")]))

        def do_POST(self):
            assert self.path == "/v1/chat/completions"
            sent.append(
                json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            )
            self.send(dict(choices=[dict(message=dict(content="review"))]))

    r = dict(
        period_d=1,
        duration_h=1,
        depth=0.01,
        score=11,
        flags=[],
        events_sampled=5,
        odd_even_z=1,
        secondary_z=1,
        table=dict(phase=[0, 0.1], observed=[0.99, 1]),
    )
    monkeypatch.setattr(a.lab, "load", lambda rid: dict(engine="transit", result=r))
    with HTTPServer(("127.0.0.1", 0), Service) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for role in local_models.ROLES:
                local_models.configure(role, server.server_port, "fixture")
                assert local_models.run(role, "example")["advice"] == "review"
        finally:
            server.shutdown()
            thread.join()
    assert isinstance(sent[0]["messages"][0]["content"], str)
    assert sent[1]["messages"][0]["content"][1]["image_url"]["url"].startswith(
        "data:image/png;base64,"
    )


def test_full_survey_followup_and_resume(home, monkeypatch):
    monkeypatch.setattr(s, "dataset", lambda key: dict(id=key))
    calls = []

    def calculate(engine, key, params, question, *, survey_result):
        calls.append((engine, params))
        return dict(id=str(len(calls)))

    t = np.arange(0, 10, 0.002)
    y = np.ones_like(t)
    y[abs((t + 0.5) % 2 - 1) < 0.04] = 0.99
    r = dict(
        period_d=2,
        epoch_bjd_tdb=0.5,
        duration_h=1.92,
        score=33,
        depth=0.01,
        flags=[],
        table=dict(bjd_tdb=t, observed=y),
    )
    monkeypatch.setattr(a.lab, "run", calculate)
    monkeypatch.setattr(
        a.lab,
        "load",
        lambda rid: dict(
            result=r if rid in ("1", "2") else dict(period_d=0.8, events=[])
        ),
    )
    monkeypatch.setattr(field, "inspect", lambda ds: dict(peaks=[dict(unmatched=True)]))
    a.put(enabled=True)
    target = dict(tic=34, field=True, known=[])
    result = {}
    for _ in range(2):
        assert a.process(109, target, result, lambda: None)
        assert result["review"] and result["unmatched"] == 1
    assert calls == [
        ("transit", dict(window=1.2)),
        ("transit", dict(window=0.7)),
        ("flare", {}),
    ]


def test_survey_limit(home, monkeypatch):
    a.enqueue(dict(sector=1, targets=[dict(tic=1, pc=2)]))
    a.put(enabled=True)
    monkeypatch.setattr(a, "pace", lambda: (0, "low battery"))
    a.tick()
    assert a.status()["counts"] == dict(waiting=1)
    assert "low battery" in a.status()["message"]


def test_alert_once(home, monkeypatch):
    sent = []
    monkeypatch.setattr(a.sys, "platform", "darwin")
    monkeypatch.setattr(a.subprocess, "run", lambda *args, **kwargs: sent.append(args))
    for _ in range(2):
        a.alert(1, 109, dict(tic=7), dict(review=True, unmatched=0))
    assert len(sent) == 1 and "TIC 7" in a.get("latest-alert")


def test_energy_guard(monkeypatch):
    monkeypatch.setattr(a.sys, "platform", "darwin")
    monkeypatch.setattr(
        a.subprocess, "check_output", lambda *args, **kwargs: "Battery Power 24%"
    )
    assert a.pace()[1] == "low battery"


def test_all_fields_backfill(home, monkeypatch):
    from kepler import field_worker as worker

    a.enqueue(dict(sector=109, targets=[dict(tic=i, pc=i) for i in range(1, 8)]))
    with a.db() as c:
        c.execute("""UPDATE auto_queue SET state='done',result='{"transit":"kept"}' """)
    monkeypatch.setattr(s, "dataset", lambda key: key)
    paths = []

    def inspect(key, path):
        paths.append(path)
        path.write_bytes(b"pixels")
        return dict(peaks=[])

    monkeypatch.setattr(field, "inspect", inspect)
    for i in range(1, 8):
        row = worker.next_field()
        assert row[2] == i
        worker.step(row)
    assert not worker.next_field()
    assert all(not p.exists() for p in paths)
    assert all(t["result"]["transit"] == "kept" for t in a.status(True)["entries"])


def test_sector_holdout():
    from kepler import recurrence

    t = np.arange(0, 12, 0.002)
    y = np.ones_like(t)
    fit = dict(period_d=2, epoch_bjd_tdb=21, duration_h=1.92, depth=0.01)
    y[abs(t % 2 - 1) < 0.04] = 0.99
    measured = recurrence.check(t, y, fit)
    assert measured["state"] == "Repeat to inspect"
    assert measured["covered"] == 6
    assert recurrence.check(t, np.ones_like(t), fit)["state"] == "Weak at fixed times"
    valid = abs(t % 2 - 1) > 0.1
    assert recurrence.check(t[valid], y[valid], fit)["state"] == "Insufficient coverage"


def test_oversized_window_has_no_phase_controls():
    from kepler import recurrence

    fit = dict(period_d=0.6, duration_h=4.8, epoch_bjd_tdb=2)
    result = recurrence.check(np.arange(100), np.ones(100), fit)
    assert result["controls"] == 0 and result["higher"] is None
    assert result["state"] == "Too broad for phase controls"


def test_survey_storage_limit(home, monkeypatch):
    from types import SimpleNamespace

    a.put(baseline=123)
    disk = SimpleNamespace(free=10 * a.GIB + 128 * 1024**2)
    monkeypatch.setattr(a.shutil, "disk_usage", lambda path: disk)
    monkeypatch.setattr(a, "usage", lambda: 123 + 3.5 * a.GIB - 1)
    assert not a.storage_limit()
    disk.free -= 1
    assert a.storage_limit()
    disk.free += 1
    monkeypatch.setattr(a, "usage", lambda: 123 + 3.5 * a.GIB)
    assert a.storage_limit()


def test_catalog_retry_reuses_stack(home, monkeypatch):
    from kepler import field_worker as worker

    a.enqueue(dict(sector=7, targets=[dict(tic=22, pc=8)]))
    with a.db() as db:
        db.execute("UPDATE auto_queue SET state='done'")
    calls = []
    prepared = dict(stack=[[2]], positions=[[0, 0]])

    def unavailable(*args):
        calls.append(True)
        raise field.CatalogUnavailable(prepared, OSError("503"))

    monkeypatch.setattr(s, "dataset", lambda key: {})
    monkeypatch.setattr(field, "inspect", unavailable)
    worker.step(worker.next_field())
    assert worker.next_field() is None
    with a.db() as db:
        db.execute("UPDATE auto_queue SET result=json_set(result,'$.retry_at',0)")

    def retry(image):
        assert image == prepared
        return dict(peaks=[], stack=image["stack"])

    monkeypatch.setattr(field, "match_catalog", retry)
    worker.step(worker.next_field())
    data = a.status(True)["entries"][0]["result"]
    assert len(calls) == 1 and data["image"]["stack"] == [[2]]
    assert not ({"pending_catalog", "pixel_error", "retry_at"} & data.keys())


def test_cached_extra_sectors(home):
    from kepler import mcp_review as m

    for n in [4, 5, 6]:
        s.save(str(n), "dataset", dict(key=f"tic-10-s{n}"))
    rows = [
        (
            10,
            5,
            json.dumps(
                dict(
                    fit_id="f",
                    warnings=[],
                    dip_score=3,
                    bright_score=1,
                    tic=10,
                    sector=5,
                    period=1,
                )
            ),
        )
    ]
    with a.db() as db:
        m.pending(db)
        assert {x[2] for x in m.extra_sectors(db, rows)} == {4, 6}
        db.execute(
            "INSERT INTO mcp_checks VALUES('f','tic-10-s4',1,?)",
            (json.dumps(dict(sector=4, state="Weak at fixed times")),),
        )
        assert [x[2] for x in m.extra_sectors(db, rows)] == [6]
        assert "1 weak at fixed times" in m.screen_summary(db, rows)[1]


def test_storage_rest_recovers_without_overriding_pause(home, monkeypatch):
    from types import SimpleNamespace

    floor = 10 * a.GIB + 128 * 1024**2
    disk = SimpleNamespace(free=floor + int(0.20 * a.GIB))
    monkeypatch.setattr(a.shutil, "disk_usage", lambda path: disk)
    monkeypatch.setattr(a, "usage", lambda: 123)
    alerts = []
    monkeypatch.setattr(a, "notify", alerts.append)
    monkeypatch.setattr(a, "process", lambda *args: True)
    a.put(enabled=True, baseline=123, refresh_after=1e12)
    a.enqueue(dict(sector=105, targets=[dict(tic=1, pc=3)]))
    a.tick()
    assert a.get("enabled") and not a.storage_limit()
    assert a.get("download_rest") == "low free space"
    disk.free = floor + int(0.30 * a.GIB)
    a.tick()
    assert a.status()["counts"] == {"waiting": 1} and len(alerts) == 1
    a.command("pause")
    disk.free = floor + a.GIB
    a.tick()
    assert a.status()["counts"] == {"waiting": 1} and not a.get("enabled")
    a.put(enabled=True)
    a.tick()
    assert a.status()["counts"] == {"done": 1} and not a.get("download_rest")
    disk.free = floor - 1
    a.tick()
    assert a.storage_limit() and a.get("enabled")
    assert "Storage limit" in a.get("message")


def test_custom_storage_reserve(home, monkeypatch):
    from types import SimpleNamespace

    disk = SimpleNamespace(free=2 * a.GIB + 128 * 1024**2)
    monkeypatch.setattr(a.shutil, "disk_usage", lambda path: disk)
    monkeypatch.setattr(a, "usage", lambda: 0)
    assert a.storage_limit()
    a.put(reserve_gib=2)
    assert not a.storage_limit()
    disk.free -= 1
    assert a.storage_limit()
    a.put(reserve_gib=0)
    assert a.storage_limit()


def test_local_advice_rejects_unrecognized_output(home, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(
        local_models, "mlx_installation", lambda: ("runner", "directory")
    )

    def answer(*args, **kwargs):
        assert kwargs["env"]["HF_HUB_OFFLINE"] == "1"
        assert "Only one sector" in kwargs["input"]
        return SimpleNamespace(stdout="publish")

    monkeypatch.setattr(local_models.subprocess, "run", answer)
    with pytest.raises(ValueError, match="No usable diagnostic"):
        local_models.mini_advice(dict(flags=[]))


def test_model_cannot_hide_eclipse_warning():
    text = local_models.explain_choice(
        "ROTATION",
        ["Near a stellar period", "Odd/even depth discrepancy or missing parity"],
    )
    assert local_models.CHECKS["BINARY"] in text
    assert local_models.CHECKS["ROTATION"] in text
    assert local_models.CHECKS["DETECTOR"] not in text


def test_bounded_pages_keep_global_filters(home):
    a.enqueue(dict(sector=7, targets=[dict(tic=t, pc=None) for t in range(1, 451)]))
    with a.db() as db:
        db.execute("""UPDATE auto_queue SET result='{"review":true}' WHERE tic=445""")
    page, total, rows = a.queue_page()
    assert (page, total, len(rows)) == (0, 450, 200)
    page, total, rows = a.queue_page(page=99)
    assert page == 2 and len(rows) == 50
    assert [x["tic"] for x in a.queue_page(1)[2]] == [445]
    assert a.queue_page(0, "445")[2][0]["tic"] == 445
    assert a.queue_page(0, "no match") == (0, 0, [])


def test_field_worker_rechecks_only_automatic_cleanup(home, monkeypatch):
    from kepler import field_worker as worker

    a.put(enabled=True)
    reasons = iter(["automatic cleanup", "", "downloads paused"])
    waits = []
    monkeypatch.setattr(a, "storage_status", lambda: {"download_wait": next(reasons)})
    monkeypatch.setattr(worker.time, "sleep", waits.append)
    assert worker.wait_for_storage()
    assert not worker.wait_for_storage()
    assert waits == [5]
    a.put(enabled=False)
    assert not worker.wait_for_storage()


def test_catalog_storage_hold_preserves_stack_and_attempts(home, monkeypatch):
    from kepler import field_worker as worker

    a.enqueue(dict(sector=7, targets=[dict(tic=22, pc=8)]))
    with a.db() as db:
        db.execute("UPDATE auto_queue SET state='done'")
    prepared = dict(stack=[[2]], positions=[[0, 0]])

    def held(*args):
        raise field.CatalogUnavailable(prepared, s.StorageHold("Intake on hold"))

    monkeypatch.setattr(s, "dataset", lambda key: {})
    monkeypatch.setattr(field, "inspect", held)
    worker.step(worker.next_field())
    result = a.status(True)["entries"][0]["result"]
    assert result["pending_catalog"] == prepared
    assert "pixel_attempts" not in result and "pixel_error" not in result
    assert worker.next_field() is None


def test_crowded_catalog_requires_exact_count_and_distinct_sources():
    text = "source_id\n" + "\n".join(map(str, range(2000)))
    assert len(field.catalog_rows(text, "count\n2000\n")) == 2000
    assert len(field.catalog_rows("source_id\n1\n")) == 1
    for count in (None, "count\n2001", "count\n2000\n2000"):
        with pytest.raises(ValueError):
            field.catalog_rows(text, count)
    with pytest.raises(ValueError):
        field.catalog_rows(text + "\n1", "count\n2001")


def test_crowded_catalog_retries_only_count(home, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    from astropy.wcs import WCS

    w = WCS(naxis=2)
    w.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    image = dict(
        wcs=w.to_header().tostring(), positions=[], stack=[[1]], epoch=2025, pixels={}
    )
    text = "source_id,ra,dec,pmra,pmdec\n" + "".join(
        f"{i},1,1,0,0\n" for i in range(2000)
    )
    queries = []

    def snapshot(url):
        queries.append(parse_qs(urlsplit(url).query)["QUERY"][0])
        if len(queries) == 2:
            raise s.StorageHold("Intake on hold")
        return dict(source=url, bytes=len(text)), text if len(
            queries
        ) == 1 else "count\n2000"

    monkeypatch.setattr(field, "snapshot", snapshot)
    cached = home / "cached"
    cached.write_text(text)
    monkeypatch.setattr(s, "blob", lambda record: cached)
    with pytest.raises(field.CatalogUnavailable) as exc:
        field.match_catalog(image)
    data = field.match_catalog(exc.value.image)
    assert data["gaia_count"]["source"] != data["gaia"]["source"]
    assert (
        queries[1]
        == queries[2]
        == queries[0].replace("source_id,ra,dec,pmra,pmdec", "COUNT(*)")
    )
