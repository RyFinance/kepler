"""Offline observing windows for fixed sky positions and cached light curves."""

import argparse
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np
from astropy import units as u
from astropy.coordinates import AltAz, EarthLocation, SkyCoord, get_body, get_sun
from astropy.io import fits
from astropy.time import Time
from astropy.utils import iers

from . import store


def cached_position(key):
    dataset = store.cached_dataset(key)
    if dataset is None:
        raise ValueError(f"No cached dataset for {key}")
    record = next((entry for entry in dataset["files"] if entry["role"] == "lc"), None)
    if not record:
        raise ValueError("Expected a TESS light curve")
    path = store.blob(record)
    header = fits.getheader(path)
    return float(header["RA_OBJ"]), float(header["DEC_OBJ"])


def windows(
    ra,
    dec,
    *,
    latitude,
    longitude,
    zone,
    evening,
    altitude=30,
    twilight=-12,
    moon_gap=25,
):
    """Sample between consecutive local noons, even on clock-change nights."""
    if not (
        0 <= ra < 360
        and -90 <= dec <= 90
        and -90 <= latitude <= 90
        and -180 <= longitude <= 180
    ):
        raise ValueError("Invalid target or site coordinates")
    if not (0 <= altitude <= 90 and -90 <= twilight <= 0 and 0 <= moon_gap <= 180):
        raise ValueError("Invalid observing limits")
    tz = ZoneInfo(zone)
    noon = datetime.combine(date.fromisoformat(evening), time(12), tzinfo=tz)
    start = noon.astimezone(UTC)
    stop = (noon + timedelta(days=1)).astimezone(UTC)
    step = timedelta(minutes=5)
    stamps = [start + i * step for i in range((stop - start) // step)]
    site = EarthLocation.from_geodetic(longitude * u.deg, latitude * u.deg)
    target = SkyCoord(ra, dec, unit="deg")
    with (
        iers.conf.set_temp("auto_download", False),
        iers.conf.set_temp("auto_max_age", None),
    ):
        times = Time(stamps, scale="utc")
        frame = AltAz(obstime=times, location=site)
        star = target.transform_to(frame)
        sun = get_sun(times).transform_to(frame)
        moon = get_body("moon", times, site, ephemeris="builtin").transform_to(frame)
        sep = star.separation(moon).deg
    dark = sun.alt.deg <= twilight
    high = star.alt.deg >= altitude
    valid = dark & high & ((moon.alt.deg < 0) | (sep >= moon_gap))
    spans = []

    def local(i):
        return stamps[i].astimezone(tz).isoformat(timespec="minutes")

    indices = np.flatnonzero(valid)
    for run in np.split(indices, np.flatnonzero(np.diff(indices) > 1) + 1):
        if len(run) < 2:
            continue
        best = run[np.argmax(star.alt.deg[run])]
        spans.append(
            dict(
                first=local(run[0]),
                last=local(run[-1]),
                minutes=int(5 * (len(run) - 1)),
                highest=local(best),
                altitude_deg=round(float(star.alt.deg[best]), 2),
                azimuth_deg=round(float(star.az.deg[best]), 2),
                moon_separation_deg=round(float(sep[best]), 2),
            )
        )
    reason = ""
    if not spans:
        if not dark.any():
            reason = "Sun never reaches the twilight limit"
        elif not (dark & high).any():
            reason = "Target too low during darkness"
        else:
            reason = "Moon exclusion or less than five minutes of visibility"
    return dict(
        ra_deg=ra,
        dec_deg=dec,
        site=dict(latitude=latitude, longitude=longitude, timezone=zone),
        evening=evening,
        windows=spans,
        reason=reason,
        criteria=dict(
            min_altitude=altitude, max_sun_altitude=twilight, minimum_moon_gap=moon_gap
        ),
        limitations="Five-minute samples, geometric horizon and bundled Earth orientation. Fixed coordinates only. No weather, terrain, proper motion or refraction.",
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--dataset")
    group.add_argument("--position", nargs=2, type=float, metavar=("RA", "DEC"))
    parser.add_argument(
        "--site", type=float, nargs=2, metavar=("LAT", "EAST_LON"), required=True
    )
    parser.add_argument("--zone", required=True)
    parser.add_argument("--evening", help="Local date YYYY-MM-DD, default today")
    parser.add_argument("--altitude", type=float, default=30)
    parser.add_argument("--twilight", type=float, default=-12)
    parser.add_argument("--moon-gap", type=float, default=25)
    opt = parser.parse_args(argv)
    try:
        ra, dec = cached_position(opt.dataset) if opt.dataset else opt.position
        evening = opt.evening or datetime.now(ZoneInfo(opt.zone)).date().isoformat()
        print(
            store.dumps(
                windows(
                    ra,
                    dec,
                    latitude=opt.site[0],
                    longitude=opt.site[1],
                    zone=opt.zone,
                    evening=evening,
                    altitude=opt.altitude,
                    twilight=opt.twilight,
                    moon_gap=opt.moon_gap,
                )
            )
        )
    except (OSError, KeyError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
