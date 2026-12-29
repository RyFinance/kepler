"""Paired, local injection tests for supplemental searches on variable stars."""

import json
import math
import time

import numpy as np

from . import autonomy as a
from . import deep_review, vetting
from . import store as s

BASE = 241
WINDOWS = (241, 97, 145)
DEVELOP = 24
VALIDATE = 64
VERSION = 1


def target_rows(db):
    # Fixed pseudo-random order and one observation per TIC, independent of fit quality.
    return db.execute("""WITH ranked AS (
        SELECT tic,sector,json_extract(result,'$.stellar_period') AS rotation,
        json_extract(result,'$.transit') AS run,
        row_number() OVER(PARTITION BY tic ORDER BY sector DESC) AS rn
        FROM auto_queue WHERE state='done' AND json_extract(result,'$.recycled') IS NULL AND json_array_length(target,'$.known')=0
        AND json_extract(result,'$.stellar_period') BETWEEN 0.35 AND 3.0)
        SELECT tic,sector,rotation,run FROM ranked WHERE rn=1 AND run IS NOT NULL
        ORDER BY (tic*104729)%1000003,tic""").fetchall()


def run_trial(row, windows, *, depths=(0.0015, 0.003, 0.006), diagnostics=False):
    tic, n, rotation, run = row
    t, y, meta, rec = vetting.curve(tic, n)
    rng = np.random.default_rng([VERSION, tic])
    p = float(rng.uniform(1.1, 2.85))
    mid = float(t[0] + rng.uniform(0.1, 0.9) * p)
    duration = float(rng.uniform(0.045, 0.095))
    depth = float(rng.choice(depths))
    x = abs((t - mid + p / 2) % p - p / 2)
    shape = np.clip((duration / 2 - x) / (0.15 * duration), 0, 1)
    injected = y * (1 - depth * shape)
    inverted = 2 * np.median(y) - y
    scores = {}
    for w in windows:

        def fit(data):
            result = vetting.split_fit(tic, n, 1.0, 10.0, t, data, meta, rec, window=w)
            state = deep_review.classify(result, [rotation], same_sector=True)
            return result, state

        start = time.process_time()
        signal, state = fit(injected)
        _, control = fit(inverted)
        found = signal["fit"]
        # The fitted timing must track the injected train through the last event.
        cycles = int((t[-1] - mid) / p)
        delta = (found["epoch_bjd_tdb"] - mid + p / 2) % p - p / 2
        drift = delta + cycles * (found["period_d"] - p)
        exact = (
            abs(found["period_d"] / p - 1) < 0.005
            and max(abs(delta), abs(drift)) < duration / 2
        )
        recovered = bool(exact and signal["holdout"]["state"] == "Repeat to inspect")
        scores[str(w)] = dict(
            recovered=recovered,
            review=recovered and state == "recheck",
            control=control == "recheck",
            wrong=not exact and state == "recheck",
            period=found["period_d"],
            state=state,
        )
        if diagnostics:
            if "alternatives" in found:
                scores[str(w)]["alternatives"] = found["alternatives"]
                scores[str(w)]["window"] = found.get("window", 97)
            _, original = fit(y)
            scores[str(w)].update(
                unmodified=original == "recheck",
                cpu=time.process_time() - start,
                drift=float(abs(drift) / duration),
                epoch_error=float(abs(delta) / duration),
                failure=(
                    "period"
                    if abs(found["period_d"] / p - 1) >= 0.005
                    else "timing"
                    if not exact
                    else "repeat"
                    if not recovered
                    else "caution"
                    if state != "recheck"
                    else "passed"
                ),
            )
    return dict(
        tic=tic,
        sector=n,
        run=run,
        sha256=rec["sha256"],
        injected=dict(period=p, epoch=mid, duration=duration, depth=depth),
        scores=scores,
    )


def totals(trials, w):
    scores = [r["scores"][str(w)] for r in trials]
    return {
        k: sum(int(score[k]) for score in scores)
        for k in ("recovered", "review", "control", "wrong")
    }


def paired(trials, candidate, reference=241):
    """Two-sided exact test for paired audits, separate from the live gate."""
    from scipy.stats import binomtest

    wins = losses = 0
    for trial in trials:
        old, new = [
            trial["scores"][str(w)]["recovered"] for w in (reference, candidate)
        ]
        wins += int(new and not old)
        losses += int(old and not new)
    p = binomtest(wins, wins + losses, 0.5).pvalue if wins + losses else 1.0
    return dict(wins=wins, losses=losses, p=p)


def select(trials, current):
    """Rank development results only. Break ties in favor of the incumbent."""

    def key(w):
        r = totals(trials, w)
        return (-r["control"] - r["wrong"], r["review"], r["recovered"], w == current)

    return max(WINDOWS, key=key)


def compare(trials, current, challenger, cycle):
    """Exact paired sign test. Spend at most 0.05 over all successive rounds."""
    start = totals(trials, current)
    end = totals(trials, challenger)
    diffs = [
        int(r["scores"][str(challenger)]["recovered"])
        - int(r["scores"][str(current)]["recovered"])
        for r in trials
    ]
    wins, losses = diffs.count(1), diffs.count(-1)
    count = wins + losses
    p = sum(math.comb(count, i) for i in range(wins, count + 1)) / 2**count
    alpha = 0.05 / (cycle * (cycle + 1))
    passed = (
        len(trials) == VALIDATE
        and len({r["tic"] for r in trials}) == VALIDATE
        and wins > losses
        and p <= alpha
        and end["review"] > start["review"]
        and end["control"] <= start["control"]
        and end["wrong"] <= start["wrong"]
    )
    return dict(
        n=len(trials),
        before=start,
        after=end,
        wins=wins,
        losses=losses,
        p=p,
        alpha=alpha,
        passed=passed,
    )


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS calibration_rounds(
        id INTEGER PRIMARY KEY, version INTEGER, incumbent INTEGER, challenger INTEGER,
        stage TEXT, decision TEXT, updated INTEGER)""")
    db.execute("""CREATE TABLE IF NOT EXISTS calibration_trials(
        tic INTEGER PRIMARY KEY, cycle INTEGER, phase TEXT, source TEXT, result TEXT)""")
    db.execute("""CREATE INDEX IF NOT EXISTS calibration_by_cycle
        ON calibration_trials(cycle,phase)""")
    db.execute("""CREATE TABLE IF NOT EXISTS calibration_rechecks(
        run TEXT, window INTEGER, tic INTEGER, sector INTEGER, state TEXT,
        data TEXT, updated INTEGER, PRIMARY KEY(run,window))""")


def incumbent(db):
    row = db.execute(
        """SELECT challenger FROM calibration_rounds
        WHERE stage='promoted' AND version=? ORDER BY id DESC LIMIT 1""",
        (VERSION,),
    ).fetchone()
    return row[0] if row and row[0] in WINDOWS else BASE


def begin(db, rows):
    """Freeze both samples together. A TIC can only participate once."""
    if len(rows) != DEVELOP + VALIDATE or len({row[0] for row in rows}) != len(rows):
        raise ValueError("Need two complete, disjoint samples")
    cycle = db.execute(
        """INSERT INTO calibration_rounds(version,incumbent,stage,updated)
        VALUES(?,?,'development',unixepoch())""",
        (VERSION, incumbent(db)),
    ).lastrowid
    db.executemany(
        "INSERT INTO calibration_trials VALUES(?,?,?,?,NULL)",
        [
            (r[0], cycle, "development" if i < DEVELOP else "validation", s.dumps(r))
            for i, r in enumerate(rows)
        ],
    )
    return cycle


def next_trial(db):
    active = db.execute("""SELECT id,incumbent,challenger,stage,version FROM calibration_rounds
        WHERE stage IN ('development','validation') ORDER BY id DESC LIMIT 1""").fetchone()
    if active and active[-1] != VERSION:
        db.execute(
            "UPDATE calibration_rounds SET stage='obsolete' WHERE id=?", (active[0],)
        )
        active = None
    if not active:
        used = {t for (t,) in db.execute("SELECT tic FROM calibration_trials")}
        rows = [r for r in target_rows(db) if r[0] not in used][: DEVELOP + VALIDATE]
        if len(rows) < DEVELOP + VALIDATE:
            return None
        active = begin(db, rows), incumbent(db), None, "development", VERSION
    cycle, current, candidate, stage, _ = active
    source = db.execute(
        """SELECT source FROM calibration_trials
        WHERE cycle=? AND phase=? AND result IS NULL ORDER BY tic LIMIT 1""",
        (cycle, stage),
    ).fetchone()
    return (
        cycle,
        json.loads(source[0]),
        WINDOWS if stage == "development" else (current, candidate),
    )


def record(db, cycle, trial):
    """Commit the last result and the next stage together, including after a restart."""
    current, candidate, stage = db.execute(
        "SELECT incumbent,challenger,stage FROM calibration_rounds WHERE id=?", (cycle,)
    ).fetchone()
    changed = db.execute(
        """UPDATE calibration_trials SET result=?
        WHERE cycle=? AND tic=? AND phase=? AND result IS NULL
        AND json_extract(source,'$[1]')=? AND json_extract(source,'$[3]')=?""",
        (s.dumps(trial), cycle, trial["tic"], stage, trial["sector"], trial["run"]),
    ).rowcount
    if not changed:
        raise ValueError("Duplicate or out-of-phase calibration result")
    results = db.execute(
        "SELECT result FROM calibration_trials WHERE cycle=? AND phase=?",
        (cycle, stage),
    ).fetchall()
    if any(r is None for (r,) in results):
        return
    sample = [json.loads(r) for (r,) in results]
    failures = sum("error" in r for r in sample)
    decision = None
    if failures:
        decision = dict(errors=failures, phase=stage)
        stage = "incomplete"
    elif stage == "development":
        candidate = select(sample, current)
        stage = "validation" if candidate != current else "kept"
        if stage == "kept":
            decision = dict(reason="Incumbent won development")
    else:
        decision = compare(sample, current, candidate, cycle)
        stage = "promoted" if decision["passed"] else "kept"
    if stage != "validation":
        # Release unused validation reservations. No scores were observed.
        db.execute(
            "DELETE FROM calibration_trials WHERE cycle=? AND result IS NULL", (cycle,)
        )
    db.execute(
        """UPDATE calibration_rounds SET stage=?,challenger=?,decision=?,updated=unixepoch()
        WHERE id=?""",
        (stage, candidate, s.dumps(decision), cycle),
    )


def idle(identifier, delay):
    """One low priority trial across the pool, after real jobs and resource guards."""
    from . import instances

    if a.get("adaptive_research", False):
        return False
    if not a.get("calibration_enabled", False) or time.time() < a.get(
        "calibration_next", 0
    ):
        return False
    with instances.lock("calibration") as owner:
        if (
            not owner
            or time.time() < a.get("calibration_next", 0)
            or not a.get("enabled")
            or not a.get("calibration_enabled")
        ):
            return False
        with a.db() as db:
            initialize(db)
            job = next_trial(db)
        if not job:
            a.put(calibration_next=int(time.time()) + 3600)
            return False
        cycle, row, windows = job
        tic, n, _, run = row
        with instances.lock(f"claims/tic-{tic}") as acquired:
            if not acquired:
                return False
            target = dict(
                tic=tic,
                sectors=[f"{n} simulation"],
                holdout=f"{n} control",
                minimum_days=1.0,
                maximum_days=10.0,
            )
            with a.db() as db:
                if not db.execute(
                    """UPDATE search_instances SET status='Calibration',target=?
                    WHERE id=? AND state='active'""",
                    (json.dumps(target), identifier),
                ).rowcount:
                    return False
            a.put(calibration_next=int(time.time()) + 1)
            try:
                try:
                    trial = run_trial(row, windows)
                    s.dumps(trial)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    trial = dict(tic=tic, sector=n, run=run, error=str(exc)[:180])
                with a.db() as db:
                    record(db, cycle, trial)
            finally:
                instances.status(identifier, "Cooling")
            return True


def supplement(tic, n, run, rotation):
    """Optional second look at a weak real fit. Keep it apart from survey alerts."""
    if a.get("adaptive_research", False):
        from . import research

        return research.supplement(tic, n, run, rotation)
    if (
        not rotation
        or not 0.35 <= rotation <= 3
        or not a.get("calibration_enabled", False)
    ):
        return
    with a.db() as db:
        window = incumbent(db)
        if (
            window == BASE
            or db.execute(
                "SELECT 1 FROM calibration_trials WHERE tic=?", (tic,)
            ).fetchone()
        ):
            return
    try:
        result = vetting.split_fit(
            tic, n, 1.0, 10.0, *vetting.curve(tic, n), window=window
        )
        state = deep_review.classify(result, [rotation], same_sector=True)
        raw = s.dumps(result)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        state, raw = "error", s.dumps(dict(error=str(exc)[:180]))
    with a.db() as db:
        db.execute(
            "INSERT OR IGNORE INTO calibration_rechecks VALUES(?,?,?,?,?,?,unixepoch())",
            (run, window, tic, n, state, raw),
        )


def summary(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='calibration_rounds'"
    ).fetchone():
        return []
    enabled = db.execute(
        "SELECT value FROM auto_settings WHERE key='calibration_enabled'"
    ).fetchone()
    if db.execute(
        "SELECT 1 FROM auto_settings WHERE key='adaptive_research' AND json_extract(value,'$')=1"
    ).fetchone():
        return ["Legacy filter calibration archived · adaptive studies in Survey Watch"]
    label = "enabled" if enabled and json.loads(enabled[0]) else "paused"
    lines = [
        f"Filter calibration · {label} · {incumbent(db)} bins · simulations excluded from alerts"
    ]
    for (
        cycle,
        stage,
        current,
        candidate,
        raw,
    ) in db.execute("""SELECT id,stage,incumbent,challenger,decision
            FROM calibration_rounds ORDER BY id DESC LIMIT 3"""):
        decision = json.loads(raw) if raw else None
        if decision and "p" in decision:
            x, y = decision["before"], decision["after"]
            detail = (
                f"{current} → {candidate} bins · recovered {x['recovered']} → {y['recovered']} of {decision['n']} "
                f"· review {x['review']} → {y['review']} · inverted {x['control']} → {y['control']} "
                f"· wrong timing {x['wrong']} → {y['wrong']} · p={decision['p']:.4g}, limit {decision['alpha']:.4g}"
            )
        elif decision:
            detail = decision.get("reason") or f"{decision['errors']} failed trials"
        else:
            done, total = db.execute(
                "SELECT count(result),count(*) FROM calibration_trials WHERE cycle=? AND phase=?",
                (cycle, stage),
            ).fetchone()
            detail = f"{done}/{total}"
        lines.append(f"Round {cycle} · {stage} · {detail}")
    for (
        tic,
        n,
        window,
        p,
    ) in db.execute("""SELECT tic,sector,window,json_extract(data,'$.fit.period_d')
        FROM calibration_rechecks WHERE state='recheck' ORDER BY updated DESC LIMIT 5"""):
        lines.append(
            f"Supplemental fit · TIC {tic} · S{n} · {p:.6f} d · {window} bins · verify independently"
        )
    return lines


def configure(enabled):
    with a.db() as db:
        initialize(db)
    a.put(calibration_enabled=enabled, calibration_next=0)


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "pause", "status"))
    action = parser.parse_args().action
    if action != "status":
        configure(action == "start")
    print("\n".join(summary(a.reader())) or "Filter calibration has not started.")


if __name__ == "__main__":
    main()
