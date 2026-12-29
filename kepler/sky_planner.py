"""Small, reproducible ZTF science cutouts. One observatory night per sample."""

import csv
import hashlib
import io
import json
import math
import re
from collections import defaultdict
from urllib.parse import urlencode

import requests
from astropy.io import fits

IRSA = "https://irsa.ipac.caltech.edu/ibe"
SKYBOT = "https://ssp.imcce.fr/webservices/skybot/api/conesearch.php"
WIDTH = 0.08
COLUMNS = "filefracday,field,filtercode,ccdid,qid,obsjd,seeing,maglimit"


def plan():
    # Sample the northern Galactic/ecliptic crossing and comparison fields.
    # Stagger in RA to avoid measuring only one patch of stellar crowding.
    return [(ra, dec) for dec in (25, 23, 21, 27) for ra in (78, 90, 83, 96, 72, 87)]


def query(ra, dec):
    if not (0 <= ra < 360 and -89 < dec < 89):
        raise ValueError("Expected ICRS RA [0,360), Dec (-89,89) degrees")
    return (
        IRSA
        + "/search/ztf/products/sci?"
        + urlencode(
            dict(
                POS=f"{ra:g},{dec:g}",
                SIZE=0.12,  # Keep the smaller image cutout away from CCD boundaries.
                INTERSECT="COVERS",
                COLUMNS=COLUMNS,
                WHERE="obsjd between 2458350 and 2460350 and infobits=0",
                ct="csv",
            )
        )
    )


def select(raw, ra, dec, season=0):
    """Prefer deep, same-band, compact sequences with six to eight nights."""
    nights = defaultdict(dict)
    reader = csv.DictReader(raw.decode("utf-8-sig").splitlines())
    if not set(COLUMNS.split(",")) <= set(reader.fieldnames or []):
        raise ValueError("Missing ZTF metadata columns")
    for row in reader:
        band = row["filtercode"]
        date = row["filefracday"][:8]
        try:
            jd, seeing, depth = (float(row[k]) for k in ("obsjd", "seeing", "maglimit"))
        except (ValueError, TypeError):
            continue
        if (
            band not in ("zr", "zg")
            or not 0.8 < seeing < 3.5
            or not 18 < depth < 25
            or not 2458350 <= jd <= 2460350
            or not re.fullmatch(r"\d{14}", row["filefracday"])
        ):
            continue
        score = depth - 0.3 * seeing
        if date not in nights[band] or score > nights[band][date][1]:
            nights[band][date] = jd, score, row
    windows = []
    for by_day in nights.values():
        data = sorted(by_day.values())
        for i in range(len(data)):
            for n in (8, 7, 6):
                group = data[i : i + n]
                if len(group) != n:
                    continue
                span = group[-1][0] - group[0][0]
                if (
                    5 <= span <= 13
                    and min(b[0] - a[0] for a, b in zip(group, group[1:])) >= 0.55
                ):
                    windows.append(
                        (sum(g[1] for g in group) / n + 0.22 * n - 0.035 * span, group)
                    )
    if not windows:
        return []
    # Prefer measurable reflex motion. Deep observations near a stationary point
    # otherwise win the ranking even when their full arc is inside the PSF.
    import numpy as np
    from astropy.coordinates import SkyCoord

    from .distant import ARCSEC, reflex

    times = np.array([[g[0][0], g[-1][0]] for _, g in windows]).ravel()
    vectors = reflex(SkyCoord(ra, dec, unit="deg"), times).reshape(-1, 2, 2)
    shifts = np.linalg.norm(vectors[:, 1] - vectors[:, 0], axis=1) * ARCSEC / 1000
    ranked = [
        (score + min(shift, 20) / 30, group)
        for (score, group), shift in zip(windows, shifts)
        if shift >= 10
    ]
    selected = []
    for _, group in sorted(ranked, key=lambda t: -t[0]):
        if all(150 < abs(group[0][0] - prev) < 1080 for prev in selected):
            if len(selected) == season:
                return [r for _, _, r in group]
            selected.append(group[0][0])
    return []


def cutout(row, ra, dec):
    day = row["filefracday"]
    image = (
        f"ztf_{day}_{int(row['field']):06}_{row['filtercode']}_"
        f"c{int(row['ccdid']):02}_o_q{int(row['qid'])}_sciimg.fits"
    )
    return (
        f"{IRSA}/data/ztf/products/sci/{day[:4]}/{day[4:8]}/{day[8:]}/{image}?"
        + urlencode(dict(center=f"{ra:g},{dec:g}", size=WIDTH, gzip="false"))
    )


def read(url):
    # A dropped cutout should not discard all earlier nights on the first failure.
    import time

    for attempt in range(2):
        try:
            return _read_once(url)
        except (
            requests.Timeout,
            requests.ConnectionError,
            requests.exceptions.ChunkedEncodingError,
        ):
            if attempt:
                raise
            time.sleep(2)


def _read_once(url):
    # Stream exclusively to RAM. Reject full-frame responses and HTML errors.
    with requests.get(url, stream=True, timeout=(10, 90)) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_content(65536):
            if len(data) + len(chunk) > 1024**2:
                raise ValueError("Archive response exceeds 1 MiB")
            data.extend(chunk)
    return bytes(data)


def observe(ra, dec, guard, progress, season=0):
    guard()
    url = query(ra, dec)
    rows = select(read(url), ra, dec, season)
    sources, frames = [], []
    for n, row in enumerate(rows, 1):
        guard()
        progress(f"ZTF exposure {n}/{len(rows)}")
        src = cutout(row, ra, dec)
        raw = read(src)
        if not raw.startswith(b"SIMPLE  =") or len(raw) % 2880:
            raise ValueError("Incomplete ZTF FITS")
        with fits.open(io.BytesIO(raw)) as h:
            hdr = h[0].header
            if (
                not math.isclose(
                    hdr["OBSJD"], float(row["obsjd"]), abs_tol=1e-5, rel_tol=0
                )
                or hdr["NAXIS"] != 2
                or not all(200 <= k <= 360 for k in h[0].shape)
            ):
                raise ValueError("Unexpected ZTF exposure")
            if h[0].fileinfo()["datLoc"] + h[0].fileinfo()["datSpan"] > len(raw):
                raise ValueError("Truncated ZTF exposure")
        sources.append(
            dict(url=src, sha256=hashlib.sha256(raw).hexdigest(), metadata=row)
        )
        frames.append(io.BytesIO(raw))
    return frames, dict(query=url, exposures=sources)


def crossmatch(track):
    """One positional veto, never a positive identity or a novelty test."""
    first = track["observations"][0]
    url = (
        SKYBOT
        + "?"
        + urlencode(
            {
                "-ep": first["jd_utc"],
                "-ra": first["ra_deg"],
                "-dec": first["dec_deg"],
                "-rd": 0.01,
                "-observer": "I41",
                "-mime": "json",
            }
        )
    )
    try:
        data = json.loads(read(url))
        if not isinstance(data, list):
            raise ValueError("Unexpected SkyBoT response")
        matches = []
        for row in data:
            sep, err = float(row["d (arcsec)"]), float(row["Err (arcsec)"])
            if not (math.isfinite(sep) and math.isfinite(err) and min(sep, err) >= 0):
                raise ValueError("Unknown uncertainty")
            if sep <= max(4, 3 * err):
                matches.append(
                    dict(name=row["Name"], separation_arcsec=sep, error_arcsec=err)
                )
        return dict(
            state="possible overlap" if matches else "no positional overlap",
            url=url,
            matches=matches[:5],
        )
    except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
        return dict(state="unchecked", url=url, error=str(exc)[:150])
