import numpy as np
from astropy.io import fits
from astropy.table import Table
from astropy.timeseries import BoxLeastSquares, LombScargle
from scipy.ndimage import median_filter
from scipy.stats import median_abs_deviation, skew


def photometry(path):
    with path.open("rb") as stream:
        is_fits = stream.read(6) == b"SIMPLE"
    if is_fits:
        with fits.open(path) as h:
            z = h[1].header
            a = h[1].data
            if z["TIMESYS"] != "TDB" or z["TIMEUNIT"] != "d":
                raise ValueError("Require TDB days and BJDREFI")
            t = a["TIME"] + z["BJDREFI"] + z.get("BJDREFF", 0)
            f = a["PDCSAP_FLUX"]
            e = a["PDCSAP_FLUX_ERR"]
            q = a["SAP_QUALITY"] if "SAP_QUALITY" in a.names else a["QUALITY"]
            meta = {
                k: h[0].header.get(k)
                for k in [
                    "OBJECT",
                    "RA_OBJ",
                    "DEC_OBJ",
                    "TELESCOP",
                    "DATA_REL",
                    "QUARTER",
                    "SECTOR",
                    "TICID",
                    "RADIUS",
                    "CAMERA",
                    "CCD",
                ]
            }
            meta["crowdsap"] = z.get("CROWDSAP")
    else:
        a = Table.read(path, format="ascii.csv")
        t, f, e, q = [np.array(a[k]) for k in ["bjd_tdb", "flux", "error", "quality"]]
        meta = {}
    good = np.isfinite(t + f + e) & (q == 0) & (e > 0) & (f > 0)
    if good.sum() < 40:
        raise ValueError("Fewer than 40 usable samples")
    idx = np.where(good)[0][np.argsort(t[good])]
    if np.any(np.diff(t[idx]) <= 0):
        raise ValueError("Duplicate times")
    meta.update(rejected=int(len(t) - len(idx)), points=len(idx))
    return *(np.array(x[idx], float) for x in (t, f, e)), meta


def detrend(t, f, window):
    cadence = np.median(np.diff(t))
    if window < 0:
        raise ValueError("Negative detrending window")
    trend = np.full(len(f), np.median(f))
    if window:
        for ids in np.split(
            np.arange(len(t)), np.where(np.diff(t) > 10 * cadence)[0] + 1
        ):
            w = min(int(window / cadence / 2), len(ids) // 2, 1500)
            if w >= 3:
                trend[ids] = median_filter(f[ids], 2 * w + 1, mode="reflect")
    return trend


def analyze(t, f, e, mode="transit", window=1.2, low=0.5, high=12.0, mask=None):
    cadence = np.median(np.diff(t))
    trend = detrend(t, f, window)
    y = f / trend
    err = e / trend
    mad = median_abs_deviation(y, scale="normal")
    if mad < 1e-12:
        raise ValueError("Dispersion is zero")
    table = dict(bjd_tdb=t, raw_flux=f, trend=trend, observed=y, error=err)
    if mode == "anomaly":
        z = (y - np.median(y)) / mad
        ls = LombScargle(t, f, e)
        freq, power = ls.autopower(
            minimum_frequency=2 / np.ptp(t), maximum_frequency=min(0.45 / cadence, 24)
        )
        hits = np.flatnonzero(abs(z) > 5)
        events = []
        for ids in np.split(
            hits,
            np.flatnonzero((np.diff(hits) > 1) | (np.diff(t[hits]) > 2 * cadence)) + 1,
        ):
            if not len(ids):
                continue
            i = ids[np.argmax(abs(z[ids]))]
            events.append(
                dict(
                    time=t[i],
                    robust_z=z[i],
                    points=len(ids),
                    span_h=(t[ids[-1]] - t[ids[0]]) * 24,
                )
            )
        events.sort(key=lambda a: -abs(a["robust_z"]))
        return dict(
            table=dict(**table, robust_z=z),
            period_d=1 / freq[power.argmax()],
            periodogram=dict(period=1 / freq, power=power),
            events=events,
            dispersion=mad,
            skew=skew(y),
            lag1=np.corrcoef(y[1:], y[:-1])[0, 1],
            score=abs(events[0]["robust_z"]) if events else 0,
            limitations="Unresolved excursions. Single cadences, flares, transits and instrument artifacts can overlap. Robust deviations are not false-alarm probabilities.",
        )
    use = np.ones(len(t), bool)
    if mask:
        p, t0, d = mask
        use = abs((t - t0 + p / 2) % p - p / 2) > d * 0.65
    hi = min(high, np.ptp(t[use]) / 2)
    if not 0.3 <= low < hi:
        raise ValueError("Need a longer baseline or narrower search bounds")
    bls = BoxLeastSquares(t[use], y[use], np.maximum(err[use], mad))
    durations = np.array([0.045, 0.065, 0.085, 0.105, 0.13, 0.16, 0.2])
    freq_step = durations.min() / np.ptp(t[use]) ** 2
    count = int(np.ceil((1 / low - 1 / hi) / freq_step))
    if count > 160000:
        raise ValueError("Narrow the frequency range or split the time series")
    periods = 1 / np.linspace(1 / low, 1 / hi, max(500, count))
    from . import fast_bls

    power = fast_bls.power(bls, periods, durations, 10)
    # Astropy may return -inf at grid points with no usable box. Preserve
    # their periods as missing, without inventing scores or moving neighbors.
    finite = np.isfinite(power)
    if not finite.any() or np.isnan(power).any() or np.isposinf(power).any():
        raise ValueError("Invalid BLS periodogram")
    i = power.argmax()
    spectrum = dict(period=periods, power=power)
    if not finite.all():
        spectrum = dict(
            period=periods[finite], power=power[finite], unscored=periods[~finite]
        )
    r = bls.power(
        np.linspace(periods[max(0, i - 1)], periods[min(len(periods) - 1, i + 1)], 51),
        durations,
        oversample=25,
    )
    if not np.isfinite(r.power.max()):
        raise ValueError("Invalid refined BLS peak")
    j = r.power.argmax()
    p, d, epoch, depth, noise = [
        r[k][j] for k in ["period", "duration", "transit_time", "depth", "depth_err"]
    ]
    stats = bls.compute_stats(p, d, epoch)
    odd, even, secondary = [
        stats[k] for k in ["depth_odd", "depth_even", "depth_phased"]
    ]
    n = int(np.sum(stats["per_transit_count"] >= 2))
    odd_z = abs(odd[0] - even[0]) / np.hypot(odd[1], even[1])
    sec_z = secondary[0] / secondary[1]
    flags = []
    if not np.isfinite(odd_z) or odd_z > 4:
        flags.append("Odd/even discrepancy or missing parity")
    if not np.isfinite(sec_z) or sec_z > 4:
        flags.append("Possible secondary eclipse or insufficient phase coverage")
    if n < 3:
        flags.append("Fewer than three sampled events")
    if depth / noise < 7:
        flags.append("Low box S/N")
    phase = (t - epoch + p / 2) % p / p - 0.5
    pred = bls.model(t, p, d, epoch)
    return dict(
        period_d=p,
        duration_h=d * 24,
        epoch_bjd_tdb=epoch,
        depth=depth,
        depth_err=noise,
        score=depth / noise,
        events_sampled=n,
        odd_even_z=odd_z if np.isfinite(odd_z) else None,
        secondary_z=sec_z if np.isfinite(sec_z) else None,
        flags=flags,
        periodogram=spectrum,
        table=dict(
            **table,
            phase=phase,
            predicted=pred,
            residual=y - pred,
            used=use.astype(int),
        ),
        limitations="Box fit only. Formal depth error and S/N assume white noise with a robust scatter floor. Correlated noise, blending, detrending, binaries and search trials can bias them. No centroid validation or planetary confirmation.",
    )
