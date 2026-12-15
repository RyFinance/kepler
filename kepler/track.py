import json

import numpy as np
from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.time import Time
from astropy.wcs import WCS
from scipy.ndimage import gaussian_filter, map_coordinates, maximum_filter
from scipy.spatial import cKDTree
from scipy.stats import median_abs_deviation


def midpoint(h):
    if "OBSJD" in h and h.get("TELESCOP") == "Palomar 48-inch":
        start = Time(h["OBSJD"], format="jd", scale="utc")
    else:
        start = Time(h["DATE-OBS"], scale=h.get("TIMESYS", "UTC").lower())
    return (start + h["EXPTIME"] * 0.5 * u.s).utc.jd


def sources(image, saturation, sigma):
    bg = np.nanmedian(image)
    im = np.nan_to_num(image - bg, nan=0.0)
    smooth = gaussian_filter(im, 1.0)
    noise = median_abs_deviation(smooth.ravel(), scale="normal")
    if not noise > 0:
        raise ValueError("No measurable sky dispersion")
    y, x = np.where((smooth == maximum_filter(smooth, 7)) & (smooth > sigma * noise))
    out = []
    for k in np.argsort(-smooth[y, x])[:300]:
        a, b = x[k], y[k]
        if min(a, b, len(image) - b, image.shape[1] - a) < 5:
            continue
        patch = im[b - 3 : b + 4, a - 3 : a + 4].clip(0)
        if patch.max() + bg >= saturation or patch.sum() < 2 * patch.max():
            continue
        yy, xx = np.indices(patch.shape)
        out.append(
            [
                a - 3 + (patch * xx).sum() / patch.sum(),
                b - 3 + (patch * yy).sum() / patch.sum(),
            ]
        )
    if not out:
        raise ValueError("Frame contains no usable sources")
    return np.array(out)


def frames(paths):
    items = []
    for path in paths:
        with fits.open(path) as h:
            a = h[0].data
            header = h[0].header
            if a.ndim != 2 or a.size > 4000000:
                raise ValueError("Use 2D cutouts ≤4 megapixels")
            w = WCS(header).celestial
            if not w.has_celestial:
                raise ValueError("Missing celestial WCS")
            items.append((midpoint(header), a.astype(float), w, header))
    if not 3 <= len(items) <= 20:
        raise ValueError("Need 3–20 frames")
    items.sort(key=lambda r: r[0])
    return items


def aligned(items):
    _, im, w, _ = items[0]
    y, x = np.indices(im.shape)
    sky = w.pixel_to_world(x, y)
    for _, a, b, _ in items:
        i, j = b.world_to_pixel(sky)
        yield map_coordinates(a, [j, i], order=1, cval=np.nan)


def detect(paths, reference=None, sigma=6.0, tolerance=1.5):
    items = frames(paths)
    times = np.array([i[0] for i in items])
    hours = (times - times[0]) * 24
    if hours[-1] > 12 or np.any(np.diff(times) <= 0):
        raise ValueError("Require distinct midpoints over ≤12 hours")
    origin = items[0][2].pixel_to_world(*(np.array(items[0][1].shape[::-1]) / 2)).icrs
    coords = []
    sources_xy = []
    for t, a, w, h in items:
        xy = sources(a, h.get("SATURATE", np.inf), sigma)
        sky = w.pixel_to_world(*xy.T).icrs
        offsets = np.column_stack([q.arcsec for q in origin.spherical_offsets_to(sky)])
        coords.append(offsets)
        sources_xy.append(xy)
    trees = [cKDTree(x) for x in coords]
    tracks = []
    for x in coords[0]:
        for y in coords[-1]:
            if np.linalg.norm(y - x) < max(5, 3 * tolerance):
                continue
            guess = x + (y - x) * hours[:, None] / hours[-1]
            distances, ids = np.array(
                [tree.query(p) for tree, p in zip(trees, guess)]
            ).T
            keep = distances <= tolerance
            if keep.sum() < max(3, len(items) - 1):
                continue
            obs = np.array([c[int(k)] for c, k in zip(coords, ids)])[keep]
            slope, offset = np.polyfit(hours[keep], obs, 1)
            res = np.linalg.norm(obs - (hours[keep, None] * slope + offset), axis=1)
            sky = origin.spherical_offsets_by(
                obs[:, 0] * u.arcsec, obs[:, 1] * u.arcsec
            )
            table = dict(
                frame=np.where(keep)[0] + 1,
                jd_utc=times[keep],
                ra_deg=sky.ra.deg,
                dec_deg=sky.dec.deg,
                residual_arcsec=res,
            )
            tracks.append(
                dict(
                    rate_arcsec_h=slope,
                    rms_arcsec=np.sqrt(np.mean(res**2)),
                    table=table,
                )
            )
    tracks.sort(key=lambda t: t["rms_arcsec"])
    if reference:
        result = json.loads(reference.read_bytes())["result"]
        rows = np.array(
            [
                [float(line.split(",")[i]) for i in (0, 3, 4, 5, 6)]
                for line in result.split("$$SOE")[1]
                .split("$$EOE")[0]
                .strip()
                .splitlines()
            ]
        )
        if (
            not np.allclose(rows[:, 0], times, rtol=0, atol=1e-7)
            or not all(i[3].get("TELESCOP") == "Palomar 48-inch" for i in items)
            or "108 Hecuba" not in result
        ):
            raise ValueError("Mismatched ephemeris")
        ref = SkyCoord(rows[:, 1], rows[:, 2], unit="deg")
        for candidate in tracks:
            tab = candidate["table"]
            indices = tab["frame"] - 1
            sep = (
                ref[indices]
                .separation(SkyCoord(tab["ra_deg"], tab["dec_deg"], unit="deg"))
                .arcsec
            )
            tab.update(
                separation_arcsec=sep,
                ra_3sigma_arcsec=rows[indices, 3],
                dec_3sigma_arcsec=rows[indices, 4],
            )
            if max(sep) < tolerance:
                candidate["match"] = "(108) Hecuba · Horizons I41"
    return dict(
        tracks=tracks,
        counts=list(map(len, coords)),
        points=len(times),
        table=tracks[0]["table"] if tracks else dict(jd_utc=times),
        limitations="ICRS tangent-plane association using image WCS. Allows one missing interior detection, at least three required. May miss accelerations, trails and saturated objects. RMS measures linearity only. No orbit or discovery inferred.",
    )
