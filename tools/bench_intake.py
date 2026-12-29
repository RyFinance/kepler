"""Paired checks on cached survey inputs without downloads or queue writes."""

import importlib.util
import json
import re
from pathlib import Path

from kepler import autonomy as a
from kepler import lab, stellar, tess
from kepler import store as s
from tools.bench_upgrade import compare


def manifests():
    seen = set()
    for rec in s.listing("tess-index"):
        match = re.search(r"sector_(\d+)_lc.sh$", rec["source"])
        if not match or match[1] in seen or not (s.ROOT / rec["sha256"]).exists():
            continue
        sector = int(match[1])
        path = s.blob(rec)
        ids = re.findall(
            rf"(?<!\S)tess\d{{13}}-s{sector:04d}-(\d{{16}})-\d{{4}}-s_lc.fits(?=\s|$)",
            path.read_text(),
        )
        if not ids:
            continue
        seen.add(match[1])
        tic = int(ids[len(ids) // 2])
        yield (
            lambda: old.product(s.blob(rec).read_text(), tic, sector),
            lambda: tess.product(s.blob(rec).read_text(), tic, sector),
        )
        if len(seen) >= 20:
            break


def inputs():
    with a.db() as db:
        rows = db.execute("""select tic,sector from auto_queue where state='done'
            and json_extract(result,'$.recycled') is null order by attempted desc limit 24""").fetchall()
    for tic, n in rows:
        rec = s.cached_dataset(f"tic-{tic}-s{n}")["files"][0]

        def decode(new):
            arrays = []
            for _ in range(2):
                path = s.blob(rec)
                t, y, e, meta = (
                    lab._survey_curve(path, rec["sha256"])
                    if new
                    else stellar.photometry(path)
                )
                arrays.append((t.tobytes(), y.tobytes(), e.tobytes(), meta))
            return arrays

        yield lambda: decode(False), lambda: decode(True)


if __name__ == "__main__":
    spec = importlib.util.spec_from_file_location(
        "kepler.previous_tess", "exports/kepler02-baseline/tess.py"
    )
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
    result = dict(manifest=compare(manifests()), decode=compare(inputs()))
    for k, v in result.items():
        print(k, v["pairs"], v["median_ratio"], v["batch_ratio"])
    Path("exports/kepler02-intake.json").write_text(json.dumps(result, indent=2))
