"""Compare complete transit and split results on locally available survey measurements."""

import json
import time
from pathlib import Path

from kepler import autonomy as a
from kepler import fast_bls, retention, stellar, vetting
from kepler import store as s


def sample(limit):
    with a.db() as db:
        rows = db.execute("""SELECT tic,sector FROM auto_queue WHERE state='done'
        AND json_extract(result,'$.recycled') IS NULL ORDER BY attempted DESC LIMIT 100""").fetchall()
    seen = set()
    for tic, n in rows:
        if n in seen:
            continue
        rec = s.cached_dataset(f"tic-{tic}-s{n}")["files"][0]
        try:
            t, y, e, m = stellar.photometry(s.blob(rec))
        except FileNotFoundError:
            continue
        if len(t) < 8000:
            continue
        seen.add(n)
        yield tic, n, rec, t, y, e, m
        if len(seen) == limit:
            break


def run(limit=3):
    native = fast_bls._native
    if not native:
        raise RuntimeError("Build the accelerator and set KEPLER_BLS=rust")
    results = []
    for tic, n, rec, t, y, e, m in sample(limit):
        for name, task in [
            ("transit", lambda: stellar.analyze(t, y, e)),
            ("split", lambda: vetting.split_fit(tic, n, 1.0, 10.0, t, y, m, rec)),
        ]:
            digests = set()
            for engine in ("astropy", "rust", "rust", "astropy"):
                calls = []

                def counted(*args):
                    ok = native(*args)
                    calls.append(ok)
                    return ok

                fast_bls._native = counted if engine == "rust" else None
                start = time.perf_counter()
                cpu = time.process_time()
                result = task()
                elapsed = time.perf_counter() - start
                cpu = time.process_time() - cpu
                if engine == "rust" and (not calls or not all(calls)):
                    raise ValueError("fallback")
                digest = retention.digest(result)
                digests.add(digest)
                results.append(
                    dict(
                        tic=tic,
                        sector=n,
                        samples=len(t),
                        source=rec["sha256"],
                        task=name,
                        engine=engine,
                        elapsed=elapsed,
                        cpu=cpu,
                        digest=digest,
                    )
                )
                print(
                    tic,
                    n,
                    name,
                    engine,
                    round(cpu, 4),
                    round(elapsed, 4),
                    digest[:8],
                    flush=True,
                )
            if len(digests) != 1:
                raise ValueError("output mismatch")
    if len(results) != 8 * limit:
        raise ValueError("Insufficient distinct sectors")
    for kind in ["transit", "split"]:
        for key in ["cpu", "elapsed"]:
            before, after = [
                sum(r[key] for r in results if r["task"] == kind and r["engine"] == eng)
                for eng in ["astropy", "rust"]
            ]
            print(kind, key, before, after, before / after)
    Path("exports/bls-timings.json").write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--sectors", type=int, default=3)
    run(parser.parse_args().sectors)
