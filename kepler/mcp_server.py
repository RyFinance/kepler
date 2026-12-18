"""Local Kepler tools. Only the stdio MCP protocol belongs on stdout."""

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

    status = a.status(True)
    rows = status.pop("entries")
    images = [r["result"] for r in rows if "image" in r["result"]]
    dashboard = ROOT / "exports" / "survey.html"
    return dict(
        **status,
        stars_scanned=len({r["tic"] for r in rows if r["state"] == "done"}),
        fields_checked=len(images),
        unmatched_peaks=sum(r.get("unmatched", 0) for r in images),
        field_status=a.get("field_status"),
        storage_limit=a.storage_limit(),
        dashboard=str(dashboard) if dashboard.exists() else None,
    )


@server.tool(annotations=read)
def survey_rows(
    kind: Literal["review", "unmatched", "errors", "recent", "waiting"] = "review",
    limit: Limit = 8,
    offset: Annotated[int, Field(ge=0)] = 0,
) -> dict[str, Any]:
    """Page through local flags or queue rows. Period in days, depth as a fraction. Recent sorts by queue position descending."""
    from . import autonomy as a

    def include(r):
        x = r["result"]
        return {
            "review": x.get("review"),
            "unmatched": x.get("unmatched"),
            "errors": r.get("error") or x.get("pixel_error"),
            "recent": r["state"] == "done",
            "waiting": r["state"] in ("waiting", "retry"),
        }[kind]

    rows = [compact(r) for r in a.status(True)["entries"] if include(r)]
    if kind == "recent":
        rows.reverse()
    return dict(total=len(rows), rows=rows[offset : offset + limit])


@server.tool(annotations=read)
def target_history(tic: Tic, sector: Sector | None = None) -> dict[str, Any]:
    """Compare survey sectors for a TIC, including catalogue matches and unmatched image peaks."""
    from . import autonomy as a

    rows = [
        r
        for r in a.status(True)["entries"]
        if r["tic"] == tic and (sector is None or sector == r["sector"])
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
) -> dict[str, Any]:
    """Test fixed transit timing on one cached TESS light curve. Use an independent sector. No download, refit or queue change."""
    from . import recurrence, stellar
    from . import store as s

    key = f"tic-{tic}-s{sector}"
    ds = next((d for d in s.listing("dataset") if d["key"] == key), None)
    if not ds:
        raise ValueError("No cached light curve for this TIC and sector")
    rec = ds["files"][0]
    t, y, _, meta = stellar.photometry(s.blob(rec))
    if meta.get("SECTOR") != sector:
        raise ValueError("Sector mismatch")
    res = recurrence.check(
        t,
        y,
        dict(
            period_d=period_days,
            epoch_bjd_tdb=epoch_bjd_tdb,
            duration_h=duration_hours,
            depth=depth_fraction,
        ),
    )
    res.pop("events", None)
    return dict(tic=tic, sector=sector, sha256=rec["sha256"], **res)


if __name__ == "__main__":
    server.run(transport="stdio")
