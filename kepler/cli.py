import argparse
import json
import platform
import sys
from pathlib import Path

from . import lab
from . import store as s


def config(arg):
    return json.loads(Path(arg).read_text())


def execute(a):
    cmd = a.command
    action = a.action
    key = a.key
    if cmd == "solar":
        from .solar_worker import command

        return command(action or "status", key, json.loads(a.params), a.refresh)
    if cmd == "research" and action == "status":
        from .research_report import snapshot

        return snapshot()
    if cmd == "research" and action == "fit":
        from .vetting import search

        if not key or not 1 <= len(a.files) <= 4:
            raise ValueError("Expected a TIC and one to four cached sectors")
        tic, sectors = int(key), [int(n) for n in a.files]
        params = json.loads(a.params)
        if not isinstance(params, dict) or set(params) - {
            "grid",
            "holdout",
            "minimum_days",
            "maximum_days",
        }:
            raise ValueError("Use grid, holdout, minimum_days or maximum_days")
        holdout = params.get("holdout")
        if (
            tic <= 0
            or min(sectors) <= 0
            or (holdout is not None and (type(holdout) is not int or holdout <= 0))
        ):
            raise ValueError("Use positive integer TIC and sector numbers")
        return search(
            tic,
            sectors,
            params.get("minimum_days", 1.0),
            params.get("maximum_days", 10.0),
            holdout,
            grid=params.get("grid", "full"),
        )
    if cmd == "local":
        from . import local_models

        return local_models.run(action, key)
    if cmd == "auto":
        from . import autonomy

        return autonomy.command(action, a.full)
    if cmd == "atlas" and action == "lookup":
        from .atlas import lookup

        return lookup(key, a.refresh)
    if cmd == "evolution":
        from . import evolution

        if action == "evaluate":
            return evolution.evaluate(config(key))
        if action == "history":
            return s.listing("evaluation")
        if action == "active":
            return evolution.active()
        if action == "promote":
            return evolution.promote(key)
        if action == "rollback":
            return evolution.rollback()
    if cmd == "doctor":
        return dict(
            python=platform.python_version(),
            machine=platform.machine(),
            home=str(s.ROOT),
            datasets=s.count("dataset"),
            runs=s.count("run"),
        )
    if cmd == "sources" or (cmd == "data" and action == "search"):
        return {
            k: dict(name=v, products=list(s.products(k)))
            for k, v in s.NAMES.items()
            if (key or "").lower() in (k + " " + v).lower()
        }
    if cmd == "data":
        if action == "download":
            return s.dataset(key, a.refresh)
        if action == "import":
            return s.imported(key, a.files, a.name)
        if action == "list":
            return s.listing("dataset")
    if cmd == "object" and action == "inspect":
        return s.dataset(key)
    if cmd == "experiment":
        if action == "history":
            return s.listing("run")
        if action == "show":
            return lab.load(key)
        if action == "run":
            conf = config(key)
            expected = conf.pop("checksums", None)
            snapshot = conf.pop("snapshot", [])
            name = conf.pop("name", conf["key"])
            if set(conf) - {"engine", "key", "params", "question", "stage"}:
                raise ValueError("Unknown experiment fields")
            if expected:
                ds = next(
                    (
                        x
                        for x in s.listing("dataset")
                        if [f["sha256"] for f in x["files"]] == expected
                    ),
                    None,
                )
                if not ds and snapshot:
                    import re

                    if expected != [f["sha256"] for f in snapshot]:
                        raise ValueError("Manifest does not match")
                    for f in snapshot:
                        if not re.fullmatch("[0-9a-f]{64}", f["sha256"]):
                            raise ValueError("Invalid digest")
                        path = Path(key).parent / "sources" / f["sha256"]
                        if s.sha(path) != f["sha256"]:
                            raise ValueError("Altered raw data")
                        s.acquire(f["role"], local=path)
                    ds = s.register("local-" + s.uid(), name, snapshot)
                if not ds:
                    ds = s.dataset(conf["key"])
                if [f["sha256"] for f in ds["files"]] != expected:
                    raise ValueError("Archive snapshot differs from experiment")
                conf["key"] = ds["id"]
            return lab.run(**conf)
    if cmd == "report" and action == "export":
        from .reports import export

        return dict(folder=export(key, a.out))
    if cmd == "campaign":
        if action == "create":
            return dict(id=lab.create(config(key)))
        if action == "list":
            with s.db() as c:
                return c.execute(
                    "select id,state from jobs order by rowid desc"
                ).fetchall()
        if action in ("run", "resume"):
            if a.background:
                return dict(pid=lab.launch(key))
            lab.worker(key)
        elif action in ("pause", "cancel"):
            lab.control(key, "paused" if action == "pause" else "cancelled")
        elif action == "review":
            return lab.review(key, a.review, a.note)
        elif action != "status":
            raise ValueError("Unknown campaign action")
        return lab.status(key)
    if cmd == "benchmark" and action == "run":
        from .benchmark import benchmark

        return benchmark(a.out)
    if (cmd, action) in [
        ("parallax", "reconstruct"),
        ("parallax", "period"),
        ("parallax", "validate"),
        ("track", "detect"),
        ("track", "identify"),
        ("transit", "vet"),
        ("transit", "search"),
        ("anomaly", "scan"),
        ("flare", "scan"),
    ]:
        engine = "period" if action == "period" else cmd
        params = json.loads(a.params)
        if a.convex:
            params["convex"] = True
        if a.boot is not None:
            params["boot"] = a.boot
        result = lab.run(engine, key, params, a.question)
        if action in ["period", "validate", "identify", "vet"] or a.full:
            return lab.load(result["id"])
        return result
    raise ValueError("Unknown command or action. See kepler --help")


def main():
    # These commands have their own option sets and can also run as modules.
    if sys.argv[1:2] == ["distant"]:
        from . import distant_worker

        return distant_worker.main(sys.argv[2:])
    if sys.argv[1:2] == ["observe"]:
        from . import observing

        return observing.main(sys.argv[2:])
    p = argparse.ArgumentParser(
        prog="kepler",
        description="Local astronomical research workstation",
        epilog="Actions: distant status/pilot/tick/local/pause/resume | observe --help | solar start/pause/status/history/tick/watch/scan/recover/cached/inspect/calibrate/benchmark/fit/show/retry | research status/fit | auto start/status/pause/resume/retry/tick | sources list | data search/download/import/list | object inspect | parallax period/reconstruct/validate | transit search/vet | track detect/identify | anomaly scan | flare scan | campaign create/list/run/status/pause/resume/cancel/review | experiment history/show/run | benchmark run | report export",
    )
    p.add_argument(
        "command",
        nargs="?",
        default="desktop",
        choices=[
            "solar",
            "research",
            "local",
            "auto",
            "atlas",
            "evolution",
            "universe",
            "desktop",
            "doctor",
            "sources",
            "object",
            "data",
            "parallax",
            "track",
            "transit",
            "anomaly",
            "flare",
            "campaign",
            "experiment",
            "benchmark",
            "report",
        ],
    )
    p.add_argument("action", nargs="?")
    p.add_argument("key", nargs="?")
    p.add_argument("files", nargs="*")
    for name in ["refresh", "convex", "full", "background"]:
        p.add_argument("--" + name, action="store_true")
    p.add_argument("--params", default="{}", help="JSON parameter object")
    p.add_argument("--question", default="")
    p.add_argument("--boot", type=int)
    p.add_argument("--name")
    p.add_argument("--note", default="")
    p.add_argument("--review", choices=lab.REVIEWS)
    p.add_argument("--out", default="exports")
    a = p.parse_args()
    if a.command == "universe":
        from .universe import start

        return start()
    if a.command == "desktop":
        from .desktop import start

        return start()
    try:
        print(s.dumps(execute(a)))
    except Exception as e:
        print(s.dumps(dict(error=f"{type(e).__name__}: {e}")), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
