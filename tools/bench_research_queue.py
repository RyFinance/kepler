"""Compare research selection on one frozen in-memory copy of completed rows."""

import json
import os
import sqlite3
from contextlib import closing
from statistics import median
from time import perf_counter

from kepler import research, store


def measure(db, rounds=11):
    previous = research.CANDIDATE_QUERY.replace(
        "INDEXED BY rd_candidates", "INDEXED BY queue_by_state_tic"
    )
    if previous == research.CANDIDATE_QUERY:
        raise ValueError("Missing reference query")
    page_size = db.execute("PRAGMA page_size").fetchone()[0]
    before = db.execute("PRAGMA page_count").fetchone()[0]
    start = perf_counter()
    db.execute(research.CANDIDATE_INDEX)
    build_seconds = perf_counter() - start
    report = dict(
        observations=db.execute("SELECT count(*) FROM auto_queue").fetchone()[0],
        rounds=rounds,
        build_seconds=build_seconds,
        index_bytes=(db.execute("PRAGMA page_count").fetchone()[0] - before)
        * page_size,
    )
    # Pin the preceding state/TIC plan. Both arms see the same database pages.
    for family, (lo, hi, _) in research.GROUPS.items():
        calls = (
            lambda: db.execute(previous, (lo, hi)).fetchall(),
            lambda: research.candidates(db, family),
        )
        expected = calls[0]()
        times = [[], []]
        for i in range(rounds):
            for arm in (i % 2, 1 - i % 2):
                start = perf_counter()
                result = calls[arm]()
                times[arm].append(perf_counter() - start)
                if result != expected:
                    raise ValueError(f"{family} selection changed")
        old, new = map(median, times)
        report[family] = dict(
            selected=len(expected),
            previous_ms=1000 * old,
            indexed_ms=1000 * new,
            speedup=old / new,
        )
    return report


def main():
    os.nice(12)
    uri = (store.ROOT / "index.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(":memory:", uri=True)) as db:
        db.execute("ATTACH DATABASE ? AS source", (uri,))
        db.execute("BEGIN")
        db.execute("""CREATE TABLE auto_queue AS SELECT tic,sector,state,target,result
            FROM source.auto_queue WHERE state='done'""")
        db.execute("CREATE INDEX queue_by_state_tic ON auto_queue(state,tic,sector)")
        for table in ("calibration_trials", "rd_star", "rd_excluded", "rd_real"):
            db.execute(f"CREATE TABLE {table}(tic INTEGER PRIMARY KEY)")
            db.execute(f"INSERT INTO {table} SELECT tic FROM source.{table}")
        db.commit()
        db.execute("DETACH DATABASE source")
        print(json.dumps(measure(db), indent=2))


if __name__ == "__main__":
    main()
