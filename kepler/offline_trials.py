"""Local-only R&D. Separate ledgers keep simulations out of survey evidence."""

import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from . import autonomy as a
from . import store


@contextmanager
def ledger():
    store.ROOT.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(store.ROOT / "joint-long-v1.sqlite", timeout=15)
    try:
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS trials(
            id INTEGER PRIMARY KEY, tic INTEGER UNIQUE, spec TEXT,
            worker INTEGER, started INTEGER, result TEXT)""")
            db.execute(
                "CREATE INDEX IF NOT EXISTS pending ON trials(id,started) WHERE result IS NULL"
            )
            yield db
    finally:
        db.close()


def plan():
    """Freeze eligible completed study subjects, excluding prior joint pilots."""
    with ledger() as db:
        if db.execute("SELECT 1 FROM trials LIMIT 1").fetchone():
            return
    excluded = set()
    for name in ("joint-plan.json", "joint-stress-plan.json"):
        path = Path(__file__).resolve().parents[1] / "exports" / name
        excluded.update(r["tic"] for r in json.loads(path.read_text()))
    conn = a.reader()
    rows = conn.execute("""SELECT r.tic, family, group_concat(q.sector)
        FROM rd_star r JOIN rd_round USING(family,num) JOIN auto_queue q ON q.tic=r.tic
        WHERE decision IS NOT NULL AND q.state='done'
        AND json_extract(q.result,'$.recycled') IS NULL AND json_array_length(q.target,'$.known')=0
        GROUP BY r.tic HAVING count(*)>=3 ORDER BY (r.tic*13007)%1000003,r.tic""").fetchall()
    specs = []
    for tic, family, nums in rows:
        if tic in excluded:
            continue
        sectors = sorted(map(int, nums.split(",")))
        for i in range(len(sectors) - 1, 1, -1):
            triple = sectors[i - 2 : i + 1]
            if triple[-1] - triple[0] != 2:
                continue
            datasets = [
                store.cached_dataset(f"tic-{tic}-s{n}", connection=conn) for n in triple
            ]
            if not all(datasets):
                continue
            hashes = [d["files"][0]["sha256"] for d in datasets]
            if all(store.present(digest) for digest in hashes):
                specs.append(
                    (
                        tic,
                        store.dumps(
                            dict(tic=tic, family=family, sectors=triple, hashes=hashes)
                        ),
                    )
                )
                break
    with ledger() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM trials LIMIT 1").fetchone():
            return
        db.executemany("INSERT INTO trials(tic,spec) VALUES(?,?)", specs)
    print(len(specs), "eligible stars")


def claim(worker):
    with ledger() as db:
        return db.execute(
            """UPDATE trials SET worker=?,started=unixepoch()
          WHERE id=(SELECT id FROM trials WHERE result IS NULL AND
          (started IS NULL OR started<unixepoch()-1800) ORDER BY id LIMIT 1)
          RETURNING id,spec,started""",
            (worker,),
        ).fetchone()


def step(worker):
    from . import instances
    from .joint_trial import replay

    job = claim(worker)
    if not job:
        return False
    i, raw, started = job
    spec = json.loads(raw)
    tic = spec["tic"]
    try:
        if not all(store.present(h) for h in spec["hashes"]):
            raise FileNotFoundError("Input unavailable")
        instances.status(worker, f"R&D · TIC {tic} · 3–9.7 d")
        result = replay(spec, i - 1, stress=True, long_period=True)
        outcome = "trial complete"
        encoded = store.dumps(result)
    except FileNotFoundError:
        # The recycler may have moved a file between preflight and reading.
        # Retain the retry timeout but release ownership of this deferred row.
        with ledger() as db:
            db.execute(
                "UPDATE trials SET worker=NULL WHERE id=? AND worker=? AND started=? AND result IS NULL",
                (i, worker, started),
            )
        instances.status(worker, f"Deferred · TIC {tic} · missing local input")
        return True
    except Exception as exc:
        outcome = f"{type(exc).__name__} · {str(exc)[:120]}"
        encoded = store.dumps(dict(**spec, error=outcome))
    with ledger() as db:
        saved = db.execute(
            """UPDATE trials SET result=? WHERE id=? AND worker=? AND started=? AND result IS NULL""",
            (encoded, i, worker, started),
        ).rowcount
    with a.db() as db:
        db.execute(
            "UPDATE search_instances SET last=? WHERE id=? AND ?",
            (f"R&D · TIC {tic} · {outcome}", worker, saved),
        )
    return True


@contextmanager
def reader():
    """Open the existing study without initializing a database or taking a write lock."""
    path = store.ROOT / "joint-long-v1.sqlite"
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.05)
    ) as db:
        db.execute("BEGIN")
        yield db


def progress():
    try:
        with reader() as db:
            total, done, errors = db.execute("""SELECT count(*),count(result),
              count(json_extract(result,'$.error')) FROM trials""").fetchone()
    except sqlite3.OperationalError:
        return "Downloads paused · waiting for trial counts"
    return f"Downloads paused · R&D simulations {done:,} / {total:,} finished · {errors:,} errors · {total - done:,} pending · excluded from survey flags"


def report():
    from .joint_trial import summarize

    with reader() as db:
        records = db.execute("""SELECT result, CASE WHEN result IS NULL THEN spec END,
            started >= unixepoch()-1800 AND worker IS NOT NULL FROM trials ORDER BY id""").fetchall()
    rows = []
    missing = leased = 0
    for raw, spec, claimed in records:
        if raw is not None:
            rows.append(json.loads(raw))
        elif not all(store.present(h) for h in json.loads(spec)["hashes"]):
            missing += 1
        elif claimed:
            leased += 1
    return dict(
        planned=len(records),
        pending=len(records) - len(rows),
        missing_inputs=missing,
        leased=leased,
        **summarize(rows, True),
    )


if __name__ == "__main__":
    import sys

    if "--plan" in sys.argv:
        plan()
    print(json.dumps(report(), indent=2))
