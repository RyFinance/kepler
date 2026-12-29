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

from . import lab, stage_metrics, survey
from . import store as s

GIB = 1024**3
MAX_PROJECT = 40_000_000_000
MAX_DATA = 35_000_000_000


_schemas = set()


def db():
    c = s.db()
    path = str(s.ROOT)
    if path not in _schemas:
        c.executescript("""
    CREATE TABLE IF NOT EXISTS auto_settings(key TEXT PRIMARY KEY,value TEXT);
    CREATE TABLE IF NOT EXISTS auto_queue(seq INTEGER PRIMARY KEY,sector INTEGER,tic INTEGER,target TEXT,state TEXT DEFAULT 'waiting',tries INTEGER DEFAULT 0,result TEXT DEFAULT '{}',error TEXT,attempted TEXT,UNIQUE(sector,tic));
    CREATE INDEX IF NOT EXISTS queue_measurements ON auto_queue(seq)
        WHERE result!='{}' OR error IS NOT NULL;
    CREATE INDEX IF NOT EXISTS queue_by_tic_state ON auto_queue(tic,state);
    CREATE INDEX IF NOT EXISTS queue_claim_order ON auto_queue(
        coalesce(json_extract(target,'$.priority'),0) DESC,tries,seq)
        WHERE state IN ('waiting','retry');
    CREATE INDEX IF NOT EXISTS queue_by_state_tic ON auto_queue(state,tic,sector);
    """)
        # Older maintenance tools stored this text field as an empty SQL string.
        if c.execute(
            "SELECT 1 FROM auto_settings WHERE key='download_rest' AND value=''"
        ).fetchone():
            c.execute("""UPDATE auto_settings SET value='""'
                             WHERE key='download_rest' AND value=''""")
            c.commit()
        _schemas.add(path)
    return c


def get(key, default=None):
    row = (
        reader()
        .execute("SELECT value FROM auto_settings WHERE key=?", (key,))
        .fetchone()
    )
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
        if not acquired:
            return True
    # A streaming tick only supervises. Long-lived children own separate locks.
    if get("stream_pipeline", False) and get("enabled", False):
        from . import instances

        if (
            reader()
            .execute("SELECT 1 FROM sqlite_master WHERE name='search_instances'")
            .fetchone()
        ):
            return any(
                state == "active" and pid and instances.busy(f"workers/search-{i}")
                for i, _, state, _, pid, *_ in instances.rows(reader())
            )
    return False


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
    rounded = np.rint(cycle)
    dt = abs(cycle - rounded) * r["period_d"]
    # Long-cadence observations can have only two measurements in a transit.
    sparse = duration < 4 * np.median(np.diff(t))
    from . import fast_controls

    supported = fast_controls.support(
        rounded, dt, flux, duration, 0.4 * r["depth"], sparse
    )
    if supported < 0:
        supported = 0
        # Each event occupies a contiguous slice in time-ordered photometry.
        # Preserve order within cycles even for imported, unordered inputs.
        if np.any(np.diff(rounded) < 0):
            order = np.argsort(rounded, kind="stable")
            rounded, dt, flux = rounded[order], dt[order], flux[order]
        edges = np.r_[0, np.flatnonzero(np.diff(rounded) != 0) + 1, len(rounded)]
        for left, right in zip(edges, edges[1:]):
            local = dt[left:right]
            block = flux[left:right]
            inside = block[local < duration / 2]
            outside = block[(local > duration) & (local < 2 * duration)]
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
    from .recycle import reactivate

    stream = get("stream_pipeline", False)
    # Previous sectors remain available through the verified lazy restore in dataset().
    if not stream:
        with stage_metrics.measure("restore"):
            reactivate(tic)
    with stage_metrics.measure("intake"):
        ds = s.dataset(key)

    def run(tag, engine, **params):
        if tag not in result:
            computed = {}
            meta = lab.run(
                engine,
                ds["id"],
                params,
                question=f"Nearby survey S{n} • {tag}",
                survey_result=computed,
            )
            result[tag] = meta["id"]
            save()
            if computed:
                return computed
        return lab.load(result[tag])["result"]

    with stage_metrics.measure("transit"):
        r = run("transit", "transit", window=1.2)
    result.update(assess(target, r))
    if stream:
        from .pipeline import screen

        with stage_metrics.measure("phase_controls"):
            result["quick_check"] = screen(r)
    if not result["reasons"]:
        with stage_metrics.measure("followup"):
            alt = run("followup", "transit", window=0.7)
        if vet(alt)[0] or abs(alt["period_d"] / r["period_d"] - 1) > 0.01:
            result["reasons"].append("Failed second detrending check")
    result.pop("review", None)
    save()
    if not get("enabled"):
        return False
    with stage_metrics.measure("stellar"):
        fl = run("stellar", "flare")
    result["bursts"] = len(fl["events"])
    result["review"] = not result["reasons"]
    check_variability(result, fl["period_d"])
    if stream:
        from . import triage

        if not target["known"] and not triage.protected(tic, result):
            with stage_metrics.measure("strict_check"):
                result["strict_check"] = triage.first_pass(ds, tic, n)
    save()
    if target["field"] and "image" not in result:
        if not get("enabled"):
            return False
        from .field import inspect

        with stage_metrics.measure("field"):
            result["image"] = inspect(ds)
        result["unmatched"] = sum(p["unmatched"] for p in result["image"]["peaks"])
        save()
    return True


def usage(*, allocated=False, root=None):
    from .compact import size

    total = 0
    with os.scandir(root or s.ROOT) as entries:
        for entry in entries:
            try:
                if allocated and entry.is_dir(follow_symlinks=False):
                    total += usage(allocated=True, root=entry.path)
                if entry.is_file(follow_symlinks=False):
                    info = entry.stat(follow_symlinks=False)
                    total += (
                        info.st_blocks * 512
                        if allocated and hasattr(info, "st_blocks")
                        else size(info)
                    )
            except FileNotFoundError:
                # Downloads and output files are committed with atomic renames.
                continue
    return total


def measured_usage(free, ceiling):
    """Share one directory walk across workers. Always measure free disk directly."""

    # Offline trials write only small result rows. Keep checking physical free
    # space on every claim, but avoid stalling all workers on a directory walk.
    offline = get("downloads_paused", False) and (
        get("offline_trials", False) or get("cache_sweep", False)
    )
    stream = get("stream_pipeline", False)
    ttl = 12 if stream or not offline else 120

    def estimate(sample):
        received = (
            get("stream_bytes", 0) - sample.get("received", 0)
            if stream and "received" in sample
            else 0
        )
        return sample["size"] + max(0, sample["free"] - free, received)

    def usable(sample):
        return (
            sample
            and 0 <= time.time() - sample["at"] < ttl
            and (sample["size"] >= ceiling or estimate(sample) < ceiling - 64 * 1024**2)
        )

    sample = get("usage_sample")
    if usable(sample):
        return estimate(sample)
    with (s.ROOT / "usage.lock").open("a") as lock:
        # A slow directory scan must not block worker heartbeats. Bound
        # new intake using measured growth and fail closed on stale samples.
        if stream:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if (
                    not sample
                    or "received" not in sample
                    or not 0 <= time.time() - sample["at"] < 300
                ):
                    return ceiling
                return estimate(sample) + 128 * 1024**2
        else:
            fcntl.flock(lock, fcntl.LOCK_EX)
        sample = get("usage_sample")
        if usable(sample):
            return estimate(sample)
        received = get("stream_bytes", 0) if stream else 0
        total = (
            usage(allocated=True) if stream or get("survey_cap_bytes", 0) else usage()
        )
        sample = dict(at=time.time(), size=total, free=free, received=received)
        put(usage_sample=sample)
        return estimate(sample)


def storage_status():
    """Headroom after preserving the system reserve and room for a pixel file."""
    free = shutil.disk_usage(s.ROOT).free
    reserve = max(2, float(get("reserve_gib", 10)))
    disk = free - reserve * GIB - 128 * 1024**2
    ceiling = get("growth_limit_gib", 3.5) * GIB + get("baseline", 0)
    cap = get("survey_cap_bytes", 0)
    stream = get("stream_pipeline", False)
    cushion = 2 * GIB
    if stream:
        from .pipeline import RESERVE, SLOT

        cap = min(
            cap or 25_000_000_000,
            MAX_DATA,
            min(MAX_PROJECT, get("emergency_cap_bytes") or 30_000_000_000),
        )
        cushion = RESERVE + SLOT
    if cap:
        ceiling = min(ceiling, cap)
    used = measured_usage(free, ceiling)
    budget = ceiling - used
    # Reserve space for files already in flight across all scan slots.
    cap_cleanup = bool(cap and used >= (min(cap, ceiling) if stream else cap) - cushion)
    # Keep room for local review results and reports. Resume at a higher
    # watermark so a temporary download cannot repeatedly flip the mode.
    margin = (384 if get("download_rest") else 256) * GIB / 1024
    reason = ""
    if get("downloads_paused", False):
        reason = "downloads paused"
    elif stream and used >= (
        get("emergency_cap_bytes", 30_000_000_000) or 30_000_000_000
    ):
        reason = "emergency storage stop"
    elif stream and not (get("cache_sweep", False) and get("recycle_enabled", False)):
        reason = "recycler disabled"
    elif cap_cleanup:
        reason = "automatic cleanup" if stream else "cache ceiling · offline cleanup"
    elif stream and disk < cushion:
        reason = "low free space"
    elif disk < margin:
        reason = "low free space"
    elif budget < min(margin, 64 * GIB / 1024):
        reason = "survey storage budget"
    return dict(
        reserve_gib=reserve,
        disk_headroom_gib=disk / GIB,
        growth_headroom_gib=budget / GIB,
        storage_limit=disk < 0 or budget <= 0 or cap_cleanup,
        cap_cleanup=cap_cleanup,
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


def scan_limit(state, stats):
    """Bound concurrent scans near the disk floor, in addition to hard stops."""
    if state.get("download_wait") or state.get("storage_limit"):
        return 0
    margin = min(state["disk_headroom_gib"], state["growth_headroom_gib"])
    if margin >= 0.75:
        return None
    capacity = max(1, min(7, int((margin - 0.25) * 16)))
    if not 0 <= time.time() - stats.get("at", 0) < 120:
        return min(3, capacity)
    if stats.get("net", 0) <= 0:
        return capacity
    # Require actual outflow, an hour of evidence and near balance. Leave
    # 256 MiB plus 64 MiB per admitted file above the existing reserve.
    if (
        stats.get("minutes", 0) >= 59
        and stats.get("outflow", 0) >= 1
        and stats["net"] <= 0.05
    ):
        return capacity
    return min(3, capacity)


def at_capacity(c, limit):
    return limit == 0 or (
        limit is not None
        and c.execute(
            "SELECT 1 FROM auto_queue WHERE state='running' LIMIT 1 OFFSET ?",
            (limit - 1,),
        ).fetchone()
        is not None
    )


def trial_limit(limit, plan, now):
    """Time-limited scan trials may only tighten the disk and resource guards."""
    if not isinstance(plan, dict):
        return limit
    start, seconds, caps = (plan.get(k) for k in ("start", "seconds", "caps"))
    if (
        type(start) is not int
        or type(seconds) is not int
        or not 1 <= seconds <= 600
        or not isinstance(caps, list)
        or not 1 <= len(caps) <= 8
    ):
        return limit
    index = int((now - start) // seconds)
    if not 0 <= index < len(caps):
        return limit
    cap = caps[index]
    if type(cap) is not int or not 1 <= cap <= 64:
        return limit
    return cap if limit is None else min(limit, cap)


def admission():
    state = storage_status()
    reason = state["download_wait"]
    prior = get("download_rest", "")
    if reason:
        mode = "Storage limit" if state["storage_limit"] else "Cached review only"
        message = (
            f"{mode} · downloads paused"
            if reason == "downloads paused"
            else f"{mode} · {reason}. Downloads retry automatically."
        )
        if reason != prior or get("message") != message:
            note(message)
        if reason != prior:
            put(download_rest=reason)
            try:
                notify(message)
            except (OSError, subprocess.SubprocessError):
                put(storage_notification_failed=True)
        return 0
    if prior:
        put(download_rest="")
        note("Storage available · restarting survey downloads")
    if get("stream_pipeline", False):
        from .pipeline import RESERVE, SLOT, WORKERS

        room = min(state["growth_headroom_gib"], state["disk_headroom_gib"]) * GIB
        limit = max(0, min(WORKERS, int((room - RESERVE) // SLOT)))
        if get("adaptive_workers", False):
            from . import fleet

            delay, reason = fleet.pace()
            if reason:
                return 0
            # A pixel follow-up needs two 64 MiB transfer leases. Near the
            # ceiling a continuous queue of light curves can starve it forever.
            # Keep a single intake lane when only one or two leases remain.
            if room <= GIB and limit:
                limit = max(1, limit - 2)
            cores = os.cpu_count() or 4
            # Leave room for cleanup and the desktop. Network waits overlap.
            limit = min(limit, max(1, cores // 3 if delay > 3 else cores - 1))
            sweep = get("pack_stats", {})
            if (
                0 <= time.time() - sweep.get("at", 0) < 180
                and sweep.get("backlog", 0) >= 128
            ):
                limit = min(limit, 2)
        return limit
    return trial_limit(
        scan_limit(state, get("cleanup_stats", {})), get("scan_trial"), time.time()
    )


def rest_downloads():
    return at_capacity(reader(), admission())


def status(full=False):
    with db() as c:
        counts = dict(c.execute("SELECT state,count(*) FROM auto_queue GROUP BY state"))
        reviewed = c.execute(
            "SELECT count(*) FROM auto_queue WHERE (result!='{}' OR error IS NOT NULL) AND json_extract(result,'$.review')=1"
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


PAGE_SIZE = 200


def queue_page(mode=0, query="", page=0):
    """Limit decoded results and UI cells regardless of backlog size."""
    conditions = (
        "1",
        "json_extract(result,'$.review')=1",
        "json_extract(result,'$.unmatched')>0",
        "json_extract(result,'$.bursts')>0",
        "error IS NOT NULL OR json_extract(result,'$.pixel_error') IS NOT NULL",
    )
    where = conditions[mode]
    if mode:
        where = "(result!='{}' OR error IS NOT NULL) AND (" + where + ")"
    args = []
    if query.strip():
        where += " AND instr(cast(tic as text),?)>0"
        args.append(query.strip())
    with db() as conn:
        conn.execute("BEGIN")
        total = conn.execute(
            "SELECT count(*) FROM auto_queue WHERE " + where, args
        ).fetchone()[0]
        page = max(0, min(page, (total - 1) // PAGE_SIZE))
        rows = conn.execute(
            "SELECT seq,sector,target,state,result,error FROM auto_queue WHERE "
            + where
            + " ORDER BY seq LIMIT ? OFFSET ?",
            [*args, PAGE_SIZE, page * PAGE_SIZE],
        ).fetchall()
    return (
        page,
        total,
        [
            dict(
                seq=i,
                sector=n,
                **json.loads(target),
                state=state,
                result=json.loads(result),
                error=error,
            )
            for i, n, target, state, result, error in rows
        ],
    )


def overview():
    c = reader()
    counts = dict(c.execute("SELECT state,count(*) FROM auto_queue GROUP BY state"))
    reviewed = c.execute(
        "SELECT count(*) FROM auto_queue WHERE (result!='{}' OR error IS NOT NULL) AND json_extract(result,'$.review')=1"
    ).fetchone()[0]
    images, unmatched, failures, version = c.execute("""
        SELECT count(json_extract(result,'$.image')),
               coalesce(sum(json_extract(result,'$.unmatched')),0),
               count(CASE WHEN json_extract(result,'$.pixel_attempts')>=3 AND json_extract(result,'$.pixel_error') IS NOT NULL THEN 1 END),
               coalesce(max(attempted),0) || ':' ||
               coalesce(sum(length(result)),0) || ':' ||
               coalesce(sum(length(coalesce(error,''))),0)
        FROM auto_queue WHERE result!='{}' OR error IS NOT NULL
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
    if pressure.isdigit() and int(pressure) > (
        2 if get("allow_pressure_two", False) else 1
    ):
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


def claim(limit=None):
    """Atomically reserve the next waiting row for one scanner process."""
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        if at_capacity(c, limit):
            return None
        # Avoid permanently starving transient failures behind hundreds of
        # thousands of zero-try rows. Never spend retries on a storage hold.
        row = c.execute("""SELECT seq,sector,target,result,tries FROM auto_queue
            WHERE state='retry' AND (attempted IS NULL OR
                unixepoch(attempted) <= unixepoch()-min(1800,60*max(1,tries)*max(1,tries)))
            ORDER BY attempted,seq LIMIT 1""").fetchone()
        if not row:
            row = c.execute("""SELECT seq,sector,target,result,tries FROM auto_queue
                INDEXED BY queue_claim_order WHERE state IN ('waiting','retry')
                AND state='waiting'
                ORDER BY coalesce(json_extract(target,'$.priority'),0) DESC,tries,seq LIMIT 1""").fetchone()
        if row:
            c.execute(
                "UPDATE auto_queue SET state='running',attempted=?,error=NULL WHERE seq=?",
                (s.now(), row[0]),
            )
        return row


def recover_scans():
    """Do not reclaim a long transfer or a live scan spanning laptop sleep."""
    from .instances import lock

    stale = (
        reader()
        .execute("""SELECT seq,attempted FROM auto_queue WHERE state='running'
        AND (attempted IS NULL OR unixepoch(attempted)<unixepoch()-300)""")
        .fetchall()
    )
    count = 0
    for seq, stamp in stale:
        with lock(f"workers/scan-{seq % 4096}") as free:
            if free:
                with db() as c:
                    count += c.execute(
                        """UPDATE auto_queue SET state='waiting'
                        WHERE seq=? AND state='running' AND attempted IS ?""",
                        (seq, stamp),
                    ).rowcount
    if count:
        put(recovered_scans=get("recovered_scans", 0) + count)
    return count


def scan_row(row):
    from .instances import lock

    with lock(f"workers/scan-{row[0] % 4096}", wait=True):
        current = (
            reader()
            .execute(
                """SELECT seq,sector,target,result,tries FROM auto_queue
            WHERE seq=? AND state='running'""",
                (row[0],),
            )
            .fetchone()
        )
        if current != row:
            return "waiting"
        return _scan_row(row)


def _scan_row(row):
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

    timings = {}
    token = stage_metrics.active.set(timings)
    try:
        with stage_metrics.measure("total"):
            complete = process(n, target, result, checkpoint)
        state = "done" if complete else "waiting"
        error = None
    except s.StorageHold:
        state, error = "waiting", None
    except Exception as e:
        from . import fleet

        outage = get("stream_pipeline", False) and fleet.network_failure(e)
        # Poor coverage in the same immutable input will not improve on retry.
        sparse = isinstance(e, ValueError) and str(e) == "Fewer than 40 usable samples"
        if not outage:
            tries += 1
        state = "retry" if tries < 3 and not sparse else "error"
        error = f"{type(e).__name__} {str(e)[:200]}"
    finally:
        stage_metrics.active.reset(token)
    with db() as c:
        stage_metrics.record(c, i, state, timings)
        changed = c.execute(
            "UPDATE auto_queue SET state=?,error=?,tries=?,result=? WHERE seq=? AND state='running'",
            (state, error, tries, s.dumps(result), i),
        ).rowcount
        if (
            changed
            and state == "done"
            and c.execute(
                "SELECT 1 FROM auto_settings WHERE key='stream_pipeline' AND value='true'"
            ).fetchone()
        ):
            if result.get("review") or result.get("unmatched"):
                c.execute(
                    """UPDATE auto_queue SET target=json_set(target,'$.priority',json('true'))
                    WHERE tic=? AND state IN ('waiting','retry')
                    AND coalesce(json_extract(target,'$.priority'),0)=0""",
                    (target["tic"],),
                )
            c.execute(
                "INSERT OR IGNORE INTO cache_sweep(seq,tier) VALUES(?,'live')", (i,)
            )
    note(f"{state.title()} · {msg}" + (f" · {error}" if error else ""))
    if state != "done" or not changed:
        return state
    alert(i, n, target, result)
    return state


def helper_budget(slots, limit, delay, reason, previous):
    """Reserve a scanner for constrained operation and scale up gradually."""
    if reason or limit == 0 or slots <= 0:
        return 0
    target = min(slots, 2) if delay > 3 else slots
    if limit is not None:
        target = min(target, max(1, limit // 4))
    return min(target, previous + 2)


def helper():
    """Low-priority extra scanner; claims rows atomically beside the main tick."""
    try:
        os.nice(10)
    except OSError:
        pass
    slot = int(os.environ.get("KEPLER_HELPER_SLOT", "-1"))
    while get("enabled") and not get("stream_pipeline", False):
        try:
            if slot >= 0 and slot >= get("helper_budget", slot + 1):
                return
            delay, reason = pace()
            if reason:
                time.sleep(20)
                continue
            limit = admission()
            if limit == 0:
                time.sleep(20)
                continue
            row = claim(limit)
            if not row:
                time.sleep(5)
                continue
            state = scan_row(row)
            if state == "waiting" or not get("enabled"):
                time.sleep(2)
                continue
            if state in ("error", "retry"):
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
        recover_scans()
        if get("stream_pipeline", False):
            from .pipeline import maintain

            return maintain()
        while get("enabled") and not get("stream_pipeline", False):
            delay, reason = pace()
            if reason:
                return note(
                    "Resting · " + reason + ". Automatic retry in about a minute."
                )
            if not get("enabled"):
                return
            limit = admission()
            if limit == 0:
                return
            row = claim(limit)
            if not row:
                if at_capacity(reader(), limit):
                    return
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
            if state in ("error", "retry"):
                time.sleep(delay)


def command(action, full=False):
    if action == "tick":
        try:
            tick()
            if not full and get("stream_pipeline", False):
                # launchd only needs a heartbeat, not a full survey recount.
                return dict(enabled=get("enabled"), message=get("message"))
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
