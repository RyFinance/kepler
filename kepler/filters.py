"""Stable reflection even when a data gap leaves very short segments."""

import numpy as np
from scipy.ndimage import median_filter as _median


def median_filter(values, size):
    if size <= len(values):
        return _median(values, size, mode="reflect")
    # Explicit repeated half-sample reflection for windows longer than the
    # segment. The cropped samples never consult the backend's edge handling.
    pad = size // 2
    extended = np.pad(values, pad, mode="symmetric")
    return _median(extended, size)[pad : pad + len(values)]
