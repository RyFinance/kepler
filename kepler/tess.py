"""Find a single SPOC product by TIC and sector in a MAST bulk manifest."""

import re

from astropy.io import fits

from . import compact
from . import store as s


def product(index, tic, sector, fast=False):
    """Extract a strict filename only. Never run the archive shell script."""
    n = f"{tic:016d}"
    suffix = "a_fast-lc" if fast else "s_lc"
    matches = set(
        re.findall(
            rf"(?<!\S)tess\d{{13}}-s{sector:04d}-{n}-\d{{4}}-{suffix}\.fits(?=\s|$)",
            index,
        )
    )
    if len(matches) != 1:
        raise ValueError("No unique SPOC light curve for this TIC, sector and cadence")
    folders = "/".join(n[i : i + 4] for i in range(0, 16, 4))
    return f"https://stpubdata.s3.amazonaws.com/tess/public/tid/s{sector:04d}/{folders}/{matches.pop()}"


def download(key, refresh=False):
    match = re.fullmatch(r"tic-([1-9]\d{0,15})-s([1-9]\d{0,3})(-fast)?", key)
    if not match:
        raise ValueError("Use tic-<number>-s<sector> with an optional -fast suffix")
    tic, sector = map(int, match.groups()[:2])
    fast = bool(match[3])
    cadence = "fast-lc" if fast else "lc"
    url = f"https://archive.stsci.edu/missions/tess/download_scripts/sector/tesscurl_sector_{sector}_{cadence}.sh"
    rec = next((r for r in s.listing("tess-index") if r["source"] == url), None)
    if refresh or not rec or not (s.ROOT / rec["sha256"]).is_file():
        rec = s.acquire("index", url)
        # A missing bulk index must never strand every target in that sector.
        product(s.blob(rec).read_text(), tic, sector, fast)
        s.save(s.uid(), "tess-index", rec)
    order = product(s.blob(rec).read_text(), tic, sector, fast)
    lc = s.acquire("lc", order)
    head = fits.getheader(s.blob(lc))
    if head.get("TICID") != tic or head.get("SECTOR") != sector:
        raise ValueError("TESS observation header disagrees with request")
    compact.on_download(lc)
    name = f"TIC {tic} · S{sector}" + (" · 20s" if fast else "")
    return s.register(key, name, [lc])
