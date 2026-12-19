"""Independent, low-priority processes for cached TESS searches."""

import asyncio
import fcntl
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager

from . import autonomy as a
from . import deep_review as deep
from . import split_review
from . import store as s

BANDS = {"All periods": None, "Short · 0.3–1 d": 0.3, "Long · 1–10 d": 1.0}


@contextmanager
def lock(name):
    path = s.ROOT / f"{name}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
        else:
            yield handle


def busy(name):
    with lock(name) as acquired:
        return acquired is None


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS search_instances(
        id INTEGER PRIMARY KEY AUTOINCREMENT, band TEXT NOT NULL,
        state TEXT DEFAULT 'active', target TEXT, pid INTEGER,
        status TEXT DEFAULT 'Starting', last TEXT DEFAULT '', completed INTEGER DEFAULT 0)""")


def create(band):
    if band not in BANDS:
        raise ValueError("Unknown period range")
    with a.db() as db:
        initialize(db)
        return db.execute(
            "INSERT INTO search_instances(band) VALUES(?)", (band,)
        ).lastrowid


def change(identifier, state):
    if state not in ("paused", "active", "closed"):
        raise ValueError("Unknown instance action")
    with a.db() as db:
        db.execute(
            "UPDATE search_instances SET state=? WHERE id=? AND state!='closed'",
            (state, identifier),
        )


def rows(db):
    return db.execute("""SELECT id,band,state,target,pid,status,last,completed
        FROM search_instances WHERE state!='closed' OR target IS NOT NULL ORDER BY id""").fetchall()


def describe(args):
    sectors = " + ".join(f"S{n}" for n in args["sectors"])
    return f"TIC {args['tic']}   ·   {sectors} → S{args['holdout']}   ·   {args['minimum_days']:g}–{args['maximum_days']:g} d"


def active(identifier):
    return (
        a.reader()
        .execute(
            "SELECT band FROM search_instances WHERE id=? AND state='active'",
            (identifier,),
        )
        .fetchone()
    )


def status(identifier, text):
    with a.db() as db:
        db.execute(
            "UPDATE search_instances SET status=?,target=NULL WHERE id=?",
            (text, identifier),
        )


async def dispatch(call, identifier=None):
    """A star stays locked through the result commit, including for timer jobs."""
    with a.db() as db:
        _, jobs = deep.queue(db)
    band = None
    if identifier is not None:
        row = active(identifier)
        if not row:
            return len(jobs), False
        band = BANDS[row[0]]
    for job in jobs:
        tries, key, args = job
        if band is not None and args["minimum_days"] != band:
            continue
        with lock(f"claims/tic-{args['tic']}") as acquired:
            if not acquired:
                continue
            # The queue snapshot may predate another process's result.
            with a.db() as db:
                saved = db.execute(
                    "SELECT state,attempts FROM deep_reviews WHERE key=?", (key,)
                ).fetchone()
                if saved and saved != ("error", tries):
                    continue
                if identifier is not None:
                    claimed = db.execute(
                        """UPDATE search_instances SET target=?,status='Fitting'
                        WHERE id=? AND state='active'""",
                        (json.dumps(args), identifier),
                    ).rowcount
                    if not claimed:
                        return len(jobs), False
            state = await deep.run_job(call, job, identifier)
            if identifier is not None:
                with a.db() as db:
                    db.execute(
                        """UPDATE search_instances SET target=NULL,status='Cooling',
                        last=?,completed=completed+? WHERE id=?""",
                        (
                            f"TIC {args['tic']} · {state}\n{args['minimum_days']:g}–{args['maximum_days']:g} d · test S{args['holdout']}",
                            state != "error",
                            identifier,
                        ),
                    )
            return len(jobs) - 1, True
    if identifier is not None:
        return len(jobs), split_review.dispatch(identifier, band)
    return len(jobs), False


async def fit(name, tic, sectors, minimum_days, maximum_days, holdout):
    from . import vetting

    return vetting.search(tic, sectors, minimum_days, maximum_days, holdout)


def ensure_running():
    """Reserve each worker before spawning. The child inherits the lock across exec."""
    with a.db() as db:
        initialize(db)
        sessions = rows(db)
    for i, _, state, *_ in sessions:
        with lock(f"workers/search-{i}") as handle:
            if not handle:
                continue
            if state != "active" or not active(i):
                status(i, "Stopped")
                continue
            with (s.ROOT / "instances.log").open("a") as log:
                fd = handle.fileno()
                status(i, "Starting")
                subprocess.Popen(
                    [sys.executable, "-m", "kepler.instances", str(i), str(fd)],
                    pass_fds=(fd,),
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    start_new_session=True,
                    env=dict(
                        os.environ,
                        OPENBLAS_NUM_THREADS="1",
                        OMP_NUM_THREADS="1",
                        MKL_NUM_THREADS="1",
                        VECLIB_MAXIMUM_THREADS="1",
                    ),
                )


def completed_count():
    return (
        a.reader()
        .execute("SELECT count(*) FROM auto_queue WHERE state='done'")
        .fetchone()[0]
    )


def worker(identifier):
    os.nice(10)
    with a.db() as db:
        db.execute(
            "UPDATE search_instances SET pid=? WHERE id=?", (os.getpid(), identifier)
        )
    try:
        while active(identifier):
            idle_at = None
            try:
                delay, reason = a.pace()
                if not a.get("enabled"):
                    reason = "Survey paused"
                elif a.storage_limit():
                    reason = "Storage limit"
                if reason:
                    status(identifier, reason)
                    delay = 15
                else:
                    before = completed_count()
                    _, worked = asyncio.run(dispatch(fit, identifier))
                    if not worked:
                        idle_at = before
                        status(identifier, "Caught up · watching for data")
                        delay = 45
            except Exception as exc:
                print(
                    time.strftime("%H:%M:%S"),
                    f"instance {identifier} error:",
                    type(exc).__name__,
                    str(exc)[:180],
                    file=sys.stderr,
                    flush=True,
                )
                status(identifier, f"Error · {str(exc)[:140]}")
                delay = 30
            for second in range(max(1, delay)):
                if not active(identifier):
                    break
                time.sleep(1)
                # Cheap indexed poll. Stagger the workers instead of waking the
                # entire pool on every commit. Keep a fallback for overdue retries.
                if (
                    idle_at is not None
                    and (second + identifier) % 5 == 0
                    and completed_count() != idle_at
                ):
                    break
    finally:
        with a.db() as db:
            db.execute(
                "UPDATE search_instances SET pid=NULL,target=NULL WHERE id=?",
                (identifier,),
            )


if __name__ == "__main__":
    i, descriptor = map(int, sys.argv[1:])
    with os.fdopen(descriptor, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        worker(i)
