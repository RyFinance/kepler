"""Independent low-priority pixel backfill with one disposable FITS file."""

import fcntl
import json
import time
from tempfile import TemporaryDirectory

from . import autonomy as a
from . import field
from . import store as s

ELIGIBLE = """state='done' AND json_extract(result,'$.image') IS NULL
        AND coalesce(json_extract(result,'$.pixel_attempts'),0)<3"""
PRIORITIES = """json_extract(result,'$.pending_catalog') IS NULL,
                 json_extract(result,'$.pixel_error') IS NULL,
                 coalesce(json_extract(result,'$.review'),0) DESC,
                 coalesce(json_extract(target,'$.priority'),0) DESC,
                 coalesce(json_extract(result,'$.field_priority'),0) DESC, seq"""


def next_field():
    # Check the small set of unmatched fields first. An IN expression in
    # ORDER BY otherwise forces a full sort on every single backfill.
    with a.db() as c:
        c.execute("""CREATE INDEX IF NOT EXISTS field_unmatched ON auto_queue(tic)
            WHERE json_extract(result,'$.unmatched')>0""")
        c.execute(f"""CREATE INDEX IF NOT EXISTS field_priority_queue ON auto_queue({PRIORITIES})
                       WHERE {ELIGIBLE}""")
        for source, restriction in [
            (
                "queue_by_state_tic",
                "AND tic IN (SELECT tic FROM auto_queue INDEXED BY field_unmatched WHERE json_extract(result,'$.unmatched')>0)",
            ),
            ("field_priority_queue", ""),
        ]:
            row = c.execute(f"""SELECT seq,sector,tic,result FROM auto_queue INDEXED BY {source}
                WHERE {ELIGIBLE} {restriction}
                AND coalesce(json_extract(result,'$.retry_at'),0)<=unixepoch()
                ORDER BY {PRIORITIES} LIMIT 1""").fetchone()
            if row:
                return row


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
                    s.cached_dataset(f"tic-{tic}-s{n}") or s.dataset(f"tic-{tic}-s{n}"),
                    Path(tmp) / "field.fits",
                )
        result.pop("pending_catalog", None)
        result.pop("retry_at", None)
        result["image"] = image
        result["unmatched"] = sum(p["unmatched"] for p in image["peaks"])
        result.pop("pixel_error", None)
    except s.StorageHold:
        return a.put(field_status="Waiting for transfer space")
    except Exception as exc:
        if isinstance(exc, field.CatalogUnavailable):
            result["pending_catalog"] = exc.image
        if isinstance(exc, field.CatalogUnavailable) and isinstance(
            exc.error, s.StorageHold
        ):
            # Keep the measured stack, even when the first catalog request is blocked.
            a.put(field_status="Waiting for transfer space")
            result["retry_at"] = int(time.time()) + 30
        else:
            result["pixel_attempts"] = result.get("pixel_attempts", 0) + 1
            result["retry_at"] = int(time.time()) + 900 * result["pixel_attempts"]
            result["pixel_error"] = str(exc)[:200]
    with a.db() as c:
        saved = c.execute(
            "UPDATE auto_queue SET result=? WHERE seq=? AND state='done' AND result=?",
            (s.dumps(result), i, raw),
        ).rowcount
    if saved:
        a.alert(i, n, dict(tic=tic), result)


def wait_for_storage():
    """Catch short openings between scans without waiting a full launchd cycle."""
    deadline = time.monotonic() + 55
    while a.get("enabled"):
        reason = a.storage_status()["download_wait"]
        if not reason:
            return True
        status = "Waiting · " + reason
        if a.get("field_status") != status:
            a.put(field_status=status)
        if reason != "automatic cleanup" or time.monotonic() >= deadline:
            return False
        time.sleep(5)
        if a.pace()[1]:
            return False
    return False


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
            if not wait_for_storage():
                return
            row = next_field()
            if not row:
                return a.put(field_status="Waiting for more light curves")
            step(row)
            time.sleep(delay)
        a.put(field_status="Paused")


if __name__ == "__main__":
    main()
