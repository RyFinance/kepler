"""Optional on-demand storage for older unflagged, reproducible observations."""

import json
import time

from . import autonomy as a
from . import instances, triage


def eligible(db, row):
    seq, tic, _, raw = row
    result = json.loads(raw)
    if result.get("quick_check", {}).get("state") == "Repeat to inspect":
        return False
    return bool(
        db.execute(
            """
        SELECT 1 FROM cache_sweep w JOIN auto_queue q USING(seq)
        WHERE w.seq=? AND w.outcome='kept' AND w.tier='strict'
        AND q.state='done' AND q.result=? AND unixepoch(q.attempted)<unixepoch()-86400
        AND json_extract(q.result,'$.recycled') IS NULL
        AND coalesce(json_extract(q.result,'$.reactivated'),0)<unixepoch()-86400
        AND NOT EXISTS(SELECT 1 FROM stellar_checks WHERE tic=? AND state!='weak')
        AND EXISTS(SELECT 1 FROM stellar_anomalies WHERE seq=w.seq AND json_extract(evidence,'$.excursions')='{}' AND json_extract(evidence,'$.error') IS NULL)
        AND (SELECT count(*) FROM auto_settings WHERE value='true'
             AND key IN ('stream_pipeline','cold_unflagged','enabled','recycle_enabled','cache_sweep'))=5
        AND NOT EXISTS(SELECT 1 FROM auto_settings WHERE key='downloads_paused' AND value='true')
        """,
            (seq, raw, tic),
        ).fetchone()
    )


def step():
    if not a.get("cold_unflagged", False) or not a.get("stream_pipeline", False):
        return
    state = a.storage_status()
    # Other projects can consume system space before the survey fills its budget.
    room = min(state["growth_headroom_gib"], state["disk_headroom_gib"])
    if room >= 2 or (room >= 1.5 and not a.get("cold_draining", False)):
        if a.get("cold_draining", False):
            a.put(cold_draining=False)
        return
    # The reserve is for the Mac. Keep reclaiming during automatic intake holds
    # while there is still space to journal a verified removal safely.
    if state["disk_headroom_gib"] + state["reserve_gib"] < 2 or a.get(
        "downloads_paused", False
    ):
        return
    db = a.reader()
    cursor = a.get("cold_cursor", 0)
    rows = db.execute(
        """SELECT w.seq,q.tic,q.sector,q.result FROM cache_sweep w
        CROSS JOIN auto_queue q ON q.seq=w.seq WHERE w.seq>? AND w.tier='strict'
        AND w.outcome='kept' ORDER BY w.seq LIMIT 128""",
        (cursor,),
    ).fetchall()
    for row in rows:
        seq, tic, _, _ = row
        with instances.lock(f"claims/tic-{tic}") as held:
            if held and eligible(db, row) and triage.tier(db, row) == "strict":
                try:
                    triage.process(row, 0, cold=True)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    a.put(
                        cold_error=dict(seq=seq, at=time.time(), error=str(exc)[:120])
                    )
    a.put(cold_cursor=rows[-1][0] if rows else 0, cold_draining=True)
