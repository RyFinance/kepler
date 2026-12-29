"""Read-only, star-level follow-up. Overlapping fits are not independent votes."""

import json
from collections import defaultdict


def summarize(rows):
    groups = []
    for period, state, raw in sorted(rows, key=lambda x: x[0]):
        if not groups or period / groups[-1]["period"] > 1.005:
            groups.append(dict(period=period, hits=set(), misses=set(), states=set()))
        group = groups[-1]
        group["states"].add(state)
        if state == "inspect" and "review_period" not in group:
            group["review_period"] = period
        for test in json.loads(raw or "{}").get("checks", []):
            if test["state"] == "Repeat to inspect":
                group["hits"].add(test["sector"])
            elif test["state"] == "Weak at fixed times":
                group["misses"].add(test["sector"])
    viable = [g for g in groups if "inspect" in g["states"]]
    if not viable:
        return None
    best = max(viable, key=lambda g: (len(g["hits"] - g["misses"]), -len(g["misses"])))
    p = best["review_period"]
    aliases = set()
    for g in groups:
        if g is best or not g["hits"]:
            continue
        ratio = max(p, g["period"]) / min(p, g["period"])
        if 2 <= round(ratio) <= 10 and abs(ratio / round(ratio) - 1) <= 0.005:
            aliases.add(round(ratio))
    issues = []
    if aliases:
        issues.append(
            "resolve "
            + ", ".join(f"{k}:1" for k in sorted(aliases))
            + " timing alternatives"
        )
    if len(viable) > 1:
        issues.append("compare competing periods")
    if best["misses"]:
        issues.append("investigate non-repeats")
    if "caution" in best["states"] or "incomplete" in best["states"]:
        issues.append("review flagged fits")
    if len(best["hits"] - best["misses"]) < 2:
        issues.append("seek fresh sector")
    return dict(
        period=p,
        repeat_sectors=sorted(best["hits"] - best["misses"]),
        conflicting_sectors=sorted(best["hits"] & best["misses"]),
        weak_sectors=sorted(best["misses"] - best["hits"]),
        competing=len(viable),
        aliases=sorted(aliases),
        actions=issues or ["verify host independently"],
        pending=any("pending" in g["states"] for g in groups),
    )


# Manually verified candidate reports. Period proximity is a literature lead only.
PRIOR_REPORTS = {
    180997904: (
        4.93668,
        "Planet Hunters NGTS §2.6.3.5",
        "https://pureadmin.qub.ac.uk/ws/portalfiles/portal/656332539/Planet_Hunters_NGTS.pdf",
    ),
    275548876: (
        9.053,
        "MNRAS 538, 2031",
        "https://academic.oup.com/mnras/article/538/3/2031/8043272",
    ),
}


def prior_report(tic, period):
    if tic in PRIOR_REPORTS:
        days, source, url = PRIOR_REPORTS[tic]
        if abs(period / days - 1) <= 0.005:
            return dict(days=days, source=source, url=url)
    return None


def reports(db):
    rows = defaultdict(list)
    for (
        tic,
        p,
        state,
        raw,
    ) in db.execute("""SELECT c.tic,c.period,c.state,t.data FROM expert_cases c
          LEFT JOIN expert_tasks t ON t.id=c.id AND t.role='Timing'
          WHERE c.state!='superseded' AND c.tic IN (SELECT tic FROM expert_cases WHERE state='inspect')"""):
        rows[tic].append((p, state, raw))
    results = {tic: summarize(items) for tic, items in rows.items()}
    for tic, item in results.items():
        prior = prior_report(tic, item["period"])
        if prior:
            item["literature"] = prior
            item["actions"].insert(
                0,
                f"compare published candidate · {prior['source']} · {prior['days']} d",
            )
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='nearby_eb'").fetchone():
        from .nearby_eb import warnings

        for tic, raw in db.execute(
            "SELECT tic,data FROM nearby_eb WHERE updated>=unixepoch()-2592000"
        ):
            if tic not in results:
                continue
            entry = json.loads(raw)
            item = results[tic]
            if "error" in entry:
                item["actions"].append("Gaia neighbor search unavailable")
                continue
            matches = warnings(item["period"], entry["rows"])
            if matches:
                item["nearby_eb"] = matches
                r = matches[0]
                item["actions"].insert(
                    0,
                    f"Check possible blend · Gaia DR3 {r['source']} at {r['arcsec']:.1f}″ · {r['period']:.6f} d",
                )
    return results


def lines(db):
    stars = reports(db)
    output = [
        f"Kepler 0.2 · {len(stars)} stars for preliminary review · repeated sectors counted once"
    ]
    for tic, g in sorted(
        stars.items(), key=lambda item: (-len(item[1]["repeat_sectors"]), item[0])
    )[:8]:
        output.append(
            f"TIC {tic} · ~{g['period']:.5f} d · {len(g['repeat_sectors'])} repeat / "
            f"{len(g['weak_sectors'])} weak / {len(g['conflicting_sectors'])} conflicting sectors · "
            + " · ".join(g["actions"])
            + (" · checks pending" if g["pending"] else "")
        )
    return output
