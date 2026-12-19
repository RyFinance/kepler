"""Independent low-priority pixel backfill with one disposable FITS file."""

import fcntl
import json
import time
from tempfile import TemporaryDirectory

from . import autonomy as a
from . import field
from . import store as s


def next_field():
    with a.db() as c:
        return c.execute("""
        SELECT seq, sector, tic, result FROM auto_queue
        WHERE state='done' AND json_extract(result,'$.image') IS NULL
        AND coalesce(json_extract(result,'$.pixel_attempts'),0)<3
        AND coalesce(json_extract(result,'$.retry_at'),0) <= unixepoch()
        ORDER BY tic IN (SELECT tic FROM auto_queue WHERE json_extract(result,'$.unmatched')>0) DESC,
                 json_extract(result,'$.pending_catalog') IS NULL,
                 json_extract(result,'$.pixel_error') IS NULL,
                 coalesce(json_extract(result,'$.review'),0) DESC,
                 coalesce(json_extract(target,'$.priority'),0) DESC,
                 coalesce(json_extract(result,'$.field_priority'),0) DESC, seq LIMIT 1
        """).fetchone()


def step(row):
    i, n, tic, raw = row
    result = json.loads(raw)
    a.put(field_status=f"Checking S{n} · TIC {tic}")
    try:
        if "pending_catalog" in result:
            image = field.match_catalog(result["pending_catalog"])
        else:
            with TemporaryDirectory(dir=s.ROOT) as tmp:
                from pathlib import Path

                image = field.inspect(
                    s.dataset(f"tic-{tic}-s{n}"), Path(tmp) / "field.fits"
                )
        result.pop("pending_catalog", None)
        result.pop("retry_at", None)
        result["image"] = image
        result["unmatched"] = sum(p["unmatched"] for p in image["peaks"])
        result.pop("pixel_error", None)
    except Exception as exc:
        result["pixel_attempts"] = result.get("pixel_attempts", 0) + 1
        result["retry_at"] = int(time.time()) + 900 * result["pixel_attempts"]
        if isinstance(exc, field.CatalogUnavailable):
            result["pending_catalog"] = exc.image
        result["pixel_error"] = str(exc)[:200]
    with a.db() as c:
        saved = c.execute(
            "UPDATE auto_queue SET result=? WHERE seq=? AND state='done' AND result=?",
            (s.dumps(result), i, raw),
        ).rowcount
    if saved:
        a.alert(i, n, dict(tic=tic), result)


def main():
    s.ROOT.mkdir(parents=True, exist_ok=True)
    with (s.ROOT / "fields.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        while a.get("enabled"):
            delay, reason = a.pace()
            if reason:
                return a.put(field_status="Resting · " + reason)
            if reason := a.storage_status()["download_wait"]:
                return a.put(field_status="Waiting · " + reason)
            row = next_field()
            if not row:
                return a.put(field_status="Waiting for more light curves")
            step(row)
            time.sleep(delay)
        a.put(field_status="Paused")


if __name__ == "__main__":
    main()
