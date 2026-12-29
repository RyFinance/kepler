"""Bounded, serialized archive and catalogue queries for the I41 survey."""

import hashlib
import io
import json
import math
import re
import time
from datetime import UTC, datetime

import numpy as np
import requests
from astropy.coordinates import SkyCoord

from . import atlas, instances, pipeline
from . import autonomy as a
from . import store as s

JPL = "https://ssd-api.jpl.nasa.gov/"
SKYBOT = "https://ssp.imcce.fr/webservices/skybot/api/conesearch.php"


def guard(network=False):
    delay, reason = a.pace()
    if reason:
        raise s.StorageHold(reason)
    state = a.storage_status()
    if min(state["growth_headroom_gib"], state["disk_headroom_gib"]) < 0.016:
        raise s.StorageHold("Insufficient space for results")
    if network and (state["download_wait"] or state["storage_limit"]):
        raise s.StorageHold(state["download_wait"] or "Intake on hold")
    return delay


class EmptyCone(ValueError):
    """No table returned. A wider query may provide usable context."""


def request(url):
    # Only module-generated URLs. No persistent responses, redirects or full frames.
    with instances.lock("solar-http", wait=True) as lock:
        lock.seek(0)
        next_at = float((s.ROOT / "solar-http.lock").read_text() or 0)
        if next_at - time.time() > 10:
            raise s.StorageHold("Archive retry backoff")
        time.sleep(max(0, next_at - time.time()))
        guard(True)
        limit = 1024**2
        retry = 1
        try:
            with (
                pipeline.reserve(limit, s.ROOT / "solar-memory-only"),
                requests.get(
                    url, stream=True, timeout=(10, 60), allow_redirects=False
                ) as response,
            ):
                if response.status_code in (429, 503):
                    value = response.headers.get("Retry-After", "")
                    retry = max(120, int(value) if value.isdigit() else 600)
                response.raise_for_status()
                if response.status_code == 204 and url.startswith(SKYBOT + "?"):
                    raise EmptyCone("No SkyBoT table")
                if response.status_code != 200:
                    raise ValueError(
                        f"Unexpected archive status {response.status_code}"
                    )
                content = io.BytesIO()
                for chunk in response.iter_content(65536):
                    if content.tell() + len(chunk) > limit:
                        raise ValueError("Response exceeds 1 MiB")
                    content.write(chunk)
                raw = content.getvalue()
        finally:
            lock.seek(0)
            lock.truncate()
            lock.write(str(time.time() + retry))
    return raw, dict(
        url=url,
        sha256=hashlib.sha256(raw).hexdigest(),
        bytes=len(raw),
        acquired=s.now(),
    )


def _jpl(raw, versions):
    data = json.loads(raw)
    if data.get("error"):
        raise ValueError(str(data["error"])[:300])
    if data.get("signature", {}).get("version") not in versions:
        raise ValueError(f"Unexpected JPL response: {str(data)[:180]}")
    return data


def watch():
    today = datetime.now(UTC).date().isoformat()
    raw, source = request(
        s.query(
            JPL + "cad.api",
            **{
                "date-min": today,
                "date-max": "+30",
                "dist-max": "0.05",
                "fullname": "true",
                "diameter": "true",
                "neo": "false",
            },
        )
    )
    data = _jpl(raw, {"1.5"})
    rows = []
    for values in data.get("data", []):
        row = dict(zip(data["fields"], values, strict=True))
        for key in ("jd", "dist", "dist_min", "dist_max", "v_rel"):
            row[key] = float(row[key])
            if not math.isfinite(row[key]):
                raise ValueError("Invalid approach")
        rows.append(row)
    if len(rows) != int(data["count"]):
        raise ValueError("Incomplete CAD response")
    return dict(source=source, rows=sorted(rows, key=lambda r: r["jd"]))


def _key(key):
    if not re.fullmatch(r"[A-Za-z0-9][ A-Za-z0-9./()+_-]{0,64}", key):
        raise ValueError("Expected a small-body name or designation")
    return key


def inspect(key):
    raw, source = request(
        s.query(JPL + "sbdb.api", sstr=_key(key), **{"full-prec": 1, "phys-par": 1})
    )
    data = _jpl(raw, {"1.3"})
    if not data.get("orbit"):
        raise ValueError(data.get("message", "No unique orbit"))
    try:
        geometry = atlas.orbit(data)
    except (ValueError, KeyError):
        geometry = None
    return dict(
        source=source,
        object=data["object"],
        orbit=data["orbit"],
        geometry=geometry,
        physical=data.get("phys_par", []),
    )


def ephemeris(raw, times):
    data = _jpl(raw, {"1.2", "1.3"})
    text = data["result"]
    name = re.search(r"Target body name:\s*([^\n{]+)", text)
    if (
        not name
        or "Center-site name: Palomar Mountain--ZTF" not in text
        or "$$EOE" not in text
    ):
        raise ValueError("Missing or ambiguous I41 ephemeris")
    rows = [
        line.split(",")
        for line in text.split("$$SOE")[-1].split("$$EOE")[0].strip().splitlines()
    ]
    if len(rows) != len(times) or not np.allclose(
        [float(x[0]) for x in rows], times, atol=1e-7, rtol=0
    ):
        raise ValueError("Horizons UTC epochs disagree")

    def uncertainty(x):
        return None if x.strip() in ("n.a.", "") else float(x)

    return dict(
        name=name[1].strip(),
        positions=[
            dict(
                jd_utc=float(r[0]),
                ra_deg=float(r[3]),
                dec_deg=float(r[4]),
                ra_3sigma_arcsec=uncertainty(r[5]),
                dec_3sigma_arcsec=uncertainty(r[6]),
            )
            for r in rows
        ],
    )


def horizons(key, times):
    key = _key(key)
    command = f"DES={key}" if "/" in key or re.match(r"\d+P$", key) else key + ";"
    raw, source = request(
        s.query(
            "https://ssd.jpl.nasa.gov/api/horizons.api",
            format="json",
            COMMAND=f"'{command}'",
            CENTER="'I41'",
            TLIST=",".join(f"'{t:.9f}'" for t in times),
            QUANTITIES="'1,36'",
            ANG_FORMAT="DEG",
            CSV_FORMAT="YES",
            EXTRA_PREC="YES",
            CAL_FORMAT="JD",
            TIME_DIGITS="FRACSEC",
        )
    )
    return dict(**ephemeris(raw, times), source=source)


def compare(candidate, ref):
    separations = []
    for obs in candidate["observations"]:
        if not obs["detected"]:
            continue
        pos = ref["positions"][obs["frame"] - 1]
        if abs(obs["jd_utc"] - pos["jd_utc"]) > 1e-7:
            raise ValueError("Reference time mismatch")
        c1, c2 = [SkyCoord(p["ra_deg"], p["dec_deg"], unit="deg") for p in (obs, pos)]
        separations.append(float(c1.separation(c2).arcsec))
    candidate["reference"] = dict(**ref, separation_arcsec=separations)
    if len(separations) >= 3 and max(separations) < 1.5:
        candidate.update(classification="known-object recovery", name=ref["name"])
        return True
    return False


def catalogue(candidate):
    """Screen both ends of a track. A positional overlap alone stays ambiguous."""
    obs = [o for o in candidate["observations"] if o["detected"]]
    checks = []
    for row in (obs[0], obs[-1]):
        for radius in (0.015, 0.1):
            try:
                raw, src = request(
                    s.query(
                        SKYBOT,
                        **{
                            "-ep": row["jd_utc"],
                            "-ra": row["ra_deg"],
                            "-dec": row["dec_deg"],
                            "-rd": radius,
                            "-observer": "I41",
                            "-mime": "json",
                            "-from": "Kepler",
                        },
                    )
                )
                break
            except EmptyCone:
                if radius == 0.1:
                    raise
        data = json.loads(raw)
        if not isinstance(data, list):
            raise ValueError("Unexpected SkyBoT response")
        hits = {}
        for obj in data:
            sep, err = float(obj["d (arcsec)"]), float(obj["Err (arcsec)"])
            if not all(math.isfinite(x) and x >= 0 for x in (sep, err)):
                raise ValueError("Unknown catalogue uncertainty")
            if sep <= max(4.0, 3 * err):
                number = str(obj.get("Num", "")).strip()
                key = (
                    number
                    if number.isdigit() and int(number) > 0
                    else obj["Name"].strip()
                )
                hits[key] = dict(
                    name=obj["Name"],
                    kind=obj.get("Class"),
                    separation_arcsec=sep,
                    error_arcsec=err,
                )
        checks.append(dict(source=src, hits=hits))
    candidate["catalogue"] = checks
    first, last = [set(r["hits"]) for r in checks]
    if not first | last:
        candidate["classification"] = "unmatched · follow up"
        return
    candidate["classification"] = "possible catalogue overlap"
    common = first & last
    if len(common) == 1:
        key = common.pop()
        ref = horizons(key, [o["jd_utc"] for o in candidate["observations"]])
        if compare(candidate, ref):
            candidate["designation"] = key
