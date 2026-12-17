"""Recheck frozen transit times using already cached, distinct TESS sectors."""

import argparse
import csv
from pathlib import Path

from kepler import autonomy, lab, recurrence, stellar
from kepler import store as s


def compare(source, other, out):
    if source == other:
        raise ValueError("Choose separate sectors")
    out.mkdir(parents=True, exist_ok=True)
    ds = {t["key"]: t for t in reversed(s.listing("dataset"))}
    with (out / "results.csv").open("w") as f:
        w = csv.writer(f)
        w.writerow(
            "tic period_days fit_depth measured_depth covered expected shifted_as_deep comparisons result original_flags".split()
        )
        for target in autonomy.status(True)["entries"]:
            tic = target["tic"]
            key = f"tic-{tic}-s{other}"
            rid = target["result"].get("transit")
            if target["sector"] != source or not rid or key not in ds:
                continue
            doc = lab.load(rid)
            fit = doc["result"]
            rec = ds[key]["files"][0]
            time, flux, _, meta = stellar.photometry(s.blob(rec))
            if (
                meta.get("SECTOR") != other
                or fit.get("SECTOR") != source
                or doc["key"] != f"tic-{tic}-s{source}"
            ):
                raise ValueError("Unexpected sector or target")
            r = recurrence.check(time, flux, fit)
            flags = target["result"].get("reasons", [])
            (out / f"{tic}.json").write_text(
                s.dumps(dict(result=r, fit=rid, holdout=rec, flags=flags))
            )
            w.writerow(
                [
                    tic,
                    fit["period_d"],
                    fit["depth"],
                    r["depth"],
                    r["covered"],
                    r["expected"],
                    r["higher"],
                    r["controls"],
                    r["state"],
                    " | ".join(flags),
                ]
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=int)
    parser.add_argument("other", type=int)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    compare(args.source, args.other, args.out)
