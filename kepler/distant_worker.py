"""Resumable, single-process archive patrol. One bounded job per timer tick."""

import argparse
import json
import os
import tempfile
import time
from pathlib import Path

from . import autonomy as a
from . import instances, sky_planner
from . import store as s

VERSION = 2


def root():
    return s.ROOT / "distant"


def save(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(s.dumps(data).encode())
            tmp.flush()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def read(path):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}


def key(ra, dec, season=0):
    return f"{ra:.6f}_{dec:+.6f}_s{season}"


def jobs():
    return [(ra, dec, season) for season in (0, 1) for ra, dec in sky_planner.plan()]


def result_path(job):
    return root() / (key(*job) + ".json")


def status():
    rows = []
    for path in sorted(root().glob("*_s[0-9].json")):
        doc = read(path)
        result = doc.get("result", {})
        planted = result.get("injections", [])
        rows.append(
            dict(
                id=path.stem,
                ra=doc["ra"],
                dec=doc["dec"],
                season=doc["season"],
                state=doc["state"],
                message=doc.get("message"),
                created=doc["created"],
                nights=result.get("nights", 0),
                area=result.get("searchable_deg2", 0),
                trials=result.get("forward", {}).get("trials", 0),
                tracks=len(result.get("tracks", [])),
                controls=result.get("reverse", {}).get("passed", 0),
                injected=len(planted),
                recovered=sum(r["recovered"] for r in planted),
            )
        )
    return dict(
        enabled=a.get("distant_enabled", False),
        running=instances.busy("distant/patrol"),
        progress=read(root() / "progress.json"),
        planned=len(jobs()),
        fields=rows,
        completed=sum(r["state"] == "searched" for r in rows),
        candidates=sum(r["tracks"] for r in rows),
    )


def guard(automatic):
    if automatic and not a.get("distant_enabled", False):
        raise s.StorageHold("Patrol paused")
    if not a.get("enabled", True):
        raise s.StorageHold("Autonomy paused")
    reason = a.pace()[1] or a.storage_status()["download_wait"]
    if reason:
        raise s.StorageHold(reason)


def next_job():
    todo = []
    for job in jobs():
        entry = read(result_path(job))
        if (
            entry.get("state") in ("searched", "no coverage", "error")
            or entry.get("retry", 0) > time.time()
        ):
            continue
        earlier = read(result_path((*job[:2], 0))) if job[2] else {}
        urgent = bool(earlier.get("result", {}).get("tracks"))
        todo.append((not urgent, job))
    return min(todo, key=lambda x: x[0])[1] if todo else None


def associate(doc):
    from .distant import link

    other = read(result_path((doc["ra"], doc["dec"], 1 - doc["season"])))
    for candidate in doc["result"]["tracks"]:
        for n, previous in enumerate(other.get("result", {}).get("tracks", [])):
            arcs = sorted(
                [candidate, previous], key=lambda x: x["observations"][0]["jd_utc"]
            )
            try:
                match = link(*arcs)
            except ValueError:
                continue
            if match["consistent"]:
                candidate.setdefault("season_checks", []).append(
                    dict(other_index=n, **match)
                )


def tick(job=None):
    from . import distant, pipeline

    automatic = job is None
    with instances.lock("distant/patrol") as held:
        if not held:
            return dict(state="busy")
        if automatic and not a.get("distant_enabled", False):
            return dict(state="paused")
        if automatic:
            job = next_job()
        if not job:
            return dict(state="no jobs due")
        ra, dec, season = job
        path = result_path(job)
        old = read(path)
        if old.get("state") == "searched":
            return old
        doc = dict(
            ra=ra,
            dec=dec,
            season=season,
            created=s.now(),
            version=VERSION,
            attempts=old.get("attempts", 0) + 1,
        )

        def progress(message):
            save(
                root() / "progress.json",
                dict(job=key(*job), message=message, at=s.now()),
            )

        def check():
            guard(automatic)

        last_check = 0.0

        def compute_guard():
            # Calling pmset on every trial group can dominate a CPU search.
            nonlocal last_check
            now = time.monotonic()
            if now - last_check >= 2:
                check()
                last_check = now

        try:
            check()
            progress("Selecting ZTF nights")
            # Single shared transfer lease. FITS, metadata and catalogue responses
            # stay in memory, so no temporary files count as retained intake.
            with (
                tempfile.TemporaryDirectory(dir=root()) as tmp,
                pipeline.reserve(16 * 1024**2, Path(tmp) / "ram"),
            ):
                frames, doc["manifest"] = sky_planner.observe(
                    ra, dec, check, progress, season
                )
                if not frames:
                    doc.update(state="no coverage", message="No suitable same-band arc")
                else:
                    progress("Stacking paths and testing injections")
                    result = distant.search(frames, guard=compute_guard, calibrate=True)
                    for n, track in enumerate(result["tracks"]):
                        if n < 5:
                            check()
                            progress("Checking SkyBoT for catalogue overlaps")
                            track["catalogue"] = sky_planner.crossmatch(track)
                        else:
                            track["catalogue"] = dict(state="unchecked")
                    result["tracks"].sort(
                        key=lambda t: (
                            t["catalogue"]["state"] == "possible overlap",
                            -t["test_score"],
                            -t["train_score"],
                        )
                    )
                    doc.update(state="searched", result=result)
                    associate(doc)
        except s.StorageHold as exc:
            progress(f"Waiting · {exc}")
            return dict(state="waiting", message=str(exc))
        except Exception as exc:
            import requests

            transient = isinstance(
                exc,
                (
                    requests.Timeout,
                    requests.ConnectionError,
                    requests.exceptions.ChunkedEncodingError,
                ),
            )
            doc.update(
                state="retry" if transient or doc["attempts"] < 3 else "error",
                message=f"{type(exc).__name__} · {str(exc)[:180]}",
                retry=time.time() + min(21600, 900 * doc["attempts"]),
            )
        save(path, doc)
        progress(doc.get("message", doc["state"]))
        return doc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("status", "tick", "pause", "resume"):
        sub.add_parser(action)
    pilot = sub.add_parser("pilot")
    pilot.add_argument("ra", type=float)
    pilot.add_argument("dec", type=float)
    pilot.add_argument("--season", type=int, choices=[0, 1], default=0)
    local = sub.add_parser("local")
    local.add_argument("paths", nargs="+", type=Path)
    local.add_argument("--low", type=float, default=200)
    local.add_argument("--high", type=float, default=1000)
    local.add_argument("--calibrate", action="store_true")
    args = parser.parse_args(argv)
    if args.action == "local":
        from . import distant

        report = distant.search(
            args.paths, args.low, args.high, calibrate=args.calibrate
        )
    elif args.action == "pilot":
        sky_planner.query(args.ra, args.dec)
        report = tick((args.ra, args.dec, args.season))
    elif args.action == "tick":
        report = tick()
    else:
        if args.action != "status":
            a.put(distant_enabled=args.action == "resume")
        report = status()
    print(s.dumps(report))
    return int(report.get("state") in ("retry", "error", "waiting"))


if __name__ == "__main__":
    raise SystemExit(main())
