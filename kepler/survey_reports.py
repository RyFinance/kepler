"""Local survey snapshots, independent of the desktop and AI clients."""

import json
import time
from datetime import datetime

from . import autonomy as a

INTERVAL = 6 * 3600


def stamp(t):
    return datetime.fromtimestamp(t).astimezone().strftime("%b %d, %Y · %H:%M %Z")


def save_followup(text):
    """Attach the latest independent assessment to the current and future reports."""
    capture()
    with a.db() as db:
        db.execute("BEGIN IMMEDIATE")
        created, body = db.execute(
            "SELECT created, body FROM survey_reports ORDER BY created DESC LIMIT 1"
        ).fetchone()
        note = f"INDEPENDENT MCP REVIEW · {stamp(time.time())}\n{text}"
        db.execute(
            "INSERT OR REPLACE INTO auto_settings(key,value) VALUES(?,?)",
            ("mcp_review", json.dumps(note)),
        )
        body = body.split("\n\nINDEPENDENT MCP REVIEW · ")[0]
        db.execute(
            "UPDATE survey_reports SET body=? WHERE created=?",
            (body + "\n\n" + note, created),
        )


def capture():
    with a.db() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS survey_reports (created INTEGER PRIMARY KEY, totals TEXT, body TEXT)"
        )
        previous = db.execute(
            "SELECT created, totals FROM survey_reports ORDER BY created DESC LIMIT 1"
        ).fetchone()
        now = int(time.time())
        if previous and now < previous[0] + INTERVAL:
            return
        old = json.loads(previous[1]) if previous else {}
        totals = dict(
            db.execute("SELECT state, count(*) FROM auto_queue GROUP BY state")
        )
        done = totals.get("done", 0)
        size = sum(totals.values())
        stars, fields, unmatched, reviews, pixel_errors = db.execute("""
            SELECT count(DISTINCT tic), count(json_extract(result,'$.image')),
            coalesce(sum(json_extract(result,'$.unmatched')),0),
            coalesce(sum(json_extract(result,'$.review')),0),count(json_extract(result,'$.pixel_error'))
            FROM auto_queue WHERE state='done'""").fetchone()
        settings = {
            k: json.loads(v)
            for k, v in db.execute(
                "SELECT key,value FROM auto_settings WHERE key IN ('message','field_status','enabled')"
            )
        }
        lines = [stamp(now), ""]
        if previous:
            lines += [
                f"Since {stamp(previous[0])}",
                f"{done - old['done']:+,} completed light curves   ·   {fields - old['fields']:+,} fields   ·   {reviews - old['reviews']:+,} review flags",
                "",
            ]
        else:
            lines += [
                "First snapshot · future reports show changes since the previous snapshot.",
                "",
            ]
        lines += [
            "SURVEY PROGRESS",
            f"{done:,} of {size:,} light curves complete across {stars:,} stars",
            f"{totals.get('waiting', 0):,} queued   ·   {totals.get('running', 0)} running   ·   {totals.get('retry', 0)} retrying   ·   {totals.get('error', 0)} failed",
            f"{fields:,} image fields checked   ·   {pixel_errors} field errors",
            "",
            "WORKER STATUS" if settings.get("enabled") else "SURVEY PAUSED",
            settings.get("message", "Waiting for first scan"),
            settings.get("field_status", ""),
            "",
            "FINDINGS",
            f"{reviews} transit review flags   ·   {unmatched} unmatched peaks",
            "These signals need follow-up before a discovery can be claimed.",
            "",
        ]
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='retired_plots'"
        ).fetchone():
            count, size = db.execute(
                "SELECT count(*),coalesce(sum(bytes),0) FROM retired_plots"
            ).fetchone()
            lines += [
                f"Cache cleanup · {count:,} verified outputs removed ({size / a.GIB:.2f} GiB gross). Original photometry retained.",
                "",
            ]
        for tic, sector, period, depth, peaks in db.execute("""
          SELECT tic,sector,json_extract(result,'$.period'),json_extract(result,'$.depth'),json_extract(result,'$.unmatched')
          FROM auto_queue WHERE state='done' AND (json_extract(result,'$.review') OR json_extract(result,'$.unmatched')>0)
          ORDER BY attempted DESC LIMIT 10"""):
            detail = f"{period:.5f} days · {depth:.3%} dip" if period and depth else ""
            if peaks:
                detail += f"  {peaks} unmatched peaks"
            lines.append(f"TIC {tic}   ·   Sector {sector}   ·   {detail}")
        lines += ["", "Open Autonomy for the full review queue."]
        review = db.execute(
            "SELECT value FROM auto_settings WHERE key='mcp_review'"
        ).fetchone()
        if review:
            lines += ["", json.loads(review[0])]
        db.execute(
            "INSERT INTO survey_reports VALUES(?,?,?)",
            (
                now,
                json.dumps(dict(done=done, fields=fields, reviews=reviews)),
                "\n".join(lines),
            ),
        )


def search_log(db, focus=False):
    """A bounded, readable history without loading the full survey queue."""
    from . import deep_review

    deep_review.initialize(db)
    lines = [
        "LOCAL TRANSIT SEARCHES",
        *deep_review.summary(db),
        "",
        "The test sector was left out of the fit. A timing match still needs independent review.",
        "Ratio compares the strongest dimming and brightening scores. Values near one are ambiguous.",
        "",
    ]
    start = len(lines)
    selection = "WHERE state IN ('inspect','caution','error')" if focus else ""
    for (
        tic,
        when,
        state,
        raw,
    ) in db.execute(f"""SELECT tic, updated, state, data FROM deep_reviews {selection}
          ORDER BY updated DESC LIMIT 50"""):
        result = json.loads(raw)
        request = result["request"]
        training = ", ".join(str(n) for n in request["sectors"])
        source = f"   ·   Search {result['instance']}" if "instance" in result else ""
        band = (
            f"   ·   {request['minimum_days']:g}–{request['maximum_days']:g} d"
            if "minimum_days" in request
            else ""
        )
        lines.append(
            f"{stamp(when)}   ·   TIC {tic}   ·   fit S{training} → test S{request['holdout']}{band}{source}"
        )
        if state == "error":
            lines.append("Interrupted · " + result["error"])
        else:
            test = result["holdout"]
            fit = result["fit"]
            ratio = result.get("ratio")
            ratio_label = f"{ratio:.2f}" if ratio is not None else "unavailable"
            depth = test["depth"]
            depth_label = (
                f"{depth * 1e6:.0f} ppm" if depth is not None else "unavailable"
            )
            lines.append(
                f"{test['state']} · {fit['period_d']:.6f} days · test depth {depth_label} · ratio {ratio_label}"
            )
            warnings = result.get("cautions", test.get("warnings", []))
            if warnings:
                lines.append(" · ".join(dict.fromkeys(warnings)))
        lines.append("")
    if len(lines) == start:
        lines.append("No searches in this view yet.")
    return "\n".join(lines)


def split_log(db):
    from . import split_review

    lines = [
        *split_review.summary(db),
        "Fits use early data and test later data from the same sector. A recheck needs another sector.",
        "Showing up to 50 results, with rechecks first.",
        "",
    ]
    for (
        tic,
        n,
        when,
        state,
        raw,
    ) in db.execute("""SELECT tic,sector,updated,state,data FROM split_reviews
        ORDER BY state='recheck' DESC,updated DESC LIMIT 50"""):
        result = json.loads(raw)
        lines.append(
            f"{stamp(when)}   ·   TIC {tic}   ·   S{n}   ·   {state}   ·   Search {result['instance']}"
        )
        if "error" in result:
            lines.append(result["error"])
        else:
            fit = result["fit"]
            lines.append(
                f"{fit['period_d']:.6f} days   ·   fitted depth {fit['depth'] * 1e6:.0f} ppm   ·   {fit['events']} sampled events"
            )
            lines.extend(result.get("cautions", []))
        lines.append("")
    return "\n".join(lines)


def page():
    from PySide6 import QtCore
    from PySide6 import QtWidgets as W

    from .desktop import btn, label, panel

    mode = W.QComboBox()
    mode.addItems(
        [
            "Six-hour reports",
            "Recent searches",
            "Matches and errors",
            "Single-sector screens",
        ]
    )
    dates = W.QComboBox()
    body = W.QPlainTextEdit()
    body.setReadOnly(True)
    body.setMinimumHeight(280)

    def display():
        dates.setVisible(mode.currentIndex() == 0)
        if mode.currentIndex():
            with a.db() as db:
                body.setPlainText(
                    split_log(db)
                    if mode.currentIndex() == 3
                    else search_log(db, mode.currentIndex() == 2)
                )
            return
        if dates.currentData() is None:
            return
        with a.db() as db:
            body.setPlainText(
                db.execute(
                    "SELECT body FROM survey_reports WHERE created=?",
                    (dates.currentData(),),
                ).fetchone()[0]
            )

    def refresh():
        capture()
        with a.db() as db:
            times = [
                r[0]
                for r in db.execute(
                    "SELECT created FROM survey_reports ORDER BY created DESC"
                )
            ]
        if dates.count() and dates.itemData(0) == times[0]:
            if (
                mode.currentIndex() or dates.currentIndex() == 0
            ) and not body.textCursor().hasSelection():
                position = body.verticalScrollBar().value()
                display()
                body.verticalScrollBar().setValue(position)
            return
        selected = dates.currentData() if dates.currentIndex() > 0 else times[0]
        dates.blockSignals(True)
        dates.clear()
        for t in times:
            dates.addItem(stamp(t), t)
        dates.setCurrentIndex(max(0, dates.findData(selected)))
        dates.blockSignals(False)
        display()

    dates.currentIndexChanged.connect(display)
    mode.currentIndexChanged.connect(display)
    widget = panel(
        label("Survey reports", "title"),
        label(
            "Reports are saved every six hours. Search history shows the latest 50 results from workers and scheduled reviews.",
            "muted",
        ),
        panel(
            mode,
            dates,
            btn(
                "Copy view",
                lambda: W.QApplication.clipboard().setText(body.toPlainText()),
            ),
            h=True,
        ),
        body,
        margin=18,
    )
    timer = QtCore.QTimer(widget)
    timer.timeout.connect(refresh)
    timer.start(60000)
    refresh()
    return widget


def health():
    """Update the current report even if downloads, MCP or the survey are resting."""
    state = a.storage_status()
    enabled = a.get("enabled", False)
    reason = a.pace()[1] if enabled else None
    wait = state["download_wait"]
    if not enabled:
        mode = "Paused by user"
    elif reason:
        mode = "Resting · " + reason
    elif state["storage_limit"]:
        mode = "Storage limit · checks and downloads waiting"
    elif wait:
        mode = "Cached review only · " + wait
    elif a.active():
        mode = "Scanning"
    else:
        mode = "Enabled · waiting for next scan"
    free = state["disk_headroom_gib"]
    text = [
        time.strftime("SURVEY WATCH · %b %d %H:%M %Z"),
        mode,
        f"Reserve {state.get('reserve_gib', 10):g} GiB · margin {free:.2f} GiB · growth budget left {state['growth_headroom_gib']:.2f} GiB",
    ]
    if (plan := a.get("runway")) and plan["until"] > time.time():
        text.append(
            f"Weekly pacing · {plan['seconds']} seconds between new observations across all scanners · through {stamp(plan['until'])}"
        )
    if wait and enabled:
        text.append(
            "Downloads resume automatically when there is room. No queued work is discarded."
        )
    if enabled and not reason:
        last = a.get("review_success", 0)
        if a.get("review_failed") or (last and time.time() - last > 1200):
            text.append(
                "Local review overdue or interrupted · next scheduled cycle will retry."
            )
    with a.db() as db:
        db.execute("BEGIN IMMEDIATE")
        created, body = db.execute(
            "SELECT created,body FROM survey_reports ORDER BY created DESC LIMIT 1"
        ).fetchone()
        # The first part is a live status strip. Preserve the six-hour snapshot.
        if body.startswith("SURVEY WATCH · "):
            body = body.split("\n\n", 1)[1]
        db.execute(
            "UPDATE survey_reports SET body=? WHERE created=?",
            ("\n".join(text) + "\n\n" + body, created),
        )


def run_timer():
    import asyncio
    import fcntl

    from . import mcp_review
    from . import store as s

    s.ROOT.mkdir(parents=True, exist_ok=True)
    with (s.ROOT / "reports.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        capture()
        health()
        from . import retention, runway

        if a.get("enabled") and not a.pace()[1]:
            try:
                runway.configure()
                retention.batch(limit=4)
            except (OSError, ValueError) as exc:
                print("Cache maintenance skipped", str(exc)[:160])
        if not a.get("enabled") or a.pace()[1] or a.storage_limit():
            return

        from . import binaries, instances, qlp, split_review

        instances.ensure_running()
        with a.db() as db:
            binaries.advance(db)
            binaries.apply(db)
        if split_review.follow_one() is None:
            qlp.follow_one()

        async def review():
            await asyncio.wait_for(mcp_review.run(), timeout=210)

        try:
            asyncio.run(review())
        except Exception:
            a.put(review_failed=True)
            raise
        else:
            a.put(review_success=int(time.time()), review_failed=False)
        finally:
            health()


if __name__ == "__main__":
    run_timer()
