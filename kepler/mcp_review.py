"""Run a bounded local MCP review from the existing macOS reports timer."""

import asyncio
import json
import os
import sys
import time

from . import autonomy as a
from . import deep_review, lab
from . import store as s


def screens(db):
    db.execute("""CREATE TABLE IF NOT EXISTS mcp_screens(
        fit TEXT PRIMARY KEY, created INTEGER, data TEXT)""")
    return db.execute("""SELECT q.tic,q.sector,m.data FROM auto_queue q
        LEFT JOIN mcp_screens m ON m.fit=json_extract(q.result,'$.transit')
        WHERE q.state='done' AND json_extract(q.result,'$.review')=1
        ORDER BY q.seq DESC""").fetchall()


def extra_sectors(db, rows):
    """Include downloaded follow-up sectors outside the main survey queue."""
    jobs = []
    for tic, source, data in rows:
        if not data:
            continue
        fit = json.loads(data)["fit_id"]
        prefix = f"tic-{tic}-s"
        cached = db.execute(
            """SELECT DISTINCT json_extract(data,'$.key') FROM records INDEXED BY datasets_by_key
             WHERE kind='dataset' AND json_extract(data,'$.key')>=?
             AND json_extract(data,'$.key')<?""",
            (prefix, f"tic-{tic}-t"),
        )
        tested = {
            v
            for (v,) in db.execute(
                "SELECT json_extract(data,'$.sector') FROM mcp_checks WHERE fit=?",
                (fit,),
            )
        }
        queued = {
            v
            for (v,) in db.execute(
                "SELECT sector FROM auto_queue WHERE tic=? AND state='done'", (tic,)
            )
        }
        for (key,) in cached:
            value = key[len(prefix) :]
            if (
                value.isdecimal()
                and int(value) != source
                and int(value) not in queued | tested
            ):
                jobs.append((tic, source, int(value), fit, key))
    return jobs


def screen_summary(db, rows):
    reviewed = [json.loads(data) for _, _, data in rows if data]
    keep = [r for r in reviewed if not r["warnings"]]
    keep.sort(key=lambda r: r["dip_score"] / max(0.01, r["bright_score"]), reverse=True)
    lines = [
        f"Discovery sectors · {len(reviewed)}/{len(rows)} flags checked · {len(reviewed) - len(keep)} cautions for host size, variability, coverage or brightening"
    ]
    weak = 0
    remaining = []
    for r in keep:
        checks = [
            json.loads(x)
            for (x,) in db.execute(
                "SELECT data FROM mcp_checks WHERE fit=?", (r["fit_id"],)
            )
        ]
        hits = [x for x in checks if x["state"] == "Repeat to inspect"]
        if hits:
            status = (
                "Timing match, needs review"
                if any(x.get("warnings") == [] for x in hits)
                else "Match with cautions or checks pending"
            )
        elif any(x["state"] == "Weak at fixed times" for x in checks):
            weak += 1
            continue
        else:
            status = "Needs another observation"
        remaining.append(
            f"TIC {r['tic']} · S{r['sector']} · {r['period']:.5f} days · {status}"
        )
    lines.append(
        f"Without cautions · {len(keep)} flags · {weak} weak at fixed times with no repeat · {len(remaining)} need follow-up"
    )
    return lines + remaining[:5]


def defer(key, exc):
    """Bad input must not pin the entire review batch to a single failure."""
    with a.db() as db:
        db.execute(
            """INSERT INTO review_delays VALUES(?,?,unixepoch()+1800)
            ON CONFLICT(key) DO UPDATE SET message=excluded.message, retry=excluded.retry""",
            (key, str(exc)[:180]),
        )


def pending(db, *, count=False, limit=12):
    db.execute("""CREATE TABLE IF NOT EXISTS review_delays(
        key TEXT PRIMARY KEY, message TEXT, retry INTEGER)""")

    db.execute("""CREATE TABLE IF NOT EXISTS mcp_checks(
        fit TEXT, test TEXT, created INTEGER, data TEXT, PRIMARY KEY(fit,test))""")
    pairs = """
        FROM auto_queue p JOIN auto_queue q ON p.tic=q.tic AND p.sector!=q.sector
        WHERE p.state='done' AND q.state='done'
        AND json_extract(p.result,'$.transit') IS NOT NULL
        AND json_extract(q.result,'$.transit') IS NOT NULL
        AND json_extract(p.result,'$.depth') BETWEEN 0.000001 AND 0.05
        AND NOT EXISTS (SELECT 1 FROM mcp_checks m
          WHERE m.fit=json_extract(p.result,'$.transit') AND (m.test=json_extract(q.result,'$.transit') OR m.test='tic-'||q.tic||'-s'||q.sector))
        AND NOT EXISTS (SELECT 1 FROM review_delays d WHERE d.key=json_extract(p.result,'$.transit')||'/'||json_extract(q.result,'$.transit') AND d.retry>unixepoch())
    """
    if count:
        return db.execute("SELECT count(*) " + pairs).fetchone()[0]
    return db.execute(
        """SELECT p.tic,p.sector,q.sector,json_extract(p.result,'$.transit'),
               json_extract(q.result,'$.transit') """
        + pairs
        + """
        ORDER BY coalesce(json_extract(p.result,'$.review'),0) DESC,
                 max(p.seq,q.seq),p.seq LIMIT ?""",
        (limit,),
    ).fetchall()


async def compare_fields(call, row):
    """Check an unmatched peak at its sky position across other completed fields."""
    tic, n = row["tic"], row["sector"]
    current = await call("inspect_field", tic=tic, sector=n)
    history = await call("target_history", tic=tic)
    others = [
        x["sector"]
        for x in history["observations"]
        if x["sector"] != n and "unmatched" in x
    ]
    lines = []
    for p in [p for p in current["peaks"] if p["unmatched"]][:3]:
        checks = []
        for other in others[:4]:
            data = await call(
                "inspect_field", tic=tic, sector=other, ra_deg=p["ra"], dec_deg=p["dec"]
            )
            q = data["probe"]
            if not q["inside"]:
                text = "outside image"
            elif q["local_maximum"] and (q["contrast"] or 0) >= 3:
                text = "local peak to inspect"
            else:
                text = "no clear peak"
            checks.append(f"S{other} {text}")
        detail = ", ".join(checks) if checks else "awaiting another field"
        lines.append(
            f"TIC {tic} field · S{n} · RA {p['ra']:.5f}°, Dec {p['dec']:.5f}° · {detail}"
        )
    return lines


async def run():
    if not a.get("enabled") or a.pace()[1] or a.storage_limit():
        return
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    deadline = time.monotonic() + 150
    batch = 120 if a.pace()[0] >= 6 else 480
    with a.db() as db:
        jobs = pending(db, limit=batch)
        rows = screens(db)
        delays = {
            k
            for (k,) in db.execute(
                "SELECT key FROM review_delays WHERE retry>unixepoch()"
            )
        }
        flags = [
            (tic, n)
            for tic, n, data in rows
            if not data and f"flag/{tic}/{n}" not in delays
        ][:80]
        extras = [j for j in extra_sectors(db, rows) if f"{j[3]}/{j[4]}" not in delays]
        jobs = (extras[:3] + jobs)[:batch]
    config = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-m", "kepler.mcp_server"],
        env={
            k: os.environ[k] for k in ("KEPLER_HOME", "HOME", "PATH") if k in os.environ
        },
    )
    async with stdio_client(config) as (rx, tx), ClientSession(rx, tx) as client:
        await client.initialize()

        async def call(name, **args):
            result = await client.call_tool(name, args)
            if result.isError:
                raise ValueError(str(result.content)[:160])
            return result.structuredContent

        status = await call("survey_status")
        stars = await call("survey_rows", kind="unmatched", limit=5)
        positions = []
        for row in stars["rows"]:
            if a.pace()[1] or not a.get("enabled"):
                break
            try:
                positions.extend(await compare_fields(call, row))
            except (ValueError, KeyError, OSError) as exc:
                positions.append(f"TIC {row['tic']} · position check unavailable")
                print(str(exc)[:160], file=sys.stderr)
        deep_pending = await deep_review.advance(call)
        await deep_review.advance_fields(call)
        for tic, n in flags:
            if time.monotonic() >= deadline or a.pace()[1] or not a.get("enabled"):
                break
            try:
                result = await call("screen_candidate", tic=tic, sector=n)
            except ValueError as exc:
                defer(f"flag/{tic}/{n}", exc)
                print(f"TIC {tic} S{n}: {exc}", file=sys.stderr)
                continue
            with a.db() as db:
                db.execute(
                    "DELETE FROM review_delays WHERE key=?", (f"flag/{tic}/{n}",)
                )
                db.execute(
                    "INSERT OR REPLACE INTO mcp_screens VALUES(?,?,?)",
                    (result["fit_id"], int(time.time()), json.dumps(result)),
                )
            await asyncio.sleep(0)
        for tic, source, sector, fit_id, test_id in jobs:
            if time.monotonic() >= deadline or a.pace()[1] or not a.get("enabled"):
                break
            try:
                # Fixed timing needs four scalars. Loading every plot would
                # reconstruct the entire periodogram for compact survey runs.
                fit = s.get(fit_id, "run").get("summary", {})
                if (
                    not {"period_d", "epoch_bjd_tdb", "duration_h", "depth"}
                    <= fit.keys()
                ):
                    fit = lab.load(fit_id)["result"]
                check = await call(
                    "check_transit",
                    tic=tic,
                    sector=sector,
                    period_days=fit["period_d"],
                    epoch_bjd_tdb=fit["epoch_bjd_tdb"],
                    duration_hours=fit["duration_h"],
                    depth_fraction=fit["depth"],
                )
            except (ValueError, OSError, KeyError) as exc:
                defer(f"{fit_id}/{test_id}", exc)
                print(f"TIC {tic} S{sector}: {exc}", file=sys.stderr)
                continue
            check.update(source=source, period=fit["period_d"])
            with a.db() as db:
                db.execute(
                    "DELETE FROM review_delays WHERE key=?", (f"{fit_id}/{test_id}",)
                )
                db.execute(
                    "INSERT OR IGNORE INTO mcp_checks VALUES(?,?,?,?)",
                    (fit_id, test_id, int(time.time()), json.dumps(check)),
                )
            await asyncio.sleep(0)
    with a.db() as db:
        since = int(time.time()) - 21600
        records = [
            dict(json.loads(r[0]), fit_id=r[1])
            for r in db.execute(
                "SELECT data,fit FROM mcp_checks WHERE created>=? ORDER BY created DESC",
                (since,),
            )
        ]
        hits = [x for x in records if x["state"] == "Repeat to inspect"]
        for hit in hits:
            other = [
                str(n)
                for (n,) in db.execute(
                    """SELECT DISTINCT json_extract(data,'$.sector')
                FROM mcp_checks WHERE fit=? AND json_extract(data,'$.state')='Weak at fixed times'
                ORDER BY 1""",
                    (hit["fit_id"],),
                )
            ]
            if other:
                hit.setdefault("warnings", ["comparison checks pending"]).append(
                    "Weak in S" + ", S".join(other)
                )
        lines = [
            time.strftime("AUTOMATED MCP CHECKS · %b %d %H:%M %Z"),
            f"Past six hours · {len(records)} timing tests · {len(hits)} preliminary repeats",
            f"Survey to date · {status['counts'].get('done', 0):,} light curves · {status['fields_checked']} fields · {stars['total']} with unmatched peaks",
        ]
        remaining = pending(db, count=True)
        delayed = db.execute(
            "SELECT count(*) FROM review_delays WHERE retry>unixepoch()"
        ).fetchone()[0]
        lines.append(f"{remaining:,} timing pairs ready · {delayed} waiting for retry")
        lines.extend(deep_review.summary(db))
        lines.append(
            f"{deep_pending} local period searches ready · one per timer cycle"
        )
        lines.extend(screen_summary(db, screens(db)))
        lines.extend(deep_review.field_summary(db))
        lines.extend(positions)
        if status["disk_headroom_gib"] < 3:
            lines.append(
                f"Storage · {status['disk_headroom_gib']:.2f} GiB above reserve. Downloads rest first so cached checks can continue."
            )
        if hits:
            lines.append(
                "Timing matches across all searches, including fits below the review threshold"
            )
        hits.sort(key=lambda x: bool(x.get("warnings", ["unchecked"])))
        for x in hits[:5]:
            caution = (
                ", ".join(x.get("warnings", ["comparison checks pending"]))
                or "needs follow-up"
            )
            lines.append(
                f"TIC {x['tic']} · S{x['source']} → S{x['sector']} · {x['period']:.5f} days · {x['depth'] * 1e6:.0f} ppm · {caution}"
            )
        db.execute("BEGIN IMMEDIATE")
        created, body = db.execute(
            "SELECT created,body FROM survey_reports ORDER BY created DESC LIMIT 1"
        ).fetchone()
        before, sep, after = body.partition("\n\nINDEPENDENT MCP REVIEW")
        before = before.split("\n\nAUTOMATED MCP CHECKS")[0]
        db.execute(
            "UPDATE survey_reports SET body=? WHERE created=?",
            (before + "\n\n" + "\n".join(lines) + sep + after, created),
        )
