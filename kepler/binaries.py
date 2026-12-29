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
        self.headers = []
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.tables.append([])
            self.headers.append([])
        elif tag == "th" and self.tables:
            self.cell = []
        elif tag == "tr" and self.tables:
            self.tables[-1].append([])
        elif tag == "td" and self.tables and self.tables[-1]:
            self.cell = []

    def handle_data(self, text):
        if self.cell is not None:
            self.cell.append(text)

    def handle_endtag(self, tag):
        if tag in ("th", "td") and self.cell is not None:
            target = self.headers[-1] if tag == "th" else self.tables[-1][-1]
            target.append("".join(self.cell).strip())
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
    explicitly_absent = False
    for headers, table in zip(parser.headers, parser.tables):
        if headers:
            # The period and its uncertainty share a tooltip. Identify the
            # visible P label, allowing an optional history column anywhere.
            if not any("In catalog?" in title for title in headers):
                continue
            positions = []
            for label in ("Signal", "In catalog?", "P [days]"):
                found = [
                    i for i, title in enumerate(headers) if title.startswith(label)
                ]
                if len(found) != 1:
                    raise ValueError("Ambiguous binary catalog columns")
                positions.append(found[0])
            signal, member, days = positions
        else:
            # Original eight-cell layout without individually labelled columns.
            signal, member, days = 0, 1, 4
        for row in table:
            if not row:
                continue
            if (
                headers
                and len(row) == len(headers) + 1
                and row[-1].lower() == "history"
            ):
                row = row[:-1]
            if headers and (len(row) != len(headers) or not row[signal].isdigit()):
                raise ValueError("Malformed binary catalog row")
            if not headers and (len(row) != 8 or not row[signal].isdigit()):
                continue
            if row[member] == "True":
                period = float(row[days])
                if not math.isfinite(period) or period <= 0:
                    raise ValueError("Invalid binary period")
                values.append(period)
            elif headers:
                if row[member] != "False":
                    raise ValueError("Unknown catalog membership")
                explicitly_absent = True
    if not values and not explicitly_absent:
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
        UNION ALL SELECT tic,1 FROM deep_reviews WHERE key GLOB 'double/*'
            AND state='caution' AND json_array_length(data,'$.cautions')=1
        UNION ALL SELECT tic,2 FROM split_reviews WHERE state='recheck')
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
