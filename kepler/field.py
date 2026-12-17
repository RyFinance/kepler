"""Conservative screen for persistent peaks missing a nearby Gaia DR3 source."""

import csv

import numpy as np
from astropy.io import fits
from astropy.time import Time
from astropy.wcs import WCS
from scipy.ndimage import maximum_filter

from . import store as s
from .survey import snapshot


def peaks(frames):
    # Require a local maximum at the same pixel in two disjoint time spans.
    stacks = []
    masks = []
    for part in np.array_split(frames, 2):
        stack = np.nanmedian(part, axis=0)
        bg = np.nanmedian(stack)
        sigma = max(1e-6, 1.4826 * np.nanmedian(abs(stack - bg)))
        masks.append((stack > bg + 6 * sigma) & (stack == maximum_filter(stack, 3)))
        stacks.append(stack - bg)
    image = np.mean(stacks, axis=0)
    positions = []
    for y, x in zip(*np.where(masks[0] & masks[1])):
        if not (0 < x < image.shape[1] - 1 and 0 < y < image.shape[0] - 1):
            continue
        cut = image[y - 1 : y + 2, x - 1 : x + 2].clip(0)
        if not np.isfinite(cut).all() or cut.max() > 0.9 * cut.sum():
            continue
        dy, dx = np.indices(cut.shape) - 1
        positions.append(
            [
                float(x + (dx * cut).sum() / cut.sum()),
                float(y + (dy * cut).sum() / cut.sum()),
            ]
        )
    return positions, image


def inspect(ds, temporary=None):
    url = ds["files"][0]["source"]
    if not url.startswith(
        "https://stpubdata.s3.amazonaws.com/tess/"
    ) or not url.endswith("_lc.fits"):
        raise ValueError("Expected two-minute TESS product")
    url = url.removesuffix("_lc.fits") + "_tp.fits"
    rec = next((r for r in s.listing("survey-pixels") if r["source"] == url), None)
    if not rec and temporary is not None:
        s.fetch(url, temporary)
        s.validate_fits(temporary)
        rec = dict(source=url, sha256=s.sha(temporary), retained=False)
        path = temporary
    else:
        if not rec:
            rec = s.acquire("image", url)
            s.save(s.uid(), "survey-pixels", rec)
        path = s.blob(rec)
    with fits.open(path) as hd:
        header = hd[0].header
        if ds["key"] != f"tic-{header['TICID']}-s{header['SECTOR']}":
            raise ValueError("Incorrect field")
        data = hd["PIXELS"].data
        good = np.flatnonzero(data["QUALITY"] == 0)
        if len(good) < 80:
            raise ValueError("Too few good frames")
        pos, image = peaks(data["FLUX"][good[:: max(len(good) // 300, 1)]])
        w = WCS(hd["APERTURE"].header).celestial
        epoch = Time(header["DATE-OBS"]).jyear
    ra, dec = w.wcs.crval
    radius = float(np.hypot(*image.shape) * max(abs(w.wcs.cdelt)))
    query = f"SELECT source_id,ra,dec,pmra,pmdec FROM gaiadr3.gaia_source WHERE 1=CONTAINS(POINT('ICRS',ra,dec),CIRCLE('ICRS',{ra},{dec},{radius}))"
    ref, text = snapshot(
        s.query(
            "https://gea.esac.esa.int/tap-server/tap/sync",
            REQUEST="doQuery",
            LANG="ADQL",
            FORMAT="csv",
            QUERY=query,
        )
    )
    rows = list(csv.DictReader(text.splitlines()))
    if not rows or len(rows) >= 2000:
        raise ValueError("Missing or possibly truncated Gaia comparison")
    coords = []
    for star in rows:
        d = float(star["dec"])
        scale = (epoch - 2016.0) / 3600000
        coords.append(
            [
                float(star["ra"])
                + float(star["pmra"] or 0) * scale / np.cos(np.deg2rad(d)),
                d + float(star["pmdec"] or 0) * scale,
            ]
        )
    xy = w.all_world2pix(coords, 0)
    found = []
    for x, y in pos:
        sep = np.linalg.norm(xy - [x, y], axis=1)
        k = int(np.nanargmin(sep))
        r, d = w.all_pix2world([[x, y]], 0)[0]
        found.append(
            dict(
                x=x,
                y=y,
                ra=r,
                dec=d,
                nearest=rows[k]["source_id"],
                offset=sep[k],
                unmatched=bool(sep[k] > 1.5),
            )
        )
    return dict(peaks=found, stack=np.nan_to_num(image).tolist(), pixels=rec, gaia=ref)
