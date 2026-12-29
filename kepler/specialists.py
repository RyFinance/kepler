"""Shared follow-up work for real survey flags. Assessments never create alerts."""

import json
import time

import numpy as np

from . import autonomy as a
from . import deep_review as deep
from . import instances, recurrence, vetting
from . import store as s

FIRST = ("Timing", "Variability", "Detector", "Aliases")
ROLES = (*FIRST, "Recovery")


def role(identifier):
    return ROLES[(identifier - 1) % len(ROLES)]


def initialize(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS expert_cases(
        id TEXT PRIMARY KEY,tic INTEGER,source INTEGER,period REAL,spec TEXT,
        state TEXT,reason TEXT,updated INTEGER);
    CREATE TABLE IF NOT EXISTS expert_tasks(
        id TEXT,role TEXT,owner INTEGER,tries INTEGER DEFAULT 0,
        due INTEGER DEFAULT 0,data TEXT,PRIMARY KEY(id,role));
    CREATE INDEX IF NOT EXISTS expert_due ON expert_tasks(role,due) WHERE data IS NULL;
    CREATE INDEX IF NOT EXISTS expert_findings ON deep_reviews(state) WHERE state='inspect';
    CREATE INDEX IF NOT EXISTS expert_split ON split_reviews(state) WHERE state='recheck';
    CREATE INDEX IF NOT EXISTS expert_flags ON auto_queue(tic,sector) WHERE state='done' AND json_extract(result,'$.review')=1;
    """)


def sources(db):
    for (
        tic,
        n,
        raw,
        summary,
    ) in db.execute("""SELECT q.tic,q.sector,q.result,json_extract(r.data,'$.summary')
         FROM auto_queue q JOIN records r ON r.id=json_extract(q.result,'$.transit')
         WHERE q.state='done' AND json_extract(q.result,'$.review')=1"""):
        if not summary:
            continue
        row = json.loads(raw)
        yield (
            "survey/" + row["transit"],
            tic,
            [n],
            json.loads(summary),
            row.get("stellar_period"),
        )
    for key, tic, n, raw in db.execute(
        "SELECT run,tic,sector,data FROM split_reviews WHERE state='recheck'"
    ):
        row = json.loads(raw)
        yield "split/" + key, tic, [n], row["fit"], row.get("stellar_period")
    for key, tic, raw in db.execute(
        "SELECT key,tic,data FROM deep_reviews WHERE state='inspect'"
    ):
        row = json.loads(raw)
        yield (
            "deep/" + key,
            tic,
            row["training"],
            row["fit"],
            row.get("stellar_periods", {}).get(str(row["training"][0])),
        )


def plan(db):
    """Consider each unique frozen fit; only revisit if a new sector arrives."""
    existing = dict(
        db.execute("SELECT id,spec FROM expert_cases WHERE state!='superseded'")
    )
    selected = {}
    for key, tic, train, fit, rotation in sources(db):
        fields = ["period_d", "epoch_bjd_tdb", "duration_h", "depth"]
        if not train or not all(
            np.isfinite(fit.get(k) or 0) and (fit.get(k) or 0) > 0 for k in fields
        ):
            continue
        others = [
            n
            for (n,) in db.execute(
                """SELECT sector FROM auto_queue WHERE tic=? AND state='done'
            AND json_extract(result,'$.recycled') IS NULL ORDER BY sector""",
                (tic,),
            )
            if n not in train
        ]
        spec = s.dumps(
            dict(
                train=train,
                fit={k: fit[k] for k in fields},
                rotation=rotation,
                others=others,
            )
        )
        if existing.pop(key, None) != spec:
            selected[key] = (tic, train[0], fit["period_d"], spec)
    # Backfill a new diagnostic for older four-check cases, once only.
    advance = [
        key
        for (key,) in db.execute("""SELECT id FROM expert_cases c WHERE state='inspect'
           AND NOT EXISTS(SELECT 1 FROM expert_tasks t WHERE t.id=c.id AND t.role='Recovery')""")
    ]
    if not selected and not existing and not advance:
        return
    db.execute("BEGIN IMMEDIATE")
    for key in advance:
        db.execute(
            "INSERT OR IGNORE INTO expert_tasks(id,role) VALUES(?,'Recovery')", (key,)
        )
        db.execute(
            "UPDATE expert_cases SET state='pending',reason='Awaiting independent period search' WHERE id=?",
            (key,),
        )
    for key in existing:
        db.execute("DELETE FROM expert_tasks WHERE id=?", (key,))
        db.execute(
            "UPDATE expert_cases SET state='superseded',spec='' WHERE id=?", (key,)
        )
    for key, (tic, n, p, spec) in selected.items():
        db.execute("DELETE FROM expert_tasks WHERE id=?", (key,))
        db.execute(
            """INSERT OR REPLACE INTO expert_cases VALUES(?,?,?,?,?,'pending','',unixepoch())""",
            (key, tic, n, p, spec),
        )
        db.executemany(
            "INSERT OR REPLACE INTO expert_tasks(id,role) VALUES(?,?)",
            [(key, r) for r in FIRST],
        )


def harmonic_groups(t, y, fit, found):
    """Measure depth by cycle class when two fits suggest an integer alias."""
    short, long = sorted((fit, found), key=lambda f: f["period_d"])
    ratio = long["period_d"] / short["period_d"]
    step = round(ratio)
    if not 2 <= step <= 10 or abs(ratio / step - 1) > 0.005:
        return None
    groups = [[] for _ in range(step)]
    for event in recurrence.check(t, y, short)["events"]:
        if event["depth"] is not None:
            k = round((event["mid"] - short["epoch_bjd_tdb"]) / short["period_d"])
            groups[k % step].append(event["depth"])
    return dict(
        multiple=step,
        counts=list(map(len, groups)),
        medians_ppm=[round(float(np.median(g)) * 1e6) if g else None for g in groups],
    )


def assess(kind, tic, n, spec):
    fit = spec["fit"]
    warnings = []
    if kind == "Recovery":
        # Choose by sector distance alone. This reuses a checked sector and is
        # an additional diagnostic, never a second independent observation.
        other = min(spec["others"], key=lambda i: (abs(i - n), i))
        if other in spec["train"]:
            raise ValueError("Training sector in recovery")
        t, y, _, rec = vetting.curve(tic, other)
        result = vetting.fit_parts([vetting.prepare(t, y)], 0.3, 10.0)
        found = result["fit"]
        # Compare only after fitting. Do not constrain the search to the old period.
        p = fit["period_d"]
        rel = found["period_d"] / p
        aligned = []
        for edge in (t[0], t[-1]):
            mid = fit["epoch_bjd_tdb"] + round((edge - fit["epoch_bjd_tdb"]) / p) * p
            aligned.append(
                float(
                    abs(
                        (mid - found["epoch_bjd_tdb"] + found["period_d"] / 2)
                        % found["period_d"]
                        - found["period_d"] / 2
                    )
                    * 24
                )
            )
        groups = harmonic_groups(t, y, fit, found)
        if groups:
            warnings.append(f"Possible {groups['multiple']}:1 period alias")
        if abs(rel - 1) > 0.005:
            warnings.append("Different strongest period in recovery sector")
        if max(aligned) > fit["duration_h"] / 2:
            warnings.append("Predicted transit times diverge")
        if found["score"] < 7 or found["events"] < 3 or (result["ratio"] or 0) < 1.2:
            warnings.append("Limited independent fit support")
        if (
            found["odd_even_z"] is None
            or found["odd_even_z"] > 4
            or found["secondary_z"] is None
            or abs(found["secondary_z"]) > 4
        ):
            warnings.append("Parity or opposite-phase caution on refit")
        return dict(
            sector=other,
            sha256=rec["sha256"],
            fit=found,
            ratio=result["ratio"],
            offset_hours=aligned,
            harmonic=groups,
            warnings=warnings,
        )
    if kind == "Timing":
        # Frozen predictions; never choose sectors by the strength of a dip.
        checks = []
        for sector in spec["others"]:
            if sector in spec["train"]:
                raise ValueError("Training sector in holdout")
            test = vetting.check(tic, sector, fit)
            if test["state"] == "Repeat to inspect":
                warnings.extend(test["warnings"])
                if (
                    not 0.5 * fit["depth"]
                    <= (test.get("depth") or 0)
                    <= 2 * fit["depth"]
                ):
                    warnings.append("Depth mismatch")
                if "residual_depth" not in test:
                    warnings.append("Missing variability control")
            checks.append(test)
        return dict(warnings=warnings, checks=checks)
    if kind == "Variability":
        return vetting.screen(tic, n, fit, spec.get("rotation"))
    t, y, meta, rec = vetting.curve(tic, n)
    if kind == "Detector":
        peers = vetting.field_controls(tic, n, fit, meta, 5)
        if any(x["state"] == "Repeat to inspect" for x in peers):
            warnings.append("Timing shared with detector peer")
        usable = sum(
            x["state"] in ("Repeat to inspect", "Weak at fixed times") for x in peers
        )
        return dict(peers=peers, usable=usable, warnings=warnings, sha256=rec["sha256"])
    if kind != "Aliases":
        raise ValueError("Unknown role")
    events = recurrence.check(t, y, fit)["events"]
    warnings.extend(vetting.cycle_warnings(events, fit))
    alt = recurrence.check(
        t, y, dict(fit, epoch_bjd_tdb=fit["epoch_bjd_tdb"] + fit["period_d"] / 2)
    )
    if alt["state"] == "Repeat to inspect":
        warnings.append("Opposite-phase dip")
    return dict(
        warnings=warnings,
        opposite=alt["state"],
        covered=sum(ev["depth"] is not None for ev in events),
        sha256=rec["sha256"],
    )


def decide(results):
    if not all(k in results for k in FIRST):
        return "pending", "Waiting for specialists"
    errors = [k for k in results if "error" in results[k]]
    if errors:
        return "incomplete", "Missing checks · " + ", ".join(errors)
    reasons = sorted({w for r in results.values() for w in r["warnings"]})
    if reasons:
        return "caution", " · ".join(reasons)
    checks = results["Timing"]["checks"]
    hits = [x["sector"] for x in checks if x["state"] == "Repeat to inspect"]
    weak = [x["sector"] for x in checks if x["state"] == "Weak at fixed times"]
    if not hits:
        if weak:
            return "weak", "No repeat at predicted times"
        return "awaiting", "Needs another usable sector"
    if weak:
        return "mixed", "Repeat and non-repeat across sectors"
    if results["Detector"]["usable"] < 3 or results["Aliases"]["covered"] < 3:
        return "incomplete", "Insufficient comparison stars or cycles"
    return "inspect", "Frozen timing repeats in " + ", ".join(
        f"S{n}" for n in hits
    ) + " · verify host independently"


def finish(db, key, spec, kind, identifier, result):
    db.execute("BEGIN IMMEDIATE")
    if not db.execute(
        "SELECT 1 FROM expert_cases WHERE id=? AND spec=?", (key, spec)
    ).fetchone():
        return
    if (
        "error" in result
        and db.execute(
            "SELECT tries FROM expert_tasks WHERE id=? AND role=?", (key, kind)
        ).fetchone()[0]
        < 2
    ):
        db.execute(
            "UPDATE expert_tasks SET tries=tries+1,due=unixepoch()+300 WHERE id=? AND role=?",
            (key, kind),
        )
        return
    db.execute(
        "UPDATE expert_tasks SET data=?,owner=?,tries=tries+1 WHERE id=? AND role=? AND data IS NULL",
        (s.dumps(deep._finite(result)), identifier, key, kind),
    )
    results = {
        r: json.loads(d)
        for r, d in db.execute(
            "SELECT role,data FROM expert_tasks WHERE id=? AND data IS NOT NULL", (key,)
        )
    }
    state, reason = decide(results)
    if state == "inspect" and "Recovery" not in results:
        db.execute(
            "INSERT OR IGNORE INTO expert_tasks(id,role) VALUES(?,'Recovery')", (key,)
        )
        state, reason = "pending", "Awaiting independent period search"
    db.execute(
        "UPDATE expert_cases SET state=?,reason=?,updated=unixepoch() WHERE id=?",
        (state, reason, key),
    )
    db.execute(
        "UPDATE search_instances SET status='Cooling',completed=completed+?,last=? WHERE id=?",
        (
            int("error" not in result),
            f"{kind} · TIC {db.execute('SELECT tic FROM expert_cases WHERE id=?', (key,)).fetchone()[0]} · {state}",
            identifier,
        ),
    )


def shortlist(db, kind, band, *, oldest=False):
    """One slot per star. Rotate oldest-first turns with finishing partial cases."""
    ordering = "updated,id" if oldest else "started DESC, updated,id"
    return db.execute(
        f"""
        WITH ready AS (
          SELECT c.id,c.tic,c.updated, t.tries,
          (c.reason!='') AS started,
          row_number() OVER (PARTITION BY c.tic ORDER BY t.tries,c.updated,c.id) AS pos
          FROM expert_tasks t JOIN expert_cases c USING(id)
          WHERE t.role=? AND t.data IS NULL AND due<=unixepoch() AND c.state='pending'
          AND (? IS NULL OR (c.period>=? AND c.period<?))
        ), chosen AS (
          SELECT id, row_number() OVER (ORDER BY {ordering}) AS priority
          FROM ready WHERE pos=1 ORDER BY priority LIMIT 16
        )
        SELECT c.id,c.tic,c.source,c.spec FROM chosen JOIN expert_cases c USING(id)
        ORDER BY priority""",
        (kind, band, band, 1 if band == 0.3 else 10.00000001),
    ).fetchall()


def dispatch(identifier):
    current = instances.active(identifier)
    if not current:
        return False
    band = instances.BANDS[current[0]]
    preferred = a.get(f"role_{identifier}") or role(identifier)
    if preferred not in ROLES:
        preferred = role(identifier)
    db = a.reader()
    for kind in dict.fromkeys([preferred, "Recovery", *ROLES]):
        jobs = shortlist(
            db, kind, band, oldest=(int(time.time() / 5) + identifier) % 4 == 0
        )
        for key, tic, n, spec in jobs:
            with instances.lock(f"claims/tic-{tic}") as held:
                if not held:
                    continue
                if not db.execute(
                    "SELECT 1 FROM expert_tasks JOIN expert_cases USING(id) WHERE id=? AND role=? AND data IS NULL AND due<=unixepoch() AND spec=? AND state='pending'",
                    (key, kind, spec),
                ).fetchone():
                    continue
                if not instances.active(identifier) or not a.get("enabled"):
                    return False
                instances.status(identifier, f"{kind} · TIC {tic}")
                try:
                    result = assess(kind, tic, n, json.loads(spec))
                except (ValueError, KeyError, TypeError, OSError) as exc:
                    result = dict(error=str(exc)[:160])
                with a.db() as writer:
                    finish(writer, key, spec, kind, identifier, result)
                return True
    return False


def snapshot():
    """One small shared queue refresh instead of rebuilding 13 identical plans."""
    with instances.lock("expert-plan") as held:
        if held and time.time() - a.get("expert_plan_at", 0) > 30:
            with a.db() as db:
                plan(db)
            with a.db() as db:
                _, jobs = deep.queue(db)
            # Preserve a supply in each period band even if one dominates the front.
            short = [j for j in jobs if j[2]["minimum_days"] == 0.3][:100]
            long = [j for j in jobs if j[2]["minimum_days"] == 1.0][:100]
            selected = {j[1] for j in jobs[:160] + short + long}
            a.put(
                expert_plan=[j for j in jobs if j[1] in selected],
                expert_plan_at=time.time(),
            )
    return a.get("expert_plan", [])


def summary(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='expert_cases'"
    ).fetchone():
        return []
    counts = dict(
        db.execute(
            "SELECT state,count(*) FROM expert_cases WHERE state!='superseded' GROUP BY state"
        )
    )
    completed = dict(
        db.execute(
            "SELECT role,count(*) FROM expert_tasks WHERE data IS NOT NULL AND json_extract(data,'$.error') IS NULL GROUP BY role"
        )
    )
    lines = [
        "Specialist checks · "
        + " · ".join(f"{r} {completed.get(r, 0)}" for r in ROLES),
        "Preliminary fits · " + " · ".join(f"{k} {v}" for k, v in counts.items()),
    ]
    from . import evidence

    lines.extend(evidence.lines(db))
    return lines
