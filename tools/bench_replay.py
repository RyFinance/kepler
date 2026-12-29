"""Local, non-mutating comparison of full plot verification across different TICs."""

import gzip
import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from kepler import autonomy as a
from kepler import cycle, retention
from kepler import store as s


def cases(count):
    with a.db() as db:
        rows = cycle.pending(db, 22000, 400)
    seen = set()
    for seq, tic, n, raw in rows:
        if tic in seen:
            continue
        fit = json.loads(raw)
        files = []
        for tag in ("stellar", "transit"):
            key = fit[tag]
            path = s.ROOT / (key + ".json.gz")
            meta = s.get(key, "run")
            if not path.is_file() or meta.get("compact_plots"):
                continue
            source = s.ROOT / meta["manifest"][0]["sha256"]
            if source.is_file():
                files.append((path, source, meta["sha256"]))
        if files:
            seen.add(tic)
            yield files
        if len(seen) >= count:
            return


def replay(files, direct):
    results = []
    for path, source, checksum in files:
        if s.sha(path) != checksum:
            raise ValueError("Input changed")
        with gzip.open(path) as f:
            data = f.read()
        doc = json.loads(data)
        digest = hashlib.sha256(data).hexdigest() if direct else retention.digest(doc)
        for key in ("table", "periodogram"):
            doc["result"][key] = None
        retention.rebuild(s.dumps(doc), digest, source=source, verify_only=True)
        results.append(digest)
    return results


def main():
    jobs = list(cases(12))
    assert len(jobs) == 12
    output = []
    expected = None
    for direct, width in [(False, 1), (True, 3), (True, 1), (True, 3), (False, 1)]:
        start = time.perf_counter()
        cpu = time.process_time()
        with ThreadPoolExecutor(width) as pool:
            results = list(pool.map(lambda files: replay(files, direct), jobs))
        row = dict(
            direct=direct,
            width=width,
            seconds=time.perf_counter() - start,
            cpu=time.process_time() - cpu,
        )
        print(row, flush=True)
        output.append(row)
        if expected is not None and results != expected:
            raise ValueError("Digest mismatch")
        expected = results
    Path("exports/replay-timing.json").write_text(
        json.dumps(dict(timings=output, digests=expected), indent=2)
    )


if __name__ == "__main__":
    main()
