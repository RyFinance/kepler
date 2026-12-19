"""Build reproducible nearby-first queues from the public TESS M-dwarf program."""

import csv
import json
import math
import re
from pathlib import Path

from . import store as s

PROGRAM = (
    "https://heasarc.gsfc.nasa.gov/docs/tess/data/approved-programs/cycle9/G09004.txt"
)
TAP = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync"


def source_urls():
    custom = s.ROOT / "survey-sources.txt"
    path = custom if custom.exists() else Path(__file__).with_name(custom.name)
    return tuple(
        dict.fromkeys(
            line
            for raw in path.read_text().splitlines()
            if (line := raw.strip()).startswith("https://")
        )
    )


def snapshot(url, kind="survey"):
    rec = s.acquire(kind, url)
    return rec, s.blob(rec).read_text()


def sectors(text):
    fields = {}
    section = None
    for line in text.splitlines():
        m = re.match(r"# Sector (\d+) targets observed", line)
        if m:
            section = int(m[1])
            fields[section] = set()
        elif section and re.match(r"^\d+,", line):
            fields[section].add(int(line.split(",")[0]))
    if not fields or not all(fields.values()):
        raise ValueError("Missing TESS sector list")
    return fields


def distances(ids):
    ids = sorted(ids)
    measured = {}
    refs = []
    for i in range(0, len(ids), 32):
        block = ids[i : i + 32]
        request = dict(
            service="Mast.Catalogs.Filtered.Tic",
            format="json",
            params=dict(
                columns="ID,ra,dec,d,e_d,plx,e_plx,GAIA",
                filters=[dict(paramName="ID", values=list(map(str, block)))],
            ),
        )
        rec, text = snapshot(
            s.query("https://mast.stsci.edu/api/v0/invoke", request=json.dumps(request))
        )
        refs.append(rec)
        result = json.loads(text)
        if result["status"] != "COMPLETE":
            raise ValueError("TIC query incomplete")
        for star in result["data"]:
            tic = int(star["ID"])
            d = star.get("d")
            err = star.get("e_d")
            if (
                tic in block
                and d
                and math.isfinite(d)
                and d > 0
                and err is not None
                and 0 <= err < 0.25 * d
            ):
                measured[tic] = d
    return measured, refs


def known():
    data = {}
    refs = []
    for table, columns, where in [
        ("toi", "tid,toi,tfopwg_disp,pl_orbper", ""),
        ("ps", "tic_id,pl_name,pl_orbper", " where default_flag=1"),
    ]:
        rec, text = snapshot(
            s.query(TAP, query=f"select {columns} from {table}" + where, format="csv")
        )
        rows = list(csv.DictReader(text.splitlines()))
        if not rows or set(columns.split(",")) - rows[0].keys():
            raise ValueError("Planet catalogue unavailable")
        refs.append(rec)
        for row in rows:
            tic = (
                (row.get("tid") or row.get("tic_id") or "").removeprefix("TIC ").strip()
            )
            if not tic.isdigit():
                continue
            name = row.get("pl_name") or f"TOI {row['toi']} ({row['tfopwg_disp']})"
            data.setdefault(int(tic), []).append([name, float(row["pl_orbper"] or 0)])
    return data, refs


def order(ids, dist):
    return sorted(ids, key=lambda t: (dist.get(t, math.inf), t))


def plan(number, ids, program):
    url = f"https://archive.stsci.edu/missions/tess/download_scripts/sector/tesscurl_sector_{number}_lc.sh"
    index, text = snapshot(url, "index")
    available = {
        int(n)
        for n in re.findall(
            rf"tess\d{{13}}-s{number:04d}-(\d{{16}})-\d{{4}}-s_lc\.fits", text
        )
    }
    ids = ids & available
    if not ids:
        raise ValueError(f"Sector {number} products pending")
    dist, refs = distances(ids)
    if not dist:
        raise ValueError("No distances returned")
    catalog, planets = known()
    s.save(s.uid(), "tess-index", index)
    return dict(
        sector=number,
        date=s.now(),
        sources=[program, index, *refs, *planets],
        targets=[
            dict(tic=t, pc=dist.get(t), known=catalog.get(t, []))
            for t in order(ids, dist)
        ],
    )
