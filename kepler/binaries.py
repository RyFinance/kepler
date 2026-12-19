"""Check shortlisted targets against the Villanova TESS eclipsing binary catalog."""

import json
import math
import re
from html.parser import HTMLParser

from . import autonomy as a
from . import survey


class CatalogRows(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.tables.append([])
        elif tag == "tr" and self.tables:
            self.tables[-1].append([])
        elif tag == "td" and self.tables and self.tables[-1]:
            self.cell = []

    def handle_data(self, text):
        if self.cell is not None:
            self.cell.append(text)

    def handle_endtag(self, tag):
        if tag == "td" and self.cell is not None:
            self.tables[-1][-1].append("".join(self.cell).strip())
            self.cell = None


def periods(tic, html):
    if not re.search(rf"\bTIC\s+0*{int(tic)}\s+details", html):
        raise ValueError("Unexpected catalog target")
    if (
        "No associated EB entries found" in html
        or "This TESS ID is not in the catalog." in html
    ) and "Orbital period in days" not in html:
        return []
    if "In catalog?" not in html or "Orbital period in days" not in html:
        raise ValueError("Unrecognized binary catalog response")
    parser = CatalogRows()
    parser.feed(html)
    values = []
    for table in parser.tables:
        for row in table:
            if len(row) == 8 and row[0].isdigit() and row[1] == "True":
                period = float(row[4])
                if not math.isfinite(period) or period <= 0:
                    raise ValueError("Invalid binary period")
                values.append(period)
    if not values:
        raise ValueError("No verified catalog periods")
    return values


def match(period, known):
    return next(
        (
            p
            for p in known
            if any(abs(period / (p * f) - 1) < 0.01 for f in (1, 0.5, 2, 1 / 3, 3))
        ),
        None,
    )


def advance(db):
    """One target per reports tick. Failed requests never imply a clean catalog."""
    from . import deep_review, split_review

    deep_review.initialize(db)
    split_review.initialize(db)
    db.execute("""CREATE TABLE IF NOT EXISTS binary_checks(
       tic INTEGER PRIMARY KEY, updated INTEGER, data TEXT)""")
    row = db.execute("""WITH leads AS (
        SELECT tic,0 priority FROM deep_reviews WHERE state='inspect'
        UNION ALL SELECT tic,1 FROM split_reviews WHERE state='recheck')
        SELECT l.tic FROM leads l LEFT JOIN binary_checks b ON b.tic=l.tic
        WHERE b.tic IS NULL OR b.updated<unixepoch()-CASE WHEN json_extract(b.data,'$.error') IS NULL
        THEN 2592000 ELSE 21600 END ORDER BY priority,l.tic LIMIT 1""").fetchone()
    if (
        not row
        or not a.get("enabled")
        or a.pace()[1]
        or a.storage_status()["download_wait"]
    ):
        return
    tic = row[0]
    try:
        source, html = survey.snapshot(f"https://tessebs.villanova.edu/{tic}")
        data = dict(source=source, periods=periods(tic, html))
    except (OSError, ValueError) as exc:
        data = dict(error=str(exc)[:180])
    db.execute(
        "INSERT OR REPLACE INTO binary_checks VALUES(?,unixepoch(),?)",
        (tic, json.dumps(data)),
    )
    return tic, data


def apply(db):
    for table, state in (("split_reviews", "recheck"), ("deep_reviews", "inspect")):
        rows = db.execute(
            f"""SELECT r.rowid,r.data,b.data FROM {table} r JOIN binary_checks b ON b.tic=r.tic
            WHERE r.state=? AND b.updated>=unixepoch()-2592000""",
            (state,),
        ).fetchall()
        for rowid, raw, catalog in rows:
            result = json.loads(raw)
            binary = json.loads(catalog)
            known = match(result["fit"]["period_d"], binary.get("periods", []))
            if not known and binary.get("periods"):
                # A period mismatch does not rule out a blend or a second signal.
                result["binary_host"] = binary
                result.setdefault("cautions", []).append(
                    "Catalogued binary on this TIC with different timing. Verify the source."
                )
                db.execute(
                    f"UPDATE {table} SET state='caution',data=? WHERE rowid=? AND data=?",
                    (json.dumps(result), rowid, raw),
                )
            if known:
                result["binary_match"] = dict(
                    period=known, source=binary["source"], previous_state=state
                )
                result.setdefault("cautions", []).append(
                    f"Catalogued eclipsing binary · {known:.6f} d or a harmonic"
                )
                db.execute(
                    f"UPDATE {table} SET state='caution',data=? WHERE rowid=? AND data=?",
                    (json.dumps(result), rowid, raw),
                )
