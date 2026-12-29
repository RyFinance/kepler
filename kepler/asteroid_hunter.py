"""Short-arc digital astrometry. Detection has no access to target ephemerides."""

import base64
import itertools

import numpy as np
from astropy import units as u
from scipy.ndimage import convolve, gaussian_filter, maximum_filter
from scipy.spatial import cKDTree
from scipy.stats import median_abs_deviation

from . import track

VERSION = 1
RADIUS = 1.35  # arcsec, association gate, not a formal uncertainty
MAX_PEAKS = 120


def _filters(image):
    yield gaussian_filter(image, 1.05)
    # Eight-pixel streaks at four position angles. Smooth across the trail.
    for angle in np.arange(4) * np.pi / 4:
        y, x = np.mgrid[-5:6, -5:6]
        a = x * np.cos(angle) + y * np.sin(angle)
        b = y * np.cos(angle) - x * np.sin(angle)
        kernel = np.exp(-0.5 * (b**2 + np.maximum(abs(a) - 3.5, 0) ** 2))
        yield convolve(image, kernel / kernel.sum())


def _peaks(frame, origin):
    _, image, wcs, header = frame
    bg = np.nanmedian(image)
    residual = np.where(np.isfinite(image), image - bg, 0)
    scores = []
    for filtered in _filters(residual):
        noise = median_abs_deviation(filtered.ravel(), scale="normal")
        if not noise > 0:
            raise ValueError("No measurable background dispersion")
        scores.append((filtered - np.median(filtered)) / noise)
    best = np.max(scores, axis=0)
    yy, xx = np.where((best == maximum_filter(best, 7)) & (best >= 4.8))
    points = []
    for index in np.argsort(-best[yy, xx])[:MAX_PEAKS]:
        y, x = int(yy[index]), int(xx[index])
        streak = best[y, x] > scores[0][y, x] * 1.12
        r = 5 if streak else 3
        if min(x, y, image.shape[0] - 1 - y, image.shape[1] - 1 - x) < r + 1:
            continue
        patch = image[y - r : y + r + 1, x - r : x + r + 1]
        if not np.isfinite(patch).all() or patch.max() >= header.get(
            "SATURATE", np.inf
        ):
            continue
        weight = (patch - bg).clip(0)
        if weight.sum() < 2.3 * weight.max() or weight.max() == 0:
            continue
        j, i = np.mgrid[-r : r + 1, -r : r + 1]
        dx, dy = [(z * weight).sum() / weight.sum() for z in (i, j)]
        if np.hypot(dx, dy) <= 1.6:
            points.append((x + dx, y + dy, best[y, x], float(streak)))
    if not points:
        return np.empty((0, 4))
    points = np.array(points)
    sky = wcs.pixel_to_world(*points[:, :2].T).icrs
    points[:, :2] = np.column_stack(
        [v.arcsec for v in origin.spherical_offsets_to(sky)]
    )
    return points[np.isfinite(points).all(axis=1)]


def _mobile(peaks, hours):
    trees = [cKDTree(p[:, :2]) for p in peaks]
    # Never use the withheld image as a veto. Closely spaced visits can
    # coincide for slow movers, so require a substantial time separation.
    for i, p in enumerate(peaks):
        static = np.zeros(len(p), bool)
        for j, tree in enumerate(trees):
            if abs(hours[i] - hours[j]) >= 0.4 * np.ptp(hours):
                static |= tree.query(p[:, :2])[0] < 1.2
        yield p[~static]


def _link(peaks, hours):
    """Seed with widely separated pairs. Allow a gap at either end or inside."""
    trees = [cKDTree(p[:, :2]) for p in peaks]
    n = len(peaks)
    hypotheses = {}
    for i, j in ((0, n - 1), (1, n - 1), (0, n - 2)):
        if j - i < 2 or not len(peaks[i]) or not len(peaks[j]):
            continue
        x, y = np.array(
            list(itertools.product(peaks[i][:, :2], peaks[j][:, :2]))
        ).transpose(1, 0, 2)
        displacement = np.linalg.norm(y - x, axis=1)
        ok = (displacement >= 5) & (displacement <= 1800 * (hours[j] - hours[i]))
        velocity = (y[ok] - x[ok]) / (hours[j] - hours[i])
        ids = np.array(
            [
                tree.query(
                    x[ok] + velocity * (t - hours[i]), distance_upper_bound=RADIUS
                )[1]
                for tree, t in zip(trees, hours)
            ]
        ).T
        for row in ids[
            (ids < np.array(list(map(len, peaks)))).sum(axis=1) >= max(3, n - 1)
        ]:
            links = tuple((k, int(v)) for k, v in enumerate(row) if v < len(peaks[k]))
            if links in hypotheses:
                continue
            data = np.array([peaks[k][v] for k, v in links])
            times = hours[[k for k, _ in links]]
            rate, offset = np.polyfit(times, data[:, :2], 1)
            res = np.linalg.norm(data[:, :2] - offset - rate * times[:, None], axis=1)
            rms = float(np.sqrt(np.mean(res**2)))
            if rms <= 0.7 and max(res) <= RADIUS and max(data[:, 2]) >= 6:
                hypotheses[links] = (rms, rate, offset)
    used = set()
    for links in sorted(hypotheses, key=lambda z: (-len(z), hypotheses[z][0])):
        if used.intersection(links):
            continue
        used.update(links)
        yield {i: peaks[i][j] for i, j in links}, hypotheses[links]


def _sky(origin, xy):
    coord = origin.spherical_offsets_by(*(xy * u.arcsec))
    return dict(ra_deg=float(coord.ra.deg), dec_deg=float(coord.dec.deg))


def _stamp(frame, sky):
    """Compact 25-pixel review image, north/east orientation follows the detector."""
    from astropy.coordinates import SkyCoord

    _, img, w, h = frame
    px, py = w.world_to_pixel(
        SkyCoord(**dict(ra=sky["ra_deg"], dec=sky["dec_deg"], unit="deg"))
    )
    x, y = round(float(px)), round(float(py))
    if min(x, y, img.shape[1] - 1 - x, img.shape[0] - 1 - y) < 12:
        return {"quality": "edge"}
    patch = img[y - 12 : y + 13, x - 12 : x + 13]
    bg = np.nanmedian(patch)
    scale = max(1.0, np.nanmedian(abs(patch - bg)) * 1.4826)
    thumb = (
        np.nan_to_num(40 + 65 * np.arcsinh((patch - bg) / scale / 2))
        .clip(0, 255)
        .astype("uint8")
    )
    quality = (
        "saturated"
        if np.nanmax(patch[8:17, 8:17]) >= h.get("SATURATE", np.inf)
        else "usable"
    )
    return dict(quality=quality, stamp=base64.b64encode(thumb.tobytes()).decode())


def search(items):
    if not 3 <= len(items) <= 8 or any(max(f[1].shape) > 512 for f in items):
        raise ValueError("Need 3–8 cutouts up to 512 pixels per side")
    jd = np.array([t for t, *_ in items])
    hours = (jd - jd[0]) * 24
    if np.any(np.diff(hours) <= 0) or not 0.08 <= hours[-1] <= 12:
        raise ValueError("Require distinct midpoints spanning 4.8 minutes to 12 hours")
    origin = items[0][2].pixel_to_world(*(np.array(items[0][1].shape[::-1]) / 2)).icrs
    peaks = [_peaks(f, origin) for f in items]
    n = len(items) - int(len(items) >= 5)
    training = list(_mobile(peaks[:n], hours[:n]))
    tracks = []
    for links, (rms, rate, offset) in _link(training, hours[:n]):
        if n < len(items):
            # Freeze the fit before looking in the last exposure.
            distance, k = cKDTree(peaks[n][:, :2]).query(offset + rate * hours[n])
            if distance <= RADIUS:
                links[n] = peaks[n][k]
        obs = []
        for i, t in enumerate(hours):
            predicted = offset + rate * t
            sky = _sky(origin, predicted)
            row = dict(
                frame=i + 1,
                jd_utc=jd[i],
                prediction=sky,
                held_out=i == n,
                detected=i in links,
                **_stamp(items[i], sky),
            )
            if i in links:
                p = links[i]
                row.update(
                    **_sky(origin, p[:2]),
                    residual_arcsec=float(np.linalg.norm(p[:2] - predicted)),
                    filter_snr=float(p[2]),
                    trail_filter=bool(p[3]),
                )
            obs.append(row)
        tested = n < len(items)
        validation = ("recovered" if n in links else "miss") if tested else "untested"
        times = hours[[i for i in links if i < n]]
        sigma = max(0.3, rms)
        speed = float(np.linalg.norm(rate))
        lead = min(0.5, np.ptp(times) / 2, 60 / speed)
        t = hours[-1] + lead
        error = sigma * np.sqrt(
            1
            + 1 / len(times)
            + (t - times.mean()) ** 2 / np.sum((times - times.mean()) ** 2)
        )
        score = (
            10 * len(links)
            + {"recovered": 20, "miss": -15, "untested": 0}[validation]
            - 10 * rms
        )
        tracks.append(
            dict(
                observations=obs,
                rate_arcsec_h=rate,
                speed_arcsec_h=speed,
                rms_arcsec=rms,
                validation=validation,
                rank=round(score, 2),
                recovery=dict(
                    jd_utc=jd[0] + t / 24,
                    **_sky(origin, offset + rate * t),
                    linear_sigma_arcsec=float(error),
                ),
                classification="catalogue pending",
            )
        )
    tracks.sort(key=lambda r: -r["rank"])
    return dict(
        version=VERSION,
        midpoints=jd,
        peaks=list(map(len, peaks)),
        mobile=list(map(len, training)),
        withheld=len(items) > n,
        tracks=tracks[:12],
        total_tracks=len(tracks),
    )


def cached(key="hecuba"):
    from . import store as s
    from .approaches import compare, ephemeris

    ds = s.cached_dataset(key)
    if not ds:
        raise ValueError("No cached image dataset")
    images = [f for f in ds["files"] if f["role"] == "image"]
    items = track.frames([s.blob(f) for f in images])
    result = search(items)
    result.update(dataset=ds["id"], sources=ds["files"])
    if ds["key"] == "hecuba":
        if any(h.get("TELESCOP") != "Palomar 48-inch" for _, _, _, h in items):
            raise ValueError("Expected Palomar observations")
        ref = next(f for f in ds["files"] if f["role"] == "ephemeris")
        data = ephemeris(s.blob(ref).read_bytes(), result["midpoints"])
        result["forced"] = forced_photometry(items, data)
        for candidate in result["tracks"]:
            compare(candidate, data)
    return result


def calibrate():
    """Inject synthetic point sources into copies of real, unmodified ZTF images."""
    from astropy.coordinates import SkyCoord

    from . import approaches
    from . import store as s

    ds = s.cached_dataset("hecuba")
    if not ds:
        raise ValueError("Cache the Hecuba reference sequence first")
    files = [f for f in ds["files"] if f["role"] == "image"]
    items = track.frames([s.blob(f) for f in files])
    origin = items[0][2].pixel_to_world(133, 133).icrs
    # Same paths for all strengths, separated from the central known target.
    rows = []
    for amplitude in (0, 2, 4, 8):
        approaches.guard()
        paths = []
        copies = []
        for i, (jd, a, w, h) in enumerate(items):
            im = a.copy()
            scale = median_abs_deviation(im.ravel(), scale="normal", nan_policy="omit")
            times = (jd - items[0][0]) * 24
            y, x = np.indices(im.shape)
            paths.append([])
            for k in range(6):
                east = (-85 if k % 2 == 0 else 85) + (
                    1 if k % 2 == 0 else -1
                ) * times * (16 + k * 3)
                north = [-85, -57, -30, 35, 60, 85][k] + 2 * times
                sky = origin.spherical_offsets_by(east * u.arcsec, north * u.arcsec)
                paths[-1].append(sky)
                px, py = w.world_to_pixel(sky)
                if not (i == 1 and k % 2 == 1):
                    im += (
                        amplitude * scale * np.exp(-((x - px) ** 2 + (y - py) ** 2) / 2)
                    )
            copies.append((jd, im, w, h))
        result = search(copies)
        hits = []
        for k in range(6):
            for t in result["tracks"]:
                if t["validation"] != "recovered":
                    continue
                errors = [
                    SkyCoord(o["ra_deg"], o["dec_deg"], unit="deg")
                    .separation(paths[i][k])
                    .arcsec
                    for i, o in enumerate(t["observations"])
                    if o["detected"]
                ]
                if max(errors) < RADIUS:
                    hits.append(k)
                    break
        rows.append(
            dict(peak_sky_sigma=amplitude, held_out_recoveries=len(hits), paths=hits)
        )
    return dict(
        dataset=ds["id"],
        sources=files,
        version=VERSION,
        trials_per_level=6,
        levels=rows,
        interpretation="Fixed artificial 1-pixel sigma PSFs, three gapped paths. Zero is the unmodified control. Not a survey completeness estimate.",
    )


def benchmark(key):
    """Compare the two-body fit with an independently generated Horizons reference."""
    from . import approaches, solar_orbit

    times = [
        2458511.88 + day + offset for day in (0, 3, 8, 11, 14) for offset in (0, 0.06)
    ]
    ref = approaches.horizons(key, times)
    return dict(
        reference=ref,
        fit=solar_orbit.solve(ref["positions"]),
        interpretation="Model comparison only. All input positions are calculated by JPL, not measured.",
    )


def forced_photometry(items, reference):
    """Matched flux at a fixed ephemeris and 32 displaced control positions."""
    rows = []
    for frame, pos in zip(items, reference["positions"], strict=True):
        jd, image, w, h = frame
        if abs(jd - pos["jd_utc"]) > 1e-7:
            raise ValueError("Forced measurement time mismatch")
        px, py = w.world_to_pixel_values(pos["ra_deg"], pos["dec_deg"])
        width = np.clip(float(h.get("SEEING", 2.5)) / 2.355, 0.8, 2)

        def measure(x, y):
            i, j = round(float(x)), round(float(y))
            if min(i, j, image.shape[1] - i - 1, image.shape[0] - j - 1) < 8:
                return np.nan
            box = image[j - 8 : j + 9, i - 8 : i + 9]
            yy, xx = np.mgrid[-8:9, -8:9]
            dist2 = (xx + i - x) ** 2 + (yy + j - y) ** 2
            if not np.isfinite(box).all() or np.any(
                box[dist2 < 25] >= h.get("SATURATE", np.inf)
            ):
                return np.nan
            bg = np.median(box[(dist2 >= 36) & (dist2 <= 64)])
            psf = np.exp(-dist2 / (2 * width**2))
            psf /= psf.sum()
            return np.sum((box - bg) * psf) / np.sum(psf**2)

        control = np.array(
            [
                measure(px + r * np.cos(angle), py + r * np.sin(angle))
                for r in (24, 42)
                for angle in np.arange(16) * np.pi / 8
            ]
        )
        control = control[np.isfinite(control)]
        signal = measure(px, py)
        row = dict(jd_utc=jd, controls=len(control), **_stamp(frame, pos))
        if len(control) >= 20 and np.isfinite(signal):
            noise = median_abs_deviation(control, scale="normal")
            if noise > 0:
                flux = signal - np.median(control)
                row.update(
                    flux_counts=flux,
                    control_mad_sigma=noise,
                    contrast=flux / noise,
                    controls_as_bright=int(np.sum(control >= signal)),
                )
        rows.append(row)
    return dict(
        rows=rows,
        interpretation="Forced measurements at JPL positions. Local control contrast is not detection significance or an identification.",
    )
