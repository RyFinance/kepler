"""Shared deterministic scientific dispatch, evidence store and bounded campaigns."""

import fcntl
import gzip
import inspect
import json
import platform
import subprocess
import sys
import time
from functools import lru_cache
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


@lru_cache(maxsize=1)
def _survey_curve(path, digest):
    """Share decoded arrays between consecutive engines on one verified blob."""
    from . import stellar

    t, y, e, details = stellar.photometry(path)
    for v in (t, y, e):
        v.flags.writeable = False
    return t, y, e, details


def run(
    engine,
    key,
    params=None,
    question="",
    stage="exploratory",
    run_id=None,
    *,
    survey_result=None,
):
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
        elif engine in ["transit", "anomaly", "flare"]:
            from . import stellar

            if survey_result is not None and len(ds["files"]) == 1 and "lc" in files:
                t, y, e, details = _survey_curve(files["lc"], ds["files"][0]["sha256"])
            else:
                t, y, e, details = stellar.photometry(files.get("lc") or files["csv"])
            if engine == "flare":
                from .flares import screen

                r = compute(screen, t, y, e)
            else:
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
        doc = dict(**meta, result=r)
        if survey_result is not None:
            if (
                engine not in ("transit", "flare")
                or len(ds["files"]) != 1
                or ds["files"][0]["role"] != "lc"
            ):
                raise ValueError("Survey output requires a single light curve")
            survey_result.update(r)
            from . import autonomy

            if (
                autonomy.get("stream_pipeline", False)
                or (
                    engine == "transit"
                    and (
                        r["score"] < 9
                        or (question.endswith(" • transit") and r["flags"])
                    )
                )
                or (engine == "flare" and not r["events"])
            ):
                from .retention import digest

                # Store the measured summary and a digest of the complete in-memory fit.
                # Regenerate the heavy plotting arrays only if someone opens the run.
                doc = dict(
                    doc,
                    plot_digest=digest(doc),
                    result=dict(r, table=None, periodogram=None),
                )
                meta["compact_plots"] = True
        with gzip.open(
            tmp, "wt", compresslevel=3 if survey_result is not None else 9
        ) as out:
            out.write(s.dumps(doc))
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
        # Keep queue updates light. Full evidence is checksum-verified when opened.
        if engine in ("transit", "flare"):
            meta["screening"] = {"flags": r["flags"]}
        elif engine == "period":
            meta["screening"] = {"score": r["periods"][0]["power"]}
        elif engine == "track":
            meta["screening"] = {
                "score": len(r["tracks"]),
                "match": next((t["match"] for t in r["tracks"] if "match" in t), None),
            }
        return s.save(rid, "run", meta)
    except Exception as exc:
        s.save(s.uid(), "failure", dict(**meta, error=str(exc), finished_at=s.now()))
        raise


def load(rid):
    meta = s.get(rid, "run")
    path = s.ROOT / (rid + ".json.gz")
    try:
        if s.sha(path) != meta["sha256"]:
            raise ValueError("Evidence has changed")
        with gzip.open(path) as f:
            doc = json.load(f)
    except FileNotFoundError:
        from . import result_archive, retention

        packed = (
            result_archive.read(rid, meta["sha256"])
            if meta.get("compact_plots")
            else None
        )
        if packed is None:
            return retention.restore(meta)
        doc = json.loads(gzip.decompress(packed))
    if "plot_digest" in doc:
        from .retention import rebuild

        digest = doc.pop("plot_digest")
        return rebuild(s.dumps(doc), digest)
    return doc


def create(config):
    config = dict(config, tasks=[dict(task) for task in config["tasks"]])
    jobs = config["tasks"]
    if not 1 <= len(jobs) <= 32:
        raise ValueError("Choose 1–32 tasks")
    ident = s.uid()
    # Pin immutable datasets at creation. Workers never fetch new observations.
    for job in jobs:
        if set(job) - {"engine", "key", "params", "question", "stage"}:
            raise ValueError("Unknown task fields")
        ds = s.cached_dataset(job["key"])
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


def campaign_record(j):
    with s.db() as c:
        record = c.execute("select state,config from jobs where id=?", (j,)).fetchone()
        if not record:
            raise ValueError("Unknown campaign")
        tasks = c.execute(
            "select idx,state,run,error from tasks where job=? order by idx", (j,)
        ).fetchall()
    return dict(id=j, state=record[0], config=json.loads(record[1]), tasks=tasks)


def status(j):
    campaign = campaign_record(j)
    reviews = s.listing("review")
    candidates = []
    for idx, state, rid, error in campaign["tasks"]:
        if state != "done":
            continue
        r = s.get(rid, "run")
        summary = r["summary"]
        screen = r.get("screening", {})
        score = screen.get("score", summary.get("score", 0))
        match = screen.get("match", summary.get("match"))
        flags = screen.get("flags", [])
        if r["engine"] == "transit" and not screen:
            flags = load(rid)["result"]["flags"]
        elif r["engine"] == "track" and not screen:
            tracks = load(rid)["result"]["tracks"]
            score = len(tracks)
            match = next((t["match"] for t in tracks if "match" in t), None)
        elif r["engine"] == "parallax":
            score = summary["constant_held_rms"] - summary["held_rms"]
        elif r["engine"] == "period" and not screen:
            score = load(rid)["result"]["periods"][0]["power"]
        if score <= campaign["config"].get("threshold", 0):
            continue
        history = [h for h in reviews if h["run"] == rid]
        candidates.append(
            dict(
                run=rid,
                name=r["name"],
                score=score,
                engine=r["engine"],
                match=match,
                flags=flags,
                reviews=history,
            )
        )
    candidates.sort(key=lambda x: (x["engine"], -x["score"]))
    return dict(**campaign, candidates=candidates)


def worker_active(j):
    """Probe the same advisory lock held by the detached worker."""
    if not j or len(j) != 16 or any(k not in "0123456789abcdef" for k in j):
        return False
    try:
        with open(s.ROOT / (j + ".lock"), "r") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True
    return False


def control(j, state):
    if state not in {
        "paused",
        "cancelled",
        "running",
        "complete",
        "finished with errors",
    }:
        raise ValueError("Unknown campaign state")
    with s.db() as c:
        updated = c.execute(
            "update jobs set state=? where id=? and state in ('ready','paused','running')",
            (state, j),
        )
        if not updated.rowcount:
            raise ValueError("Campaign has ended")


def worker(j):
    campaign_record(j)
    with open(s.ROOT / (j + ".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = campaign_record(j)
        control(j, "running")
        for i, st, rid, _ in state["tasks"]:
            if st in ("done", "error"):
                continue
            with s.db() as c:
                started = c.execute(
                    "update tasks set state='running' where run=? and exists(select 1 from jobs where id=? and state='running')",
                    (rid, j),
                )
                if not started.rowcount:
                    return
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
        with s.db() as c:
            c.execute(
                """update jobs set state=case when exists
                 (select 1 from tasks where job=? and state='error')
                 then 'finished with errors' else 'complete' end
                 where id=? and state='running'""",
                (j, j),
            )


def launch(j):
    if campaign_record(j)["state"] not in ("paused", "ready", "running"):
        raise ValueError("Campaign has ended")
    if worker_active(j):
        raise ValueError("Worker still active. Wait for the current task to finish.")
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
