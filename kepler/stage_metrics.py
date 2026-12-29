"""Per-scan timings. Keep the latest 4096 sequence slots, outside scientific results."""

import json
import time
from contextlib import contextmanager
from contextvars import ContextVar

active = ContextVar("scan_metrics", default=None)


@contextmanager
def measure(label):
    timings = active.get()
    if timings is None:
        yield
        return
    start = time.monotonic()
    try:
        yield
    finally:
        timings[label] = timings.get(label, 0) + round(
            (time.monotonic() - start) * 1000, 2
        )


def record(db, seq, state, timings):
    db.execute("""CREATE TABLE IF NOT EXISTS scan_timings(
      slot INTEGER PRIMARY KEY, seq INTEGER, updated INTEGER, state TEXT, data TEXT)""")
    db.execute(
        "INSERT OR REPLACE INTO scan_timings VALUES(?,?,unixepoch(),?,?)",
        (seq % 4096, seq, state, json.dumps(timings)),
    )


def summary(db, seconds=900):
    """Timings for completed scans only. Nested measurements never add to totals."""
    from collections import defaultdict
    from math import ceil
    from statistics import median

    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='scan_timings'"
    ).fetchone():
        return {}
    values = defaultdict(list)
    for (raw,) in db.execute(
        """SELECT data FROM scan_timings WHERE state='done'
             AND updated>=unixepoch()-?""",
        (seconds,),
    ):
        for k, v in json.loads(raw).items():
            values[k].append(v)
    return {
        k: dict(
            n=len(v),
            median=median(v),
            p90=sorted(v)[ceil(0.9 * len(v)) - 1],
            total=sum(v),
        )
        for k, v in values.items()
    }


def lines(db):
    metrics = summary(db)
    if not metrics:
        return []
    stages = [
        "restore",
        "intake",
        "transit",
        "phase_controls",
        "strict_check",
        "followup",
        "stellar",
        "field",
    ]
    present = [k for k in stages if k in metrics]
    if not present:
        return []
    dominant = max(present, key=lambda k: metrics[k]["total"])
    output = [
        f"Scan timings · last 15 min · {metrics['total']['n']} completed samples · most worker time in {dominant}"
    ]
    for key in [
        "total",
        *stages,
        "manifest",
        "acquire",
        "transfer",
        "headers",
        "body",
        "backoff",
        "validation",
        "compression",
    ]:
        if key not in metrics:
            continue
        data = metrics[key]
        label = {
            "phase_controls": "Phase controls",
            "strict_check": "Alternate period search",
            "transfer": "Transfer incl. retries",
            "headers": "Request to headers",
            "body": "Stream to disk",
            "backoff": "Retry waits",
            "validation": "FITS validation",
            "total": "Scan processing",
        }.get(key, key.title())
        output.append(
            f"{label} · median {data['median']:,.0f} ms · p90 {data['p90']:,.0f} ms · n={data['n']}"
        )
    return output
