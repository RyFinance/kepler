"""Compact regenerated plot arrays only for rejected second-pass survey fits."""

import json
import os
import time

from . import autonomy as a
from . import instances, recycle, retention, store


def candidates(db):
    return db.execute("""SELECT q.seq,q.tic,q.sector,q.result FROM auto_queue q
        WHERE q.state='done' AND unixepoch(q.attempted)<unixepoch()-21600
        AND json_extract(q.result,'$.review')=0
        AND json_extract(q.result,'$.bursts')=0
        AND json_array_length(q.target,'$.known')=0
        AND coalesce(json_extract(q.result,'$.unmatched'),0)=0
        AND json_extract(q.result,'$.recycled') IS NULL
        AND json_type(q.result,'$.followup')='text'
        AND json_extract(q.result,'$.reasons')='["Failed second detrending check"]'
        AND NOT EXISTS(SELECT 1 FROM auto_queue h WHERE h.tic=q.tic AND h.state='done'
         AND (json_extract(h.result,'$.review')=1 OR json_extract(h.result,'$.unmatched')>0
          OR json_extract(h.result,'$.bursts')>0))
        AND NOT EXISTS(SELECT 1 FROM expert_cases e WHERE e.tic=q.tic AND e.state='inspect')
        AND (NOT EXISTS(SELECT 1 FROM retired_plots WHERE run=json_extract(q.result,'$.transit'))
          OR NOT EXISTS(SELECT 1 FROM retired_plots WHERE run=json_extract(q.result,'$.followup')))
        ORDER BY q.seq""").fetchall()


def run(limit=12):
    saved = files = errors = 0
    with instances.lock("rejected-plots") as held:
        if not held:
            return
        rows = candidates(a.reader())
        print("eligible", len(rows), flush=True)
        for row in rows:
            if (
                files >= limit
                or errors >= 3
                or not a.get("enabled")
                or not a.get("recycle_enabled")
                or a.pace() != (2, None)
            ):
                break
            _, tic, n, raw = row
            with instances.lock(f"claims/tic-{tic}") as claimed:
                if not claimed:
                    continue
                ds = store.cached_dataset(f"tic-{tic}-s{n}")
                if not ds or len(ds["files"]) != 1:
                    continue
                rec = ds["files"][0]
                src = store.ROOT / rec["sha256"]
                if not recycle.trusted(rec, tic, n) or not src.is_file():
                    continue
                for tag in ("transit", "followup"):
                    if files >= limit:
                        break
                    rid = json.loads(raw)[tag]
                    if not (store.ROOT / (rid + ".json.gz")).is_file():
                        continue
                    meta = store.get(rid, "run")
                    if meta.get("compact_plots") or meta["manifest"] != [rec]:
                        continue
                    try:
                        amount = retention.retire(row, tag, source=src, automatic=True)
                    except (ValueError, KeyError, OSError, TypeError) as exc:
                        print(tic, tag, str(exc)[:100], flush=True)
                        errors += 1
                        break
                    if amount:
                        saved += amount
                        files += 1
                        if files % 25 == 0:
                            print(files, saved, flush=True)
                        time.sleep(0.02)
        print(dict(files=files, saved=saved, errors=errors), flush=True)


if __name__ == "__main__":
    import sys

    os.nice(12)
    run(int(sys.argv[1]))
