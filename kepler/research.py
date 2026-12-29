"""Prospective paired studies on cached observations. Never writes survey flags."""

import json
import time
from collections import Counter
from pathlib import Path

from . import autonomy as a
from . import calibration as c
from . import deep_review, instances, vetting
from . import store as s

VERSION = 1
BASE = "241"
ARMS = ("97", "biweight97", "145", "73", "121", "193")
GROUPS = {
    "rapid": (0.35, 3.0, (1500, 3000, 6000)),
    "slow": (3.1, 10.0, (250, 500, 1000)),
}
N = 512
AUDIT = 128

# Restrict the range scan to non-recycled, uncatalogued, completed inputs.
# SQLite otherwise prefers scanning every completed TIC in sector order.
CANDIDATE_INDEX = """CREATE INDEX IF NOT EXISTS rd_candidates ON auto_queue(
    json_extract(result,'$.stellar_period'),tic,sector DESC,json_extract(result,'$.transit'))
    WHERE state='done' AND json_extract(result,'$.recycled') IS NULL
    AND json_array_length(target,'$.known')=0"""


def initialize(db):
    c.initialize(db)
    db.execute(CANDIDATE_INDEX)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS rd_round(
      family TEXT, num INTEGER, spec TEXT NOT NULL, decision TEXT, created INTEGER,
      PRIMARY KEY(family,num));
    CREATE TABLE IF NOT EXISTS rd_star(
      tic INTEGER PRIMARY KEY, family TEXT, num INTEGER, data TEXT, created INTEGER);
    CREATE INDEX IF NOT EXISTS rd_batch ON rd_star(family,num);
    CREATE TABLE IF NOT EXISTS rd_excluded(tic INTEGER PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS rd_real(
      tic INTEGER PRIMARY KEY, run TEXT UNIQUE, family TEXT,num INTEGER,
      arm TEXT,state TEXT,created INTEGER);
    """)
    for rel in ("filter-study/cohort.json", "shallow-study/plan.json"):
        path = Path(__file__).resolve().parents[1] / "exports" / rel
        if path.exists():
            db.executemany(
                "INSERT OR IGNORE INTO rd_excluded VALUES(?)",
                [(row[0],) for row in json.loads(path.read_text())["rows"]],
            )


def window(name):
    if name not in (BASE, *ARMS):
        raise ValueError("Unknown filter")
    return name if name == "biweight97" else int(name)


CANDIDATE_QUERY = """WITH eligible AS (
        SELECT q.tic,q.sector,json_extract(q.result,'$.stellar_period') rotation,
        json_extract(q.result,'$.transit') run,
        row_number() OVER(PARTITION BY q.tic ORDER BY q.sector DESC) AS rn
        FROM auto_queue q INDEXED BY rd_candidates WHERE q.state='done'
        AND json_extract(q.result,'$.recycled') IS NULL
        AND json_array_length(q.target,'$.known')=0
        AND json_extract(q.result,'$.stellar_period') BETWEEN ? AND ?
        AND q.tic NOT IN (SELECT tic FROM calibration_trials)
        AND q.tic NOT IN (SELECT tic FROM rd_star)
        AND q.tic NOT IN (SELECT tic FROM rd_excluded)
        AND q.tic NOT IN (SELECT tic FROM rd_real))
        SELECT tic,sector,rotation,run FROM eligible WHERE rn=1 AND run IS NOT NULL
        ORDER BY (tic*104729)%1000003,tic LIMIT 128"""


def candidates(db, family):
    lo, hi, _ = GROUPS[family]
    return db.execute(CANDIDATE_QUERY, (lo, hi)).fetchall()


def metrics(rows, arm):
    scores = [r["scores"][arm] for r in rows]
    return dict(
        **c.totals(rows, arm),
        unmodified=sum(t["unmodified"] for t in scores),
        cpu=round(sum(t["cpu"] for t in scores), 4),
        outcomes=dict(Counter(t["failure"] for t in scores)),
    )


def assess(spec, rows):
    size = spec["size"]
    if len(rows) != size or len({r["tic"] for r in rows}) != size:
        raise ValueError("Expected full disjoint cohort")
    valid = [r for r in rows if "error" not in r]
    arms = spec["arms"]
    totals = {w: metrics(valid, w) for w in arms}
    by_depth = {
        str(d): {
            w: metrics(
                [r for r in valid if round(r["injected"]["depth"] * 1e6) == d], w
            )
            for w in arms
        }
        for d in spec["depths"]
    }
    old = totals[BASE]
    tests = {}
    for w in arms[1:]:
        trial = totals[w]
        comparison = c.paired(valid, w)
        safe = all(trial[k] <= old[k] for k in ("wrong", "control", "unmodified"))
        efficient = trial["cpu"] <= old["cpu"] * 1.5
        passed = (
            len(valid) == size
            and comparison["wins"] > comparison["losses"]
            and comparison["p"] <= spec["alpha"]
            and safe
            and efficient
            and trial["review"] > old["review"]
        )
        tests[w] = dict(**comparison, safe=safe, efficient=efficient, passed=passed)
    winners = [w for w in tests if tests[w]["passed"]]
    winner = max(
        winners,
        key=lambda w: (totals[w]["review"], totals[w]["recovered"], -totals[w]["cpu"]),
        default=BASE,
    )
    if spec["phase"] == "audit":
        w = arms[1]
        # Independent post-selection guard. Never promote on the audit alone.
        winner = (
            w
            if (
                len(valid) == size
                and tests[w]["safe"]
                and tests[w]["efficient"]
                and totals[w]["review"] >= old["review"]
                and totals[w]["recovered"] >= old["recovered"]
            )
            else BASE
        )
    if spec["rollout"] == 100:
        live = arms[1]
        safe = tests[live]["safe"] and tests[live]["efficient"] and len(valid) == size
        if (
            safe
            and totals[live]["review"] >= old["review"]
            and totals[live]["recovered"] >= old["recovered"]
        ):
            if winner == BASE or totals[winner]["review"] <= totals[live]["review"]:
                winner = live
        elif winner == live:
            winner = BASE
    if spec.get("halt"):
        winner = BASE
    return dict(
        n=size,
        valid=len(valid),
        errors=size - len(valid),
        totals=totals,
        tests=tests,
        winner=winner,
        by_depth=by_depth,
    )


def choose(history):
    """Explore untested widths first, then favor cumulative safe gains.
    Repeated losses trigger a cooldown. Keep one slot for under-tested options."""
    if not history:
        return ["97", "biweight97"]
    gains = Counter()
    count = Counter()
    losses = Counter()
    last = {}
    for i, decision in enumerate(history):
        baseline = decision["totals"][BASE]
        for arm, test in decision["tests"].items():
            score = decision["totals"][arm]
            last[arm] = i
            count[arm] += decision["valid"]
            delta = score["review"] - baseline["review"]
            gains[arm] += delta + 0.25 * (test["wins"] - test["losses"])
            if not test["safe"] or not test["efficient"] or delta <= 0:
                losses[arm] += 1
                gains[arm] -= max(1, decision["valid"] * 0.05)
    pool = [w for w in ARMS if losses[w] < 2 or len(history) - last[w] > 2]
    if len(pool) < 2:
        pool = list(ARMS)
    # Test an adjacent scale in the direction suggested by timing failures.
    failure = history[-1]["totals"][BASE]["outcomes"]
    target = 73 if failure.get("period", 0) > failure.get("timing", 0) else 145
    explore = min(
        pool, key=lambda w: (count[w], abs(int(w.replace("biweight", "")) - target))
    )
    best = max(
        (w for w in pool if w != explore), key=lambda w: gains[w] / max(1, count[w])
    )
    return [explore, best]


def current(db, family):
    row = db.execute(
        "SELECT num,spec FROM rd_round WHERE family=? AND decision IS NULL ORDER BY num DESC LIMIT 1",
        (family,),
    ).fetchone()
    return (row[0], json.loads(row[1])) if row else None


def advance(db, family):
    if current(db, family):
        return current(db, family)
    runs = [
        (i, json.loads(spec), json.loads(decision))
        for i, spec, decision in db.execute(
            "SELECT num,spec,decision FROM rd_round WHERE family=? ORDER BY num",
            (family,),
        )
    ]
    num = len(runs) + 1
    history = [r for _, spec, r in runs if spec["phase"] == "test"]
    prev = runs[-1][2]["winner"] if runs else BASE
    audited = bool(runs and runs[-1][1]["phase"] == "audit")
    retained = bool(
        runs and runs[-1][1]["rollout"] == 100 and prev == runs[-1][1]["arms"][1]
    )
    phase = "audit" if prev != BASE and not (audited or retained) else "test"
    selected = choose(history)
    if prev != BASE:
        selected = (
            [prev]
            if phase == "audit"
            else [prev, next(w for w in selected if w != prev)]
        )
    # Separate budgets for both populations and both challengers across looks.
    look = len(history) + 1
    spec = dict(
        version=VERSION,
        trial_version=c.VERSION,
        phase=phase,
        depths=GROUPS[family][2],
        size=AUDIT if phase == "audit" else N,
        arms=[BASE, *selected],
        alpha=0.05 / (4 * look * (look + 1)),
        rollout=100
        if (audited or retained) and prev != BASE
        else 10
        if prev != BASE
        else 0,
    )
    db.execute(
        "INSERT INTO rd_round VALUES(?,?,?,NULL,unixepoch())",
        (family, num, s.dumps(spec)),
    )
    return current(db, family)


def record(db, family, num, row):
    active = current(db, family)
    if not active or active[0] != num:
        raise ValueError("Stale study")
    spec = active[1]
    if "error" not in row and set(row["scores"]) != set(spec["arms"]):
        raise ValueError("Wrong arms")
    db.execute(
        "INSERT INTO rd_star VALUES(?,?,?,?,unixepoch())",
        (row["tic"], family, num, s.dumps(row)),
    )
    if (
        db.execute(
            "SELECT count(*) FROM rd_star WHERE family=? AND num=?", (family, num)
        ).fetchone()[0]
        == spec["size"]
    ):
        trials = [
            json.loads(x)
            for (x,) in db.execute(
                "SELECT data FROM rd_star WHERE family=? AND num=?", (family, num)
            )
        ]
        decision = assess(spec, trials)
        db.execute(
            "UPDATE rd_round SET decision=? WHERE family=? AND num=?",
            (s.dumps(decision), family, num),
        )
        advance(db, family)
        return decision


def enabled():
    return all(
        a.get(key, False)
        for key in ("enabled", "calibration_enabled", "adaptive_research")
    )


def eligible(db, tic):
    return not db.execute(
        """SELECT 1 FROM rd_star WHERE tic=?
        UNION ALL SELECT 1 FROM rd_excluded WHERE tic=?
        UNION ALL SELECT 1 FROM calibration_trials WHERE tic=?
        UNION ALL SELECT 1 FROM rd_real WHERE tic=?""",
        (tic,) * 4,
    ).fetchone()


def supplement(tic, n, run, rotation):
    if not rotation or not enabled():
        return
    family = next(
        (f for f, (lo, hi, _) in GROUPS.items() if lo <= rotation <= hi), None
    )
    if not family:
        return
    with a.db() as db:
        active = current(db, family)
        if not active or not eligible(db, tic):
            return
        num, spec = active
        if spec["version"] != VERSION or (tic * 104729) % 100 >= spec["rollout"]:
            return
        arm = spec["arms"][1]
    try:
        fit = vetting.split_fit(
            tic, n, 1.0, 10.0, *vetting.curve(tic, n), window=window(arm)
        )
        state = deep_review.classify(fit, [rotation], same_sector=True)
        raw = s.dumps(fit)
    except (ValueError, TypeError, OSError, KeyError) as exc:
        state, raw = "error", s.dumps(dict(error=str(exc)[:160]))
    with a.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if current(db, family) != active or not eligible(db, tic) or not enabled():
            return
        db.execute(
            "INSERT INTO rd_real VALUES(?,?,?,?,?,?,unixepoch())",
            (tic, run, family, num, arm, state),
        )
        db.execute(
            "INSERT OR IGNORE INTO calibration_rechecks VALUES(?,?,?,?,?,?,unixepoch())",
            (run, arm, tic, n, state, raw),
        )
        # Suspend enrollment immediately on a real execution failure.
        if state == "error":
            db.execute(
                "UPDATE rd_round SET spec=json_set(spec,'$.rollout',0,'$.halt',1) WHERE family=? AND num=?",
                (family, num),
            )


def status(db):
    info = {}
    for family in GROUPS:
        active = current(db, family)
        if not active:
            continue
        num, spec = active
        rows = [
            json.loads(x)
            for (x,) in db.execute(
                "SELECT data FROM rd_star WHERE family=? AND num=?", (family, num)
            )
        ]
        valid = [r for r in rows if "scores" in r]
        previous = db.execute(
            "SELECT decision FROM rd_round WHERE family=? AND num=?", (family, num - 1)
        ).fetchone()
        info[family] = dict(
            num=num,
            spec=spec,
            count=len(rows),
            errors=len(rows) - len(valid),
            totals={w: metrics(valid, w) for w in spec["arms"]},
            previous=json.loads(previous[0]) if previous else None,
        )
    return info


def update(message):
    with a.db() as db:
        state = status(db)
    a.put(research_progress=dict(at=int(time.time()), message=message, studies=state))


def run(seconds=480):
    with instances.lock("adaptive-research") as owner:
        if not owner or not enabled():
            return
        with a.db() as db:
            initialize(db)
            db.commit()
            db.execute("BEGIN IMMEDIATE")
            for family in GROUPS:
                advance(db, family)
        until = time.monotonic() + seconds
        queues = {f: [] for f in GROUPS}
        exhausted = set()
        completed = 0
        update("Collecting paired trials")
        while time.monotonic() < until and enabled():
            if (
                a.pace()[1]
                or a.storage_status()["disk_headroom_gib"] < 0.35
                or a.storage_limit()
            ):
                update("Waiting for resource headroom")
                return
            worked = False
            for family in GROUPS:
                if family in exhausted:
                    continue
                with a.db() as db:
                    num, spec = current(db, family)
                    if spec["version"] != VERSION or spec["trial_version"] != c.VERSION:
                        raise ValueError(
                            "Study version changed. Freeze a new protocol."
                        )
                    if not queues[family]:
                        queues[family] = list(reversed(candidates(db, family)))
                    if not queues[family]:
                        exhausted.add(family)
                        continue
                row = queues[family].pop()
                tic, n, rotation, rid = row
                with instances.lock(f"claims/tic-{tic}") as held:
                    if not held:
                        continue
                    with a.db() as db:
                        if (
                            not eligible(db, tic)
                            or not db.execute(
                                """SELECT 1 FROM auto_queue WHERE tic=? AND sector=? AND state='done'
                            AND json_extract(result,'$.transit')=? AND json_extract(result,'$.recycled') IS NULL""",
                                (tic, n, rid),
                            ).fetchone()
                        ):
                            continue
                    if not enabled():
                        return
                    try:
                        result = c.run_trial(
                            row,
                            [window(w) for w in spec["arms"]],
                            depths=[v / 1e6 for v in spec["depths"]],
                            diagnostics=True,
                        )
                        result["rotation"] = rotation
                        s.dumps(result)
                    except (OSError, ValueError, KeyError, TypeError) as exc:
                        result = dict(tic=tic, sector=n, run=rid, error=str(exc)[:160])
                    with a.db() as db:
                        db.execute("BEGIN IMMEDIATE")
                        if not eligible(db, tic):
                            continue
                        decision = record(db, family, num, result)
                    completed += 1
                    worked = True
                    if decision or completed % 8 == 0:
                        update("Collecting paired trials")
            if len(exhausted) == len(GROUPS):
                break
            if not worked:
                time.sleep(0.25)
        update(
            "Waiting for unused stars"
            if len(exhausted) == len(GROUPS)
            else "Checkpoint saved"
        )


if __name__ == "__main__":
    try:
        run()
    except Exception as exc:
        a.put(research_error=dict(at=int(time.time()), message=str(exc)[:200]))
        raise
