"""Pack small survey documents byte-for-byte to avoid one APFS block per run."""

import gzip
import hashlib
import json
import re
import shutil
import sqlite3
import stat
import time
from contextlib import closing

from . import autonomy as a
from . import instances
from . import store as s


def location():
    return s.ROOT / "survey-results.sqlite"


def read(rid, expected):
    path = location()
    if not path.is_file():
        return
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
    ) as db:
        row = db.execute("SELECT body FROM documents WHERE run=?", (rid,)).fetchone()
    if row:
        if hashlib.sha256(row[0]).hexdigest() != expected:
            raise ValueError("Archived survey result has changed")
        return row[0]


def pack(db, rows):
    pending = []
    for rid, sha in rows:
        if not re.fullmatch("[0-9a-f]{16}", rid):
            continue
        path = s.ROOT / (rid + ".json.gz")
        try:
            info = path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > 3000
                or info.st_blocks * 512 <= info.st_size + 256
            ):
                continue
            data = path.read_bytes()
        except FileNotFoundError:
            continue
        if hashlib.sha256(data).hexdigest() != sha or not json.loads(
            gzip.decompress(data)
        ).get("plot_digest"):
            continue
        pending.append((rid, path, info, data))
    # Append only. If interrupted after commit both copies remain valid.
    with db:
        db.executemany(
            "INSERT OR IGNORE INTO documents VALUES(?,?)",
            ((rid, data) for rid, _, _, data in pending),
        )
    removed = 0
    for rid, path, before, data in pending:
        if db.execute("SELECT body FROM documents WHERE run=?", (rid,)).fetchone() != (
            data,
        ):
            continue
        try:
            after = path.lstat()
            if (after.st_ino, after.st_ctime_ns, after.st_nlink) == (
                before.st_ino,
                before.st_ctime_ns,
                1,
            ) and path.read_bytes() == data:
                path.unlink()
                removed += 1
        except FileNotFoundError:
            pass
    return removed


def sweep(seconds=15):
    end = time.monotonic() + seconds
    count = 0
    with instances.lock("survey-results") as held:
        if not held or not a.get("archive_small_results", False):
            return
        with closing(sqlite3.connect(location(), timeout=10)) as db:
            db.execute("PRAGMA page_size=16384")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA fullfsync=ON")
            db.execute(
                "CREATE TABLE IF NOT EXISTS documents(run TEXT PRIMARY KEY,body BLOB NOT NULL)"
            )
            db.execute("CREATE TABLE IF NOT EXISTS progress(cursor INTEGER)")
            row = db.execute("SELECT cursor FROM progress").fetchone()
            cursor = row[0] if row else 0
            while (
                time.monotonic() < end
                and a.get("enabled")
                and a.get("archive_small_results", False)
            ):
                if (
                    a.pace()[1]
                    or shutil.disk_usage(s.ROOT).free
                    < (a.get("reserve_gib", 10) + 0.15) * a.GIB
                ):
                    break
                rows = (
                    a.reader()
                    .execute(
                        """SELECT rowid,id,json_extract(data,'$.sha256') FROM records
                    WHERE rowid>? AND kind='run' AND json_extract(data,'$.compact_plots')=1
                    AND unixepoch(created)<unixepoch()-600 ORDER BY rowid LIMIT 512""",
                        (cursor,),
                    )
                    .fetchall()
                )
                if not rows:
                    break
                count += pack(db, [(rid, sha) for _, rid, sha in rows])
                cursor = rows[-1][0]
                with db:
                    db.execute("DELETE FROM progress")
                    db.execute("INSERT INTO progress VALUES(?)", (cursor,))
    return count
