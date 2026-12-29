"""Preliminary Sun-only I41 orbit fit. No impact or long-range extrapolation."""

import numpy as np
from astropy import units as u
from astropy.constants import c
from astropy.coordinates import EarthLocation, SkyCoord, get_body_barycentric
from astropy.time import Time
from astropy.utils import iers
from scipy.integrate import solve_ivp
from scipy.optimize import least_squares

from .cosmos import GM

C = c.to_value(u.au / u.day)
ASEC = u.rad.to(u.arcsec)
# Palomar 48-inch I41, Horizons observer coordinates.
SITE = EarthLocation.from_geodetic(243.1402 * u.deg, 33.3572755 * u.deg, 1665.52 * u.m)


def observer(jd):
    time = Time(jd, format="jd", scale="utc")
    with iers.conf.set_temp("auto_download", False):
        site = SITE.get_gcrs_posvel(time)[0].xyz.to_value(u.au)
    earth = get_body_barycentric("earth", time, ephemeris="builtin")
    sun = get_body_barycentric("sun", time, ephemeris="builtin")
    return time.tdb.jd, ((earth - sun).xyz.to_value(u.au) + site).T


def directions(state, dt, sites):
    def derivative(_, y):
        return np.r_[y[3:], -GM * y[:3] / np.linalg.norm(y[:3]) ** 3]

    # Epoch at the first reception. Integrate backward for light travel time.
    past, future = [
        solve_ivp(
            derivative,
            (0, limit),
            state,
            method="DOP853",
            dense_output=True,
            rtol=2e-11,
            atol=1e-13,
        )
        for limit in (-0.25, max(dt) + 0.01)
    ]
    if not (past.success and future.success):
        raise ValueError("Orbit propagation failed")
    emission = dt.copy()
    for _ in range(4):
        if emission.min() < -0.25:
            raise ValueError("Range outside short-arc model")
        pos = np.empty_like(sites)
        mask = emission < 0
        for keep, sol in ((mask, past), (~mask, future)):
            if keep.any():
                pos[keep] = sol.sol(emission[keep])[:3].T
        relative = pos - sites
        distances = np.linalg.norm(relative, axis=1)
        emission = dt - distances / C
    return relative / distances[:, None]


def solve(observations, sigma_arcsec=0.5):
    if not 0.2 <= sigma_arcsec <= 2 or not 8 <= len(observations) <= 80:
        raise ValueError("Need 8–80 I41 centroids and 0.2–2 arcsec one-axis errors")
    obs = sorted(observations, key=lambda o: o["jd_utc"])
    jd = np.array([o["jd_utc"] for o in obs])
    nights = np.floor(jd - 0.5)
    held = nights == nights[-1]
    train = ~held
    if (
        len(np.unique(nights)) < 4
        or train.sum() < 6
        or held.sum() < 2
        or np.any(np.diff(jd) <= 0)
        or np.ptp(jd[train]) < 5
        or np.ptp(jd) > 60
    ):
        raise ValueError(
            "Use ≥4 nights, 5–60 days, six training positions and two withheld"
        )
    sky = SkyCoord([o["ra_deg"] for o in obs], [o["dec_deg"] for o in obs], unit="deg")
    rays = sky.cartesian.xyz.value.T
    east = np.column_stack((-np.sin(sky.ra.rad), np.cos(sky.ra.rad), np.zeros(len(jd))))
    axes = np.stack((east, np.cross(rays, east)), axis=1)
    times, sites = observer(jd)
    dt = times - times[0]

    def residual(y, mask):
        p = directions(y, dt[mask], sites[mask])
        if np.any((p * rays[mask]).sum(axis=1) <= 0):
            raise ValueError("Wrong line of sight")
        return np.einsum("nij,nj->ni", axes[mask], p - rays[mask]).ravel() * ASEC

    solutions = []
    for distance in (0.15, 0.6, 1.5, 2.5, 4.0):
        points = sites[train] + distance * rays[train]
        v = np.polyfit(dt[train], points, 1)[0]
        seed = np.r_[points[0] + v * distance / C, v]
        try:
            fit = least_squares(
                residual, seed, args=(train,), x_scale="jac", max_nfev=65
            )
        except ValueError:
            continue
        if fit.success and np.linalg.norm(fit.x[3:]) < 0.1:
            solutions.append(fit)
    if not solutions:
        raise ValueError("No converged short-arc solution")
    fit = min(solutions, key=lambda f: f.cost)
    rms = float(np.sqrt(2 * fit.cost / train.sum()))
    _, sv, vt = np.linalg.svd(fit.jac, full_matrices=False)
    if (
        sv[-1] < sv[0] * 1e-8
        or rms > 3 * sigma_arcsec
        or any(
            f.cost - fit.cost < 5 * sigma_arcsec**2
            and np.linalg.norm(f.x[:3] - fit.x[:3]) > 0.02
            for f in solutions
        )
    ):
        raise ValueError("Ambiguous, poorly conditioned or inconsistent arc")
    cov = (
        vt.T * (max(sigma_arcsec**2, 2 * fit.cost / (fit.fun.size - 6)) / sv**2)
    ) @ vt
    pred = directions(fit.x, dt[held], sites[held])
    diff = np.linalg.norm(pred - rays[held], axis=1)
    errors = 2 * np.arcsin(diff / 2) * ASEC
    r, v = fit.x[:3], fit.x[3:]
    h = np.cross(r, v)
    e = np.linalg.norm(np.cross(v, h) / GM - r / np.linalg.norm(r))
    return dict(
        epoch_jd_tdb=times[0],
        state_au_au_day=fit.x,
        covariance=cov,
        frame="Heliocentric ICRS axes · Sun only · local linear covariance",
        eccentricity=e,
        perihelion_au=h @ h / GM / (1 + e),
        train_rms_arcsec=rms,
        predictions=[
            dict(
                jd_utc=t,
                ra_deg=np.rad2deg(np.arctan2(p[1], p[0])) % 360,
                dec_deg=np.rad2deg(np.arcsin(p[2])),
                error_arcsec=err,
            )
            for t, p, err in zip(jd[held], pred, errors)
        ],
        validation="consistent" if max(errors) < 3 * sigma_arcsec else "failed",
        observations=obs,
        sigma_arcsec=sigma_arcsec,
    )


def fit(tracks, sigma_arcsec=0.5):
    """Caller explicitly proposes the linkage. Never auto-merge by proximity."""
    from .solar_worker import get

    rows = []
    for key, index in tracks:
        job = get(key)
        if job["kind"] not in ("scan", "recover") and not (
            job["kind"] == "cached" and job["args"]["key"] == "hecuba"
        ):
            raise ValueError("I41 archive jobs required")
        selected = job["result"]["tracks"][index]
        rows.extend(
            {k: o[k] for k in ("jd_utc", "ra_deg", "dec_deg")}
            for o in selected["observations"]
            if o["detected"]
        )
    return solve(rows, sigma_arcsec)
