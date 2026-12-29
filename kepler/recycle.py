"""Recycle downloaded SPOC copies after completed negative screens, preserving provenance."""

import json
import os
import re
import stat
import time

from . import autonomy as a
from . import store as s

PREFIX = "https://stpubdata.s3.amazonaws.com/tess/public/tid/"


BLOCKS = """h.state!='done' OR json_extract(h.result,'$.review') IS NOT 0
          OR json_extract(h.result,'$.bursts') IS NOT 0
          OR json_extract(h.result,'$.followup') IS NOT NULL
          OR coalesce(json_extract(h.result,'$.unmatched'),0)>0
          OR json_array_length(h.target,'$.known') IS NOT 0"""


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS recycled_curves(
      digest TEXT PRIMARY KEY, tic INTEGER, sector INTEGER, source TEXT,
      bytes INTEGER, removed INTEGER, restored INTEGER)""")
    db.execute("""CREATE TABLE IF NOT EXISTS mcp_checks(
        fit TEXT, test TEXT, created INTEGER, data TEXT, PRIMARY KEY(fit,test))""")
    db.execute("CREATE INDEX IF NOT EXISTS deep_by_tic ON deep_reviews(tic,state)")
    db.execute("CREATE INDEX IF NOT EXISTS split_by_tic ON split_reviews(tic,state)")
    db.execute(
        "CREATE INDEX IF NOT EXISTS review_run ON records(json_extract(data,'$.run')) WHERE kind='review'"
    )
    db.execute("CREATE INDEX IF NOT EXISTS task_run ON tasks(run)")
    db.execute(
        "CREATE INDEX IF NOT EXISTS cleanup_done ON auto_queue(seq) WHERE state='done'"
    )

    db.execute(
        f"""CREATE INDEX IF NOT EXISTS cleanup_blockers ON auto_queue(tic) WHERE {BLOCKS.replace("h.", "")}"""
    )
    db.execute("""CREATE INDEX IF NOT EXISTS cleanup_unpacked ON records(id)
                WHERE coalesce(json_extract(data,'$.compact_plots'),0)=0""")
    db.execute("""CREATE INDEX IF NOT EXISTS cleanup_hot ON auto_queue(seq)
        WHERE state='done' AND json_extract(result,'$.recycled') IS NULL""")
    db.execute("""CREATE INDEX IF NOT EXISTS cleanup_depth ON auto_queue(tic,seq,json_extract(result,'$.transit'))
        WHERE json_extract(result,'$.depth') BETWEEN 0.000001 AND 0.05""")
    db.execute(
        """CREATE INDEX IF NOT EXISTS cleanup_weak ON deep_reviews(tic,key) WHERE state='weak'"""
    )
    db.execute(
        """CREATE INDEX IF NOT EXISTS cleanup_split ON split_reviews(run,low) WHERE state='weak'"""
    )


def trusted(rec, tic, n):
    number = f"{tic:016d}"
    path = "/".join(number[i : i + 4] for i in range(0, 16, 4))
    base = f"{PREFIX}s{n:04d}/{path}/"
    return (
        rec.get("role") == "lc"
        and re.fullmatch("[0-9a-f]{64}", rec["sha256"])
        and re.fullmatch(
            re.escape(base) + rf"tess\d{{13}}-s{n:04d}-{number}-\d{{4}}-s_lc\.fits",
            rec.get("source", ""),
        )
        is not None
    )


# Only untouched, automatically queued future sectors can be cold. The scanner
# restores their earlier sectors before publishing any new measurements.
FUTURE = """(h.state='waiting' AND h.tries=0 AND h.result='{}'
    AND json_type(h.target,'$.batch')='text' AND json_extract(h.target,'$.tic')=h.tic
    AND json_extract(h.target,'$.priority')=0 AND json_array_length(h.target,'$.known')=0
    AND EXISTS(SELECT 1 FROM auto_settings WHERE key='cold_future' AND value='true'))"""


def eligible(db, limit, after=0, exact=False, ready=False):
    # Protect active work, alerts, ambiguous screens and flare events.
    # Fast pass through already compact runs while expensive replays catch up.
    compact = (
        """AND NOT EXISTS (SELECT 1 FROM records r INDEXED BY cleanup_unpacked
        WHERE r.id IN (json_extract(q.result,'$.transit'),json_extract(q.result,'$.stellar'))
        AND coalesce(json_extract(r.data,'$.compact_plots'),0)=0
        AND NOT EXISTS(SELECT 1 FROM retired_plots WHERE run=r.id))"""
        if ready
        else ""
    )
    if not exact:
        # Limit the larger SQLite read cache to the batch planner connection.
        db.execute("PRAGMA cache_size=-32768")
    return db.execute(
        f"""SELECT q.seq,q.tic,q.sector,q.result FROM auto_queue q INDEXED BY cleanup_hot
        WHERE q.seq{("=" if exact else ">")}? AND q.state='done' AND unixepoch(q.attempted)<unixepoch()-300
        AND coalesce(json_extract(q.result,'$.reactivated'),0)<unixepoch()-3600
        AND json_extract(q.result,'$.recycled') IS NULL
        AND NOT EXISTS (SELECT 1 FROM calibration_trials c WHERE c.tic=q.tic AND c.result IS NULL)
        AND NOT EXISTS (SELECT 1 FROM deep_reviews d WHERE d.tic=q.tic AND d.state!='weak')
        AND NOT EXISTS (SELECT 1 FROM split_reviews x WHERE x.tic=q.tic AND x.state!='weak')
        AND NOT EXISTS (SELECT 1 FROM auto_queue h INDEXED BY cleanup_blockers WHERE h.tic=q.tic AND NOT coalesce({FUTURE},0) AND (
          {BLOCKS}))
        AND NOT EXISTS (SELECT 1 FROM auto_queue p INDEXED BY cleanup_depth WHERE p.tic=q.tic AND p.seq!=q.seq
          AND json_extract(p.result,'$.depth') BETWEEN 0.000001 AND 0.05
          AND NOT EXISTS(SELECT 1 FROM mcp_checks m WHERE m.fit=json_extract(p.result,'$.transit')
            AND m.test IN (json_extract(q.result,'$.transit'),'tic-'||q.tic||'-s'||q.sector)))
        AND ((SELECT count(*) FROM split_reviews x INDEXED BY cleanup_split WHERE x.run=json_extract(q.result,'$.transit')
                AND x.low IN (0.3,1) AND x.state='weak')=2
          OR (SELECT count(*) FROM deep_reviews d INDEXED BY cleanup_weak WHERE d.tic=q.tic AND d.state='weak'
                AND instr(d.key,'/'||json_extract(q.result,'$.transit'))>0)>=2)
        AND NOT EXISTS (SELECT 1 FROM calibration_rechecks r WHERE r.tic=q.tic AND r.state!='weak')
        {compact} ORDER BY q.seq LIMIT ?""",
        (after, limit),
    ).fetchall()


def release(row):
    from . import compact

    seq, tic, n, raw = row
    result = json.loads(raw)
    ids = result["transit"], result["stellar"]
    key = f"tic-{tic}-s{n}"
    ds = s.cached_dataset(key)
    if not ds or len(ds["files"]) != 1:
        return 0
    rec = ds["files"][0]
    if not trusted(rec, tic, n):
        return 0
    digest = rec["sha256"]
    path = s.ROOT / digest
    before = path.lstat()
    if (
        not stat.S_ISREG(before.st_mode)
        or before.st_nlink != 1
        or before.st_mode & 0o222
    ):
        return 0
    if s.sha(path) != digest:
        return 0
    size = compact.size(before)
    # Keep the input until both output files are compact or exactly replayed.
    from . import retention

    for tag in ("stellar", "transit"):
        rid = result[tag]
        meta = s.get(rid, "run")
        if "sha256" not in meta:
            return 0
        output = s.ROOT / (rid + ".json.gz")
        if not output.exists() and meta.get("compact_plots"):
            from . import result_archive

            if result_archive.read(rid, meta["sha256"]) is None:
                return 0
        elif not output.exists():
            with a.db() as db:
                if not db.execute(
                    "SELECT 1 FROM retired_plots WHERE run=? AND original_sha=?",
                    (rid, meta["sha256"]),
                ).fetchone():
                    return 0
        elif meta.get("compact_plots"):
            if s.sha(output) != meta["sha256"]:
                return 0
        else:
            if not retention.retire(row, tag, source=path, automatic=True):
                return 0
    # Hold the per-star lock in the caller. Recheck the queue and manual references
    # under the write lock, then commit the recovery URL before unlinking.
    with a.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if eligible(db, 1, seq, exact=True) != [row]:
            return 0
        runs = db.execute(
            """SELECT id FROM records WHERE kind='run' AND json_extract(data,'$.dataset')=?""",
            (ds["id"],),
        ).fetchall()
        if {rid for (rid,) in runs} != set(ids):
            return 0
        if db.execute(
            """SELECT 1 FROM records WHERE kind='review' AND json_extract(data,'$.run') IN (?,?)
            UNION ALL SELECT 1 FROM tasks WHERE run IN (?,?)""",
            ids + ids,
        ).fetchone():
            return 0
        if not db.execute(
            """UPDATE auto_queue SET result=json_set(result,'$.recycled',unixepoch())
                WHERE seq=? AND result=? AND state='done'
                AND (SELECT count(*) FROM auto_settings WHERE key IN ('enabled','recycle_enabled') AND value='true')=2""",
            (seq, raw),
        ).rowcount:
            return 0
        db.execute(
            "INSERT OR REPLACE INTO recycled_curves VALUES(?,?,?,?,?,unixepoch(),NULL)",
            (digest, tic, n, rec["source"], size),
        )
    current = path.lstat()
    if (current.st_ino, current.st_mtime_ns) != (before.st_ino, before.st_mtime_ns):
        return 0
    path.unlink()
    return size


def restore(rec):
    """Recover a recorded source for replay or a later sector."""
    path = s.ROOT / rec["sha256"]
    if s.present(rec["sha256"]):
        return
    with s.db() as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='recycled_curves'"
        ).fetchone():
            return
        row = db.execute(
            "SELECT tic,sector,source FROM recycled_curves WHERE digest=?",
            (rec["sha256"],),
        ).fetchone()
    if not row or not trusted(rec, *row[:2]) or rec["source"] != row[2]:
        return
    from .instances import lock

    # Concurrent sectors of a star can need the very same file. Join the
    # in-flight transfer and recheck after the owner releases its lock.
    with lock(f"claims/restore-{rec['sha256']}", wait=True):
        if path.exists():
            return
        if a.storage_status()["storage_limit"]:
            raise OSError("Free space required to restore archived TESS observation")
        if a.get("downloads_paused", False):
            raise OSError("Survey downloads paused")
        fetched = s.acquire("lc", rec["source"])
        if fetched["sha256"] != rec["sha256"]:
            raise ValueError(
                "Archive changed. Cannot reproduce the original observation."
            )
        from . import compact, stage_metrics

        with stage_metrics.measure("restore_compression"):
            compact.on_download(fetched)
        with a.db() as db:
            db.execute(
                "UPDATE recycled_curves SET restored=unixepoch() WHERE digest=?",
                (rec["sha256"],),
            )
            # A reopened measurement gets a grace period, then rejoins cleanup.
            db.execute(
                """UPDATE auto_queue SET result=json_set(json_remove(result,'$.recycled'),
              '$.reactivated',unixepoch()) WHERE tic=? AND sector=? AND state='done'
              AND json_extract(result,'$.recycled') IS NOT NULL""",
                row[:2],
            )


def reactivate(tic):
    if not a.get("cold_future"):
        return
    with a.db() as db:
        rows = db.execute(
            """SELECT seq,sector FROM auto_queue WHERE tic=? AND state='done'
            AND json_extract(result,'$.recycled') IS NOT NULL""",
            (tic,),
        ).fetchall()
    for seq, sector in rows:
        ds = s.cached_dataset(f"tic-{tic}-s{sector}")
        rec = ds["files"][0]
        restore(rec)
        s.blob(rec)
        with a.db() as db:
            db.execute(
                """UPDATE auto_queue SET result=json_set(json_remove(result,'$.recycled'),
                '$.reactivated',unixepoch()) WHERE seq=?""",
                (seq,),
            )


def batch(limit=200, *, ready=False):
    from . import calibration, deep_review, retention, split_review
    from .instances import lock

    cursor_key = "ready_cursor" if ready else "recycle_cursor"
    with lock("curve-ready" if ready else "curve-cleanup") as held:
        if (
            not held
            or not a.get("recycle_enabled")
            or not a.get("enabled")
            or a.pace()[1]
        ):
            return 0
        with a.db() as db:
            deep_review.initialize(db)
            split_review.initialize(db)
            calibration.initialize(db)
            retention.initialize(db)
            initialize(db)
            jobs = eligible(db, limit, a.get(cursor_key, 0), ready=ready)
        cursor = 0
        total = 0
        for i, row in enumerate(jobs):
            if i % 25 == 0 and (
                a.pace()[1] or not a.get("enabled") or not a.get("recycle_enabled")
            ):
                break
            cursor = row[0]
            with lock(f"claims/tic-{row[1]}") as held:
                if held:
                    try:
                        total += release(row)
                    except (OSError, ValueError, KeyError, TypeError) as e:
                        print(
                            "Kept cached observation", row[1], str(e)[:110], flush=True
                        )
        else:
            if len(jobs) < limit:
                cursor = 0
        a.put(**{cursor_key: cursor})
        return total


def maintain():
    os.nice(10)
    for _ in range(30):
        freed = batch(limit=32)
        if not freed and not a.get("recycle_cursor"):
            break
        time.sleep(0.25)


if __name__ == "__main__":
    maintain()
