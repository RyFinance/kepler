"""Read-only benchmark of stellar controls and compression on a fixed local sample."""

import hashlib
import json
import time
import zlib
from collections import Counter

import numpy as np

from kepler import autonomy as a
from kepler import lcpack, stellar_checks


def main():
    rng = np.random.default_rng(42593)
    summary = {
        kind: Counter()
        for kind in ("noise", "transit", "secondary", "spike", "excursion")
    }
    t = 2459000 + np.arange(12 * 360) / 360
    error = np.full(len(t), 0.001)
    start = time.monotonic()
    for i in range(32):
        fit = dict(
            period_d=float(rng.uniform(1.2, 2.3)),
            duration_h=2.4,
            epoch_bjd_tdb=t[0] + rng.uniform(0.1, 1.2),
            depth=0.003,
        )
        p = fit["period_d"]
        phase = abs((t - fit["epoch_bjd_tdb"] + p / 2) % p - p / 2)
        y = rng.normal(1, error)
        for kind in ("noise", "transit", "secondary"):
            if kind == "transit":
                y[phase < 0.05] -= 0.003
            if kind == "secondary":
                y[phase > p / 2 - 0.05] -= 0.0025
            summary[kind][stellar_checks.fixed_test(t, y, fit)[0]] += 1
        y = rng.normal(1, error)
        y[800] += 0.2
        summary["spike"][
            "flagged" if stellar_checks.excursions(t, y, error) else "quiet"
        ] += 1
        y[420:430] -= 0.009
        summary["excursion"][
            "dip" if "dip" in stellar_checks.excursions(t, y, error) else "missed"
        ] += 1
    print(
        json.dumps(dict(synthetic=summary, seconds=round(time.monotonic() - start, 3)))
    )
    # Take a stable sample from the first planned retrospective cohort. Use
    # only resident inputs. The benchmark never writes to the survey queue.
    db = a.reader()
    rows = db.execute("""SELECT tic,sector,fit,state FROM stellar_checks
        WHERE prospective=0 AND state NOT IN ('pending','error','unavailable')
        ORDER BY planned,tic,sector LIMIT 12""").fetchall()
    if len(rows) != 12:
        raise ValueError("Need twelve completed local tests")
    start = time.monotonic()
    samples = []
    original = old = new = 0
    for tic, sector, frozen, expected in rows:
        if (
            a.pace()[1]
            or min(
                a.storage_status()[k]
                for k in ("disk_headroom_gib", "growth_headroom_gib")
            )
            < 0.16
        ):
            raise RuntimeError("Resource hold")
        digest, t, y, e = stellar_checks.local_curve(tic, sector)
        fit = json.loads(frozen)
        assert digest != fit["sha256"]
        result, _ = stellar_checks.fixed_test(t, y, fit)
        assert result == expected
        path = lcpack.archive(digest)
        raw = (
            lcpack.decode(path.read_bytes(), digest)
            if path.exists()
            else (a.s.ROOT / digest).read_bytes()
        )
        data = lcpack.encode(raw)
        assert (
            lcpack.decode(data, digest) == raw
            and hashlib.sha256(raw).hexdigest() == digest
        )
        off = lcpack.HEADER.size
        old += off + len(zlib.compress(zlib.decompress(data[off:]), 2))
        new += len(data)
        original += len(raw)
        samples.append(dict(tic=tic, sector=sector, sha256=digest, state=result))
    print(
        json.dumps(
            dict(
                replayed=samples,
                original_bytes=original,
                level2_bytes=old,
                level6_bytes=new,
                seconds=round(time.monotonic() - start, 3),
            )
        )
    )


if __name__ == "__main__":
    main()
