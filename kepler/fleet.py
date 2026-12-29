"""Resource checks shared by the stellar processes and a bounded health journal."""

import json
import os
import subprocess
import sys
import threading
import time

from . import autonomy as a
from . import instances, stage_metrics

STALL_SECONDS = 900


def pace():
    """One macOS power and pressure probe per two seconds across the pool."""

    def recent():
        sample = a.get("worker_pace", {})
        if 0 <= time.time() - sample.get("at", 0) < 2:
            return sample["delay"], sample["reason"]

    cached = recent()
    if cached:
        return cached
    with instances.lock("workers/power", wait=True):
        cached = recent()
        if cached:
            return cached
        delay, reason = a.pace()
        a.put(worker_pace=dict(at=time.time(), delay=delay, reason=reason))
        return delay, reason


def network_failure(exc):
    """Pause stellar intake after a cluster of exhausted transient requests."""
    from requests import RequestException

    if isinstance(exc, RequestException):
        if (
            exc.response is not None
            and exc.response.status_code < 500
            and exc.response.status_code not in (408, 429)
        ):
            return False
    elif not isinstance(exc, OSError) or str(exc) != "Request retry budget exhausted":
        return False
    with instances.lock("workers/network", wait=True):
        now = time.time()
        previous = a.get("archive_health", {})
        failures = [t for t in previous.get("failures", []) if 0 <= now - t < 120]
        failures.append(now)
        until = previous.get("until", 0)
        if len(failures) >= 3 and now >= until:
            until = now + 120
        a.put(archive_health=dict(failures=failures[-16:], until=until))
        return now < until


def overnight(delay):
    """The existing minute timer renews a short idle-sleep assertion on AC."""
    remaining = int(a.get("awake_until", 0) - time.time())
    if a.get("awake_on_ac", False) and a.get("enabled", False):
        remaining = 140
    if sys.platform == "darwin" and delay == 2 and remaining > 0:
        subprocess.Popen(
            ["/usr/bin/caffeinate", "-i", "-t", str(min(140, remaining))],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )


class Monitor:
    """A hung worker can only retire itself. The timer replaces it after lock release."""

    def __init__(self, identifier):
        self.identifier = identifier
        self.last = time.monotonic()
        self.start = time.time()
        self.next_write = 0
        self.finished = threading.Event()
        self.tasks = 0
        self.errors = 0

    def beat(self):
        self.last = time.monotonic()
        if self.last >= self.next_write:
            self.next_write = self.last + 30
            a.put(
                **{
                    f"worker_health_{self.identifier}": dict(
                        pid=os.getpid(),
                        started=self.start,
                        at=time.time(),
                        tasks=self.tasks,
                        errors=self.errors,
                        cpu_s=round(time.process_time(), 2),
                    )
                }
            )

    def watch(self):
        while not self.finished.wait(30):
            if time.monotonic() - self.last > STALL_SECONDS:
                print(
                    f"Worker {self.identifier} stalled, restarting",
                    file=sys.stderr,
                    flush=True,
                )
                os._exit(75)


def report():
    db = a.reader()
    now = time.time()
    workers = []
    sessions = (
        instances.rows(db)
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='search_instances'"
        ).fetchone()
        else []
    )
    for i, _, state, _, pid, status, _, count in sessions:
        m = a.get(f"worker_health_{i}", {})
        age = round(now - m["at"]) if pid and pid == m.get("pid") else None
        live = instances.busy(f"workers/search-{i}")
        workers.append(
            dict(
                id=i,
                state=state,
                status=status,
                pid=pid,
                age_s=age,
                healthy=live and age is not None and 0 <= age < STALL_SECONDS,
                completed=count,
                session=m if age is not None else None,
            )
        )
    checks = {}
    census = 0
    validation = {}
    prospective = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='stellar_checks'").fetchone():
        checks = dict(
            db.execute("SELECT state,count(*) FROM stellar_checks GROUP BY state")
        )
        prospective = dict(
            db.execute(
                "SELECT state,count(*) FROM stellar_checks WHERE prospective=1 GROUP BY state"
            )
        )
        validation = dict(
            db.execute("""SELECT CASE WHEN json_extract(evidence,'$.validation.state')='inspect'
                THEN coalesce(json_extract(evidence,'$.review.state'),'pending')
                ELSE coalesce(json_extract(evidence,'$.validation.state'),'pending') END,count(*)
            FROM stellar_checks WHERE state='repeat' GROUP BY 1""")
        )
        census = db.execute(
            "SELECT count(*) FROM stellar_anomalies WHERE evidence IS NOT NULL"
        ).fetchone()[0]
    return dict(
        storage=a.storage_status(),
        project=a.get("project_budget"),
        awake_until=a.get("awake_until"),
        power=a.get("worker_pace"),
        workers=workers,
        stages_ms=stage_metrics.summary(db),
        recovered=a.get("recovered_scans", 0),
        checks=checks,
        prospective=prospective,
        repeat_validation=validation,
        anomaly_screens=census,
        archive_health=a.get("archive_health"),
        sweep=a.get("pack_stats"),
    )


if __name__ == "__main__":
    print(json.dumps(report(), indent=2))
