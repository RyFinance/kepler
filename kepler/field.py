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


class CatalogUnavailable(Exception):
    def __init__(self, image, error):
        super().__init__(str(error))
        self.image = image
        self.error = error


def inspect(ds, temporary=None):
    url = ds["files"][0]["source"]
    if not url.startswith(
        "https://stpubdata.s3.amazonaws.com/tess/"
    ) or not url.endswith("_lc.fits"):
        raise ValueError("Expected two-minute TESS product")
    url = url.removesuffix("_lc.fits") + "_tp.fits"
    rec = next((r for r in s.listing("survey-pixels") if r["source"] == url), None)
    if not rec and temporary is not None:
        s.fetch(url, temporary, limit=128 * 1024**2)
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
    prepared = dict(
        positions=pos,
        stack=np.nan_to_num(image).tolist(),
        pixels=rec,
        epoch=epoch,
        wcs=w.to_header().tostring(),
    )
    return match_catalog(prepared)


def catalog_url(columns, region):
    return s.query(
        "https://gea.esac.esa.int/tap-server/tap/sync",
        REQUEST="doQuery",
        LANG="ADQL",
        FORMAT="csv",
        QUERY=f"SELECT {columns} FROM gaiadr3.gaia_source WHERE {region}",
    )


def catalog_rows(text, count_text=None):
    rows = list(csv.DictReader(text.splitlines()))
    if not rows:
        raise ValueError("Empty Gaia comparison")
    if len(rows) >= 2000:
        # A CSV response alone does not establish that a crowded field is complete.
        counts = list(csv.reader((count_text or "").splitlines()))
        if (
            len(counts) != 2
            or counts[1] != [str(len(rows))]
            or len({r["source_id"] for r in rows if r["source_id"]}) != len(rows)
        ):
            raise ValueError("Incomplete Gaia catalog")
    return rows


def match_catalog(prepared):
    """Retry a catalog query using the measured positions and WCS alone."""
    w = WCS(fits.Header.fromstring(prepared["wcs"])).celestial
    pos = prepared["positions"]
    image = np.asarray(prepared["stack"])
    epoch = prepared["epoch"]
    ra, dec = w.wcs.crval
    radius = float(np.hypot(*image.shape) * max(abs(w.wcs.cdelt)))
    region = f"1=CONTAINS(POINT('ICRS',ra,dec),CIRCLE('ICRS',{ra},{dec},{radius}))"
    url = catalog_url("source_id,ra,dec,pmra,pmdec", region)
    try:
        ref = prepared.get("catalog")
        if ref and ref["source"] == url:
            try:
                text = s.blob(ref).read_text()
            except (OSError, ValueError):
                ref = None
        if not ref or ref["source"] != url:
            ref, text = snapshot(url)
            if ref["bytes"] >= 256 * 1024:
                from . import compact

                compact.on_download(ref)
        extra = {}
        count_text = None
        if len(text.splitlines()) > 2000:
            prepared = dict(prepared, catalog=ref)
            extra["gaia_count"], count_text = snapshot(catalog_url("COUNT(*)", region))
        try:
            rows = catalog_rows(text, count_text)
        except ValueError:
            # A truncated response needs a fresh catalog, not another count.
            prepared.pop("catalog", None)
            raise
    except (OSError, ValueError, KeyError, csv.Error) as exc:
        raise CatalogUnavailable(prepared, exc) from exc
    found = match_positions(w, pos, epoch, rows)
    return dict(
        peaks=found,
        stack=np.nan_to_num(image).tolist(),
        pixels=prepared["pixels"],
        gaia=ref,
        **extra,
    )


def match_positions(w, pos, epoch, rows):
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
    return found


def faint_peaks(tic, sector, image):
    """Search a combined stack at lower contrast. Require a separate sector before review."""
    ds = s.cached_dataset(f"tic-{tic}-s{sector}")
    if not ds:
        raise ValueError("Missing light curve")
    stack = np.array(image["stack"], dtype=float)
    rec = ds["files"][0]
    with fits.open(s.blob(rec)) as hd:
        header = hd[0].header
        aperture = hd["APERTURE"]
        if (header["TICID"], header["SECTOR"], aperture.data.shape) != (
            tic,
            sector,
            stack.shape,
        ):
            raise ValueError("Field identity or geometry mismatch")
        w = WCS(aperture.header).celestial
        epoch = Time(header["DATE-OBS"]).jyear
    for p in image["peaks"]:
        pixel = w.all_world2pix([[p["ra"], p["dec"]]], 0)[0]
        if not np.linalg.norm(pixel - [p["x"], p["y"]]) < 0.05:
            raise ValueError("Aperture and image coordinates disagree")
    count = image.get("gaia_count")
    rows = catalog_rows(
        s.blob(image["gaia"]).read_text(), s.blob(count).read_text() if count else None
    )
    bg = np.median(stack)
    scale = max(1e-6, 1.4826 * np.median(abs(stack - bg)))
    pos = []
    contrasts = []
    for y, x in zip(
        *np.where((stack == maximum_filter(stack, 3)) & (stack > bg + 2 * scale))
    ):
        if not (0 < x < stack.shape[1] - 1 and 0 < y < stack.shape[0] - 1):
            continue
        cut = (stack[y - 1 : y + 2, x - 1 : x + 2] - bg).clip(0)
        if cut.max() > 0.88 * cut.sum():
            continue
        dy, dx = np.indices(cut.shape) - 1
        pos.append([x + (dx * cut).sum() / cut.sum(), y + (dy * cut).sum() / cut.sum()])
        contrasts.append(float((stack[y, x] - bg) / scale))
    found = match_positions(w, pos, epoch, rows)
    return dict(
        light_curve=rec["sha256"],
        gaia=image["gaia"]["sha256"],
        pixels=image["pixels"]["sha256"],
        peaks=[dict(p, contrast=z) for p, z in zip(found, contrasts) if p["unmatched"]],
    )


def probe(tic, sector, stack, ra, dec):
    """Project a fixed sky position into a cached image. Contrast is descriptive only."""
    ds = s.cached_dataset(f"tic-{tic}-s{sector}")
    if not ds or stack is None:
        raise ValueError("Missing cached aperture or field stack")
    image = np.asarray(stack)
    with fits.open(s.blob(ds["files"][0])) as hd:
        header = hd[0].header
        aperture = hd["APERTURE"]
        if (header["TICID"], header["SECTOR"], aperture.data.shape) != (
            tic,
            sector,
            image.shape,
        ):
            raise ValueError("Field identity or geometry mismatch")
        x, y = WCS(aperture.header).celestial.all_world2pix([[ra, dec]], 0)[0]
    if not (-0.5 <= x < image.shape[1] - 0.5 and -0.5 <= y < image.shape[0] - 0.5):
        return dict(inside=False)
    i, j = int(y + 0.5), int(x + 0.5)
    bg = np.median(image)
    mad = 1.4826 * np.median(abs(image - bg))
    local = image[max(0, i - 1) : i + 2, max(0, j - 1) : j + 2]
    return dict(
        inside=True,
        x=float(x),
        y=float(y),
        local_maximum=bool(local.size == 9 and image[i, j] == local.max()),
        contrast=float((image[i, j] - bg) / mad) if mad > 0 else None,
    )
