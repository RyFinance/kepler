"""Dense relative DAMIT photometry. Body-to-ecliptic convention follows DAMIT."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import trimesh
from astropy.timeseries import LombScargle
from scipy.optimize import least_squares
from scipy.signal import find_peaks
from scipy.spatial import ConvexHull
from scipy.spatial.transform import Rotation

TAU = 2 * np.pi


def unit(v):
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


@dataclass
class Curves:
    a: np.ndarray
    g: np.ndarray
    epoch: float

    def __post_init__(self):
        self.t = self.a[:, 0] - self.epoch
        self.sun = unit(self.a[:, 2:5])
        self.eye = unit(self.a[:, 5:8])
        self.n = np.bincount(self.g)
        self.y = self.norm(self.a[:, 1])
        self.w = np.sqrt(1 / self.n[self.g])

    def mean(self, x):
        return np.bincount(self.g, x)[self.g] / self.n[self.g]

    def norm(self, x):
        return x / self.mean(x)

    def subset(self, groups, cap=None):
        rows = []
        for i in groups:
            ids = np.where(self.g == i)[0]
            ids = ids[np.argsort(self.t[ids])]
            rows.append(
                ids
                if not cap or len(ids) <= cap
                else ids[np.linspace(0, len(ids) - 1, cap).astype(int)]
            )
        return Curves(
            self.a[np.concatenate(rows)],
            np.repeat(np.arange(len(rows)), list(map(len, rows))),
            self.epoch,
        )


def read(path):
    f = iter(Path(path).read_text().strip().splitlines())
    rows = []
    dropped = []
    for i in range(int(next(f))):
        n, cal = map(int, next(f).split())
        a = np.array([next(f).split() for _ in range(n)], float)
        if (
            a.shape != (n, 8)
            or not np.isfinite(a).all()
            or (a[:, 1] <= 0).any()
            or any((np.linalg.norm(a[:, s : s + 3], axis=1) == 0).any() for s in [2, 5])
        ):
            raise ValueError(f"Invalid DAMIT curve {i + 1}")
        if cal != 0 or n < 10 or np.ptp(a[:, 0]) > 1 or np.ptp(a[:, 0]) < 0.02:
            dropped.append(i + 1)
            continue
        rows.append(a)
    if next(f, None) is not None:
        raise ValueError("Trailing DAMIT records")
    if len(rows) < 5:
        raise ValueError(
            "Require ≥5 dense relative curves, each 10+ points spanning 0.02–1 day"
        )
    a = np.vstack(rows)
    return Curves(
        a,
        np.repeat(np.arange(len(rows)), list(map(len, rows))),
        np.floor(np.min(a[:, 0])),
    ), dropped


def basis(longitude, b):
    return Rotation.from_euler("ZY", [longitude, np.pi / 2 - b]).as_matrix()


def body(v, r, phase):
    x, y, z = (v @ r).T
    c, s = np.cos(phase), np.sin(phase)
    return np.column_stack((c * x + s * y, c * y - s * x, z))


def periods(d, low=2.0, high=24.0):
    span = np.ptp(d.t)
    if not 1 <= low < high <= 500 or span < 1:
        raise ValueError("Need 1–500 h period bounds and at least one day of data")
    # Per-night DC removal for screening only. Each night carries equal total weight.
    ls = LombScargle(d.t, d.y - 1, dy=1 / d.w)
    step = 1 / (7 * span)
    if (48 / low - 24 / high) / step > 10000000:
        raise ValueError("Narrow period range")
    f = np.arange(24 / high, 48 / low, step)
    power = np.concatenate(
        [
            ls.power(z, method="fast", assume_regular_frequency=True)
            if len(z) > 3
            else ls.power(z, method="cython")
            for z in np.array_split(f, 1 + len(f) // 180000)
        ]
    )
    peaks = find_peaks(power, distance=5)[0]
    peaks = peaks[np.argsort(-power[peaks])[:80]]
    out = []
    for j in peaks:
        for harmonic in [2, 1]:
            p = 24 * harmonic / f[j]
            if low <= p <= high:
                phase = (d.t * 24 / p) % 1
                X = np.column_stack(
                    [
                        fn(TAU * k * phase)
                        for k in range(1, 4)
                        for fn in [np.cos, np.sin]
                    ]
                )
                X -= np.column_stack([d.mean(col) for col in X.T])
                co = np.linalg.lstsq(X * d.w[:, None], (d.y - 1) * d.w, rcond=None)[0]
                bins = np.minimum((phase * 20).astype(int), 19)
                avg = np.bincount(bins, d.y)[bins] / np.bincount(bins)[bins]
                out.append(
                    dict(
                        hours=p,
                        harmonic=harmonic,
                        power=power[j],
                        fourier_rms=np.sqrt(np.mean((d.y - 1 - X @ co) ** 2)),
                        pdm=np.mean((d.y - avg) ** 2) / np.var(d.y),
                        coverage=len(np.unique(bins)) / 20,
                        daily_alias_hours=[
                            24 * harmonic / k for k in (f[j] - 1, f[j] + 1) if k > 0
                        ],
                        resolution_h=p * p * step * 7 / (24 * harmonic),
                    )
                )
    if not out:
        raise ValueError("No frequency maxima in interval")
    return out


def seeds(d, candidates, count, bounds):
    # At opposition, an ellipsoid's squared projected area has a second harmonic.
    # Rank frequency/pole combinations with a linearized two-quadrature model.
    span = np.ptp(d.t)
    centers = []
    for c in candidates:
        f = 24 / c["hours"]
        if all(abs(f - a) > 0.014 for a in centers):
            centers.append(f)
        if len(centers) == 6:
            break
    width = min(max(0.006, 6 / span), 0.08, 200 / span)
    freq = np.unique(
        np.concatenate(
            [np.arange(f - width, f + width, 1 / (12 * span)) for f in centers]
            + [[24 / c["hours"] for c in candidates]]
        )
    )
    freq = freq[(freq >= bounds[0]) & (freq <= bounds[1])]
    v = unit(d.eye + d.sun)
    w = d.w**2
    y = (d.y - 1) * w
    # Factor the direction-dependent projection into six symmetric products.
    i, j = np.triu_indices(3)
    tensor = v[:, i] * v[:, j] * np.where(i == j, 1, 2) * y[:, None]
    FT = np.concatenate(
        [
            np.exp(2j * TAU * fs[:, None] * d.t) @ tensor
            for fs in np.array_split(freq, 1 + len(freq) // 256)
        ]
    )
    out = []
    for b in np.radians([-72, -36, 0, 36, 72]):
        for longitude in np.arange(8) * np.pi / 4:
            r = basis(longitude, b)
            h = r[:, 0] - 1j * r[:, 1]
            corr = -(FT @ (h[i] * h[j]))
            peaks = find_peaks(np.abs(corr))[0]
            for idx in peaks[np.argsort(-np.abs(corr[peaks]))[:8]]:
                phase = -np.angle(corr[idx]) / 2
                q = -(np.exp(2j * (TAU * freq[idx] * d.t + phase)) * (v @ h) ** 2).real
                q -= d.mean(q)
                score = np.dot(q, y) / np.sqrt(np.dot(q * q, w) + 1e-12)
                out.append((score, freq[idx], longitude, b, phase))
    chosen = []
    for s in sorted(out, reverse=True):
        if all(
            abs(s[1] - a[1]) * np.ptp(d.t) > 0.25
            or np.dot(basis(*s[2:4])[:, 2], basis(*a[2:4])[:, 2]) < 0.78
            for a in chosen
        ):
            chosen.append(s)
            if len(chosen) >= count:
                break
    return chosen


def surface(x, level=2):
    sphere = trimesh.creation.icosphere(subdivisions=level)
    v = np.asarray(sphere.vertices)
    if len(x) > 6:
        a, b, c = v.T
        terms = np.array(
            [
                a * (a * a - 3 * b * b),
                b * (3 * a * a - b * b),
                c * (a * a - b * b),
                2 * a * b * c,
                8 * a * a * b * b - 1,
                c * (5 * c * c - 3) / 2,
            ]
        )
        v = v * np.exp(x[6:] @ terms)[:, None]
        hull = ConvexHull(v)
        faces = hull.simplices.copy()
        tri = v[faces]
        flip = (
            np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
            * hull.equations[:, :3]
        ).sum(1) < 0
        faces[flip] = faces[flip, ::-1]
    else:
        faces = sphere.faces
    mesh = trimesh.Trimesh(v * [x[0], 1, x[1]], faces, process=False)
    mesh.remove_unreferenced_vertices()
    return mesh


def flux(s, e, normals, area, lambert=0.1):
    from ._facets import integrate

    return np.frombuffer(
        integrate(
            *(np.ascontiguousarray(a, dtype="d") for a in (s, e, normals, area)),
            float(lambert),
        ),
        dtype="d",
    )


def predict(d, x, level=2, lambert=0.1):
    r = basis(*x[2:4])
    phase = x[4] + TAU * x[5] * d.t
    if level == 0:
        v = body(unit(d.eye + d.sun), r, phase)
        raw = np.linalg.norm(v / [x[0], 1, x[1]], axis=1)
    else:
        mesh = surface(x, level)
        raw = flux(
            body(d.sun, r, phase),
            body(d.eye, r, phase),
            mesh.face_normals,
            mesh.area_faces,
            lambert,
        )
    return d.norm(raw)


def refine(d, x0, level=2, reg=0.08, lambert=0.1, limits=(0.0, 24.0)):
    span = np.ptp(d.t)
    freq = x0[5]

    def decode(z):
        x = z.copy()
        x[5] = freq + z[5] / span
        return x

    def fun(z):
        x = decode(z)
        return np.r_[
            (predict(d, x, level, lambert) - d.y) * d.w, x[6:] * reg * np.sqrt(len(d.n))
        ]

    z = x0.copy()
    z[5] = 0
    extra = len(z) - 6
    fit = least_squares(
        fun,
        z,
        bounds=(
            [
                1,
                0.35,
                -np.inf,
                -np.pi / 2,
                -np.inf,
                max(-0.4, (limits[0] - freq) * span),
            ]
            + [-0.095] * extra,
            [3, 1, np.inf, np.pi / 2, np.inf, min(0.4, (limits[1] - freq) * span)]
            + [0.095] * extra,
        ),
        ftol=1e-7,
        max_nfev=40,
    )
    return decode(fit.x), np.sqrt(2 * fit.cost / len(d.n)), fit.status


def solve(
    d,
    starts=12,
    boot=8,
    seed=42,
    convex=False,
    low=2.0,
    high=24.0,
    lambert=0.1,
    reg=0.08,
):
    if (
        not 1 <= starts <= 64
        or not 0 <= boot <= 200
        or not 0 <= lambert <= 1
        or reg < 0
    ):
        raise ValueError("Invalid solver budget or scattering parameters")
    hold = np.arange(len(d.n)) % 5 == 4
    groups = np.where(~hold)[0]
    train = d.subset(groups, 32)
    candidates = periods(train, low, high)
    limits = (24 / high, 24 / low)
    init = seeds(train, candidates, starts, limits)
    if not init:
        raise ValueError("Insufficient frequency coverage to initialize inversion")

    def first(s):
        return refine(train, np.array([1.35, 0.8, *s[2:], s[1]]), 0, limits=limits)

    with ThreadPoolExecutor(2) as pool:
        rough = sorted(pool.map(first, init), key=lambda r: r[1])

        def fine(r):
            return refine(train, r[0], lambert=lambert, limits=limits)

        fits = sorted(pool.map(fine, rough[:4]), key=lambda r: r[1])
        x = fits[0][0]
        if convex:
            fits.insert(
                0,
                refine(
                    train,
                    np.r_[x, np.zeros(6)],
                    reg=reg,
                    lambert=lambert,
                    limits=limits,
                ),
            )
            x = fits[0][0]
        rng = np.random.default_rng(seed)

        def resample(g):
            return refine(d.subset(g, 24), x, reg=reg, lambert=lambert, limits=limits)

        samples = list(
            pool.map(resample, [rng.choice(groups, len(groups)) for _ in range(boot)])
        )
    mesh = surface(x)
    if not (mesh.is_volume and mesh.is_convex and np.all(mesh.area_faces > 0)):
        raise ValueError("Invalid fitted hull")

    def record(r):
        a, cost, status = r
        return dict(
            parameters=a,
            period_h=24 / a[5],
            pole_deg=[np.degrees(a[2]) % 360, np.degrees(a[3])],
            objective=cost,
            status=status,
        )

    pred = predict(d, x, lambert=lambert)
    res = d.y - pred

    def rms(k):
        return np.sqrt(np.mean(res[hold[d.g] == k] ** 2))

    return dict(
        **record(fits[0]),
        model="Convex hull" if convex else "Triaxial ellipsoid",
        epoch_jd=d.epoch,
        periods=candidates,
        alternatives=list(map(record, fits)),
        initial_fits=list(map(record, rough)),
        bootstrap=list(map(record, samples)),
        train_rms=rms(False),
        held_rms=rms(True),
        constant_held_rms=np.sqrt(np.mean((d.y[hold[d.g]] - 1) ** 2)),
        curves=len(d.n),
        points=len(d.t),
        facets=len(mesh.faces),
        table=dict(
            jd=d.a[:, 0],
            group=d.g + 1,
            held=hold[d.g].astype(int),
            observed=d.y,
            predicted=pred,
            residual=res,
            phase=(d.t * x[5] + x[4] / TAU) % 1,
            sun_x=d.sun[:, 0],
            sun_y=d.sun[:, 1],
            sun_z=d.sun[:, 2],
            earth_x=d.eye[:, 0],
            earth_y=d.eye[:, 1],
            earth_z=d.eye[:, 2],
        ),
        limitations="Relative size only. Equal total weight per dense curve. No supplied error bars. Held curves independently mean-normalized. Local group bootstrap excludes alias uncertainty. Uniform surface, principal-axis spin. JD scale unspecified.",
    )
