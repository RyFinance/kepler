"""Create an observer brief from the completed focus job without publishing it."""

import json
import math
from pathlib import Path

import numpy as np
from astropy import units as u
from astropy.constants import G, M_jup, M_sun
from astropy.coordinates import AltAz, EarthLocation, SkyCoord, get_sun
from astropy.io import fits
from astropy.time import Time
from astropy.utils import iers
from scipy.optimize import brentq

from . import autonomy, spectra_search, store, target_focus


def mass_min(period_days, star_solar, k_ms, eccentricity=0):
    """Single-lined spectroscopic mass function, sin(i)=1. K must be fitted."""
    if (
        not all(np.isfinite(x) and x > 0 for x in (period_days, star_solar, k_ms))
        or not 0 <= eccentricity < 1
    ):
        raise ValueError("Invalid orbital inputs")
    f = (
        period_days
        * 86400
        * k_ms**3
        * (1 - eccentricity**2) ** 1.5
        / (2 * math.pi * G.value * M_sun.value)
    )
    return (
        brentq(lambda m: m**3 / (m + star_solar) ** 2 - f, 0, 2 * (star_solar + 4 * f))
        * M_sun.value
        / M_jup.value
    )


def windows(ra, dec, p, epoch, duration, now=None):
    iers.conf.auto_download = False
    start = (now or Time.now()).tdb.jd
    sky = SkyCoord(ra, dec, unit="deg")
    half = duration * 12 + 1
    first = math.ceil((start + half / 24 - epoch) / p)
    for name, lon, lat in [
        ("Siding Spring, Australia", 149.07, -31.27),
        ("Cerro Tololo, Chile", -70.8, -30.17),
        ("Sutherland, South Africa", 20.81, -32.38),
    ]:
        site = EarthLocation.from_geodetic(lon, lat)
        t = Time(
            epoch + np.arange(first, first + min(2000, math.ceil(366 / p))) * p,
            format="jd",
            scale="tdb",
            location=site,
        )
        mid = (t - t.light_travel_time(sky)).utc
        frame = AltAz(
            obstime=mid[:, None] + np.linspace(-half, half, 11) * u.hour, location=site
        )
        ok = (sky.transform_to(frame).alt.deg.min(1) > 30) & (
            get_sun(frame.obstime).transform_to(frame).alt.deg.max(1) < -12
        )
        for m in mid[ok][:3]:
            yield f"{name} | {(m - half * u.hour).iso[:16]} | {m.iso[:16]} | {(m + half * u.hour).iso[:16]}"


def report(plan, rows, path, ra, dec, catalogs):
    tic = plan["tic"]
    p, epoch, d = plan["period"], plan["epoch"], plan["duration"]
    if tic == target_focus.TIC:
        d = target_focus.PROFILE.get("window_hours", d * 24) / 24
    lines = [
        f"# TIC {tic} observing request",
        f"Please identify which source dims at RA {ra:.7f}°, Dec {dec:+.7f}° and check the field for archival spectra.",
        f"Predicted midpoint BJD TDB = {epoch:.6f} + {p:.8f} × cycle. Provisional timing, subject to drift.",
        "## Observing windows in UTC",
        "Site | Start | Midpoint | End",
        "---|---|---|---",
        *windows(ra, dec, p, epoch, d),
        "",
        "Allow extra time for timing uncertainty. Verify weather, lunar separation and site constraints.",
    ]
    if tic == target_focus.TIC and target_focus.PROFILE.get("note"):
        lines.append(target_focus.PROFILE["note"])
    lines += [
        "## Photometry at the predicted times",
        "Each row is a diagnostic. Repeated reductions of a sector share observations. Depths are medians in parts per million. A dash indicates insufficient coverage.\n",
        "Sector | Method | Usable events | Depth | Half phase",
        "---|---|---|---|---",
    ]
    for r in rows:
        if not r or "error" in r:
            continue
        lines.append(
            f"{r['sector']} | {r['method']} | {len(r['events'])} | {r['primary']} | {r['half']}"
        )
    lines += [
        "",
        "## Public archive checks",
        "Nearby entries can be unrelated. Counts refer to returned rows. No match does not establish novelty.",
    ]
    for name, v in catalogs.items():
        lines.append(
            f"- [{name}]({v['url']}) · "
            + (f"{v['count']} rows" if "count" in v else "query unavailable")
        )
    lines += [
        "",
        "## Velocity follow-up",
        "Obtain high-resolution spectra through the orbit. Check for blended lines and fit the velocity semi-amplitude before estimating mass. An archive velocity range alone gives no reliable mass.",
    ]
    lines = [line.replace(" | None", " | —") for line in lines]
    path.write_text("\n\n".join(lines[:4]) + "\n\n" + "\n".join(lines[4:]) + "\n")


def generate(token):
    plan = autonomy.get("target_focus")
    if not plan or plan["token"] != token:
        raise ValueError("Selection changed")
    rows = target_focus.results(plan)
    if not all(rows) or all("error" in r for r in rows):
        raise ValueError("Complete the focus checks first")
    tic = plan["tic"]
    folder = Path.home() / "Downloads" / f"Kepler-TIC-{tic}-{token[:8]}"
    folder.mkdir(exist_ok=True)
    for job in plan["jobs"]:
        ds = store.cached_dataset(f"tic-{tic}-s{job['sector']}")
        if ds and store.present(ds["files"][0]["sha256"]):
            h = fits.getheader(store.blob(ds["files"][0]))
            if int(h["TICID"]) != tic:
                raise ValueError("Invalid target ID")
            ra, dec = h["RA_OBJ"], h["DEC_OBJ"]
            break
    else:
        raise ValueError("No local coordinates")
    (folder / "measurements.json").write_text(
        json.dumps(dict(plan=plan, results=rows), indent=2)
    )
    if autonomy.storage_limit() or autonomy.get("downloads_paused"):
        raise ValueError("Archive queries paused by storage or download settings")
    catalogs = spectra_search.check(ra, dec, folder / "archives")
    path = folder / "observing-request.md"
    report(plan, rows, path, ra, dec, catalogs)
    print(path)


if __name__ == "__main__":
    import sys

    generate(sys.argv[1])
