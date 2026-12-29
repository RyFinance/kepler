"""Local Kepler tools. Only the stdio MCP protocol belongs on stdout."""

import json
import os
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

for variable in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
    os.environ[variable] = "1"

server = FastMCP(
    "Kepler",
    instructions="Local TESS research. Start with survey_status. Review flags and repeat checks are preliminary, never confirmed discoveries.",
)
read = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
Tic = Annotated[int, Field(gt=0, le=10**16 - 1)]
Sector = Annotated[int, Field(gt=0, le=9999)]
Limit = Annotated[int, Field(ge=1, le=25)]
ROOT = Path(os.environ.get("KEPLER_HOME", Path(__file__).resolve().parents[1]))


def compact(row):
    result = row["result"]
    return dict(
        tic=row["tic"],
        sector=row["sector"],
        distance_pc=row.get("pc"),
        state=row["state"],
        error=row.get("error"),
        **{
            k: result[k]
            for k in (
                "period",
                "score",
                "depth",
                "dips",
                "review",
                "matches",
                "reasons",
                "stellar_period",
                "unmatched",
                "pixel_error",
            )
            if k in result
        },
    )


@server.tool(annotations=read)
def survey_status() -> dict[str, Any]:
    """Return live survey counts, worker state, image coverage and disk guard status."""
    from . import autonomy as a

    status = a.status()
    status.pop("entries")
    with a.db() as db:
        stars, fields, unmatched = db.execute("""
            SELECT count(DISTINCT CASE WHEN state='done' THEN tic END),
                   count(json_extract(result,'$.image')),
                   coalesce(sum(json_extract(result,'$.unmatched')),0)
            FROM auto_queue
        """).fetchone()
        scans = {}
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='deep_reviews'"
        ).fetchone():
            scans = dict(
                db.execute("SELECT state,count(*) FROM deep_reviews GROUP BY state")
            )
        singles = {}
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='split_reviews'"
        ).fetchone():
            singles = dict(
                db.execute("SELECT state,count(*) FROM split_reviews GROUP BY state")
            )
    if a.get("adaptive_workers", False) and a.get("stream_pipeline", False):
        from . import fleet

        live = fleet.report()
        status["stellar_fleet"] = dict(
            healthy=sum(
                w["healthy"] for w in live["workers"] if w["state"] == "active"
            ),
            active_workers=sum(w["state"] == "active" for w in live["workers"]),
            checks=live["checks"],
            prospective=live["prospective"],
            repeat_validation=live["repeat_validation"],
            anomaly_screens=live["anomaly_screens"],
            survey_cap_bytes=a.get("survey_cap_bytes"),
            combined_cap_bytes=a.get("emergency_cap_bytes"),
        )
    dashboard = ROOT / "exports" / "survey.html"
    return dict(
        **status,
        local_period_searches=scans,
        single_sector_screens=singles,
        last_local_review=a.get("review_success"),
        local_review_failed=a.get("review_failed", False),
        stars_scanned=stars,
        fields_checked=fields,
        unmatched_peaks=unmatched,
        field_status=a.get("field_status"),
        **a.storage_status(),
        dashboard=str(dashboard) if dashboard.exists() else None,
    )


@server.tool(annotations=read)
def research_status(
    study: Literal["benchmark", "pilot", "long", "filters"] = "benchmark",
    group: Literal["all", "rapid", "slow", "short", "long"] = "all",
) -> dict[str, Any]:
    """Compare local simulations, never real flags. Benchmark and pilot use different stars. Filter studies group by rotation only."""
    from .research_report import snapshot

    if study == "filters" and group in ("short", "long"):
        raise ValueError("Select all, rapid or slow for filter studies")
    data = snapshot(only=study)
    if study in data["errors"]:
        return dict(study=study, state="unavailable")
    if study not in data:
        return dict(study=study, state="no local results")
    report = data[study]
    if study == "filters":
        return dict(
            study=study,
            simulations=True,
            rounds={
                name: {
                    k: entry[k] for k in ("num", "count", "errors", "spec", "totals")
                }
                for name, entry in report.items()
                if group in ("all", name)
            },
        )
    return dict(
        study=study,
        group=group,
        simulations=True,
        progress={
            k: report[k]
            for k in ("planned", "attempted", "pending", "missing_inputs", "errors")
            if k in report
        },
        metrics=report[group],
        interpretation="Paired injections with fixed predictions on the third sector. CPU covers fitting only. Original and inverted repeats are controls, not confirmed false positives.",
    )


@server.tool(annotations=read)
def survey_rows(
    kind: Literal["review", "unmatched", "errors", "recent", "waiting"] = "review",
    limit: Limit = 8,
    offset: Annotated[int, Field(ge=0)] = 0,
) -> dict[str, Any]:
    """Page through local flags or queue rows. Period in days, depth as a fraction. Recent sorts by queue position descending."""
    from . import autonomy as a

    condition = {
        "review": "json_extract(result,'$.review')=1",
        "unmatched": "json_extract(result,'$.unmatched')>0",
        "errors": "error IS NOT NULL OR json_extract(result,'$.pixel_error') IS NOT NULL",
        "recent": "state='done'",
        "waiting": "state IN ('waiting','retry')",
    }[kind]
    order = "DESC" if kind == "recent" else "ASC"
    with a.db() as db:
        db.execute("BEGIN")
        total = db.execute(
            f"SELECT count(*) FROM auto_queue WHERE {condition}"
        ).fetchone()[0]
        rows = [
            compact(
                dict(
                    tic=tic,
                    sector=sector,
                    state=state,
                    error=error,
                    pc=pc,
                    result=json.loads(raw),
                )
            )
            for tic, sector, state, error, pc, raw in db.execute(
                f"""SELECT tic,sector,state,error,json_extract(target,'$.pc'),result
                    FROM auto_queue WHERE {condition} ORDER BY seq {order} LIMIT ? OFFSET ?""",
                (limit, offset),
            )
        ]
    return dict(total=total, rows=rows)


@server.tool(annotations=read)
def target_history(tic: Tic, sector: Sector | None = None) -> dict[str, Any]:
    """Compare survey sectors for a TIC, including catalogue matches and unmatched image peaks."""
    from . import autonomy as a

    with a.db() as db:
        rows = [
            dict(
                tic=tic,
                sector=n,
                state=state,
                error=error,
                result=json.loads(raw),
                **json.loads(target),
            )
            for n, state, error, raw, target in db.execute(
                """SELECT sector,state,error,result,json_remove(target,'$.tic') FROM auto_queue
                       WHERE tic=? AND (? IS NULL OR sector=?) ORDER BY seq""",
                (tic, sector, sector),
            )
        ]
    return dict(
        tic=tic,
        total=len(rows),
        observations=[
            dict(
                **compact(r),
                known=r.get("known", []),
                unmatched_sources=[
                    p
                    for p in r["result"].get("image", {}).get("peaks", [])
                    if p["unmatched"]
                ][:10],
            )
            for r in rows[:25]
        ],
    )


@server.tool(annotations=read)
def repeat_checks(tic: Tic | None = None, limit: Limit = 8) -> dict[str, Any]:
    """Read the secondary search's most recently written held-out checks. A repeat can be stellar variability."""
    import json

    files = []
    for name in ("paired", "symmetric"):
        files.extend((ROOT / "exports" / name).glob(f"{tic or '*'}-*-test*.json"))
    rows = []
    for file in sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)[:limit]:
        r = json.loads(file.read_text())
        if "training" in r:
            fit = r["training"]
            star, secs, p, x = (
                fit["tic"],
                fit["sectors"],
                fit["positive"]["period"],
                r["test"],
            )
            shape = file.with_suffix(".shape")
            residual = (
                json.loads(shape.read_text())["residual"] if shape.exists() else None
            )
        else:
            star, secs, p, x = r["tic"], r["train"], r["fit"]["period_d"], r["check"]
            residual = r.get("residual")
        rows.append(
            dict(
                tic=star,
                fit_sectors=secs,
                period_days=p,
                test_sector=int(file.stem.split("test")[-1]),
                method=file.parent.name,
                state=x["state"],
                covered=x.get("covered"),
                depth=x.get("depth"),
                residual_depth=residual,
            )
        )
    return dict(total=len(files), checks=rows)


@server.tool(annotations=read)
def check_transit(
    tic: Tic,
    sector: Sector,
    period_days: Annotated[float, Field(ge=0.1, le=10000)],
    epoch_bjd_tdb: Annotated[float, Field(ge=2400000, le=2600000)],
    duration_hours: Annotated[float, Field(gt=0, le=48)],
    depth_fraction: Annotated[float, Field(gt=0, lt=1)],
    field_limit: Annotated[int, Field(ge=0, le=16)] = 6,
) -> dict[str, Any]:
    """Test fixed transit timing on one cached TESS light curve. Use an independent sector. No download, refit or queue change."""
    from . import vetting

    return vetting.check(
        tic,
        sector,
        dict(
            period_d=period_days,
            epoch_bjd_tdb=epoch_bjd_tdb,
            duration_h=duration_hours,
            depth=depth_fraction,
        ),
        field_limit,
    )


@server.tool(annotations=read)
def fit_transits(
    tic: Tic,
    sectors: Annotated[list[Sector], Field(min_length=1, max_length=4)],
    minimum_days: float = 0.5,
    maximum_days: float = 10,
    holdout: Sector | None = None,
    grid: Literal["full", "adaptive"] = "full",
) -> dict[str, Any]:
    """Search cached sectors (span <=150 days) for dips and inverted peaks. Optionally test one excluded sector. The experimental adaptive grid can miss peaks."""
    from . import vetting

    return vetting.search(tic, sectors, minimum_days, maximum_days, holdout, grid=grid)


@server.tool(annotations=read)
def inspect_field(
    tic: Tic,
    sector: Sector,
    ra_deg: Annotated[float, Field(ge=0, lt=360)] | None = None,
    dec_deg: Annotated[float, Field(ge=-90, le=90)] | None = None,
    faint: bool = False,
) -> dict[str, Any]:
    """Read a cached TESS image stack and Gaia comparison. Optional sky position in degrees tests the nearest pixel for a local maximum. Set faint for exploratory peaks needing cross-sector checks. Offsets are pixels, contrast is in scaled MAD units."""
    from . import autonomy as a

    with a.db() as db:
        row = db.execute(
            "SELECT result FROM auto_queue WHERE tic=? AND sector=?", (tic, sector)
        ).fetchone()
    if not row:
        raise ValueError("Unknown observation")
    info = json.loads(row[0])
    image = info.get("image")
    stack = (image or info.get("pending_catalog", {})).get("stack")
    if (ra_deg is None) != (dec_deg is None):
        raise ValueError("Provide both coordinates")
    from . import field

    return dict(
        tic=tic,
        sector=sector,
        matched_catalog=image is not None,
        faint=field.faint_peaks(tic, sector, image) if faint and image else None,
        peaks=image["peaks"] if image else None,
        stack=stack,
        probe=field.probe(tic, sector, stack, ra_deg, dec_deg)
        if ra_deg is not None
        else None,
        gaia_sha256=image["gaia"]["sha256"] if image else None,
        error=info.get("pixel_error"),
        retry_at=info.get("retry_at"),
    )


@server.tool(annotations=read)
def screen_candidate(tic: Tic, sector: Sector) -> dict[str, Any]:
    """Check the saved survey fit against smooth variability and brightenings in its discovery sector. Triage only."""
    from . import autonomy as a
    from . import lab, vetting

    with a.db() as db:
        row = db.execute(
            """SELECT json_extract(result,'$.transit'),json_extract(result,'$.stellar_period')
           FROM auto_queue WHERE state='done' AND tic=? AND sector=?""",
            (tic, sector),
        ).fetchone()
    if not row or not row[0]:
        raise ValueError("No completed fit")
    return dict(
        fit_id=row[0], **vetting.screen(tic, sector, lab.load(row[0])["result"], row[1])
    )


if __name__ == "__main__":
    server.run(transport="stdio")
