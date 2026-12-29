"""Short-arc digital tracking. Trial distances are hypotheses, never orbit fits."""

import warnings

import numpy as np
from astropy import units as u
from astropy.coordinates import get_body_barycentric
from astropy.time import Time
from scipy.ndimage import gaussian_filter, maximum_filter

from . import track

ARCSEC = 180 / np.pi * 3600
LIMITATIONS = (
    "Geocentric parallax and constant tangential drift. A short arc cannot separate "
    "distance and orbital motion. Scores use empirical noise, without a trials correction. "
    "Blends, bad subtractions and stationary points can hide or imitate motion. "
    "Two withheld nights are a screen. Require another season and orbit review."
)


def reflex(origin, jd):
    """Negative Earth displacement in the ICRS east/north basis, in AU."""
    ra, dec = origin.ra.rad, origin.dec.rad
    axes = np.array(
        [
            [-np.sin(ra), np.cos(ra), 0],
            [-np.cos(ra) * np.sin(dec), -np.sin(ra) * np.sin(dec), np.cos(dec)],
        ]
    )
    earth = get_body_barycentric(
        "earth", Time(jd, format="jd", scale="utc"), ephemeris="builtin"
    ).xyz.to_value(u.au)
    return -(axes @ (earth - earth[:, :1])).T


def escape(distance):
    # Angular speed for a transverse solar escape velocity in arcsec/day.
    return 0.01720209895 * np.sqrt(2) * ARCSEC / distance**1.5


def grid(jd, parallax, matrix, low, high):
    """Sample inverse range and cross-track drift at about a pixel per arc.

    Over one week along-track orbital speed is largely degenerate with range.
    Extend the template bank by the permitted along-track motion at each end.
    """
    if not 60 <= low < high <= 5000:
        raise ValueError("Require 60 ≤ minimum < maximum ≤ 5000 AU")
    dt = jd - jd[0]
    scale = np.sqrt(abs(np.linalg.det(matrix)))
    norm = np.linalg.norm(parallax[-1])
    if norm * ARCSEC / low < 5 * scale:
        raise ValueError("Insufficient parallax baseline")
    along = parallax[-1] / norm
    normal = np.array([-along[1], along[0]])
    span = norm * ARCSEC
    start = max(4 * scale, span / high - escape(high) * dt[-1])
    end = span / low + escape(low) * dt[-1]
    for length in np.linspace(start, end, int(np.ceil((end - start) / scale)) + 1):
        dist = np.clip(span / length, low, high)
        drift = (length - span / dist) / dt[-1]
        free = np.sqrt(max(0, escape(dist) ** 2 - drift**2))
        steps = int(np.ceil(free * dt[-1] / (1.4 * scale)))
        for step in range(-steps, steps + 1):
            velocity = drift * along + normal * (step / max(1, steps)) * free
            xy = (parallax * ARCSEC / dist + dt[:, None] * velocity) @ matrix.T
            yield dist, velocity, xy


def prepare(items):
    if not 6 <= len(items) <= 10:
        raise ValueError("Use 6–10 nightly exposures")
    jd = np.array([item[0] for item in items])
    if not 4 <= np.ptp(jd) <= 15 or np.min(np.diff(jd)) < 0.55:
        raise ValueError("Need distinct nights over 4–15 days")
    _, img, w, _ = items[0]
    if not all(40 <= min(a.shape) and max(a.shape) <= 512 for _, a, _, _ in items):
        raise ValueError("Use small 40–512 pixel cutouts")
    if len({h.get("FILTER") for _, _, _, h in items}) > 1:
        raise ValueError("Use one band per arc")
    cy, cx = np.array(img.shape) // 2
    origin = w.pixel_to_world(cx, cy).icrs
    unit = w.pixel_to_world([cx + 1, cx], [cy, cy + 1]).icrs
    axes = np.array([k.arcsec for k in origin.spherical_offsets_to(unit)])
    scales = np.linalg.svd(axes, compute_uv=False)
    if scales.min() < 0.5 or scales.max() > 2:
        raise ValueError("Expected 0.5–2 arcsec per pixel")
    cube = []
    for image, (_, _, _, header) in zip(track.aligned(items), items):
        image[image >= header.get("SATURATE", np.inf)] = np.nan
        image = (image - np.nanmedian(image)) * 10 ** (
            0.4 * (26 - header.get("MAGZP", 26))
        )
        if np.isfinite(image).mean() < 0.65:
            raise ValueError("Not enough shared sky")
        cube.append(image)
    return jd, w, reflex(origin, jd), np.linalg.inv(axes), np.asarray(cube, dtype="f4")


def dispersion(image):
    noise = 1.4826 * np.nanmedian(abs(image - np.nanmedian(image)))
    if not np.isfinite(noise) or noise <= 0:
        raise ValueError("No usable background dispersion")
    return noise


def scores(cube):
    # Freeze the stellar template and masks before touching either test date.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        reference = np.nanmedian(cube[:-2], axis=0)
    bright = maximum_filter(
        np.nan_to_num(reference) > 12 * dispersion(reference), size=3
    )
    layers = []
    for image in cube:
        bad = maximum_filter(~np.isfinite(image - reference), size=7) | bright
        bad[:4] = bad[-4:] = bad[:, :4] = bad[:, -4:] = True
        layer = gaussian_filter(np.nan_to_num(image - reference), 1.15)
        layer[bad] = np.nan
        layers.append((layer - np.nanmedian(layer)) / dispersion(layer))
    return np.array(layers)


def stack(layers, bank, sign, guard, rejected=None):
    """Search training data only, including independent searches with reversed reflex."""
    train = layers[:-2]
    h, w = train.shape[1:]
    # Soft saturation retains a gradient for bright injections. Hard clipping
    # tied many neighboring routes and biased the withheld prediction.
    clipped = 10 * np.tanh(train / 10)
    found = []
    footprint = np.zeros((h, w), bool)
    trials = 0
    for i, (_, _, xy) in enumerate(bank):
        if i % 64 == 0:
            guard()
        delta = sign * np.rint(xy).astype(int)
        if np.any(np.ptp(delta, axis=0) >= [w, h]):
            continue
        # Exclude out-of-frame positions on the prediction dates geometrically.
        x0, y0 = -delta.min(axis=0)
        x1, y1 = [w, h] - delta.max(axis=0)
        total = np.zeros((y1 - y0, x1 - x0), dtype="f4")
        for frame, (x, y) in zip(clipped, delta):
            total += frame[y0 + y : y1 + y, x0 + x : x1 + x]
        footprint[y0:y1, x0:x1] |= np.isfinite(total)
        trials += 1
        iy, ix = np.where(total >= 6.5 * np.sqrt(len(train)))
        if not len(iy):
            continue
        best = np.argsort(-total[iy, ix])[:30]
        for j in best:
            xs, ys = (delta + [ix[j] + x0, iy[j] + y0]).T
            z = train[np.arange(len(train)), ys[:-2], xs[:-2]]
            if np.sum(z >= 2) < max(3, len(train) - 1) or z.min() < -1:
                continue
            found.append((float(total[iy[j], ix[j]] / np.sqrt(len(train))), i, xs, ys))
    # One frozen prediction per source. Never optimize a fit on its test dates.
    chosen = []
    for score, i, xs, ys in sorted(found, key=lambda f: -f[0]):
        if any(
            np.median(np.hypot(xs[:-2] - p[2][:-2], ys[:-2] - p[3][:-2])) < 4
            for p in chosen
        ):
            continue
        chosen.append((score, i, xs, ys))
        if len(chosen) >= 40:
            break
    passed = []
    for score, i, xs, ys in chosen:
        z = layers[np.arange(len(layers)), ys, xs]
        if np.all(z[-2:] >= 3) and sum(z[-2:].clip(max=6)) >= 7:
            passed.append((score, i, xs, ys, z))
        elif rejected is not None:
            rejected.append((score, i, xs, ys, z))
    return passed, dict(
        trials=trials,
        proposals=len(chosen),
        passed=len(passed),
        searchable_pixels=int(footprint.sum()),
        proposal_limit=len(chosen) == 40,
    )


def describe(hit, bank, jd, w, layer):
    score, i, x, y, z = hit
    dist, v, _ = bank[i]
    sky = w.pixel_to_world(x, y).icrs
    observations = []
    for k, (a, b) in enumerate(zip(x, y)):
        stamp = np.pad(layer[k], 4, constant_values=np.nan)[b : b + 9, a : a + 9]
        observations.append(
            dict(
                jd_utc=jd[k],
                ra_deg=sky.ra.deg[k],
                dec_deg=sky.dec.deg[k],
                column_pixel=int(a),
                row_pixel=int(b),
                score=float(z[k]) if np.isfinite(z[k]) else None,
                held=k >= len(jd) - 2,
                stamp=np.nan_to_num(stamp).clip(-9, 9).round(1),
            )
        )
    return dict(
        trial_au=float(dist),
        drift_arcsec_day=v,
        train_score=score,
        test_score=float(min(z[-2:])) if np.isfinite(z[-2:]).all() else None,
        observations=observations,
    )


def search(paths, low=200, high=1000, *, guard=lambda: None, calibrate=False):
    return analyze(prepare(track.frames(paths)), low, high, guard, calibrate)


def analyze(inputs, low, high, guard, calibrate):
    jd, w, parallax, matrix, cube = inputs
    bank = []
    for entry in grid(jd, parallax, matrix, low, high):
        if len(bank) >= 4500:
            raise ValueError("Split this distance interval into smaller jobs")
        bank.append(entry)
    layer = scores(cube)
    rejected = []
    hits, positive = stack(layer, bank, 1, guard, rejected)
    _, control = stack(layer, bank, -1, guard)
    if not positive["searchable_pixels"]:
        raise ValueError("No testable paths in this field")
    area = 1 / abs(np.linalg.det(matrix)) / 3600**2
    result = dict(
        jd_utc=jd,
        nights=len(jd),
        distance_au=[low, high],
        training=len(jd) - 2,
        field_deg2=area * cube[0].size,
        searchable_deg2=positive["searchable_pixels"] * area,
        forward=positive,
        reverse=control,
        tracks=[describe(hit, bank, jd, w, layer) for hit in hits],
        rejected=[describe(hit, bank, jd, w, layer) for hit in rejected[:5]],
        limitations=LIMITATIONS,
    )
    if calibrate:
        result["injections"] = inject(inputs, bank, guard)
    return result


def inject(inputs, bank, guard):
    """Blind recovery count on a copy, with fractional positions and off-grid ranges."""
    jd, w, parallax, matrix, cube = inputs
    rng = np.random.default_rng(914)
    height, width = cube.shape[1:]
    sample = cube.copy()
    y, x = np.indices((height, width))
    targets = []
    strengths = [2.5, 4, 6]
    noise = [dispersion(frame) for frame in cube]
    for i in range(18):
        dist = rng.uniform(min(t[0] for t in bank), max(t[0] for t in bank))
        theta = rng.uniform(0, 2 * np.pi)
        v = escape(dist) * 0.6 * np.array([np.sin(theta), np.cos(theta)])
        path = (parallax * ARCSEC / dist + (jd - jd[0])[:, None] * v) @ matrix.T
        left, right = 9 - path.min(axis=0), [width - 9, height - 9] - path.max(axis=0)
        if np.any(right <= left):
            continue
        for _ in range(30):
            coords = path + rng.uniform(left, right)
            if all(
                np.min(np.linalg.norm(coords - prev, axis=1)) > 10
                for prev, _, _ in targets
            ):
                break
        else:
            continue
        strength = strengths[i % 3]
        targets.append((coords, dist, strength))
        for k, (px, py) in enumerate(coords):
            sample[k] += (
                strength
                * noise[k]
                * np.exp(-((x - px) ** 2 + (y - py) ** 2) / (2 * 1.15**2))
            )
    hits, _ = stack(scores(sample), bank, 1, guard)
    return [
        dict(
            trial_au=float(dist),
            peak_over_pixel_noise=strength,
            recovered=any(
                np.max(np.linalg.norm(coords - np.c_[xs, ys], axis=1)) <= 2.5
                for _, _, xs, ys, _ in hits
            ),
        )
        for coords, dist, strength in targets
    ]


def link(first, second, low=200, high=1000):
    """Screen two independently detected arcs, withholding the second arc's last two dates."""
    from astropy.coordinates import SkyCoord

    a, b = first["observations"], second["observations"]
    if len(a) < 6 or len(b) < 6 or b[0]["jd_utc"] - a[-1]["jd_utc"] < 90:
        raise ValueError("Need two ordered seasons at least 90 days apart")
    rows = a + b
    jd = np.array([r["jd_utc"] for r in rows])
    if np.any(np.diff(jd) <= 0) or np.ptp(jd) > 1100:
        raise ValueError("Use distinct dates spanning at most three years")
    sky = SkyCoord(
        [r["ra_deg"] for r in rows], [r["dec_deg"] for r in rows], unit="deg"
    )
    east, north = sky[0].spherical_offsets_to(sky)
    pos = np.column_stack([east.arcsec, north.arcsec])
    dt = jd - jd[0]
    design = np.zeros((len(rows), 2, 5))
    design[:, :, :2] = np.eye(2)
    design[:, :, 2:4] = dt[:, None, None] * np.eye(2)
    design[:, :, 4] = reflex(sky[0], jd) * ARCSEC
    fit, _, rank, _ = np.linalg.lstsq(
        design[:-2].reshape(-1, 5), pos[:-2].ravel(), rcond=None
    )
    residual = np.linalg.norm(design @ fit - pos, axis=1)
    dist = float(1 / fit[4]) if fit[4] > 0 else None
    return dict(
        consistent=bool(
            rank == 5
            and dist
            and low <= dist <= high
            and np.linalg.norm(fit[2:4]) <= escape(dist)
            and residual[:-2].max() <= 2.5
            and residual[-2:].max() <= 2.5
        ),
        trial_au=dist,
        drift_arcsec_day=fit[2:4],
        residual_arcsec=residual,
        limitations="First-order tangent-plane check on preselected arcs. Both seasons are selected, so new observations are still required.",
    )
