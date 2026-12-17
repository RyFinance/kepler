import numpy as np
import pytest
from astropy.io import fits

from kepler import flares, store, tess


def test_flare_sign_and_gap_controls():
    t = np.arange(240.0) / 720
    y = np.ones_like(t)
    y[20] = 1.45
    y[50:54] += [0.20, 0.1, 0.08, 0.05]
    y[150:154] -= [0.2, 0.1, 0.08, 0.05]
    e = np.full_like(t, 0.01)
    pos, neg = flares.triggers(t, y, e)
    assert [p["index"] for p in pos] == [50]
    assert [p["index"] for p in neg] == [150]
    assert pos[0]["flags"] == []
    t[55:] += 1 / 720
    assert flares.triggers(t, y, e)[0][0]["flags"] == ["Gap near baseline"]
    t[52:] += 1 / 720
    assert not flares.triggers(t, y, e)[0]


def test_mast_index():
    f = "tess2026277215959-s0109-0000000123456789-0311-s_lc.fits"
    assert tess.product("curl -o " + f + " url", 123456789, 109).endswith(
        "0000/0001/2345/6789/" + f
    )
    with pytest.raises(ValueError):
        tess.product("curl -o " + f + " url", 123456789, 109, True)
    with pytest.raises(ValueError):
        tess.product(f + " " + f.replace("0311", "0312"), 123456789, 109)


def test_optional_empty_extension(tmp_path):
    path = tmp_path / "pix.fits"
    h = fits.PrimaryHDU()
    h.header["TELESCOP"] = "TESS"
    parts = [
        h,
        fits.ImageHDU(np.ones((2, 2)), name="PIXELS"),
        fits.ImageHDU(np.ones((2, 2)), name="APERTURE"),
        fits.BinTableHDU.from_columns(
            [fits.Column(name="index", format="J", array=np.array([], int))],
            name="TARGET COSMIC RAY",
        ),
    ]
    fits.HDUList(parts).writeto(path, checksum=True)
    store.validate_fits(path)
    parts[-1].name = "OTHER"
    fits.HDUList(parts).writeto(path, checksum=True, overwrite=True)
    with pytest.raises(ValueError, match="Empty"):
        store.validate_fits(path)


def test_sensitive_threshold_preserves_shape_cuts():
    t = np.arange(200.0) / 720
    y = np.ones_like(t)
    y[20] += 0.07
    y[100:104] += [0.070, 0.055, 0.042, 0.035]
    e = np.full_like(t, 0.01)
    assert not flares.triggers(t, y, e)[0]
    assert [p["index"] for p in flares.triggers(t, y, e, peak=6)[0]] == [100]
