"""Evict reproducible plots of rejected survey fits, retaining the original measurements."""

import gzip
import hashlib
import json
import os
import re
import sqlite3
import stat
import time

from . import autonomy as a
from . import store as s


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS retired_plots(
        run TEXT PRIMARY KEY, archived INTEGER, bytes INTEGER,
        original_sha TEXT, content_sha TEXT, body TEXT)""")


def candidates(db, limit):
    from . import split_review

    initialize(db)
    split_review.initialize(db)
    # Only single-sector stars with two completed negative screens. Field checks use
    # the unchanged FITS. Do not touch follow-ups, flares, positive or ambiguous fits.
    return db.execute(
        """
        WITH singles AS MATERIALIZED (SELECT tic FROM auto_queue GROUP BY tic HAVING count(*)=1),
        weak AS MATERIALIZED (SELECT run,tic,sector FROM split_reviews WHERE state='weak'
                 AND low IN (0.3,1.0) GROUP BY run,tic,sector HAVING count(*)=2)
        SELECT q.seq,q.tic,q.sector,q.result
        FROM auto_queue q JOIN singles USING(tic) JOIN weak w USING(tic,sector)
        WHERE q.state='done' AND w.run=json_extract(q.result,'$.transit')
        AND unixepoch(q.attempted) < unixepoch()-21600
        AND json_extract(q.result,'$.recycled') IS NULL
        AND NOT EXISTS(SELECT 1 FROM records WHERE id=w.run AND json_extract(data,'$.compact_plots')=1)
        AND json_extract(q.result,'$.review')=0 AND json_extract(q.result,'$.bursts')=0
        AND json_extract(q.result,'$.score')<7
        AND json_extract(q.result,'$.followup') IS NULL
        AND json_type(q.result,'$.stellar')='text'
        AND NOT EXISTS (SELECT 1 FROM records WHERE kind='review'
          AND json_extract(data,'$.run') IN (w.run,json_extract(q.result,'$.stellar')))
        AND NOT EXISTS (SELECT 1 FROM tasks WHERE run IN (w.run,json_extract(q.result,'$.stellar')))
        AND coalesce(json_extract(q.result,'$.unmatched'),0)=0
        AND json_array_length(q.target,'$.known')=0
        AND (NOT EXISTS (SELECT 1 FROM retired_plots WHERE run=w.run)
          OR NOT EXISTS (SELECT 1 FROM retired_plots WHERE run=json_extract(q.result,'$.stellar')))
        ORDER BY q.seq LIMIT ?""",
        (limit,),
    ).fetchall()


def digest(doc):
    return hashlib.sha256(s.dumps(doc).encode()).hexdigest()


def rebuild(body, expected, *, source=None, verify_only=False):
    from . import flares, recycle, stellar

    doc = json.loads(body)
    rec = doc["manifest"][0]
    if source is None:
        recycle.restore(rec)
        source = s.blob(rec)
    elif s.sha(source) != rec["sha256"]:
        raise ValueError("Replay source checksum mismatch")
    t, y, err, _ = stellar.photometry(source)
    fit = {"transit": stellar.analyze, "flare": flares.screen}[doc["engine"]]
    plots = fit(t, y, err, **doc["effective_parameters"])
    for key in ("table", "periodogram"):
        doc["result"][key] = plots[key]
    encoded = s.dumps(doc).encode()
    if hashlib.sha256(encoded).hexdigest() != expected:
        raise ValueError(
            "Local plot reconstruction differs from the original. Re-run this analysis."
        )
    # Match the list-based interface of lab.load.
    return None if verify_only else json.loads(encoded)


def restore(meta):
    with s.db() as db:
        initialize(db)
        row = db.execute(
            "SELECT body,content_sha FROM retired_plots WHERE run=? AND original_sha=?",
            (meta["id"], meta["sha256"]),
        ).fetchone()
    if not row:
        raise FileNotFoundError(f"Missing evidence for {meta['id']}")
    return rebuild(*row)


def retire(row, tag, *, source=None, automatic=False):
    seq, tic, sector, raw = row
    rid = json.loads(raw)[tag]
    if not re.fullmatch("[0-9a-f]{16}", rid):
        return 0
    path = s.ROOT / (rid + ".json.gz")
    if not path.exists():
        return 0
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        return 0
    meta = s.get(rid, "run")
    if (
        meta["key"] != f"tic-{tic}-s{sector}"
        or meta["question"] != f"Nearby survey S{sector} • {tag}"
        or meta["engine"]
        != {"stellar": "flare", "transit": "transit", "followup": "transit"}[tag]
        or len(meta["manifest"]) != 1
        or meta["manifest"][0]["role"] != "lc"
        or s.sha(path) != meta["sha256"]
    ):
        return 0
    with gzip.open(path) as file:
        # Survey archives are written with s.dumps. Hash the exact stored
        # representation before decoding. Noncanonical archives fail closed.
        payload = file.read()
    expected = hashlib.sha256(payload).hexdigest()
    doc = json.loads(payload)
    del payload
    if any(
        doc[key] != meta[key]
        for key in ("id", "key", "manifest", "engine", "effective_parameters")
    ):
        return 0
    if "plot_digest" in doc:
        return 0
    for key in ("table", "periodogram"):
        doc["result"][key] = None
    body = s.dumps(doc)
    # Full offline replay and exact comparison before deleting any plot file.
    rebuild(body, expected, source=source, verify_only=True)
    with a.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute(
            """SELECT 1 FROM auto_queue WHERE seq=? AND state='done' AND result=?
            AND (? OR NOT EXISTS(SELECT 1 FROM auto_queue WHERE tic=? AND seq!=?))
            AND (NOT ? OR EXISTS(SELECT 1 FROM auto_settings WHERE key='recycle_enabled' AND value='true'))
            AND NOT EXISTS(SELECT 1 FROM records WHERE kind='review' AND json_extract(data,'$.run')=?)
            AND NOT EXISTS(SELECT 1 FROM tasks WHERE run=?)
            AND EXISTS(SELECT 1 FROM auto_settings WHERE key='enabled' AND value='true')""",
            (seq, raw, automatic, tic, seq, automatic, rid, rid),
        ).fetchone():
            return 0
        db.execute(
            "INSERT OR REPLACE INTO retired_plots VALUES(?,unixepoch(),?,?,?,?)",
            (rid, before.st_size, meta["sha256"], expected, body),
        )
    # Commit recovery data first. A crash between commit and unlink leaves the original usable.
    current = path.lstat()
    if (current.st_ino, current.st_mtime_ns) != (before.st_ino, before.st_mtime_ns):
        return 0
    path.unlink()
    return before.st_size


def _batch(limit):
    from .instances import lock

    with lock("plot-cleanup") as owned:
        if not owned or not a.get("enabled") or a.pace()[1]:
            return 0
        with a.db() as db:
            deadline = time.monotonic() + 2
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 50000)
            jobs = candidates(db, limit)
        saved = 0
        for row in jobs:
            if not a.get("enabled") or a.pace()[1]:
                break
            with lock(f"claims/tic-{row[1]}") as claimed:
                if not claimed:
                    continue
                for tag in ("stellar", "transit"):
                    try:
                        saved += retire(row, tag)
                    except (OSError, ValueError, KeyError, TypeError) as exc:
                        print("Retained", row[1], tag, str(exc)[:120], flush=True)
        return saved


def batch(limit=12):
    try:
        return _batch(limit)
    except sqlite3.OperationalError as exc:
        if str(exc) not in ("database is locked", "interrupted"):
            raise
        print("Cleanup deferred until the next cycle", str(exc), flush=True)
        return 0


if __name__ == "__main__":
    os.nice(15)
    for _ in range(160):
        n = batch()
        print(s.now(), n, flush=True)
        if not n:
            break
        time.sleep(2)
