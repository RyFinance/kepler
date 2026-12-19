"""Local, resumable TESS survey. Atomic claims, resource checks, no automatic publication."""

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager

import numpy as np

from . import lab, runway, survey
from . import store as s

GIB = 1024**3


_schemas = set()


def db():
    c = s.db()
    path = str(s.ROOT)
    if path not in _schemas:
        c.executescript("""
    CREATE TABLE IF NOT EXISTS auto_settings(key TEXT PRIMARY KEY,value TEXT);
    CREATE TABLE IF NOT EXISTS auto_queue(seq INTEGER PRIMARY KEY,sector INTEGER,tic INTEGER,target TEXT,state TEXT DEFAULT 'waiting',tries INTEGER DEFAULT 0,result TEXT DEFAULT '{}',error TEXT,attempted TEXT,UNIQUE(sector,tic));
    CREATE INDEX IF NOT EXISTS queue_by_state_tic ON auto_queue(state,tic,sector);
    """)
        # Older maintenance tools stored this text field as an empty SQL string.
        c.execute("""UPDATE auto_settings SET value='""'
                         WHERE key='download_rest' AND value=''""")
        c.commit()
        _schemas.add(path)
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
        seen = {
            tic
            for (tic,) in c.execute("SELECT tic FROM auto_queue WHERE sector=?", (n,))
        }
        ordered = [target for target in ordered if target["tic"] not in seen]
        if not ordered:
            return 0
        c.execute(
            "INSERT INTO auto_settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (f"plan-{n}", s.dumps(plan)),
        )
        for t in ordered:
            c.execute(
                "INSERT INTO auto_queue(sector,tic,target) VALUES(?,?,?)",
                (n, t["tic"], s.dumps(dict(t, field=False))),
            )
    return len(ordered)


def refresh():
    with db() as c:
        seen = {}
        for sector, tic in c.execute("SELECT sector,tic FROM auto_queue"):
            seen.setdefault(sector, set()).add(tic)
    issues = []
    for url in survey.source_urls():
        try:
            rec, text = survey.snapshot(url)
            sectors = survey.sectors(text)
        except Exception as exc:
            issues.append(str(exc)[:120])
            continue
        for n, ids in sorted(sectors.items(), reverse=True):
            remaining = ids - seen.get(n, set())
            if not remaining:
                continue
            try:
                plan = survey.plan(n, remaining, rec)
            except Exception as exc:
                issues.append(f"S{n}: {str(exc)[:110]}")
                continue
            if enqueue(plan):
                return True
    detail = f" Latest release check: {issues[0]}" if issues else ""
    note("Waiting for published TESS products. Rechecking every six hours." + detail)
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
    from .compact import size

    total = 0
    with os.scandir(s.ROOT) as entries:
        for entry in entries:
            try:
                if entry.is_file(follow_symlinks=False):
                    total += size(entry.stat(follow_symlinks=False))
            except FileNotFoundError:
                # Downloads and output files are committed with atomic renames.
                continue
    return total


def storage_status():
    """Headroom after preserving the system reserve and room for a pixel file."""
    free = shutil.disk_usage(s.ROOT).free
    reserve = max(2, float(get("reserve_gib", 10)))
    disk = free - reserve * GIB - 128 * 1024**2
    budget = get("growth_limit_gib", 3.5) * GIB - (usage() - get("baseline", 0))
    # Keep room for local review results and reports. Resume at a higher
    # watermark so a temporary download cannot repeatedly flip the mode.
    margin = (384 if get("download_rest") else 256) * GIB / 1024
    reason = ""
    if disk < margin:
        reason = "low free space"
    elif budget < min(margin, 64 * GIB / 1024):
        reason = "survey storage budget"
    return dict(
        reserve_gib=reserve,
        disk_headroom_gib=round(disk / GIB, 3),
        growth_headroom_gib=round(budget / GIB, 3),
        storage_limit=disk < 0 or budget <= 0,
        download_wait=reason,
    )


def storage_limit():
    return storage_status()["storage_limit"]


def notify(message):
    if sys.platform != "darwin":
        return
    # Pass the message as data, never as AppleScript source.
    subprocess.run(
        [
            "/usr/bin/osascript",
            "-e",
            "on run argv",
            "-e",
            'display notification (item 1 of argv) with title "Kepler" sound name "Glass"',
            "-e",
            "end run",
            message,
        ],
        timeout=5,
        check=True,
    )


def rest_downloads():
    state = storage_status()
    reason = state["download_wait"]
    prior = get("download_rest", "")
    if reason:
        mode = "Storage limit" if state["storage_limit"] else "Cached review only"
        message = f"{mode} · {reason}. Downloads retry automatically."
        if reason != prior or get("message") != message:
            note(message)
        if reason != prior:
            put(download_rest=reason)
            try:
                notify(message)
            except (OSError, subprocess.SubprocessError):
                put(storage_notification_failed=True)
        return True
    if prior:
        put(download_rest="")
        note("Storage available · restarting survey downloads")
    return False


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


_read = threading.local()


def reader():
    key = (os.getpid(), str(s.ROOT))
    if getattr(_read, "key", None) != key:
        _read.key, _read.conn = key, db()
    return _read.conn


def overview():
    c = reader()
    counts = dict(c.execute("SELECT state,count(*) FROM auto_queue GROUP BY state"))
    reviewed = c.execute(
        "SELECT count(*) FROM auto_queue WHERE json_extract(result,'$.review')=1"
    ).fetchone()[0]
    images, unmatched, failures, version = c.execute("""
        SELECT count(json_extract(result,'$.image')),
               coalesce(sum(json_extract(result,'$.unmatched')),0),
               count(CASE WHEN json_extract(result,'$.pixel_attempts')>=3 AND json_extract(result,'$.pixel_error') IS NOT NULL THEN 1 END),
               coalesce(max(attempted),0) || ':' ||
               coalesce(sum(length(result)),0) || ':' ||
               coalesce(sum(length(coalesce(error,''))),0)
        FROM auto_queue
    """).fetchone()
    settings = dict(
        c.execute(
            "SELECT key,value FROM auto_settings WHERE key IN ('enabled','message','updated','field_status','download_rest','latest-alert')"
        )
    )
    return dict(
        enabled=json.loads(settings.get("enabled", "false")),
        active=active(),
        counts=counts,
        review=reviewed,
        message=json.loads(settings["message"]) if "message" in settings else "Ready",
        updated=json.loads(settings["updated"]) if "updated" in settings else "",
        field_status=json.loads(
            settings.get("field_status", '"Waiting for pixel worker"')
        ),
        download_rest=json.loads(settings.get("download_rest", '""')),
        latest_alert=json.loads(settings.get("latest-alert", '""')),
        field_failures=failures,
        images=images,
        unmatched=unmatched,
        version=(tuple(sorted(counts.items())), version),
    )


def pace():
    if sys.platform != "darwin":
        return 3, None

    def read(*args):
        try:
            return subprocess.check_output(args, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return ""

    power = read("/usr/bin/pmset", "-g", "batt")
    battery = "Battery Power" in power
    level = re.search(r"(\d+)%", power)
    if battery and (not level or int(level[1]) <= 25):
        return 0, "low battery"
    pressure = read(
        "/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"
    ).strip()
    if pressure.isdigit() and int(pressure) > 1:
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
        try:
            notify(text)
        except (OSError, subprocess.SubprocessError):
            put(**{token + "-failed": True})


def claim():
    """Atomically reserve the next waiting row for one scanner process."""
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute(
            "SELECT seq,sector,target,result,tries FROM auto_queue WHERE state IN ('waiting','retry') ORDER BY coalesce(json_extract(target,'$.priority'),0) DESC,tries,seq LIMIT 1"
        ).fetchone()
        if row and not runway.reserve(c, time.time()):
            return None
        if row:
            c.execute(
                "UPDATE auto_queue SET state='running',attempted=?,error=NULL WHERE seq=?",
                (s.now(), row[0]),
            )
        return row


def scan_row(row):
    i, n, t, raw, tries = row
    target = json.loads(t)
    result = json.loads(raw)
    msg = f"S{n} · TIC {target['tic']} · " + (
        f"{target['pc']:.2f} pc" if target["pc"] else "distance unknown"
    )
    note("Scanning " + msg)

    def checkpoint():
        with db() as c:
            c.execute(
                "UPDATE auto_queue SET result=? WHERE seq=? AND state='running'",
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
            "UPDATE auto_queue SET state=?,error=?,tries=?,result=? WHERE seq=? AND state='running'",
            (state, error, tries, s.dumps(result), i),
        )
    note(f"{state.title()} · {msg}" + (f" · {error}" if error else ""))
    if state == "waiting":
        return state
    alert(i, n, target, result)
    return state


def helper():
    """Low-priority extra scanner; claims rows atomically beside the main tick."""
    try:
        os.nice(10)
    except OSError:
        pass
    while get("enabled"):
        try:
            if wait := runway.interval(get("runway"), time.time()):
                time.sleep(min(wait, 10))
                continue
            delay, reason = pace()
            if reason:
                time.sleep(20)
                continue
            if rest_downloads():
                time.sleep(20)
                continue
            row = claim()
            if not row:
                time.sleep(5)
                continue
            state = scan_row(row)
            if state == "waiting" or not get("enabled"):
                time.sleep(2)
                continue
            time.sleep(delay)
        except Exception as exc:
            print(
                time.strftime("%H:%M:%S"),
                "scan helper error:",
                type(exc).__name__,
                str(exc)[:180],
                file=sys.stderr,
                flush=True,
            )
            time.sleep(5)


def tick():
    with exclusive() as locked:
        if not locked or not get("enabled"):
            return
        if get("baseline") is None:
            put(baseline=usage())
        with db() as c:
            # Recover rows abandoned by a crashed scanner, never a live helper.
            c.execute(
                """UPDATE auto_queue SET state='waiting' WHERE state='running'
                AND (attempted IS NULL OR
                     strftime('%s',attempted) < strftime('%s','now') - 300)"""
            )
        while get("enabled"):
            if wait := runway.interval(get("runway"), time.time()):
                time.sleep(min(wait, 10))
                continue
            delay, reason = pace()
            if reason:
                return note(
                    "Resting · " + reason + ". Automatic retry in about a minute."
                )
            if not get("enabled"):
                return
            if rest_downloads():
                return
            row = claim()
            if not row:
                if runway.interval(get("runway"), time.time()):
                    continue
                if time.time() >= get("refresh_after", 0):
                    put(refresh_after=time.time() + 21600)
                    if refresh():
                        put(refresh_after=0)
                        continue
                return
            state = scan_row(row)
            if state == "waiting":
                return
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
                c.execute("""UPDATE auto_queue
                SET result=json_remove(result,'$.pixel_attempts','$.retry_at','$.pixel_error')
                WHERE state='done' AND json_extract(result,'$.pixel_attempts')>=3
                AND json_extract(result,'$.pixel_error') IS NOT NULL
                AND json_type(result,'$.image') IS NULL""")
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
    elif action == "helper":
        helper()
    elif action != "status":
        raise ValueError("Use start, status, pause, resume, retry, tick or helper")
    return status(full)
