"""Read-only views of injection studies. Never enqueue or classify a target."""

import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from . import offline_trials, research, store

PILOT = "joint-adaptive-v1"
PROTOCOL = "joint-adaptive-v2"
EXPORTS = (
    Path(os.environ.get("KEPLER_HOME", Path(__file__).resolve().parents[1])) / "exports"
)


def filters():
    path = store.ROOT / "index.sqlite3"
    if not path.is_file():
        return {}
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1)
    ) as db:
        db.execute("BEGIN")
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='rd_round'"
        ).fetchone():
            return {}
        studies = research.status(db)
        message = db.execute(
            "SELECT value FROM auto_settings WHERE key='research_progress'"
        ).fetchone()
        if message:
            last = json.loads(message[0])
            for family, entry in studies.items():
                if last.get("studies", {}).get(family, {}).get("num") == entry["num"]:
                    entry["activity"] = dict(at=last["at"], message=last["message"])
        return studies


def grid(protocol):
    path = EXPORTS / protocol / "summary.json"
    if not path.is_file():
        return None
    data = json.loads(path.read_text())
    if data["engine"]["protocol"] != protocol:
        raise ValueError("Unknown benchmark protocol")
    return data


def snapshot(only=None):
    """Keep unavailable studies separate from studies with zero recoveries."""
    result = {"errors": {}}
    for key, read in (
        ("filters", filters),
        ("long", offline_trials.report),
        ("benchmark", lambda: grid(PROTOCOL)),
        ("pilot", lambda: grid(PILOT)),
    ):
        if only is not None and only != key:
            continue
        if key == "long" and not (store.ROOT / "joint-long-v1.sqlite").is_file():
            continue
        try:
            study = read()
            if study:
                result[key] = study
        except (sqlite3.Error, OSError, ValueError, KeyError, TypeError) as exc:
            result["errors"][key] = str(exc)[:160]
    return result


def error_count(study):
    n = study["errors"]
    return f"{n:,} error" if n == 1 else f"{n:,} errors"


def grid_table(study, group):
    metrics = study[group]
    headers = [
        "Search",
        "Recovered",
        "Gains / losses",
        "Wrong",
        "Inverted",
        "Original",
        "Fit CPU",
        "Speedup",
    ]
    rows = []
    for arm, name in (
        ("joint", "Full grid"),
        ("fast", "Stride 4"),
        ("adaptive", "Adaptive"),
        ("timed", "Adaptive + timing"),
    ):
        if arm not in metrics:
            continue
        score = metrics[arm]
        pair = metrics["vs_full"].get(arm)
        rows.append(
            [
                name,
                f"{score['correct']:,} / {metrics['n']:,}",
                f"{pair['wins']} / {pair['losses']}" if pair else "—",
                score["wrong_repeat"],
                score["inverted"],
                score["original"],
                f"{score['cpu']:,.2f} s",
                f"{pair['speedup']:.2f}×" if pair and "speedup" in pair else "—",
            ]
        )
    note = (
        "Recovery requires the injected period, timing and a repeat in the third sector. "
        "Gains, losses and fit speed compare with the full grid. “Wrong” counts repeats at an incorrect period or time. "
        "Control repeats can include real variability."
    )
    details = f"{study['attempted']:,} / {study['planned']:,} finished   ·   {error_count(study)}   ·   {study['pending']:,} pending"
    if "missing_inputs" in study:
        details += f"   ·   {study['missing_inputs']:,} missing local inputs"
    if study.get("pause"):
        details += "   ·   " + study["pause"]
    return headers, rows, details, note


def filter_table(study):
    spec = study["spec"]
    valid = study["count"] - study["errors"]
    headers = [
        "Filter",
        "Recovered",
        "Review",
        "Wrong",
        "Inverted",
        "Original",
        "Trial CPU",
    ]
    rows = []
    for arm in spec["arms"]:
        score = study["totals"][arm]
        rows.append(
            [
                "Biweight 97" if arm == "biweight97" else f"{arm} bins",
                f"{score['recovered']:,} / {valid:,}",
                score["review"],
                score["wrong"],
                score["control"],
                score["unmodified"],
                f"{score['cpu']:,.2f} s",
            ]
        )
    details = (
        f"Round {study['num']}   ·   {spec['phase'].title()}   ·   {study['count']} / {spec['size']} finished"
        f"   ·   {error_count(study)}   ·   {spec['rollout']}% supplemental rollout"
    )
    if "activity" in study:
        activity = study["activity"]
        stamp = time.strftime("%b %d %H:%M", time.localtime(activity["at"]))
        details += f"   ·   {activity['message']} ({stamp})"
    note = (
        "Trials test an earlier fit against later samples in the same sector. Review counts correct injections passing all checks. "
        "Wrong, inverted and original count review alerts. Trial CPU includes all three inputs."
    )
    return headers, rows, details, note
