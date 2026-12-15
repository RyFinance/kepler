"""Shared deterministic scientific dispatch, evidence store and bounded campaigns."""

import fcntl
import gzip
import inspect
import json
import platform
import subprocess
import sys
import time
from importlib.metadata import version

import numpy as np

from . import store as s


def reference(path):
    import trimesh

    with open(path) as f:
        nv, nf = map(int, f.readline().split())
        vertices = np.array([f.readline().split() for _ in range(nv)], float)
        faces = np.array([f.readline().split() for _ in range(nf)], int) - 1
    return trimesh.Trimesh(vertices, faces, process=False)


def compare(fit, refs):
    from itertools import product

    from . import parallax as p

    mesh = p.surface(fit["parameters"])
    ref = reference(refs["reference_shape"])
    pole = refs["reference_spin"].read_text().splitlines()[0].split()
    lon, lat, period = map(float, pole)
    angle = np.dot(
        p.basis(*np.radians([lon, lat]))[:, 2], p.basis(*fit["parameters"][2:4])[:, 2]
    )

    def align(m):
        v = (m.vertices - m.center_mass) @ m.principal_inertia_vectors.T
        return (
            v / np.ptp(v[:, 0]),
            np.ptp(v, axis=0) / np.ptp(v[:, 1]),
            m.volume / np.ptp(v[:, 0]) ** 3,
        )

    a, ax, vol = align(mesh)
    b, bx, refvol = align(ref)
    dirs = np.asarray(p.trimesh.creation.icosphere(subdivisions=2).vertices)
    err = min(
        np.mean(((a @ dirs.T).max(0) - ((b * sign) @ dirs.T).max(0)) ** 2) ** 0.5
        for sign in product([-1, 1], repeat=3)
    )
    return dict(
        reference="DAMIT 112 • Kaasalainen et al. (2002), A. Nathues (2005), Hanuš et al. (2013) • https://damit.cuni.cz/asteroid_models/view/112",
        period_h=period,
        pole_deg=[lon, lat],
        period_delta_s=(fit["period_h"] - period) * 3600,
        pole_error_deg=np.degrees(np.arccos(np.clip(angle, -1, 1))),
        axis_ratios=ax,
        reference_ratios=bx,
        normalized_volume_ratio=vol / refvol,
        support_rms=err,
    )


def run(engine, key, params=None, question="", stage="exploratory", run_id=None):
    params = dict(params or {})
    if engine == "transit" and "window" not in params:
        from .evolution import active

        params["window"] = active()["window"]
    rid = run_id or s.uid()
    start = time.monotonic()
    meta = dict(
        id=rid,
        engine=engine,
        target=key,
        params=params,
        question=question,
        stage=stage,
        started=s.now(),
        hardware=platform.machine(),
        system=platform.system(),
        python=platform.python_version(),
        versions={
            n: version(n)
            for n in ["kepler-workstation", "astropy", "scipy", "numpy", "trimesh"]
        },
    )
    try:
        ds = s.dataset(key)
        meta.update(
            dataset=ds["id"], name=ds["name"], manifest=ds["files"], key=ds["key"]
        )
        files = {f["role"]: s.blob(f) for f in ds["files"]}

        def compute(fn, *args):
            bound = inspect.signature(fn).bind(*args, **params)
            bound.apply_defaults()
            meta["effective_parameters"] = {
                k: v for k, v in list(bound.arguments.items())[len(args) :]
            }
            return fn(*args, **params)

        if engine in ["parallax", "period"]:
            from . import parallax as p

            d, drop = p.read(files["damit"])
            if engine == "period":
                r = dict(
                    periods=compute(p.periods, d.subset(range(len(d.n)), 32)),
                    points=len(d.t),
                    limitations="Screening only. Frequency peak may be a harmonic or daily alias.",
                )
            else:
                r = compute(p.solve, d)
                accepted = np.array(
                    [j for j in range(1, len(d.n) + len(drop) + 1) if j not in drop]
                )
                r["table"]["source_group"] = accepted[d.g]
                if "reference_shape" in files:
                    r["comparison"] = compare(r, files)
                if "citations" in files:
                    r["citations"] = files["citations"].read_text(errors="replace")
            r["excluded_groups"] = drop
        elif engine in ["transit", "anomaly"]:
            from . import stellar

            t, y, e, details = stellar.photometry(files.get("lc") or files["csv"])
            r = compute(stellar.analyze, t, y, e, engine)
            r.update(details)
            if "catalogue" in files:
                record = json.loads(files["catalogue"].read_bytes())[0]
                r["catalogue"] = record
                if engine == "transit":
                    diff = r["period_d"] - record["pl_orbper"]
                    r["period_delta_d"] = diff
                    r["match"] = (
                        record["pl_name"]
                        if abs(diff) < 0.01 * record["pl_orbper"]
                        else "Period mismatch"
                    )
        elif engine == "track":
            from . import track

            r = compute(
                track.detect,
                [s.blob(f) for f in ds["files"] if f["role"] == "image"],
                files.get("ephemeris"),
            )
        else:
            raise ValueError("Unsupported engine")
        meta.update(finished=s.now(), seconds=time.monotonic() - start)
        tmp = s.ROOT / (rid + ".tmp")
        with gzip.open(tmp, "wt") as out:
            out.write(s.dumps(dict(**meta, result=r)))
        dest = s.ROOT / (rid + ".json.gz")
        tmp.replace(dest)
        meta.update(
            sha256=s.sha(dest),
            summary={
                k: v
                for k, v in r.items()
                if k != "citations" and isinstance(v, (str, int, float))
            },
        )
        return s.save(rid, "run", meta)
    except Exception as exc:
        s.save(s.uid(), "failure", dict(**meta, error=str(exc), finished_at=s.now()))
        raise


def load(rid):
    meta = s.get(rid, "run")
    path = s.ROOT / (rid + ".json.gz")
    if s.sha(path) != meta["sha256"]:
        raise ValueError("Evidence has changed")
    with gzip.open(path) as f:
        return json.load(f)


def create(config):
    jobs = config["tasks"]
    if not 1 <= len(jobs) <= 32:
        raise ValueError("Choose 1–32 tasks")
    ident = s.uid()
    # Pin immutable datasets at creation. Workers never fetch new observations.
    for job in jobs:
        if set(job) - {"engine", "key", "params", "question", "stage"}:
            raise ValueError("Unknown task fields")
        ds = next(
            (d for d in s.listing("dataset") if job["key"] in (d["key"], d["id"])), None
        )
        if not ds:
            raise ValueError("Download before scheduling: " + job["key"])
        job["key"] = ds["id"]
    with s.db() as c:
        c.execute("insert into jobs values(?,?,?)", (ident, "ready", s.dumps(config)))
        c.executemany(
            "insert into tasks values(?,?,'waiting',?,NULL)",
            [(ident, i, s.uid()) for i in range(len(jobs))],
        )
    return ident


def status(j):
    with s.db() as c:
        record = c.execute("select state,config from jobs where id=?", (j,)).fetchone()
        if not record:
            raise ValueError("Unknown campaign")
        tasks = c.execute(
            "select idx,state,run,error from tasks where job=? order by idx", (j,)
        ).fetchall()
    reviews = s.listing("review")
    candidates = []
    for idx, state, rid, error in tasks:
        if state != "done":
            continue
        r = s.get(rid, "run")
        summary = r["summary"]
        score = summary.get("score", 0)
        if r["engine"] == "track":
            score = len(load(rid)["result"]["tracks"])
        elif r["engine"] == "parallax":
            score = summary["constant_held_rms"] - summary["held_rms"]
        elif r["engine"] == "period":
            score = load(rid)["result"]["periods"][0]["power"]
        if score <= json.loads(record[1]).get("threshold", 0):
            continue
        history = [h for h in reviews if h["run"] == rid]
        candidates.append(
            dict(
                run=rid,
                name=r["name"],
                score=score,
                engine=r["engine"],
                match=summary.get("match"),
                flags=load(rid)["result"]["flags"] if r["engine"] == "transit" else [],
                reviews=history,
            )
        )
    candidates.sort(key=lambda x: (x["engine"], -x["score"]))
    return dict(
        id=j,
        state=record[0],
        config=json.loads(record[1]),
        tasks=tasks,
        candidates=candidates,
    )


def control(j, state):
    prev = status(j)["state"]
    if prev in ["cancelled", "complete", "finished with errors"]:
        raise ValueError("Campaign has ended")
    with s.db() as c:
        c.execute("update jobs set state=? where id=?", (state, j))


def worker(j):
    state = status(j)
    with open(s.ROOT / (j + ".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        control(j, "running")
        for i, st, rid, _ in state["tasks"]:
            if st in ("done", "error"):
                continue
            if status(j)["state"] != "running":
                return
            with s.db() as c:
                c.execute("update tasks set state='running' where run=?", (rid,))
            try:
                try:
                    s.get(rid, "run")
                except ValueError:
                    run(**state["config"]["tasks"][i], run_id=rid)
                outcome = "done"
                error = None
            except Exception as exc:
                outcome = "error"
                error = str(exc)
            with s.db() as c:
                c.execute(
                    "update tasks set state=?,error=? where run=?",
                    (outcome, error, rid),
                )
        st = status(j)
        if st["state"] == "running":
            control(
                j,
                "finished with errors"
                if any(t[1] == "error" for t in st["tasks"])
                else "complete",
            )


def launch(j):
    if status(j)["state"] not in ("paused", "ready", "running"):
        raise ValueError("Campaign has ended")
    with open(s.ROOT / (j + ".log"), "ab") as out:
        return subprocess.Popen(
            [sys.executable, "-m", "kepler.cli", "campaign", "run", j],
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=out,
            start_new_session=True,
        ).pid


REVIEWS = [
    "Unreviewed",
    "Known object",
    "Known event",
    "Likely artifact",
    "Insufficient evidence",
    "Interesting candidate",
    "Follow-up required",
    "Rejected",
]


def review(rid, decision, note):
    s.get(rid, "run")
    if decision not in REVIEWS:
        raise ValueError("Invalid status")
    return s.save(
        s.uid(), "review", dict(run=rid, status=decision, note=note, created=s.now())
    )
