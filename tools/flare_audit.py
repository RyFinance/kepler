"""Audit a Kepler flare candidate in TESS aperture data, same-CCD stars and target pixels."""

import numpy as np
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.table import Table

from kepler import store as s


def audit(path, pixels, btjd, controls, gaia, out):
    """Times are BTJD, i.e. BJD TDB minus 2457000. Use only unflagged cadences."""
    s.validate_fits(path)
    s.validate_fits(pixels)
    head = fits.getheader(path)
    tic = head["TICID"]
    row = dict(tic=tic, sector=head["SECTOR"], camera=head["CAMERA"], ccd=head["CCD"])
    data = fits.getdata(path, 1)
    time = data["TIME"]
    good = (data["QUALITY"] == 0) & np.isfinite(
        time + data["SAP_FLUX"] + data["PDCSAP_FLUX"]
    )
    k = np.argmin(np.where(good, abs(time - btjd), np.inf))
    if abs(time[k] - btjd) > 0.001:
        raise ValueError("No matching cadence")
    dt = (time - time[k]) * 1440
    pre = good & (dt >= -60) & (dt <= -10)
    if pre.sum() < 10:
        raise ValueError("Insufficient pre-event samples")
    row.update(
        btjd=time[k], cadence=int(data["CADENCENO"][k]), baseline_points=int(pre.sum())
    )
    curves = {}
    for key in ["SAP_FLUX", "PDCSAP_FLUX", "SAP_BKG"]:
        y = data[key].astype(float)
        base = np.median(y[pre])
        scatter = np.median(abs(y[pre] - base)) * 1.4826
        curves[key] = 100 * (y / base - 1)
        row[key + "_pct"] = curves[key][k]
        row[key + "_delta"] = y[k] - base
        row[key + "_scatter"] = scatter
    # All comparisons use actual detector cadence numbers, not barycentric timestamps.
    peers = []
    for file in controls:
        other = fits.getheader(file)
        if other["TICID"] == tic or any(
            other[q] != head[q] for q in ["CAMERA", "CCD", "SECTOR"]
        ):
            continue
        a = fits.getdata(file, 1)
        i = np.flatnonzero((a["CADENCENO"] == row["cadence"]) & (a["QUALITY"] == 0))
        if not len(i):
            continue
        j = i[0]
        before = (
            (a["QUALITY"] == 0)
            & (a["TIME"] < a["TIME"][j] - 10 / 1440)
            & (a["TIME"] > a["TIME"][j] - 60 / 1440)
        )
        if before.sum() < 10:
            continue
        change = 100 * (a["SAP_FLUX"][j] / np.nanmedian(a["SAP_FLUX"][before]) - 1)
        if np.isfinite(change):
            peers.append([int(other["TICID"]), float(change)])
    row["same_ccd_sap_pct"] = peers
    row["baseline_sensitivity_pct"] = [
        float(
            100
            * (
                data["SAP_FLUX"][k] / np.median(data["SAP_FLUX"][pre & (dt >= -start)])
                - 1
            )
        )
        for start in [30, 45, 60]
    ]
    mask = (abs(dt) <= 90) & good
    Table(
        dict(
            minutes=dt[mask], btjd=time[mask], **{q: v[mask] for q, v in curves.items()}
        )
    ).write(out / f"{tic}-profile.csv", overwrite=True)
    with fits.open(pixels) as hd:
        if any(
            hd[0].header[q] != head[q] for q in ["TICID", "SECTOR", "CAMERA", "CCD"]
        ):
            raise ValueError("Pixel target mismatch")
        pix = hd["PIXELS"].data
        pt = (pix["TIME"] - time[k]) * 1440
        valid = pix["QUALITY"] == 0
        burst = valid & (pt >= -2.1) & (pt <= 4.1)
        baseline = valid & (pt >= -60) & (pt <= -10)
        if burst.sum() < 3 or baseline.sum() < 10:
            raise ValueError("Insufficient pixels")
        flux = pix["FLUX"]
        diff = np.nanmean(flux[burst].astype(float), axis=0) - np.nanmedian(
            flux[baseline], axis=0
        )
        wh = hd["APERTURE"].header
        x0, y0 = wh["CRPIX1"] - 1, wh["CRPIX2"] - 1
        y, x = np.indices(diff.shape)
        radius = np.hypot(x - x0, y - y0)
        diff -= np.nanmedian(diff[radius > 3.5])
        np.savetxt(out / f"{tic}-difference.csv", diff, delimiter=",", fmt="%.7g")
        centers = []
        for rad in [1.9, 2.5, 3.0]:
            weight = np.where(radius <= rad, diff, 0)
            if np.nansum(weight) <= 0:
                raise ValueError("No positive difference flux")
            cx, cy = [np.nansum(ax * weight) / np.nansum(weight) for ax in [x, y]]
            centers.append(
                [float(rad), float(cx), float(cy), float(np.hypot(cx - x0, cy - y0))]
            )
        row.update(
            expected_xy=[x0, y0],
            centroids=centers,
            burst_samples=int(burst.sum()),
            pixel_sha256=s.sha(pixels),
        )
    ga = Table.read(gaia, format="ascii.csv")
    coords = SkyCoord(ga["ra"], ga["dec"], unit="deg")
    sep = coords.separation(
        SkyCoord(head["RA_OBJ"], head["DEC_OBJ"], unit="deg")
    ).arcsec
    order = np.argsort(sep)
    row["gaia_dr3_nearest"] = [
        dict(
            source=str(ga["source_id"][i]),
            separation_arcsec=float(sep[i]),
            G=float(ga["phot_g_mean_mag"][i]),
        )
        for i in order[:3]
    ]
    (out / f"{tic}-audit.json").write_text(s.dumps(row))
    return row


def fast_check(path, btjd, out):
    s.validate_fits(path)
    a = fits.getdata(path, 1)
    t = a["TIME"]
    valid = (a["QUALITY"] == 0) & np.isfinite(t + a["SAP_FLUX"] + a["PDCSAP_FLUX"])
    dt = (t - btjd) * 1440
    pre = valid & (dt >= -60) & (dt <= -10)
    use = valid & (abs(dt) < 12)
    if pre.sum() < 20 or use.sum() < 10:
        raise ValueError("Insufficient fast data")
    cols = {
        k: 100 * (a[k][use].astype(float) / np.nanmedian(a[k][pre]) - 1)
        for k in ["SAP_FLUX", "PDCSAP_FLUX"]
    }
    table = Table(dict(minutes=dt[use], btjd=t[use], **cols))
    table.write(out / "fast.csv", overwrite=True)
    i = np.argmax(cols["SAP_FLUX"])
    return dict(
        btjd=t[use][i],
        sap_pct=cols["SAP_FLUX"][i],
        pdcsap_pct=cols["PDCSAP_FLUX"][i],
        adjacent_sap_pct=cols["SAP_FLUX"][i + 1],
        baseline_scatter_pct=100
        * np.nanstd(a["SAP_FLUX"][pre])
        / np.nanmedian(a["SAP_FLUX"][pre]),
    )
