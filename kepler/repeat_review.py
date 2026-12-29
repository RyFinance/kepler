"""Additional review of repeats. Preserve the frozen search, tests and first verdicts."""

import json
import re
import time
import subprocess
from urllib.parse import urlencode

import numpy as np
from . import autonomy as a, binaries, nearby_eb, recurrence, vetting, survey


def challenge(t, y, fit):
    p, epoch = fit["period_d"], fit["epoch_bjd_tdb"]
    width = fit["duration_h"] / 24 / p
    phase = ((t - epoch) / p + 0.5) % 1 - 0.5
    on = np.abs(phase) < width / 2
    off = np.abs(phase) > 0.8 * width
    bins = np.floor((phase + 0.5) * 160).astype(int)
    ids, counts = np.unique(bins[off], return_counts=True)
    ids = ids[counts >= 4]
    if len(ids) < 45 or on.sum() < 12 or not 0 < width < 0.25 or not fit["depth"] > 0:
        raise ValueError("Insufficient phase coverage")
    flux = y / np.median(y)
    med = [np.median(flux[off & (bins == j)]) for j in ids]
    ratios = []
    for k in (2, 4):

        def design(ph):
            return np.column_stack(
                [np.ones_like(ph)]
                + [
                    fn(2 * np.pi * j * ph)
                    for j in range(1, k + 1)
                    for fn in (np.sin, np.cos)
                ]
            )

        model = design((ids + 0.5) / 160 - 0.5)
        if np.linalg.cond(model) > 1e5:
            raise ValueError("Unconstrained variability fit")
        coef = np.linalg.lstsq(model, med, rcond=None)[0]
        ratios.append(
            float(np.median(design(phase[on]) @ coef - flux[on]) / fit["depth"])
        )
    # Paired offset injection into real data, testing the fixed-time stage only.
    shifted = dict(fit, epoch_bjd_tdb=epoch + 0.37 * p)
    mask = abs((phase - 0.37 + 0.5) % 1 - 0.5) < width / 2
    before = recurrence.check(t, y, shifted)
    after = recurrence.check(t, y * (1 - mask * fit["depth"]), shifted)
    recovered = None
    if before["depth"] is not None and after["depth"] is not None:
        recovered = float((after["depth"] - before["depth"]) / fit["depth"])
    if not np.isfinite(ratios).all() or (
        recovered is not None and not np.isfinite(recovered)
    ):
        raise ValueError("Invalid challenge")
    return dict(
        ratios=ratios,
        injected_fraction=recovered,
        offset_state=before["state"],
        injected_state=after["state"],
    )


def gaia(ra, dec):
    url = "https://vizier.cfa.harvard.edu/viz-bin/asu-tsv?" + urlencode(
        {
            "-source": "I/358/veb",
            "-out": "Source,RA_ICRS,DE_ICRS,Freq",
            "-c": f"{ra:.8f} {dec:+.8f}",
            "-c.rs": 90,
            "-out.max": 1000,
        }
    )
    text = subprocess.check_output(
        ["curl", "-fsSL", "--max-time", "12", "--max-filesize", "300000", url],
        text=True,
        timeout=15,
    )
    header = "Source\tRA_ICRS\tDE_ICRS\tFreq"
    if "#Name: I/358/veb" not in text or "#ERROR" in text or "Error=" in text:
        raise ValueError("Unverified VizieR response")
    lines = [
        l.strip() for l in text.splitlines() if l.strip() and not l.startswith("#")
    ]
    if not lines:
        if not all("#Column\t" + key + "\t" in text for key in header.split("\t")):
            raise ValueError("Missing catalog schema")
        return dict(url=url, nearby=[])
    if lines[0] != header:
        raise ValueError("Unexpected VizieR columns")
    rows = [line.split("\t") for line in lines[1:] if line.split("\t")[0].isdigit()]
    if len(rows) >= 1000 or not rows or any(len(r) != 4 for r in rows):
        raise ValueError("Incomplete VizieR results")
    return dict(
        url=url,
        nearby=nearby_eb.parse(
            "source_id,ra,dec,frequency\n" + "\n".join(",".join(r) for r in rows),
            ra,
            dec,
        ),
    )


def villanova_record(tic, source, html):
    # A staged entry is neither a negative lookup nor a measured binary period.
    text = " ".join(html.split())
    if (
        re.search(rf"\bTIC 0*{int(tic)} details\b", text)
        and "This system is currently staged for inclusion in the TESS EB catalog." in text
        and "Orbital period in days" not in text
    ):
        return dict(source=source, staged=True)
    return dict(source=source, periods=binaries.periods(tic, html))


def assess(fit, local, catalogs):
    reasons = []
    missing = []
    if not local or "error" in local:
        missing.append("light curve")
    else:
        shift = local.get("centroid", {}).get("state")
        if shift == "inspect shift":
            reasons.append("Centroid shift during dip, investigate blend")
        elif shift != "no shift flag":
            missing.append("centroid coverage")
        if min(local["ratios"]) < 0.4:
            reasons.append("Sensitive to stellar variability")
        if local["offset_state"] == "Repeat to inspect":
            reasons.append("Offset timing also repeats")
        if local["injected_fraction"] is None:
            missing.append("injection coverage")
        elif (
            not 0.6 <= local["injected_fraction"] <= 1.4
            or local["injected_state"] != "Repeat to inspect"
        ):
            reasons.append("Offset injection unreliable")
    for key, field in (("villanova", "periods"), ("gaia", "nearby")):
        if field not in catalogs.get(key, {}):
            missing.append(key)
    p = fit["period_d"]
    periods = catalogs.get("villanova", {}).get("periods", [])
    if catalogs.get("villanova", {}).get("staged"):
        reasons.append("Staged for the TESS eclipsing binary catalog, period unavailable")
    elif binaries.match(p, periods):
        reasons.append("Listed binary timing or harmonic")
    elif periods:
        reasons.append("Binary host with different timing")
    matches = nearby_eb.warnings(p, catalogs.get("gaia", {}).get("nearby", []))
    if matches:
        reasons.append("Gaia binary timing within 90 arcsec")
    return dict(
        state="caution" if reasons else "pending" if missing else "inspect",
        reasons=reasons,
        missing=missing,
        nearby_matches=matches,
    )


def initialize(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS repeat_catalog(tic INTEGER,kind TEXT,updated INTEGER,data TEXT,PRIMARY KEY(tic,kind))"
    )


def advance(limit=4, network=True):
    with a.db() as db:
        initialize(db)
        rows = db.execute("""SELECT tic,sector,fit,evidence FROM stellar_checks WHERE state='repeat'
            AND json_extract(evidence,'$.validation.state')='inspect'
            ORDER BY prospective DESC,updated DESC""").fetchall()
        cache = {
            (tic, k): json.loads(raw)
            for tic, k, raw in db.execute("""SELECT tic,kind,data FROM repeat_catalog
            WHERE updated>unixepoch()-CASE
                WHEN json_extract(data,'$.staged')=1 THEN 86400
                WHEN json_extract(data,'$.error') IS NULL THEN 2592000 ELSE 21600 END""")
        }
    spent = 0
    for tic, n, raw, original in rows:
        fit = json.loads(raw)
        prior = json.loads(original)
        last = prior.get("review", {})
        local = last.get("local")
        if spent < limit and (
            not local
            or ("centroid" not in local and "error" not in local)
            or ("error" in local and time.time() - last["checked"] > 21600)
        ):
            spent += 1
            try:
                t, y, meta, rec = vetting.curve(tic, n)
                if rec["sha256"] != prior["sha256"]:
                    raise ValueError("Input changed")
                local = challenge(t, y, fit)
                local.update(ra=meta["RA_OBJ"], dec=meta["DEC_OBJ"])
                from . import centroid

                try:
                    local["centroid"] = centroid.inspect(tic, n, prior["sha256"], fit)
                except (
                    OSError,
                    ValueError,
                    KeyError,
                    TypeError,
                    ArithmeticError,
                ) as exc:
                    local["centroid"] = dict(state="unavailable", error=str(exc)[:140])
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                ArithmeticError,
                np.linalg.LinAlgError,
            ) as exc:
                local = dict(error=str(exc)[:140])
        if not local:
            continue
        for k in ("villanova", "gaia"):
            if not network or (tic, k) in cache or "ra" not in local:
                continue
            network = False
            try:
                if k == "villanova":
                    source, html = survey.snapshot(
                        f"https://tessebs.villanova.edu/{tic}"
                    )
                    data = villanova_record(tic, source, html)
                else:
                    data = gaia(local["ra"], local["dec"])
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                data = dict(error=str(exc)[:140])
            with a.db() as db:
                db.execute(
                    "INSERT OR REPLACE INTO repeat_catalog VALUES(?,?,unixepoch(),?)",
                    (tic, k, json.dumps(data)),
                )
            cache[tic, k] = data
        cats = {k: cache.get((tic, k), {}) for k in ("villanova", "gaia")}
        review = dict(
            assess(fit, local, cats),
            local=local,
            checked=last.get("checked")
            if local is last.get("local")
            else int(time.time()),
        )
        if review != last:
            with a.db() as db:
                db.execute(
                    """UPDATE stellar_checks SET evidence=json_set(evidence,'$.review',json(?))
                    WHERE tic=? AND sector=? AND evidence=?""",
                    (json.dumps(review, allow_nan=False), tic, n, original),
                )
    return spent


def tick():
    if not a.get("enabled") or a.pace()[1] or not a.get("stellar_followup"):
        return
    state = a.storage_status()
    if min(state["disk_headroom_gib"], state["growth_headroom_gib"]) < 0.16:
        return
    if (
        a.reader()
        .execute("SELECT 1 FROM sqlite_master WHERE name='stellar_checks'")
        .fetchone()
    ):
        advance(network=not state["download_wait"])


def report(db):
    lines = [
        "REPEAT EVIDENCE   /   preliminary only",
        "Each row covers one sector. A catalog match cannot identify the dimming source.",
        "Planned means specified before sector processing. Archived means retrospective.",
        "",
    ]
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='stellar_checks'"
    ).fetchone():
        return "No repeat tests yet."
    for (
        tic,
        n,
        prospective,
        raw,
        ev,
    ) in db.execute("""SELECT tic,sector,prospective,fit,evidence FROM stellar_checks
        WHERE state='repeat' ORDER BY json_extract(evidence,'$.review.state')='inspect' DESC,
        prospective DESC,tic,sector LIMIT 500"""):
        evidence = json.loads(ev)
        prior = evidence.get("validation", {})
        review = evidence.get("review", {})
        state = (
            review.get("state", "pending")
            if prior.get("state") == "inspect"
            else prior.get("state", "pending")
        )
        reasons = prior.get("warnings", []) + review.get("reasons", [])
        reasons += ["Awaiting " + v for v in review.get("missing", [])]
        lines.append(
            f"{state.upper()}   TIC {tic}   S{n}   {json.loads(raw)['period_d']:.6f} d   {'Planned' if prospective else 'Archived'}"
        )
        if prior.get("error"):
            reasons.append(prior["error"])
        lines.extend("   " + r for r in reasons)
        for match in review.get("nearby_matches", []):
            lines.append(
                f"   Gaia {match['source']}   {match['arcsec']:.1f} arcsec   {match['period']:.6f} d"
            )
        local = review.get("local", {})
        if "centroid" in local:
            lines.append("   Centroid   " + local["centroid"]["state"])
        if "ratios" in local:
            lo, hi = local["ratios"]
            lines.append(
                f"   Depth vs source after 2 and 4 harmonics   {lo:.0%} / {hi:.0%}   ·   injected dip   {local['injected_state']}"
            )
        lines.append("")
    return "\n".join(lines)
