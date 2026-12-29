"""Bounded archive search. Store the query and separate failures from empty results."""

import csv
import datetime
import io
import json
import math
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlencode


def searches(ra, dec):
    ra, dec = float(ra), float(dec)
    if not (0 <= ra < 360 and -90 <= dec <= 90):
        raise ValueError("Invalid coordinates")

    def box(x, y):
        dx = 0.006 / max(0.00001, math.cos(math.radians(dec)))
        rx = f"{x} between {ra - dx} and {ra + dx}"
        if ra < dx or ra + dx > 360:
            rx = (
                f"({x}>={(ra - dx) % 360} or {x}<={(ra + dx) % 360})"
                if dx < 180
                else "1=1"
            )
        return f"{rx} and {y} between {dec - 0.006} and {dec + 0.006}"

    eso = "https://archive.eso.org/tap_obs/sync"
    for label, sql in [
        (
            "eso",
            "SELECT TOP 50 instrument_name,dataproduct_type,t_min,obs_id FROM ivoa.ObsCore WHERE "
            + box("s_ra", "s_dec"),
        ),
        (
            "raw",
            "SELECT TOP 50 instrument,dp_id,dp_cat,dp_type FROM dbo.raw WHERE "
            + box("ra", "dec"),
        ),
        (
            "gaia",
            f"SELECT TOP 50 source_id,ra,dec,radial_velocity,rv_nb_transits,rv_amplitude_robust,has_rvs,has_epoch_photometry FROM gaiadr3.gaia_source WHERE 1=CONTAINS(POINT('ICRS',ra,dec),CIRCLE('ICRS',{ra},{dec},0.005))",
        ),
    ]:
        base = (
            "https://gea.esac.esa.int/tap-server/tap/sync" if label == "gaia" else eso
        )
        yield (
            label,
            base
            + "?"
            + urlencode(dict(REQUEST="doQuery", LANG="ADQL", FORMAT="csv", QUERY=sql)),
            "csv",
        )
    for label, cat in [
        ("rave", "III/283"),
        ("galah", "J/MNRAS/506/150"),
        ("galah4", "J/other/PASA/42.51"),
        ("apogee", "III/286"),
        ("sb9", "B/sb9"),
        ("wds", "B/wds"),
    ]:
        yield (
            label,
            "https://vizier.cfa.harvard.edu/viz-bin/asu-tsv?"
            + urlencode(
                {"-source": cat, "-c": f"{ra} {dec:+}", "-c.rs": 18, "-out.max": 15}
            ),
            "tsv",
        )


def parse(body, fmt):
    if not body.strip() or body.lstrip().startswith("<"):
        raise ValueError("Invalid archive response")
    if fmt == "tsv":
        if "#Table" not in body or "#Column" not in body or "#error" in body.lower():
            raise ValueError("Catalog unavailable")
        rows = []
        reading = False
        for line in body.splitlines():
            if line.startswith("#") or not line.strip():
                reading = False
            elif line.startswith("---"):
                reading = True
            elif reading:
                rows.append(line)
        return rows
    rd = csv.DictReader(io.StringIO(body))
    if not rd.fieldnames or len(rd.fieldnames) < 2:
        raise ValueError("Missing archive columns")
    rows = list(rd)
    if any(None in row or None in row.values() for row in rows):
        raise ValueError("Malformed CSV")
    return rows


def check(ra, dec, folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)

    def save(item):
        label, url, fmt = item
        result = dict(
            url=url, utc=datetime.datetime.now(datetime.timezone.utc).isoformat()
        )
        try:
            response = subprocess.run(
                [
                    "curl",
                    "-fsSL",
                    "--max-time",
                    "165",
                    "--max-filesize",
                    "3000000",
                    url,
                ],
                capture_output=True,
                text=True,
                timeout=170,
            )
            if response.returncode:
                raise ValueError(response.stderr)
            rows = parse(response.stdout, fmt)
            result.update(rows=rows, count=len(rows))
            (folder / (label + "." + fmt)).write_text(response.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            result["error"] = str(exc)[:250]
        (folder / (label + ".json")).write_text(json.dumps(result, indent=2))
        return label, result

    with ThreadPoolExecutor(4) as pool:
        return dict(pool.map(save, searches(ra, dec)))


if __name__ == "__main__":
    import sys

    check(*sys.argv[1:])
