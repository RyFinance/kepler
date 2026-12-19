"""Gaia DR3 neighbor + blend-risk check for the two preliminary candidates."""

import json
import math
import urllib.parse
import urllib.request
from pathlib import Path

TARGETS = {
    259019958: (222.5615884, -66.4804904, 10.1431),
    248186790: (194.3864552, -47.8816232, 12.9544),
    253451973: (196.8110241, -54.3061021, 9.7727),
}
RADIUS_DEG = 0.02  # 72 arcsec, TESS aperture scale ~21"/px


def query(ra, dec):
    adql = (
        "SELECT TOP 150 source_id, ra, dec, phot_g_mean_mag, bp_rp, parallax, "
        "pmra, pmdec, ruwe FROM gaiadr3.gaia_source WHERE 1=CONTAINS("
        f"POINT('ICRS', ra, dec), CIRCLE('ICRS', {ra}, {dec}, {RADIUS_DEG})) "
        "ORDER BY phot_g_mean_mag"
    )
    url = "https://gea.esac.esa.int/tap-server/tap/sync?" + urllib.parse.urlencode(
        dict(REQUEST="doQuery", LANG="ADQL", FORMAT="csv", QUERY=adql)
    )
    raw = urllib.request.urlopen(url, timeout=90).read().decode()
    lines = [line for line in raw.strip().splitlines() if line]
    head = [h.strip() for h in lines[0].split(",")]
    return [dict(zip(head, line.split(","))) for line in lines[1:]]


def main():
    out = {}
    for tic, (ra, dec, tmag) in TARGETS.items():
        rows = query(ra, dec)
        items = []
        for r in rows:
            dra = (float(r["ra"]) - ra) * math.cos(math.radians(dec))
            ddec = float(r["dec"]) - dec
            sep = math.hypot(dra, ddec) * 3600.0
            g = float(r["phot_g_mean_mag"])
            items.append(
                dict(
                    source_id=r["source_id"],
                    sep_arcsec=round(sep, 2),
                    gmag=round(g, 2),
                    bp_rp=round(float(r["bp_rp"]), 2)
                    if r["bp_rp"] not in ("", "NaN")
                    else None,
                    parallax_mas=round(float(r["parallax"]), 3)
                    if r["parallax"] not in ("", "NaN")
                    else None,
                    pmra=round(float(r["pmra"]), 2)
                    if r["pmra"] not in ("", "NaN")
                    else None,
                    pmdec=round(float(r["pmdec"]), 2)
                    if r["pmdec"] not in ("", "NaN")
                    else None,
                    ruwe=round(float(r["ruwe"]), 2)
                    if r["ruwe"] not in ("", "NaN")
                    else None,
                )
            )
        items.sort(key=lambda x: x["sep_arcsec"])
        host = items[0]
        g0 = host["gmag"]
        within = [x for x in items if x["sep_arcsec"] > 1.0 and x["sep_arcsec"] <= 42.0]
        for x in within:
            x["flux_frac_of_host"] = round(10 ** (-0.4 * (x["gmag"] - g0)), 5)
        print(
            f"\nTIC {tic}  ra={ra:.5f} dec={dec:.5f}  Tmag={tmag}  Gaia sources={len(items)}"
        )
        print("  nearest/ host:", host)
        print("  neighbors within 42 arcsec (flux fraction uses G):")
        for x in sorted(within, key=lambda y: -y["flux_frac_of_host"]):
            print("   ", x)
        # candidate host identification: nearest to TIC coordinates
        out[str(tic)] = dict(
            tmag=tmag, host=host, neighbors_within_42=within, n_sources=len(items)
        )
    Path(__file__).with_name("gaia_neighbors.json").write_text(
        json.dumps(out, indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
