import json
import sqlite3

import numpy as np
import pytest

from kepler import autonomy as a
from kepler import (
    binaries,
    fast_bls,
    instances,
    joint_trial,
    lcpack,
    offline_trials,
    research,
    research_report,
    store,
    timing,
    vetting,
)
from tools import bench_adaptive


@pytest.mark.parametrize("stride", [5, 7])
def test_adaptive_revisits_runner_up_and_grid_ends(monkeypatch, stride):
    grid = np.arange(9701)
    scores = np.zeros(len(grid))
    scores[stride * 20] = 4
    scores[stride * 100] = 3
    scores[stride * 100 + 2] = 5
    visited = []

    def power(model, periods, durations, pad, snr):
        assert pad == 5 and snr
        visited.extend(periods.tolist())
        return scores[periods]

    monkeypatch.setattr(fast_bls, "power", power)
    assert fast_bls.adaptive_peak(None, grid, None, stride) == stride * 100 + 2
    assert {0, len(grid) - 1} <= set(visited)
    assert len(set(visited)) == len(visited) < len(grid) // 4
    scores[[0, -1]] = 7
    assert fast_bls.adaptive_peak(None, grid, None, stride) == 0
    scores[-1] = 8
    assert fast_bls.adaptive_peak(None, grid, None, stride) == len(grid) - 1


def test_adaptive_preserves_reference_fine_fit():
    rng = np.random.default_rng(35)
    parts = []
    for start in (0, 19):
        t = 2460000 + start + np.arange(0, 17, 1 / 240)
        flux = rng.normal(0, 0.00035, len(t))
        flux[abs((t - 2460000.37 + 2.7) % 5.4 - 2.7) < 0.016] -= 0.003
        parts.append((t, flux, np.full_like(t, 0.00035)))
    full = vetting.fit_parts(parts, 4.0, 7.0)
    assert abs(full["fit"]["period_d"] - 5.4) < 0.002
    for stride in (5, 7):
        result = vetting.fit_parts(parts, 4.0, 7.0, adaptive_stride=stride)
        assert full["fit"] == result["fit"]
        assert result["inverted"]["score"] > 0
    with pytest.raises(ValueError, match="stride"):
        vetting.fit_parts(parts, 4.0, 7.0, coarse_stride=4, adaptive_stride=7)
    with pytest.raises(ValueError, match="stride"):
        vetting.fit_parts(parts, 4.0, 7.0, adaptive_stride=0)


def spec(tic=15):
    return dict(tic=tic, family="slow", sectors=[1, 2, 3], hashes=["a", "b", "c"])


def test_frozen_search_does_not_consume_holdout(monkeypatch):
    fits = []
    late = 1.0

    def curve(tic, sector):
        t = sector * 30 + np.arange(0, 22, 1 / 720)
        y = np.full_like(t, late if sector == 3 else 1.0)
        return t, y, {}, dict(sha256="abc"[sector - 1])

    def search(parts, *args, **kwargs):
        assert len(parts) == 2
        assert max(t[-1] for t, y in parts) < 90
        fits.append((kwargs, tuple(y.tobytes() for t, y in parts)))
        return dict(fit=dict(period_d=4, epoch_bjd_tdb=30, duration_h=1, depth=0.001))

    def refine(t, y, fit):
        assert t[-1] < 90
        return None

    monkeypatch.setattr(vetting, "curve", curve)
    monkeypatch.setattr(vetting, "prepare", lambda t, y: (t, y))
    monkeypatch.setattr(vetting, "fit_parts", search)
    monkeypatch.setattr(timing, "refine", refine)
    monkeypatch.setattr(
        joint_trial.recurrence,
        "check",
        lambda t, y, fit: dict(
            state="Repeat to inspect" if y.mean() > 0.5 else "Weak at fixed times"
        ),
    )
    first = joint_trial.replay(
        spec(), 0, stress=True, long_period=True, adaptive_stride=5
    )
    late = 0.2
    second = joint_trial.replay(
        spec(), 0, stress=True, long_period=True, adaptive_stride=5
    )
    assert fits[:9] == fits[9:] and len(fits) == 18
    for kind in ("injected", "inverted", "original"):
        assert all(x["repeat"] for x in first[kind].values())
        assert not any(x["repeat"] for x in second[kind].values())
    with pytest.raises(ValueError, match="distinct"):
        joint_trial.replay(dict(spec(), sectors=[1, 2, 2]), 0)
    with pytest.raises(ValueError, match="Changed"):
        joint_trial.replay(dict(spec(), hashes=["a", "z", "c"]), 0)


def scored(i, left, right):
    def scores(correct):
        return dict(
            correct=correct,
            repeat=correct,
            matched=True,
            drift=0.1,
            period=3,
            state="Repeat to inspect" if correct else "Weak at fixed times",
            cpu=1.0,
        )

    inputs = dict(
        joint=scores(left),
        fast=scores(False),
        adaptive=scores(right),
        timed=dict(scores(right), adjusted=False),
    )
    return dict(
        spec(i),
        truth=[3, 9, 0.038, 0.001],
        injected=inputs,
        original=inputs,
        inverted=inputs,
    )


def test_paired_gains_losses_and_failures():
    rows = [scored(1, True, False), scored(2, False, True), dict(tic=3, error="bad")]
    data = joint_trial.summarize(rows, True, adaptive=True)
    assert data["attempted"] == 3 and data["errors"] == 1
    group = data["short"]
    assert group["joint"]["correct"] == group["adaptive"]["correct"] == 1
    assert group["adaptive"]["cpu"] == 6
    pair = group["vs_full"]["adaptive"]
    assert pair["wins"] == pair["losses"] == 1
    assert pair["original"]["recurrence"] == 2
    assert "speedup" not in data["long"]["vs_full"]["fast"]
    with pytest.raises(ValueError, match="Duplicate"):
        joint_trial.summarize(rows + rows, True, adaptive=True)


def test_compressed_claim_and_disappearing_input(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "ROOT", tmp_path)
    with a.db() as db:
        instances.initialize(db)
    hashes = [v * 64 for v in "abc"]
    for digest in hashes:
        path = lcpack.archive(digest)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    with offline_trials.ledger() as db:
        for i in (1, 2):
            db.execute(
                "INSERT INTO trials(tic,spec) VALUES(?,?)",
                (i, store.dumps(dict(spec(i), hashes=hashes))),
            )

    def replay(row, idx, **kw):
        if idx == 1:
            lcpack.archive(hashes[0]).unlink()
            raise FileNotFoundError
        return dict(scored(1, True, True), hashes=hashes)

    monkeypatch.setattr(joint_trial, "replay", replay)
    assert offline_trials.step(1)
    assert offline_trials.step(2)
    assert not offline_trials.step(3)
    result = offline_trials.report()
    assert result["pending"] == result["missing_inputs"] == 1
    assert result["errors"] == 0 and result["all"]["n"] == 1
    with offline_trials.reader() as db:
        assert db.execute(
            "select worker,result from trials where tic=2"
        ).fetchone() == (None, None)
        with pytest.raises(sqlite3.OperationalError):
            db.execute("delete from trials")


def test_index_matches_original_queue(db_for_research):
    db = db_for_research
    for tic in range(1, 165):
        for sector in (4, 6):
            target = store.dumps(dict(known=[1] if tic == 3 else []))
            result = dict(transit=f"r{sector}", stellar_period=0.35 if tic % 2 else 5)
            if tic == 5 and sector == 6:
                result["recycled"] = True
            db.execute(
                "INSERT INTO auto_queue(tic,sector,state,target,result) VALUES(?,?,'done',?,?)",
                (tic, sector, target, store.dumps(result)),
            )
    db.execute("INSERT INTO rd_excluded VALUES(7)")
    for family, (lo, hi, _) in research.GROUPS.items():
        old = research.CANDIDATE_QUERY.replace(" INDEXED BY rd_candidates", "")
        assert research.candidates(db, family) == db.execute(old, (lo, hi)).fetchall()
    found = {tic: n for tic, n, *_ in research.candidates(db, "rapid")}
    assert 3 not in found and 7 not in found and found[5] == 4 and found[1] == 6


@pytest.fixture
def db_for_research(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "ROOT", tmp_path)
    with a.db() as db:
        research.initialize(db)
        db.execute("delete from rd_excluded")
        yield db


def test_resumable_study(tmp_path, monkeypatch):
    monkeypatch.setattr(
        bench_adaptive, "select", lambda size, protocol: [spec(1), spec(2)]
    )
    monkeypatch.setattr(store, "present", lambda h: True)
    monkeypatch.setattr(a, "get", lambda key: True)
    monkeypatch.setattr(a, "pace", lambda: (6, None))
    monkeypatch.setattr(
        a, "storage_status", lambda: dict(disk_headroom_gib=1, growth_headroom_gib=0.3)
    )
    calls = []

    def run(row, i, **kw):
        calls.append(i)
        assert kw["adaptive_stride"] == 5
        if calls == [0, 1]:
            raise FileNotFoundError
        return scored(row["tic"], False, True)

    monkeypatch.setattr(bench_adaptive, "replay", run)
    first = bench_adaptive.run(tmp_path, 2)
    assert first["deferred"] == [2] and first["errors"] == 0 and first["pending"] == 1
    report = bench_adaptive.run(tmp_path, 2, report_only=True)
    assert report["pending"] == 1 and calls == [0, 1]
    result = bench_adaptive.run(tmp_path, 2)
    assert result["pending"] == 0 and calls == [0, 1, 1]
    with pytest.raises(ValueError, match="protocol"):
        bench_adaptive.run(tmp_path, 2, protocol=bench_adaptive.PILOT)
    damaged = tmp_path / "00000.json"
    damaged.write_text(json.dumps(scored(9, True, False)))
    with pytest.raises(ValueError, match="frozen input"):
        bench_adaptive.run(tmp_path, 2)


def test_status_isolated_empty_and_broken(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "ROOT", tmp_path)
    monkeypatch.setattr(research_report, "EXPORTS", tmp_path)
    assert research_report.snapshot() == dict(errors={})
    assert not list(tmp_path.iterdir())
    (tmp_path / research_report.PILOT).mkdir()
    (tmp_path / research_report.PILOT / "summary.json").write_text("{")
    assert "pilot" in research_report.snapshot()["errors"]


def test_catalog_header_history_and_nonmembers():
    html = """<title>TIC 20 details</title><table><thead>
    <th>Signal</th><th>In catalog?</th><th>History</th>
    <th>P [days]<span>Orbital period in days</span></th>
    <th>σP [days]<span>Orbital period in days</span></th></thead>
    <tr><td>1</td><td>True</td><td>2018</td><td>2.33</td><td>0.2</td></tr></table>"""
    assert binaries.periods(20, html) == [2.33]
    assert binaries.periods(20, html.replace("True", "False").replace("2.33", "")) == []
    for bad in ("nan", "0", "-42"):
        with pytest.raises(ValueError):
            binaries.periods(20, html.replace("2.33", bad))
    with pytest.raises(ValueError, match="membership"):
        binaries.periods(20, html.replace("True", "Unknown"))
    with pytest.raises(ValueError, match="Ambiguous"):
        binaries.periods(20, html.replace("σP", "P"))


def test_grid_selector_and_summary_refresh(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from kepler import desktop, research_panel
    from kepler.mcp_server import research_status

    monkeypatch.setattr(store, "ROOT", tmp_path)
    monkeypatch.setattr(research_report, "EXPORTS", tmp_path)
    summary = dict(
        engine={"protocol": research_report.PROTOCOL},
        planned=2,
        pending=0,
        **joint_trial.summarize(
            [scored(1, True, False), scored(2, True, True)], True, adaptive=True
        ),
    )
    folder = tmp_path / research_report.PROTOCOL
    folder.mkdir()
    (folder / "summary.json").write_text(json.dumps(summary))
    report = research_report.snapshot()
    assert research_status("benchmark", "short")["metrics"]["adaptive"]["correct"] == 1
    app = desktop.app()
    panel = research_panel.ResearchPanel()
    panel.update(report)
    app.processEvents()
    assert panel.study.currentData() == "benchmark"
    assert panel.table.item(2, 1).text() == "1 / 2"
    assert panel.table.item(2, 2).text() == "0 / 1"
    assert panel.progress.value() == 2
    panel.group.setCurrentIndex(panel.group.findData("rapid"))
    assert panel.table.item(2, 1).text() == "0 / 0"
    panel.update(report)
    assert panel.group.currentData() == "rapid"
    panel.update({"errors": {"long": "database locked"}})
    assert panel.table.isHidden() and "database locked" in panel.details.text()
    panel.frame.close()


def test_trial_summaries_show_current_round_only(db_for_research):
    db = db_for_research
    num, specification = research.advance(db, "slow")
    db.commit()
    a.put(
        research_progress=dict(
            at=11111, message="Waiting for unused stars", studies={"slow": {"num": num}}
        )
    )
    data = research_report.filters()["slow"]
    assert "Waiting for unused stars" in research_report.filter_table(data)[2]
    a.put(
        research_progress=dict(
            at=11111, message="stale", studies={"slow": {"num": num - 1}}
        )
    )
    assert "activity" not in research_report.filters()["slow"]
    assert data["spec"] == json.loads(store.dumps(specification))


def test_manual_fit_uses_requested_grid_and_marks_experimental_results(monkeypatch):
    from types import SimpleNamespace

    from kepler import cli, mcp_server

    monkeypatch.setattr(
        vetting, "curve", lambda tic, n: ([], [], {}, dict(sha256=str(n)))
    )
    monkeypatch.setattr(vetting, "prepare", lambda t, y: "source")
    calls = []

    def fit(parts, low, high, **kw):
        calls.append((parts, low, high, kw))
        return dict(fit={"score": 10})

    monkeypatch.setattr(vetting, "fit_parts", fit)
    request = SimpleNamespace(
        command="research", action="fit", key="10", files=["1", "2"], params="{}"
    )
    assert "grid" not in cli.execute(request)
    assert calls[-1] == (["source", "source"], 1, 10, {})
    request.params = '{"grid":"adaptive"}'
    for result in [
        cli.execute(request),
        mcp_server.fit_transits(10, [1, 2], 1, 10, grid="adaptive"),
    ]:
        assert result["grid"]["stride"] == 5
        assert "Experimental" in result["interpretation"]
    assert all(kwargs == dict(adaptive_stride=5) for _, _, _, kwargs in calls[1:])
    request.params = '{"grid":"other"}'
    with pytest.raises(ValueError, match="grid"):
        cli.execute(request)
    request.params = '{"grid":"adaptive","holdout":2}'
    with pytest.raises(ValueError, match="distinct"):
        cli.execute(request)
    assert len(calls) == 3
