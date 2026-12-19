"""TESSCut FFI difference-image centroid check for TIC 259019958."""

import io
import urllib.request
import zipfile
from pathlib import Path

import numpy as np
from astropy.io import fits
from astropy.wcs import WCS

HERE = Path(__file__).resolve().parent
TIC = 259019958
RA, DEC = 222.561588375682, -66.4804903509967
P = 10.6036246
E = 2459337.578096
D = 2.47 / 24
SECTOR = 102


def cutout():
    dest = HERE / f"holdout/{TIC}/tesscut-s{SECTOR}.fits"
    if dest.exists():
        return fits.open(dest)
    url = (
        "https://mast.stsci.edu/tesscut/api/v0.1/astrocut?"
        f"ra={RA}&dec={DEC}&y=11&x=11&units=px&sector={SECTOR}"
    )
    data = urllib.request.urlopen(url, timeout=180).read()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
        print("zip:", names, flush=True)
        fitsname = [n for n in names if n.endswith(".fits")][0]
        dest.write_bytes(z.read(fitsname))
    print("saved", dest, flush=True)
    return fits.open(dest)


def main():
    hd = cutout()
    tpf = hd[1]
    t = (
        np.asarray(tpf.data["TIME"])
        + tpf.header["BJDREFI"]
        + tpf.header.get("BJDREFF", 0)
    )
    q = np.asarray(tpf.data["QUALITY"])
    cube = np.asarray(tpf.data["FLUX"], dtype=float)
    w = WCS(tpf.header) if tpf.header.get("CTYPE1") else WCS(hd[2].header)
    from astropy.coordinates import SkyCoord

    xc, yc = (
        np.asarray(v).ravel()[0]
        for v in w.world_to_pixel(SkyCoord(RA, DEC, unit="deg"))
    )
    xc, yc = float(xc), float(yc)
    ix, iy = int(round(xc)), int(round(yc))
    print(
        f"cube={cube.shape} target pixel x={xc:.2f} y={yc:.2f} -> center {ix},{iy}",
        flush=True,
    )
    good = (q == 0) & np.isfinite(cube[:, iy, ix])
    t, cube = t[good], cube[good]
    # in/out transit cadences at all observed cycles
    ph = (t - E) / P
    incad = np.abs(ph - np.rint(ph)) * P < D / 2
    outcad = (np.abs(ph - np.rint(ph)) * P > 0.12) & (
        np.abs(ph - np.rint(ph)) * P < 0.4
    )
    print(f"n_good={len(t)} in={incad.sum()} out={outcad.sum()}", flush=True)
    diff = np.nanmedian(cube[outcad], axis=0) - np.nanmedian(cube[incad], axis=0)
    # centroid of positive difference (flux lost during transit)
    sub = diff.copy()
    sub[sub < 0] = 0
    total = sub.sum()
    yy2, xx2 = np.mgrid[0 : diff.shape[0], 0 : diff.shape[1]]
    cx = (xx2 * sub).sum() / total
    cy = (yy2 * sub).sum() / total
    print(
        f"difference centroid: x={cx:.2f} y={cy:.2f} vs target x={xc:.2f} y={yc:.2f} "
        f"offset={np.hypot(cx - xc, cy - yc):.2f} px",
        flush=True,
    )
    print("difference image (positive=flux lost; rows y, cols x):", flush=True)

    def fmt(v):
        return f"{v / 1000:+6.1f}k"

    for row in diff:
        print(" ".join(fmt(v) for v in row), flush=True)
    # brightest pixels out of transit
    ref = np.nanmedian(cube[outcad], axis=0)
    order = np.argsort(ref.ravel())[::-1][:6]
    print(
        "brightest pixels:",
        [
            (
                int(o % diff.shape[1]),
                int(o // diff.shape[1]),
                round(float(ref.ravel()[o])),
            )
            for o in order
        ],
        flush=True,
    )


if __name__ == "__main__":
    main()
