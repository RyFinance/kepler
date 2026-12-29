"""Continuous cleanup of reproducible survey products. Run from the cleanup agent."""

import json
import tempfile
import time
from pathlib import Path

from . import autonomy as a
from . import recycle, retention
from . import store as s
from .instances import lock


def active():
    return a.get("enabled") and a.get("recycle_enabled") and not a.pace()[1]


def lane_allowed(kind):
    # Keep raw observations available for the frozen offline study.
    if a.get("stream_pipeline", False):
        return kind in ("recent", "cold")
    return kind in ("recent", "plots") or not a.get("downloads_paused", False)


def pending(db, after, limit, remote=False):
    # Rebuild derived plots only. This never authorizes removing measurements.
    # Each completed sector can be replayed independently of other sectors.
    return db.execute(
        """SELECT q.seq,q.tic,q.sector,q.result FROM auto_queue q
        WHERE q.state='done' AND q.seq>? AND unixepoch(q.attempted)<unixepoch()-300
          AND (json_extract(q.result,'$.recycled') IS NOT NULL)=?
          AND json_extract(q.result,'$.review')=0
          AND json_extract(q.result,'$.bursts')=0
          AND json_extract(q.result,'$.followup') IS NULL
          AND coalesce(json_extract(q.result,'$.unmatched'),0)=0
          AND json_array_length(q.target,'$.known')=0
          AND EXISTS (SELECT 1 FROM records r WHERE r.kind='run'
              AND r.id IN (json_extract(q.result,'$.transit'),json_extract(q.result,'$.stellar'))
              AND coalesce(json_extract(r.data,'$.compact_plots'),0)=0
              AND NOT EXISTS(SELECT 1 FROM retired_plots WHERE run=r.id)
              AND NOT EXISTS(SELECT 1 FROM tasks WHERE run=r.id)
              AND NOT EXISTS(SELECT 1 FROM records WHERE kind='review' AND json_extract(data,'$.run')=r.id))
        ORDER BY q.seq LIMIT ?""",
        (after, remote, limit),
    ).fetchall()


def compact(row, remote=False):
    _, tic, sector, raw = row
    result = json.loads(raw)
    ds = s.cached_dataset(f"tic-{tic}-s{sector}")
    if not ds or len(ds["files"]) != 1:
        return 0
    rec = ds["files"][0]
    if not recycle.trusted(rec, tic, sector):
        return 0

    def replay(source):
        saved = 0
        for tag in ("stellar", "transit"):
            meta = s.get(result[tag], "run")
            if meta.get("compact_plots") or meta.get("manifest") != [rec]:
                continue
            saved += retention.retire(row, tag, source=source, automatic=True)
        return saved

    if s.present(rec["sha256"]):
        return replay(s.blob(rec))
    if not remote or not active() or a.storage_status()["download_wait"]:
        return 0
    with a.db() as db:
        if not db.execute(
            """SELECT 1 FROM recycled_curves
            WHERE digest=? AND tic=? AND sector=? AND source=? AND restored IS NULL""",
            (rec["sha256"], tic, sector, rec["source"]),
        ).fetchone():
            return 0
    # One temporary copy for both exact replays. Never refill the permanent cache.
    with tempfile.TemporaryDirectory(dir=s.ROOT, prefix=".replay-") as directory:
        source = Path(directory) / "curve"
        s.fetch(rec["source"], source)
        return replay(source)


def local_replays(rows, width):
    """Parallelize across stars only. An interrupted page can be replayed safely."""
    from concurrent.futures import ThreadPoolExecutor

    groups = {}
    for row in rows:
        groups.setdefault(row[1], []).append(row)

    def verify(group):
        saved = 0
        tic = group[0][1]
        with lock(f"claims/tic-{tic}") as claimed:
            if not claimed:
                return 0, False
            for row in group:
                if not active():
                    return saved, True
                try:
                    saved += compact(row, False)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    a.put(cleanup_warning=f"TIC {tic}: {str(exc)[:140]}")
        return saved, False

    with ThreadPoolExecutor(max_workers=width) as pool:
        results = list(pool.map(verify, groups.values()))
    return sum(item[0] for item in results), any(item[1] for item in results)


def drain(remote=False, limit=64):
    key = "remote_plot_cursor" if remote else "local_plot_cursor"
    with lock(key) as held:
        if not held or not active():
            return 0
        with a.db() as db:
            retention.initialize(db)
            recycle.initialize(db)
            rows = pending(db, a.get(key, 0), limit, remote)
        width = min(3, max(1, int(a.get("local_replay_workers", 1))))
        if not remote and rows and width > 1 and a.pace() == (2, None):
            start = time.monotonic()
            saved, paused = local_replays(rows, width)
            updates = dict(
                local_replay_stats=dict(
                    at=int(time.time()),
                    rows=len(rows),
                    width=width,
                    bytes=saved,
                    seconds=round(time.monotonic() - start, 3),
                )
            )
            if not paused:
                updates[key] = rows[-1][0] if len(rows) == limit else 0
            a.put(**updates)
            return saved
        saved = 0
        cursor = 0
        for i, row in enumerate(rows):
            if i % 4 == 0 and not active():
                break
            cursor = row[0]
            with lock(f"claims/tic-{row[1]}") as claimed:
                if claimed:
                    try:
                        saved += compact(row, remote)
                    except (OSError, ValueError, KeyError, TypeError) as exc:
                        a.put(cleanup_warning=f"TIC {row[1]}: {str(exc)[:140]}")
                        if remote:
                            break
        else:
            if len(rows) < limit:
                cursor = 0
        a.put(**{key: cursor})
        return saved


def stats():
    now = int(time.time())
    import shutil

    size = (
        a.measured_usage(
            shutil.disk_usage(s.ROOT).free,
            a.get("growth_limit_gib", 3.5) * a.GIB + a.get("baseline", 0),
        )
        / a.GIB
    )
    previous = a.get("cleanup_stats", {})
    # Keep the on-disk measurement distinct from the survey's growth budget.
    if now - previous.get("measured_at", 0) >= 300:
        physical = a.usage(allocated=True) / a.GIB
        measured_at = now
    else:
        physical = previous["allocated"]
        measured_at = previous["measured_at"]
    history = [x for x in a.get("cleanup_history", []) if now - 3600 <= x[0] <= now]
    history.append([now, size])
    with a.db() as db:
        released = sum(
            db.execute(
                f"SELECT coalesce(sum(bytes),0) FROM {table} WHERE {stamp}>unixepoch()-3600"
            ).fetchone()[0]
            for table, stamp in (
                ("retired_plots", "archived"),
                ("recycled_curves", "removed"),
            )
        )
    # Counters and size share the same time interval, including new DB writes.
    with a.db() as db:
        out = (
            sum(
                db.execute(
                    f"SELECT coalesce(sum(bytes),0) FROM {table} WHERE {stamp}>?",
                    (history[0][0],),
                ).fetchone()[0]
                for table, stamp in (
                    ("retired_plots", "archived"),
                    ("recycled_curves", "removed"),
                )
            )
            / a.GIB
        )
    changes = {}
    # Recover reserve progressively instead of stopping all scans during migration.
    target = a.get("reserve_target_gib")
    if target:
        free = shutil.disk_usage(s.ROOT).free / a.GIB
        # Leave working space for concurrent scans while rebuilding the reserve.
        reserve = min(target, int(free - 3))
        if reserve > a.get("reserve_gib", 10):
            changes["reserve_gib"] = reserve
    target_size = a.get("growth_target_gib")
    if target_size:
        # Do not let the historical working set fill back up after migration.
        ceiling = max(target_size, int(size) + 3)
        if ceiling < a.get("growth_limit_gib", 3.5):
            changes["growth_limit_gib"] = ceiling
    a.put(
        cleanup_history=history[-121:],
        cleanup_stats=dict(
            at=now,
            size=size,
            allocated=physical,
            measured_at=measured_at,
            released=released / a.GIB,
            inflow=max(0, size - history[0][1] + out),
            outflow=out,
            net=size - history[0][1],
            minutes=round((now - history[0][0]) / 60),
        ),
        **changes,
    )


def run():
    from concurrent.futures import ThreadPoolExecutor

    from . import calibration, deep_review, split_review

    with lock("cycle") as owned:
        if not owned or not active():
            return
        with a.db() as db:
            for mod in (deep_review, split_review, calibration, retention, recycle):
                mod.initialize(db)
        from . import compact, rejected_plots

        try:
            restored = compact.catch_up()
            if restored:
                a.put(restore_compression_stats=dict(restored, at=int(time.time())))
        except (OSError, ValueError) as exc:
            print("Restore compression deferred", str(exc)[:150])
        # Independent queues let slow archive fetches and local CPU work overlap.
        # Periodic exits reload code and give launchd a clean recovery boundary.
        until = time.monotonic() + 540

        def worker(kind):
            next_plots = 0
            while time.monotonic() < until:
                # Stay resumable through a short survey pause. Otherwise one
                # transfer spanning the pause can leave every other lane idle.
                if not active() or not lane_allowed(kind):
                    time.sleep(5)
                    continue
                try:
                    if kind == "cold":
                        from . import cold_cache

                        cold_cache.step()
                        time.sleep(2)
                        continue
                    if kind == "recent":
                        if (
                            a.get("pack_kept", False)
                            and a.get("cache_sweep", False)
                            and (
                                a.get("downloads_paused", False)
                                or a.get("stream_pipeline", False)
                            )
                        ):
                            # Resume verified compression after a reboot or an interrupted sweep.
                            from . import pack_sweep

                            pack_sweep.main(until)
                        result = compact.recent()
                        if result:
                            a.put(recent_compression_stats=result)
                        if time.monotonic() >= next_plots and a.pace() == (2, None):
                            next_plots = time.monotonic() + 60
                            rejected_plots.run(limit=24)
                        for _ in range(2 if a.get("stream_pipeline", False) else 12):
                            if time.monotonic() >= until:
                                return
                            time.sleep(5)
                        continue
                    if kind == "ready":
                        saved = recycle.batch(256, ready=True)
                        if not a.get("ready_cursor"):
                            time.sleep(30)
                    elif kind == "curves":
                        saved = recycle.batch(32)
                        if not saved and a.get("recycle_cursor"):
                            # A page of protected hard links must not delay the next page.
                            continue
                    else:
                        saved = drain(kind == "archive", 2 if kind == "archive" else 8)
                    a.put(**{"cleanup_" + kind: dict(at=int(time.time()), bytes=saved)})
                except Exception as exc:
                    a.put(
                        **{"cleanup_" + kind + "_error": f"{s.now()} {str(exc)[:160]}"}
                    )
                    saved = 0
                if not saved:
                    time.sleep(20)

        with ThreadPoolExecutor(max_workers=5) as pool:
            lanes = (
                ("recent", "cold")
                if a.get("stream_pipeline", False)
                else ("curves", "plots", "archive", "ready", "recent")
            )
            jobs = [pool.submit(worker, k) for k in lanes]
            while any(not j.done() for j in jobs):
                stats()
                time.sleep(30)
            for job in jobs:
                job.result()


if __name__ == "__main__":
    run()
