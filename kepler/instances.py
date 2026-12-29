"""Independent, low-priority processes for cached TESS searches."""

import asyncio
import fcntl
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import contextmanager

from . import autonomy as a
from . import deep_review as deep
from . import split_review
from . import store as s

BANDS = {"All periods": None, "Short · 0.3–1 d": 0.3, "Long · 1–10 d": 1.0}


@contextmanager
def lock(name, *, wait=False):
    path = s.ROOT / f"{name}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        try:
            fcntl.flock(
                handle, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB
            )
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
            "UPDATE search_instances SET status=?1,target=NULL WHERE id=?2 AND (status IS NOT ?1 OR target IS NOT NULL)",
            (text, identifier),
        )


def scan_one(identifier):
    """Idle instance workers help scan queued observations instead of waiting."""
    from . import fleet

    if not a.get("enabled") or fleet.pace()[1]:
        return False
    if not active(identifier):
        return False
    limit = a.admission()
    if limit == 0 or a.at_capacity(a.reader(), limit):
        return False
    row = a.claim(limit)
    if not row:
        return False
    seq, sector, raw, result, tries = row
    tic = json.loads(raw)["tic"]
    try:
        with a.db() as db:
            if not db.execute(
                "UPDATE search_instances SET status=? WHERE id=? AND state='active'",
                (f"Scanning S{sector} · TIC {tic}", identifier),
            ).rowcount:
                db.execute(
                    "UPDATE auto_queue SET state='waiting' WHERE seq=? AND state='running'",
                    (seq,),
                )
                return False
        state = a.scan_row(row)
        if state == "done" and a.get("stream_pipeline", False):
            from . import triage

            # If another sector is still running, the durable queue takes over.
            triage.step(identifier, only=seq)
        if state == "waiting" and a.get("stream_pipeline", False):
            time.sleep(1)
        with a.db() as db:
            db.execute(
                """UPDATE search_instances SET status='Cooling',last=?,completed=completed+?
                WHERE id=?""",
                (f"TIC {tic} · S{sector} · {state}", state == "done", identifier),
            )
        return True
    except Exception as exc:
        print(
            time.strftime("%H:%M:%S"),
            f"instance {identifier} scan error:",
            type(exc).__name__,
            str(exc)[:180],
            file=sys.stderr,
            flush=True,
        )
        with a.db() as db:
            db.execute(
                "UPDATE auto_queue SET state=CASE WHEN tries>=2 THEN 'error' ELSE 'retry' END,tries=tries+1 WHERE seq=? AND state='running'",
                (seq,),
            )
            db.execute(
                "UPDATE search_instances SET status='Cooling' WHERE id=?", (identifier,)
            )
        return True


async def dispatch(call, identifier=None, *, snapshot=None):
    """A star stays locked through the result commit, including for timer jobs."""
    if snapshot is None:
        with a.db() as db:
            _, jobs = deep.queue(db)
    else:
        jobs = snapshot
    band = None
    if identifier is not None:
        row = active(identifier)
        if not row:
            return len(jobs), False
        band = BANDS[row[0]]
    for index, job in enumerate(jobs):
        tries, key, args = job
        if band is not None and args["minimum_days"] != band:
            continue
        with lock(f"claims/tic-{args['tic']}") as acquired:
            if not acquired:
                continue
            # The queue snapshot may predate another process's result.
            saved = (
                a.reader()
                .execute("SELECT state,attempts FROM deep_reviews WHERE key=?", (key,))
                .fetchone()
            )
            if saved and saved != ("error", tries):
                continue
            if identifier is not None:
                with a.db() as db:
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
            remaining = len(jobs) - 1
            if snapshot is not None:
                del snapshot[: index + 1]
            return remaining, True
    if snapshot is not None:
        snapshot.clear()
    if identifier is not None:
        return len(jobs), split_review.dispatch(identifier, band)
    return len(jobs), False


async def fit(name, tic, sectors, minimum_days, maximum_days, holdout):
    from . import vetting

    # Reactivate previously released measurements only when a later sector needs them.
    for n in [*sectors, holdout]:
        ds = s.cached_dataset(f"tic-{tic}-s{n}")
        if ds and not s.present(ds["files"][0]["sha256"]):
            from .recycle import restore

            restore(ds["files"][0])
    return vetting.search(tic, sectors, minimum_days, maximum_days, holdout)


def resident_ids(sessions, elapsed):
    """After memory pressure, resume one worker per role before adding replicas."""
    active_ids = sorted(i for i, _, state, *_ in sessions if state == "active")
    if elapsed < 30:
        return set()
    if elapsed >= 900:
        return set(active_ids)
    from .specialists import role

    first = {}
    for i in active_ids:
        first.setdefault(role(i), i)
    selected = set(first.values())
    extra = [i for i in active_ids if i not in selected]
    selected.update(extra[: int(elapsed // 120)])
    return selected


def reserve_idle(leases):
    """Hold deferred worker slots across polls so older desktop launchers also wait."""
    with a.db() as db:
        initialize(db)
        sessions = rows(db)
    elapsed = time.time() - a.get("memory_pressure_at", 0)
    permitted = resident_ids(sessions, elapsed if elapsed >= 0 else 900)
    deferred = {i for i, _, state, *_ in sessions if state == "active"} - permitted
    for i in set(leases) - deferred:
        leases.pop(i).__exit__(None, None, None)
    for i in sorted(deferred - set(leases)):
        scope = lock(f"workers/search-{i}")
        if scope.__enter__() is None:
            scope.__exit__(None, None, None)
            continue
        leases[i] = scope
        status(i, "Waiting for memory recovery")


def ensure_running():
    """Reserve each worker before spawning. The child inherits the lock across exec."""
    with a.db() as db:
        initialize(db)
        sessions = rows(db)
    pressure = a.get("memory_pressure_at", 0)
    allowed = resident_ids(
        sessions, time.time() - pressure if pressure <= time.time() else 900
    )
    for i, _, state, *_ in sessions:
        with lock(f"workers/search-{i}") as handle:
            if not handle:
                continue
            if state != "active" or not active(i):
                status(i, "Stopped")
                continue
            if i not in allowed:
                status(i, "Waiting for memory recovery")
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


def idle_trial(identifier):
    """Only take an offline trial after exhausting normal work and scan slots."""
    from . import offline_trials

    if not active(identifier) or not a.get("enabled") or a.pace()[1]:
        return False
    state = a.storage_status()
    if (
        state["storage_limit"]
        or min(state["disk_headroom_gib"], state["growth_headroom_gib"]) < 0.08
    ):
        return False
    return offline_trials.step(identifier)


def worker(identifier):
    if not a.get("full_speed_workers", False):
        os.nice(10)
    with a.db() as db:
        db.execute(
            "UPDATE search_instances SET pid=? WHERE id=?", (os.getpid(), identifier)
        )
    snapshot = []
    refresh_at = 0
    from . import fleet, specialists, target_focus, triage

    monitor = fleet.Monitor(identifier)
    generation = a.get("worker_generation", 0)
    threading.Thread(target=monitor.watch, daemon=True).start()

    next_check = 0
    try:
        while active(identifier):
            idle_at = None
            try:
                monitor.beat()
                if generation != a.get("worker_generation", 0):
                    return
                delay, reason = fleet.pace()
                if reason == "memory pressure":
                    a.put(memory_pressure_at=time.time())
                    status(identifier, "Waiting for memory recovery")
                    return
                if not a.get("enabled"):
                    reason = "Survey paused"
                elif not reason and a.get("stream_pipeline", False):
                    from . import pipeline

                    if pipeline.step(identifier):
                        monitor.tasks += 1
                    else:
                        time.sleep((5 if a.storage_limit() else 1) + identifier / 20)
                    continue
                elif not reason and triage.requested():
                    if triage.step(identifier):
                        continue
                    status(identifier, "Offline triage idle · downloads paused")
                    time.sleep(5)
                    continue
                elif not reason and a.storage_limit():
                    reason = "Storage limit"
                if reason:
                    status(identifier, reason)
                    delay = 15
                elif target_focus.step(identifier):
                    continue
                elif a.get("downloads_paused", False) and a.get(
                    "offline_trials", False
                ):
                    from . import offline_trials

                    if offline_trials.step(identifier):
                        continue
                    status(identifier, "R&D queue drained · downloads paused")
                    delay = 15
                else:
                    expert = a.get("specialists_enabled", False)
                    if expert and time.monotonic() >= next_check:
                        next_check = time.monotonic() + 1
                        if specialists.dispatch(identifier):
                            next_check = time.monotonic() + 1
                            continue
                    before = completed_count()
                    # Reuse a small queue slice. Per-star locks and a fresh state
                    # check still guard every individual claim.
                    if not snapshot or time.monotonic() >= refresh_at:
                        if expert:
                            snapshot = specialists.snapshot()
                        else:
                            with a.db() as db:
                                _, jobs = deep.queue(db)
                            snapshot = jobs[:160]
                            del jobs
                        refresh_at = time.monotonic() + 15
                    _, worked = asyncio.run(
                        dispatch(fit, identifier, snapshot=snapshot)
                    )
                    if not worked:
                        row = active(identifier)
                        if row and BANDS[row[0]] != 0.3:
                            from . import calibration

                            worked = calibration.idle(identifier, delay)
                    if not worked:
                        worked = scan_one(identifier)
                    if not worked and a.get("idle_trials", False):
                        worked = idle_trial(identifier)
                    if worked:
                        delay = 0
                    else:
                        idle_at = before
                        limit = a.admission()
                        if limit == 0:
                            status(identifier, "Waiting for disk headroom")
                        elif a.at_capacity(a.reader(), limit):
                            status(
                                identifier,
                                f"Storage pacing · {limit} scan slots in use",
                            )
                        else:
                            status(identifier, "Caught up · watching for data")
                        delay = 15
            except Exception as exc:
                monitor.errors += 1
                print(
                    time.strftime("%H:%M:%S"),
                    f"instance {identifier} error:",
                    type(exc).__name__,
                    str(exc)[:180],
                    file=sys.stderr,
                    flush=True,
                )
                if isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc):
                    # A reporter or checkpoint can outlast the busy timeout.
                    # Retry without an additional status write on the same lock.
                    delay = 2
                else:
                    status(identifier, f"Error · {str(exc)[:140]}")
                    delay = 30
            for second in range(max(0, delay)):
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
        monitor.finished.set()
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
