"""Durable, low-priority Solar System queue. One field at a time per store."""

import hashlib
import json
import os
import subprocess
import sys
import time

from . import approaches, asteroid_hunter, instances, solar_archive
from . import autonomy as a
from . import store as s


def db():
    c = s.db()
    c.execute("""CREATE TABLE IF NOT EXISTS solar_jobs(
        id TEXT PRIMARY KEY, kind TEXT, args TEXT, priority REAL, state TEXT,
        due REAL, tries INTEGER DEFAULT 0, note TEXT DEFAULT '', updated TEXT, result TEXT)""")
    return c


def submit(kind, args, priority=50, refresh=False):
    args = json.dumps(args, sort_keys=True, allow_nan=False)
    key = hashlib.sha256(
        f"{asteroid_hunter.VERSION}:{kind}:{args}".encode()
    ).hexdigest()[:16]
    with db() as c:
        c.execute(
            "INSERT OR IGNORE INTO solar_jobs(id,kind,args,priority,state,due,updated) VALUES(?,?,?,?,'queued',0,?)",
            (key, kind, args, priority, s.now()),
        )
        if refresh:
            c.execute(
                "UPDATE solar_jobs SET state='queued',tries=0,due=0,note='' WHERE id=? AND state!='running'",
                (key,),
            )
    return key


def get(key):
    with db() as c:
        row = c.execute(
            "SELECT kind,args,state,updated,note,result FROM solar_jobs WHERE id=?",
            (key,),
        ).fetchone()
    if not row:
        raise ValueError("Unknown solar job")
    kind, args, state, updated, note, result = row
    return dict(
        id=key,
        kind=kind,
        args=json.loads(args),
        state=state,
        updated=updated,
        note=note,
        result=json.loads(result) if result else None,
    )


def status():
    with db() as c:
        rows = c.execute("""SELECT id,kind,state,updated,note,json_array_length(result,'$.tracks'),
            json_extract(result,'$.night'),json_array_length(result,'$.sources'),json_extract(args,'$.key')
            FROM solar_jobs WHERE id IN (SELECT id FROM solar_jobs ORDER BY updated DESC LIMIT 100)
            OR kind IN ('watch','calibrate') OR state IN ('waiting','running','queued')
            ORDER BY updated DESC""").fetchall()
        counts = dict(c.execute("SELECT state,count(*) FROM solar_jobs GROUP BY state"))
    return dict(
        active=instances.busy("solar-service"),
        enabled=a.get("solar_enabled", False),
        message=a.get("solar_message", "Idle"),
        counts=counts,
        jobs=[
            dict(
                zip(
                    (
                        "id",
                        "kind",
                        "state",
                        "updated",
                        "note",
                        "tracks",
                        "night",
                        "sources",
                        "target",
                    ),
                    r,
                )
            )
            for r in rows
        ],
    )


def execute(kind, args):
    if kind == "recover":
        return solar_archive.recover(**args)
    if kind == "cached":
        return asteroid_hunter.cached(**args)
    if kind == "calibrate":
        return asteroid_hunter.calibrate()
    if kind == "benchmark":
        return asteroid_hunter.benchmark(**args)
    if kind == "watch":
        return approaches.watch()
    if kind == "inspect":
        return approaches.inspect(**args)
    if kind == "scan":
        return solar_archive.scan(solar_archive.plan(**args["field"]))
    if kind == "check":
        parent = get(args["parent"])
        if parent["state"] != "done":
            raise ValueError("Parent scan incomplete")
        result = parent["result"]
        candidate = result["tracks"][args["index"]]
        approaches.catalogue(candidate)
        return candidate
    if kind == "fit":
        from .solar_orbit import fit

        return fit(**args)
    raise ValueError("Unknown solar job")


def followups(kind, key, args, result):
    if kind in ("scan", "recover"):
        for index, t in enumerate(result["tracks"]):
            if "designation" in t:
                submit("inspect", dict(key=t["designation"]), 55)
                continue
            submit(
                "check",
                dict(parent=key, index=index),
                70 + t["rank"] / 10,
                refresh=True,
            )
    elif kind == "check":
        if "designation" in result:
            submit("inspect", dict(key=result["designation"]), 55)
        if (
            result["classification"] == "unmatched · follow up"
            and result["validation"] != "miss"
        ):
            from astropy import units as u
            from astropy.coordinates import SkyCoord
            from astropy.time import Time

            # Point one night either side. No identity assumed across nights.
            if "origin" in get(args["parent"])["args"]:
                return
            pos = result["recovery"]
            sky = SkyCoord(pos["ra_deg"], pos["dec_deg"], unit="deg")
            for direction in (1, -1):
                predicted = sky.spherical_offsets_by(
                    *(v * 24 * direction * u.arcsec for v in result["rate_arcsec_h"])
                )
                start = Time(pos["jd_utc"] + direction, format="jd").isot[:10]
                field = dict(
                    ra=round(float(predicted.ra.deg), 6),
                    dec=round(float(predicted.dec.deg), 6),
                    start=start,
                    days=1,
                )
                if abs(field["dec"]) < 85:
                    submit(
                        "scan", dict(field=field, origin=key), 60 + result["rank"] / 10
                    )
    elif kind == "watch":
        # Review uncertain, upcoming encounters first. This orders research only.
        from astropy.time import Time

        now = Time.now().tdb.jd
        upcoming = [r for r in result["rows"] if r["jd"] > now]
        for row in sorted(
            upcoming,
            key=lambda r: (
                (r["jd"] - now)
                / (1 + (r["dist_max"] - r["dist_min"]) / max(r["dist"], 1e-8))
            ),
        )[:3]:
            submit("inspect", dict(key=row["des"]), 45)


def tick(key=None):
    with instances.lock("solar-step") as lock:
        if not lock:
            return dict(state="busy")
        with db() as c:
            # The process lock is released by the OS on interruption.
            c.execute(
                "UPDATE solar_jobs SET state='queued',note='Interrupted' WHERE state='running'"
            )
            row = c.execute(
                """SELECT id,kind,args,tries FROM solar_jobs WHERE state IN ('queued','waiting')
                AND due<=? AND (? IS NULL OR id=?) ORDER BY priority DESC,rowid LIMIT 1""",
                (time.time(), key, key),
            ).fetchone()
            if not row:
                return get(key) if key else dict(state="idle")
            key, kind, raw, tries = row
            args = json.loads(raw)
            c.execute(
                "UPDATE solar_jobs SET state='running',updated=? WHERE id=?",
                (s.now(), key),
            )
        try:
            approaches.guard(kind not in ("cached", "fit", "calibrate"))
            result = execute(kind, args)
            approaches.guard()
            payload = s.dumps(result)
            if len(payload) > 1024**2:
                raise ValueError("Result exceeds evidence limit")
            # A crash before final commit leaves the job reclaimable. The
            # step lock prevents children consuming an incomplete parent.
            followups(kind, key, args, result)
            with db() as c:
                c.execute(
                    "UPDATE solar_jobs SET result=?,updated=?,note='',state='done',tries=0 WHERE id=?",
                    (payload, s.now(), key),
                )
                if kind == "check":
                    c.execute(
                        "UPDATE solar_jobs SET result=json_set(result,?,json(?)),updated=? WHERE id=?",
                        (
                            f"$.tracks[{args['index']}]",
                            payload,
                            s.now(),
                            args["parent"],
                        ),
                    )
        except Exception as exc:
            hold = isinstance(exc, s.StorageHold)
            tries += int(not hold)
            state = "failed" if tries >= 4 else "waiting"
            delay = 120 if hold else 60 * 4**tries
            with db() as c:
                c.execute(
                    "UPDATE solar_jobs SET state=?,due=?,tries=?,note=?,updated=? WHERE id=?",
                    (
                        state,
                        time.time() + delay,
                        tries,
                        f"{type(exc).__name__}: {exc}"[:320],
                        s.now(),
                        key,
                    ),
                )
        return get(key)


def schedule():
    """One CAD snapshot per six hours. One fresh ecliptic field per half hour."""
    now = time.time()
    if now >= a.get("solar_watch_due", 0):
        submit("watch", {}, 100, refresh=True)
        a.put(solar_watch_due=now + 21600)
    if now >= a.get("solar_field_due", 0):
        import numpy as np
        from astropy import units as u
        from astropy.coordinates import BarycentricMeanEcliptic, SkyCoord
        from astropy.time import Time

        k = a.get("solar_cursor", 0)
        lon = (165 + 17 * k) % 360
        lat = (0, 2, -2, 5, -5)[k % 5]
        center = SkyCoord(
            lon * u.deg, lat * u.deg, frame=BarycentricMeanEcliptic()
        ).icrs
        # Rough opposition season, with a 90-day search window.
        year = 2019 + k // 360 % 5
        day = (lon / 360 * 365 + 80 + 182.5 - 45) % 365
        start = Time(Time(f"{year}-01-01").jd + np.floor(day), format="jd").isot[:10]
        field = dict(
            ra=round(float(center.ra.deg), 6),
            dec=round(float(center.dec.deg), 6),
            start=start,
            days=90,
        )
        submit("scan", dict(field=field), 20)
        a.put(solar_cursor=k + 1, solar_field_due=now + 1800)


def service():
    with instances.lock("solar-service") as lock:
        if not lock:
            return
        os.nice(10)
        while a.get("solar_enabled", False):
            delay = 60
            try:
                if not a.get("enabled", True):
                    message = "Global survey paused"
                else:
                    delay = approaches.guard()
                    schedule()
                    job = tick()
                    message = (
                        "Waiting for work"
                        if job["state"] == "idle"
                        else f"{job.get('kind', 'Worker')} · {job['state']} {job.get('note', '')}"
                    )
                    if job["state"] in ("idle", "busy"):
                        delay = 45
            except Exception as exc:
                message = str(exc)[:250]
                delay = 120
            if not a.get("solar_enabled", False):
                break
            if message != a.get("solar_message"):
                a.put(solar_message=message)
            for _ in range(int(delay)):
                if not a.get("solar_enabled", False):
                    break
                time.sleep(1)


def command(action, key=None, params=None, refresh=False):
    params = params or {}
    if action == "history":
        with db() as c:
            rows = c.execute(
                """SELECT rowid,id,kind,state,updated,json_extract(args,'$.key'),
                json_array_length(result,'$.tracks') FROM solar_jobs
                WHERE rowid < ? ORDER BY rowid DESC LIMIT 200""",
                (int(key) if key else 2**63 - 1,),
            ).fetchall()
        return [
            dict(
                zip(("cursor", "id", "kind", "state", "updated", "target", "tracks"), r)
            )
            for r in rows
        ]
    if action == "status":
        return status()
    if action == "show":
        return get(key)
    if action == "pause":
        a.put(solar_enabled=False, solar_message="Paused after active step")
        return status()
    if action == "start":
        a.put(solar_enabled=True, solar_message="Starting")
        if not instances.busy("solar-service"):
            subprocess.Popen(
                [sys.executable, "-m", "kepler.solar_worker"],
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=dict(
                    os.environ,
                    OPENBLAS_NUM_THREADS="1",
                    OMP_NUM_THREADS="1",
                    VECLIB_MAXIMUM_THREADS="1",
                ),
            )
        return dict(enabled=True)
    if action == "tick":
        return tick()
    if action == "retry":
        job = get(key)
        submit(job["kind"], job["args"], refresh=True)
        return tick(key)
    if action == "scan":
        field = solar_archive.plan(**params)
        args = dict(field={k: v for k, v in field.items() if k != "query"})
    elif action == "recover":
        from datetime import date

        args = dict(
            key=approaches._key(key or "108"),
            start=date.fromisoformat(params["start"]).isoformat(),
        )
    elif action == "cached":
        args = dict(key=key or "hecuba")
    elif action in ("watch", "calibrate"):
        args = {}
    elif action in ("inspect", "benchmark"):
        args = dict(key=approaches._key(key or "108"))
    elif action == "fit":
        args = params
    else:
        raise ValueError(
            "Use solar start/pause/status/history/tick/cached/watch/scan/recover/inspect/calibrate/benchmark/fit/show/retry"
        )
    job = submit(action, args, 90, refresh=refresh)
    outcome = tick(job)
    return get(job) if outcome["state"] == "busy" else outcome


if __name__ == "__main__":
    service()
