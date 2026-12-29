"""Advisory Gaia DR3 eclipsing binary cone checks. Never promote or veto automatically."""

import csv
import io
import json
import math
import subprocess
from urllib.parse import urlencode

from astropy.io import fits

from . import autonomy as a
from . import store


def parse(text, ra, dec):
    table = csv.DictReader(io.StringIO(text))
    if table.fieldnames != ["source_id", "ra", "dec", "frequency"]:
        raise ValueError("Unexpected Gaia response")
    rows = []
    for r in table:
        x, y, f = map(float, (r["ra"], r["dec"], r["frequency"]))
        if not r["source_id"].isdigit() or not (
            0 <= x < 360 and -90 <= y <= 90 and math.isfinite(f) and f > 0
        ):
            raise ValueError("Invalid Gaia source")
        h = (
            math.sin(math.radians(y - dec) / 2) ** 2
            + math.cos(math.radians(y))
            * math.cos(math.radians(dec))
            * math.sin(math.radians(x - ra) / 2) ** 2
        )
        sep = 7200 * math.degrees(math.asin(math.sqrt(min(1, h))))
        if sep <= 90.001:
            rows.append(dict(source=r["source_id"], arcsec=sep, period=1 / f))
    return sorted(rows, key=lambda r: r["arcsec"])


def warnings(period, rows):
    return [
        r
        for r in rows
        if any(abs(period / r["period"] / k - 1) <= 0.005 for k in (1, 0.5, 2))
    ]


def lookup(ra, dec):
    query = f"""SELECT g.source_id,g.ra,g.dec,e.frequency FROM gaiadr3.gaia_source AS g
    JOIN gaiadr3.vari_eclipsing_binary AS e ON g.source_id=e.source_id
    WHERE 1=CONTAINS(POINT('ICRS',g.ra,g.dec),CIRCLE('ICRS',{float(ra):.8f},{float(dec):.8f},0.025))"""
    url = "https://gea.esac.esa.int/tap-server/tap/sync?" + urlencode(
        dict(REQUEST="doQuery", LANG="ADQL", FORMAT="csv", QUERY=query)
    )
    text = subprocess.check_output(
        ["curl", "-fsSL", "--max-time", "20", "--max-filesize", "300000", url],
        timeout=24,
        text=True,
    )
    return dict(url=url, rows=parse(text, ra, dec))


def advance():
    if not a.get("enabled") or a.pace()[1] or a.storage_status()["download_wait"]:
        return
    with a.db() as db:
        if not db.execute(
            "select 1 from sqlite_master where name='expert_cases'"
        ).fetchone():
            return
        db.execute(
            "CREATE TABLE IF NOT EXISTS nearby_eb(tic INTEGER PRIMARY KEY,updated INTEGER,data TEXT)"
        )
        row = db.execute("""select e.tic,e.source from expert_cases e left join nearby_eb b on b.tic=e.tic
        where e.state='inspect' and (b.tic is null or b.updated<unixepoch()-case when json_extract(b.data,'$.error') is null then 2592000 else 21600 end)
        order by e.updated desc limit 1""").fetchone()
    if not row:
        return
    tic, n = row
    try:
        ds = store.cached_dataset(f"tic-{tic}-s{n}")
        if not ds:
            raise ValueError("No cached input")
        hdr = fits.getheader(store.blob(ds["files"][0]))
        if (hdr["TICID"], hdr["SECTOR"]) != (tic, n):
            raise ValueError("Input mismatch")
        result = lookup(hdr["RA_OBJ"], hdr["DEC_OBJ"])
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        subprocess.SubprocessError,
    ) as e:
        result = dict(error=str(e)[:160])
    with a.db() as db:
        db.execute(
            "insert or replace into nearby_eb values(?,unixepoch(),?)",
            (tic, json.dumps(result)),
        )
    return tic, result
