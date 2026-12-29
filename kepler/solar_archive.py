"""Plan and acquire a single high-cadence Palomar night in memory."""

import csv
import io
import math
import re
from collections import defaultdict
from datetime import date

import numpy as np
from astropy.io import fits
from astropy.time import Time

from . import approaches, track
from . import store as s
from .asteroid_hunter import forced_photometry, search

BASE = "https://irsa.ipac.caltech.edu/ibe"
COLUMNS = "filefracday,field,filtercode,ccdid,qid,obsjd,seeing,maglimit"


def plan(ra, dec, start, days=30):
    ra, dec = float(ra), float(dec)
    if not (
        0 <= ra < 360 and -85 < dec < 85 and type(days) is int and 1 <= days <= 100
    ):
        raise ValueError("Use RA [0,360), Dec (-85,85), 1–100 days")
    begin = Time(date.fromisoformat(start).isoformat()).jd
    return dict(
        ra=ra,
        dec=dec,
        start=start,
        days=days,
        query=s.query(
            BASE + "/search/ztf/products/sci",
            POS=f"{ra:.7f},{dec:.7f}",
            WHERE=f"obsjd between {begin} and {begin + days} and infobits=0",
            columns=COLUMNS,
            ct="csv",
        ),
    )


def select(raw):
    nights = defaultdict(dict)
    reader = csv.DictReader(raw.decode("utf-8-sig").splitlines())
    if not set(COLUMNS.split(",")) <= set(reader.fieldnames or ()):
        raise ValueError("Missing ZTF metadata")
    for row in reader:
        stamp = row["filefracday"]
        try:
            jd, seeing, depth = (float(row[k]) for k in ("obsjd", "seeing", "maglimit"))
            if (
                not re.fullmatch(r"\d{14}", stamp)
                or row["filtercode"] not in ("zg", "zr", "zi")
                or not 0.8 < seeing < 4
                or not 17 < depth < 25
                or not math.isfinite(jd)
            ):
                continue
        except (ValueError, TypeError):
            continue
        nights[stamp[:8]][jd] = row
    ranked = []
    for day, frames in nights.items():
        epochs = np.array(sorted(frames))
        if len(epochs) < 3 or not 0.08 < np.ptp(epochs) * 24 <= 12:
            continue
        indexes = np.rint(np.linspace(0, len(epochs) - 1, min(8, len(epochs)))).astype(
            int
        )
        rows = [frames[t] for t in epochs[indexes]]
        rank = (
            len(rows)
            + min(2, np.ptp(epochs) * 24)
            + np.mean([float(x["maglimit"]) - 0.3 * float(x["seeing"]) for x in rows])
        )
        ranked.append(dict(day=day, rank=float(rank), rows=rows))
    return sorted(ranked, key=lambda n: -n["rank"])


def cutout(row, ra, dec):
    day = row["filefracday"]
    name = (
        f"ztf_{day}_{int(row['field']):06}_{row['filtercode']}_"
        f"c{int(row['ccdid']):02}_o_q{int(row['qid'])}_sciimg.fits"
    )
    return s.query(
        f"{BASE}/data/ztf/products/sci/{day[:4]}/{day[4:8]}/{day[8:]}/{name}",
        center=f"{ra:.7f},{dec:.7f}",
        size="0.075",
        gzip="false",
    )


def recover(key, start):
    """Targeted precovery. Use predicted pointing, never a blind discovery."""
    epoch = Time(date.fromisoformat(start).isoformat()).jd + 9 / 24
    center = approaches.horizons(key, [epoch])
    p = center["positions"][0]
    result = scan(plan(p["ra_deg"], p["dec_deg"], start, 1), target=key)
    result.update(pointing=center, target=key)
    return result


def scan(field, target=None):
    raw, metadata = approaches.request(field["query"])
    nights = select(raw)
    result = dict(
        field=field,
        metadata=metadata,
        nights=[n["day"] for n in nights],
        tracks=[],
        sources=[],
    )
    night = nights[0] if nights else None
    if not night:
        return result
    frames = []
    centers = [(field["ra"], field["dec"])] * len(night["rows"])
    if target:
        # Point at exposure starts. Compare at actual FITS midpoints only.
        pointings = approaches.horizons(
            target, [float(r["obsjd"]) for r in night["rows"]]
        )
        result["pointings"] = pointings
        centers = [(p["ra_deg"], p["dec_deg"]) for p in pointings["positions"]]
    for row, center in zip(night["rows"], centers):
        url = cutout(row, *center)
        raw, source = approaches.request(url)
        if not raw.startswith(b"SIMPLE  =") or len(raw) % 2880:
            raise ValueError("Malformed image response")
        with fits.open(io.BytesIO(raw)) as hdus:
            header = hdus[0].header
            info = hdus[0].fileinfo()
            if (
                header.get("TELESCOP") != "Palomar 48-inch"
                or header["NAXIS"] != 2
                or any(not 96 <= n <= 320 for n in hdus[0].shape)
                or info["datLoc"] + info["datSpan"] > len(raw)
                or not math.isclose(
                    header["OBSJD"], float(row["obsjd"]), abs_tol=1e-6, rel_tol=0
                )
            ):
                raise ValueError("Cutout size, site or exposure mismatch")
        frames.append(io.BytesIO(raw))
        result["sources"].append(dict(**source, metadata=row))
    approaches.guard()
    items = track.frames(frames)
    for (_, image, wcs, _), center in zip(items, centers):
        x, y = wcs.world_to_pixel_values(*center)
        if not (0 <= x < image.shape[1] and 0 <= y < image.shape[0]):
            raise ValueError("WCS misses requested field")
    result.update(search(items), night=night["day"])
    if target:
        ref = approaches.horizons(target, result["midpoints"])
        result["reference"] = ref
        result["forced"] = forced_photometry(items, ref)
        for t in result["tracks"]:
            if approaches.compare(t, ref):
                t["designation"] = target
    return result
