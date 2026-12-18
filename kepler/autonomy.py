"""Local, resumable TESS survey. One writer, resource checks, no automatic publication."""

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager

import numpy as np

from . import lab, survey
from . import store as s

GIB = 1024**3


def db():
    c = s.db()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS auto_settings(key TEXT PRIMARY KEY,value TEXT);
    CREATE TABLE IF NOT EXISTS auto_queue(seq INTEGER PRIMARY KEY,sector INTEGER,tic INTEGER,target TEXT,state TEXT DEFAULT 'waiting',tries INTEGER DEFAULT 0,result TEXT DEFAULT '{}',error TEXT,attempted TEXT,UNIQUE(sector,tic));
    """)
    return c


def get(key, default=None):
    with db() as c:
        row = c.execute(
            "SELECT value FROM auto_settings WHERE key=?", (key,)
        ).fetchone()
        return json.loads(row[0]) if row else default


def put(**values):
    with db() as c:
        c.executemany(
            "INSERT OR REPLACE INTO auto_settings VALUES(?,?)",
            [(k, s.dumps(v)) for k, v in values.items()],
        )


def note(message):
    put(message=message, updated=s.now())


@contextmanager
def exclusive():
    s.ROOT.mkdir(parents=True, exist_ok=True)
    with (s.ROOT / "autonomy.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def active():
    with exclusive() as acquired:
        return not acquired


def enqueue(plan):
    n = plan["sector"]
    ordered = sorted(
        plan["targets"], key=lambda t: (t["pc"] is None, t["pc"] or 0, t["tic"])
    )
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        if c.execute("SELECT 1 FROM auto_queue WHERE sector=?", (n,)).fetchone():
            return 0
        c.execute("INSERT INTO auto_settings VALUES(?,?)", (f"plan-{n}", s.dumps(plan)))
        for t in ordered:
            c.execute(
                "INSERT INTO auto_queue(sector,tic,target) VALUES(?,?,?)",
                (n, t["tic"], s.dumps(dict(t, field=False))),
            )
    return len(ordered)


def refresh():
    rec, text = survey.snapshot(survey.PROGRAM)
    with db() as c:
        seen = {r[0] for r in c.execute("SELECT DISTINCT sector FROM auto_queue")}
    for n, ids in sorted(survey.sectors(text).items(), reverse=True):
        if n in seen:
            continue
        note(f"Checking S{n} for published light curves")
        try:
            plan = survey.plan(n, ids, rec)
        except Exception as exc:
            note(f"S{n} unavailable. {str(exc)[:150]}")
            continue
        enqueue(plan)
        return True
    return False


def vet(r):
    reasons = list(r["flags"])
    if r.get("secondary_z") is not None and r["secondary_z"] < -5:
        reasons.append("Strong brightening at opposite phase")
    if r["score"] < 9 and "Low box S/N" not in reasons:
        reasons.append("Box S/N below 9")
    if not 0 < r["depth"] <= 0.05:
        reasons.append("Depth outside screen")
    if r["duration_h"] > r["period_d"] * 24 * 0.12:
        reasons.append("Long duty cycle")
    # Count individual dips relative to nearby samples. A high score can come from one event.
    a = r["table"]
    flux = np.asarray(a["observed"])
    t = np.asarray(a["bjd_tdb"])
    cycle = (t - r["epoch_bjd_tdb"]) / r["period_d"]
    duration = r["duration_h"] / 24
    dt = abs(cycle - np.rint(cycle)) * r["period_d"]
    # Long-cadence observations can have only two measurements in a transit.
    sparse = duration < 4 * np.median(np.diff(t))
    supported = 0
    for k in np.unique(np.rint(cycle)):
        here = np.rint(cycle) == k
        inside = flux[here & (dt < duration / 2)]
        outside = flux[here & (dt > duration) & (dt < 2 * duration)]
        if (
            len(inside) >= (2 if sparse else 3)
            and len(outside) >= (3 if sparse else 6)
            and np.median(outside) - np.median(inside) > 0.4 * r["depth"]
        ):
            supported += 1
    if supported < 3:
        reasons.append("Fewer than three local dips")
    return reasons, supported


def assess(target, r):
    reasons, hits = vet(r)
    matches = [
        name
        for name, p in target["known"]
        if p and any(abs(r["period_d"] / p - q) < 0.01 * q for q in (0.5, 1, 2))
    ]
    if matches:
        reasons.append("Catalog period or harmonic")
    return dict(
        period=r["period_d"],
        score=r["score"],
        depth=r["depth"],
        dips=hits,
        reasons=reasons,
        matches=matches,
    )


def check_variability(result, period):
    """A short coherent oscillation can fool both box searches at an integer multiple."""
    ratio = result["period"] / period
    result["stellar_period"] = period
    harmonic = round(ratio)
    if 2 <= harmonic <= 15 and abs(ratio - harmonic) < 0.005 * harmonic:
        reason = f"Box period near {harmonic} × variability period ({period:.5f} d)"
        if reason not in result["reasons"]:
            result["reasons"].append(reason)
        result["review"] = False


def process(n, target, result, save):
    tic = target["tic"]
    key = f"tic-{tic}-s{n}"
    ds = s.dataset(key)

    def run(tag, engine, **params):
        if tag not in result:
            meta = lab.run(
                engine, ds["id"], params, question=f"Nearby survey S{n} • {tag}"
            )
            result[tag] = meta["id"]
            save()
        return lab.load(result[tag])["result"]

    r = run("transit", "transit", window=1.2)
    result.update(assess(target, r))
    if not result["reasons"]:
        alt = run("followup", "transit", window=0.7)
        if vet(alt)[0] or abs(alt["period_d"] / r["period_d"] - 1) > 0.01:
            result["reasons"].append("Failed second detrending check")
    result.pop("review", None)
    save()
    if not get("enabled"):
        return False
    fl = run("stellar", "flare")
    result["bursts"] = len(fl["events"])
    result["review"] = not result["reasons"]
    check_variability(result, fl["period_d"])
    save()
    if target["field"] and "image" not in result:
        if not get("enabled"):
            return False
        from .field import inspect

        result["image"] = inspect(ds)
        result["unmatched"] = sum(p["unmatched"] for p in result["image"]["peaks"])
        save()
    return True


def usage():
    return sum(p.stat().st_size for p in s.ROOT.iterdir() if p.is_file())


def storage_limit():
    # Reserve room for the next light curve and temporary pixel download.
    return (
        shutil.disk_usage(s.ROOT).free < 10 * GIB + 128 * 1024**2
        or usage() - get("baseline", 0) >= 3.5 * GIB
    )


def status(full=False):
    with db() as c:
        counts = dict(c.execute("SELECT state,count(*) FROM auto_queue GROUP BY state"))
        reviewed = c.execute(
            "SELECT count(*) FROM auto_queue WHERE json_extract(result,'$.review')=1"
        ).fetchone()[0]
        entries = []
        if full:
            for i, n, t, state, result, err in c.execute(
                "SELECT seq,sector,target,state,result,error FROM auto_queue ORDER BY seq"
            ):
                entries.append(
                    dict(
                        seq=i,
                        sector=n,
                        **json.loads(t),
                        state=state,
                        result=json.loads(result),
                        error=err,
                    )
                )
    return dict(
        enabled=get("enabled", False),
        active=active(),
        counts=counts,
        review=reviewed,
        message=get("message", "Ready"),
        updated=get("updated", ""),
        entries=entries,
    )


def pace():
    if sys.platform != "darwin":
        return 3, None

    def read(*args):
        return subprocess.check_output(args, text=True, timeout=4)

    power = read("/usr/bin/pmset", "-g", "batt")
    battery = "Battery Power" in power
    level = re.search(r"(\d+)%", power)
    if battery and (not level or int(level[1]) <= 25):
        return 0, "low battery"
    if int(read("/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level")) > 1:
        return 0, "memory pressure"
    thermal = read("/usr/bin/pmset", "-g", "therm")
    if any(
        int(n) > 0
        for n in re.findall(
            r"(?:Thermal|Performance)_Warning_Level\s*=\s*(\d+)", thermal
        )
    ) or any(
        int(n) < 90
        for n in re.findall(r"CPU_(?:Speed|Scheduler)_Limit\s*=\s*(\d+)", thermal)
    ):
        return 0, "thermal throttling"
    return (6 if battery else 2), None


def alert(seq, sector, target, result):
    for key, name in [
        ("review", "Transit candidate"),
        ("unmatched", "Unmatched light source"),
    ]:
        token = f"alert-{seq}-{key}"
        if not result.get(key) or get(token):
            continue
        text = f"{name} · TIC {int(target['tic'])} · S{int(sector)}. Open Kepler Autonomy to review."
        put(**{token: text, "latest-alert": text})
        if sys.platform == "darwin":
            try:
                subprocess.run(
                    [
                        "/usr/bin/osascript",
                        "-e",
                        f'display notification "{text}" with title "Kepler · Review needed" sound name "Glass"',
                    ],
                    timeout=5,
                    check=True,
                )
            except (OSError, subprocess.SubprocessError):
                put(**{token + "-failed": True})


def tick():
    with exclusive() as locked:
        if not locked or not get("enabled"):
            return
        if get("baseline") is None:
            put(baseline=usage())
        with db() as c:
            c.execute("UPDATE auto_queue SET state='waiting' WHERE state='running'")
        while True:
            delay, reason = pace()
            if reason:
                return note(
                    "Resting · " + reason + ". Automatic retry in about a minute."
                )
            if not get("enabled"):
                return
            if storage_limit():
                put(enabled=False)
                return note(
                    "Paused at storage limit. Check free space and survey growth."
                )
            with db() as c:
                row = c.execute(
                    "SELECT seq,sector,target,result,tries FROM auto_queue WHERE state IN ('waiting','retry') ORDER BY tries,seq LIMIT 1"
                ).fetchone()
            if not row:
                if time.time() >= get("refresh_after", 0):
                    put(refresh_after=time.time() + 21600)
                    if refresh():
                        continue
                    note(
                        "Waiting for new G09004 products. Rechecking every six hours. "
                        + get("message", "")[:160]
                        if "unavailable" in get("message", "")
                        else "Waiting for new G09004 products. Rechecking every six hours."
                    )
                return
            i, n, t, raw, tries = row
            target = json.loads(t)
            result = json.loads(raw)
            msg = f"S{n} · TIC {target['tic']} · " + (
                f"{target['pc']:.2f} pc" if target["pc"] else "distance unknown"
            )
            note("Scanning " + msg)
            with db() as c:
                c.execute(
                    "UPDATE auto_queue SET state='running',attempted=?,error=NULL WHERE seq=?",
                    (s.now(), i),
                )

            def checkpoint():
                with db() as c:
                    c.execute(
                        "UPDATE auto_queue SET result=? WHERE seq=?",
                        (s.dumps(result), i),
                    )

            try:
                complete = process(n, target, result, checkpoint)
                state = "done" if complete else "waiting"
                error = None
            except Exception as e:
                tries += 1
                state = "retry" if tries < 3 else "error"
                error = f"{type(e).__name__} {str(e)[:200]}"
            with db() as c:
                c.execute(
                    "UPDATE auto_queue SET state=?,error=?,tries=?,result=? WHERE seq=?",
                    (state, error, tries, s.dumps(result), i),
                )
            note(f"{state.title()} · {msg}" + (f" · {error}" if error else ""))
            if state == "waiting":
                return
            alert(i, n, target, result)
            if not get("enabled"):
                return
            time.sleep(delay)


def command(action, full=False):
    if action == "tick":
        try:
            tick()
        except Exception as e:
            note("Scan interrupted. " + str(e)[:200])
            raise
    elif action == "pause":
        put(enabled=False)
    elif action in ("start", "resume", "retry"):
        if action == "retry":
            with db() as c:
                c.execute(
                    "UPDATE auto_queue SET state='waiting',tries=0 WHERE state='error'"
                )
        put(enabled=True)
        if not active():
            env = dict(
                os.environ,
                OPENBLAS_NUM_THREADS="1",
                OMP_NUM_THREADS="1",
                VECLIB_MAXIMUM_THREADS="1",
            )
            with open(s.ROOT / "autonomy.log", "ab") as log:
                subprocess.Popen(
                    [sys.executable, "-m", "kepler.cli", "auto", "tick"],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    start_new_session=True,
                )
    elif action != "status":
        raise ValueError("Use start, status, pause, resume, retry or tick")
    return status(full)
