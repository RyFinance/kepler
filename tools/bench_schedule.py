"""Replay one round of requests from the active worker bands on a frozen copy."""

import json
import time
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from kepler import autonomy as a
from kepler import instances, split_review
from kepler import store as s


def main():
    source = s.ROOT / "index.sqlite3"
    with a.db() as db:
        bands = [
            instances.BANDS[b]
            for (b,) in db.execute(
                "SELECT band FROM search_instances WHERE state='active' order by id"
            )
        ]
    with TemporaryDirectory() as td:
        original = s.ROOT
        try:
            s.ROOT = Path(td)
            with a.db() as db:
                split_review.initialize(db)
                db.execute("ATTACH DATABASE ? AS live", (str(source),))
                db.execute("""INSERT INTO main.auto_queue(seq,tic,sector,state,result,target)
                    SELECT seq,tic,sector,state,result,target FROM live.auto_queue WHERE state='done'""")
                db.execute("""INSERT INTO main.split_reviews(run,low,tic,sector,updated,attempts,state)
                    SELECT run,low,tic,sector,updated,attempts,state FROM live.split_reviews""")
            timings = [[], []]
            for i in range(5):
                with a.db() as db:
                    db.execute(
                        "DELETE FROM auto_settings WHERE key LIKE 'split_plan_%'"
                    )
                outputs = [[], []]
                for mode in (0, 1) if i % 2 == 0 else (1, 0):
                    start = time.perf_counter()
                    for b in bands:
                        if mode:
                            jobs = split_review.shared_pending(b)
                        else:
                            with a.db() as db:
                                jobs = split_review.pending(db, b)
                        outputs[mode].append([tuple(x) for x in jobs])
                    timings[mode].append(time.perf_counter() - start)
                assert outputs[0] == outputs[1]
            result = dict(
                bands=bands,
                timings=timings,
                median_ratio=median(x / y for x, y in zip(*timings)),
                jobs=[len(x) for x in outputs[0]],
            )
            print(result)
            Path("exports/kepler02-schedule.json").write_text(
                json.dumps(result, indent=2)
            )
        finally:
            s.ROOT = original


if __name__ == "__main__":
    main()
