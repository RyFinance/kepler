"""Verify complete offline replay of already-retained survey targets before discarding redundant plot arrays."""

import json
import os
import sqlite3
import time

from . import autonomy as a
from . import instances, recycle, retention, triage
from . import store as s
from .pack_sweep import ready


def queue(db, *, refresh=False):
    db.execute(
        """CREATE TABLE IF NOT EXISTS plots(run TEXT PRIMARY KEY,seq INTEGER,tag TEXT,amount INTEGER,note TEXT)"""
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS plots_pending ON plots(seq) WHERE amount IS NULL"
    )
    if not refresh and db.execute("SELECT 1 FROM plots LIMIT 1").fetchone():
        return
    source = a.reader()
    cursor = 0
    items = []
    while True:
        rows = source.execute(
            """SELECT q.seq,json_extract(q.result,'$.transit'),json_extract(q.result,'$.followup'),json_extract(q.result,'$.stellar')
        FROM cache_sweep w CROSS JOIN auto_queue q ON q.seq=w.seq WHERE w.seq>? AND q.state='done' ORDER BY w.seq LIMIT 512""",
            (cursor,),
        ).fetchall()
        if not rows:
            break
        for cursor, *ids in rows:
            for tag, rid in zip(("transit", "followup", "stellar"), ids):
                if rid and len(rid) == 16:
                    try:
                        if (s.ROOT / (rid + ".json.gz")).stat().st_size > 100000:
                            items.append((rid, cursor, tag))
                    except FileNotFoundError:
                        pass
    with db:
        db.executemany("INSERT OR IGNORE INTO plots(run,seq,tag) VALUES(?,?,?)", items)


def one(db, offset=0):
    items = db.execute(
        """SELECT run,seq,tag FROM plots WHERE amount IS NULL ORDER BY seq LIMIT 64"""
    ).fetchall()
    if not items:
        return False
    offset %= len(items)
    for rid, seq, tag in items[offset:] + items[:offset]:
        row = (
            a.reader()
            .execute(
                """SELECT q.seq,q.tic,q.sector,q.result,w.outcome FROM auto_queue q JOIN cache_sweep w USING(seq)
                    WHERE q.seq=? AND q.state='done'""",
                (seq,),
            )
            .fetchone()
        )
        if not row:
            continue
        _, tic, n, raw, outcome = row
        if outcome is None:
            continue
        with instances.lock(f"claims/tic-{tic}") as held:
            if (
                not held
                or not db.execute(
                    "SELECT 1 FROM plots WHERE run=? AND amount IS NULL", (rid,)
                ).fetchone()
            ):
                continue
            amount, note = 0, "retained"
            try:
                if outcome == "kept" and json.loads(raw).get(tag) == rid:
                    ds = s.cached_dataset(f"tic-{tic}-s{n}", connection=a.reader())
                    rec = ds["files"][0]
                    if (
                        len(ds["files"]) == 1
                        and recycle.trusted(rec, tic, n)
                        and s.present(rec["sha256"])
                    ):
                        src = s.blob(rec)
                        amount = retention.retire(
                            row[:4], tag, source=src, automatic=True
                        )
                        if amount:
                            note = "verified"
            except (ValueError, KeyError, OSError, TypeError) as exc:
                note = str(exc)[:140]
            with db:
                db.execute(
                    "UPDATE plots SET amount=?,note=? WHERE run=?", (amount, note, rid)
                )
            return True
    time.sleep(2)
    return True


def main(slot):
    os.nice(10)
    with instances.lock(f"plot-sweep-{slot}") as owned:
        if not owned:
            return
        with sqlite3.connect(s.ROOT / "plot_sweep.sqlite", timeout=60) as db:
            with instances.lock("plot-plan", wait=True):
                queue(db)
            print(
                "planned",
                db.execute("select count(*) from plots").fetchone(),
                flush=True,
            )
            while triage.enabled(a.reader()):
                if not ready():
                    time.sleep(10)
                    continue
                try:
                    if not one(db, slot):
                        break
                except sqlite3.OperationalError as exc:
                    print(str(exc), flush=True)
                    time.sleep(2)


if __name__ == "__main__":
    import sys

    main(int(sys.argv[1]))
