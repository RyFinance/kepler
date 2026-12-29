"""Immutable blobs and small, addressable observation collections."""

import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import requests
from astropy.io import fits

ROOT = Path(
    os.environ.get("KEPLER_HOME", Path.home() / "Library/Application Support/Kepler")
)
LIMIT = 64 * 1024**2


def now():
    return datetime.now(UTC).isoformat()


def uid():
    return uuid.uuid4().hex[:16]


def dumps(o):
    return json.dumps(
        o, default=lambda x: x.tolist(), allow_nan=False, ensure_ascii=False
    )


def sha(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


_schemas = set()


class _Connection(sqlite3.Connection):
    """Release SQLite page caches when a transaction context exits."""

    def __exit__(self, *exc):
        try:
            return super().__exit__(*exc)
        finally:
            self.close()


def db():
    ROOT.mkdir(parents=True, exist_ok=True)
    path = str(ROOT / "index.sqlite3")
    conn = sqlite3.connect(path, timeout=10, factory=_Connection)
    if path not in _schemas:
        # A long comparison query must not block writes from all the scanners.
        if conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
 CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY,kind TEXT,created TEXT,data TEXT);
 CREATE INDEX IF NOT EXISTS records_by_kind ON records(kind);
 CREATE INDEX IF NOT EXISTS runs_by_dataset ON records(json_extract(data,'$.dataset')) WHERE kind='run';
 CREATE INDEX IF NOT EXISTS datasets_by_key ON records(json_extract(data,'$.key')) WHERE kind='dataset';
 CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,state TEXT,config TEXT);
 CREATE TABLE IF NOT EXISTS tasks(job TEXT,idx INTEGER,state TEXT,run TEXT,error TEXT,PRIMARY KEY(job,idx));
 """)
        _schemas.add(path)
    return conn


def save(key, kind, data):
    with db() as c:
        c.execute(
            "insert into records values(?,?,?,?)", (key, kind, now(), dumps(data))
        )
    return data


def get(key, kind=None):
    with db() as c:
        r = c.execute("select data,kind from records where id=?", (key,)).fetchone()
    if not r or kind and kind != r[1]:
        raise ValueError(f"No {kind or 'record'} {key}")
    return json.loads(r[0])


def listing(kind):
    with db() as c:
        return [
            json.loads(row[0])
            for row in c.execute(
                "select data from records where kind=? order by rowid desc", (kind,)
            )
        ]


def count(kind):
    with db() as c:
        return c.execute(
            "SELECT count(*) FROM records WHERE kind=?", (kind,)
        ).fetchone()[0]


def run_headers(after=0, *, limit=-1, offset=0):
    """Small history projection. Reading full manifests here scales poorly."""
    with db() as c:
        return c.execute(
            """SELECT rowid,id,json_extract(data,'$.name'),json_extract(data,'$.engine'),
            json_extract(data,'$.summary.model'),json_extract(data,'$.started')
            FROM records WHERE kind='run' AND rowid>? ORDER BY rowid DESC LIMIT ? OFFSET ?""",
            (after, limit, offset),
        ).fetchall()


def latest_run(dataset):
    with db() as c:
        row = c.execute(
            """SELECT id FROM records WHERE kind='run' AND
             json_extract(data,'$.dataset')=? ORDER BY rowid DESC LIMIT 1""",
            (dataset,),
        ).fetchone()
        return row[0] if row else None


class DatasetIndex:
    """Share one view of append-only dataset headers across desktop pages."""

    def __init__(self):
        self.after = 0
        self.headers = {}

    def refresh(self):
        with db() as c:
            rows = c.execute(
                """SELECT rowid,json_extract(data,'$.key'),id,json_extract(data,'$.name'),
                json_extract(data,'$.created'),json_extract(data,'$.files[0].role')
                FROM records WHERE kind='dataset' AND rowid>? ORDER BY rowid""",
                (self.after,),
            )
            for index, key, rid, name, created, role in rows:
                self.headers[key] = dict(id=rid, name=name, created=created, role=role)
                self.after = index
        return self.headers


def dataset_headers():
    return DatasetIndex().refresh()


def present(digest):
    if (ROOT / digest).is_file():
        return True
    from .lcpack import archive

    return len(digest) == 64 and archive(digest).is_file()


def blob(record):
    p = ROOT / record["sha256"]
    try:
        digest = sha(p)
    except FileNotFoundError:
        if record.get("role") != "lc" or not present(record["sha256"]):
            raise
        from .lcpack import open_local

        return open_local(record["sha256"])
    if digest != record["sha256"]:
        raise ValueError(f"Corrupt object {p.name}")
    return p


def validate_fits(p):
    with fits.open(p) as hdus:
        hdus.verify("exception")
        for i, h in enumerate(hdus):
            info = hdus.fileinfo(i)
            start = info["hdrLoc"]
            end = info["datLoc"] + info["datSpan"]
            if "CHECKSUM" in h.header:
                # Verify raw HDU directly, including products with CHECKSUM but no DATASUM.
                total = 0
                with open(p, "rb") as stream:
                    stream.seek(start)
                    for pos in range(start, end, 1024**2):
                        size = min(end - pos, 1024**2)
                        words = np.fromfile(stream, count=size // 4, dtype=">u4")
                        if words.nbytes != size:
                            raise ValueError("Truncated FITS data")
                        total += int(words.sum())
                if total % 4294967295:
                    raise ValueError("Invalid FITS checksum")
            if h.data is not None and h.data.size == 0:
                # TESS target pixel products may have no recorded cosmic rays.
                # Keep checksum and nonempty checks for science extensions.
                if (
                    h.name == "TARGET COSMIC RAY"
                    and isinstance(h, fits.BinTableHDU)
                    and "PIXELS" in hdus
                    and "APERTURE" in hdus
                    and hdus[0].header.get("TELESCOP") == "TESS"
                ):
                    continue
                raise ValueError("Empty FITS extension")


_transport = threading.local()


def _download(url, **kwargs):
    """Reuse an HTTPS connection only for the public TESS archive on this thread."""
    if not url.startswith("https://stpubdata.s3.amazonaws.com/tess/public/tid/"):
        return requests.get(url, **kwargs)
    if getattr(_transport, "pid", None) != os.getpid():
        _transport.session = requests.Session()
        _transport.pid = os.getpid()
    _transport.session.cookies.clear()
    return _transport.session.get(url, **kwargs)


class StorageHold(OSError):
    """A temporary capacity hold must not spend the observation's retry budget."""


def fetch(url, p, *, limit=LIMIT):
    from . import autonomy as a

    if a.get("stream_pipeline", False):
        from .pipeline import reserve

        with reserve(limit, p):
            return _fetch(url, p, limit)
    return _fetch(url, p, limit)


def _fetch(url, p, limit):
    from . import autonomy as a
    from . import stage_metrics

    if a.get("survey_cap_bytes", 0) and (
        a.get("downloads_paused", False) or a.storage_status()["cap_cleanup"]
    ):
        raise StorageHold("Offline survey cleanup · downloads blocked")
    for n in range(4):
        offset = p.stat().st_size if p.exists() else 0
        try:
            with stage_metrics.measure("headers"):
                response = _download(
                    url,
                    headers={"Range": f"bytes={offset}-", "Accept-Encoding": "identity"}
                    if offset
                    else {},
                    stream=True,
                    timeout=(15, 90),
                )
            with response as r:
                if r.status_code == 416:
                    p.unlink(missing_ok=True)
                    continue
                if r.status_code == 429:
                    with stage_metrics.measure("backoff"):
                        time.sleep(min(90, int(r.headers.get("Retry-After", "15"))))
                    continue
                r.raise_for_status()
                if r.status_code == 206 and not r.headers.get(
                    "Content-Range", ""
                ).startswith(f"bytes {offset}-"):
                    raise ValueError("Invalid range")
                if int(r.headers.get("Content-Length", 0)) > limit:
                    raise ValueError(f"File exceeds {limit // 1024**2} MiB")
                with (
                    stage_metrics.measure("body"),
                    p.open("ab" if r.status_code == 206 else "wb") as out,
                ):
                    for chunk in r.iter_content(65536):
                        if out.tell() + len(chunk) > limit:
                            raise ValueError(f"File exceeds {limit // 1024**2} MiB")
                        out.write(chunk)
                return
        except requests.RequestException as exc:
            if n == 3 or exc.response is not None and exc.response.status_code < 500:
                raise
            with stage_metrics.measure("backoff"):
                time.sleep(2**n)
    raise OSError("Request retry budget exhausted")


def acquire(role, url=None, local=None):
    from . import stage_metrics

    ROOT.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(ROOT).free < LIMIT * 2:
        raise OSError("Insufficient free disk space for acquisition")
    source = url or Path(local).name
    tmp = ROOT / (hashlib.sha256(source.encode()).hexdigest() + ".part")
    with open(str(tmp) + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if url:
            with stage_metrics.measure("transfer"):
                fetch(url, tmp)
        else:
            if Path(local).stat().st_size > LIMIT:
                raise ValueError("File exceeds 64 MiB")
            shutil.copyfile(local, tmp)
        try:
            if role in ["image", "lc"]:
                with stage_metrics.measure("validation"):
                    validate_fits(tmp)
            if role in ["ephemeris", "catalogue"]:
                json.loads(tmp.read_bytes())
            if role == "damit":
                from .parallax import read

                read(tmp)
            if not tmp.stat().st_size:
                raise ValueError("Empty file")
            digest = sha(tmp)
            dest = ROOT / digest
            if dest.exists() and sha(dest) == digest:
                tmp.unlink()
            else:
                tmp.replace(dest)
                dest.chmod(0o444)
            return dict(
                role=role,
                source=source,
                sha256=digest,
                bytes=dest.stat().st_size,
                acquired=now(),
            )
        except Exception:
            tmp.unlink(missing_ok=True)
            raise


STARS = {
    "tres2": ("TrES-2 b", "011446443"),
    "hatp7": ("HAT-P-7 b", "010666592"),
    "wasp18": ("WASP-18 b", "100100827"),
}
NAMES = {
    "eunomia": "(15) Eunomia",
    "juno": "(3) Juno",
    "hecuba": "(108) Hecuba",
    **{k: v[0] for k, v in STARS.items()},
}


def query(url, **params):
    return requests.Request("GET", url, params=params).prepare().url


def products(key):
    base = "https://damit.cuni.cz/"
    if key in ("eunomia", "juno") or key.startswith("damit-"):
        i = {"eunomia": 108, "juno": 102}.get(key) or int(key[6:])
        yield "damit", base + f"light_curves/exportAllForAsteroid/{i}/plaintext"
        yield "citations", base + f"light_curves/lcRef/{i}"
        if key == "eunomia":
            yield "reference_shape", base + "stored_files/open/92/shape.txt"
            yield (
                "reference_spin",
                base + "generated_files/open/AsteroidModel/112/spin.txt",
            )
    elif key in STARS:
        planet, num = STARS[key]
        path = (
            f"kepler/lightcurves/{num[:4]}/{num}/kplr{num}-2009166043257_llc.fits"
            if key != "wasp18"
            else "tess/tid/s0002/0000/0001/0010/0827/tess2018234235059-s0002-0000000100100827-0121-s_lc.fits"
        )
        yield "lc", "https://archive.stsci.edu/missions/" + path
        yield (
            "catalogue",
            query(
                "https://exoplanetarchive.ipac.caltech.edu/TAP/sync",
                query=f"select pl_name,pl_orbper,pl_tranmid,pl_trandep,pl_trandur,pl_refname from ps where pl_name='{planet}' and default_flag=1",
                format="json",
            ),
        )
    elif key == "hecuba":
        for frac, field, band, ccd in [
            ("379734", 522, "zr", 3),
            ("416979", 1516, "zr", 9),
            ("421285", 522, "zg", 3),
            ("464769", 522, "zg", 3),
            ("499861", 1516, "zg", 9),
        ]:
            yield (
                "image",
                query(
                    f"https://irsa.ipac.caltech.edu/ibe/data/ztf/products/sci/2019/0128/{frac}/ztf_20190128{frac}_{field:06}_{band}_c{ccd:02}_o_q2_sciimg.fits",
                    center="163.344,9.137",
                    size="0.075",
                ),
            )
        yield (
            "ephemeris",
            query(
                "https://ssd.jpl.nasa.gov/api/horizons.api",
                format="json",
                COMMAND="'108;'",
                CENTER="'I41'",
                TLIST=",".join(
                    f"'{x}'"
                    for x in [
                        "2458511.879919011",
                        "2458511.917175911",
                        "2458511.921469911",
                        "2458511.965057911",
                        "2458512.000046311",
                    ]
                ),
                QUANTITIES="'1,36'",
                ANG_FORMAT="DEG",
                CSV_FORMAT="YES",
                EXTRA_PREC="YES",
                CAL_FORMAT="JD",
                TIME_DIGITS="FRACSEC",
            ),
        )
    else:
        raise ValueError("Unknown product")


def register(key, name, files):
    id = uid()
    return save(
        id, "dataset", dict(id=id, key=key, name=name, files=files, created=now())
    )


def cached_dataset(key, *, connection=None):
    """Latest cached dataset by ID or key, with no implicit download."""
    if connection is None:
        with db() as conn:
            return cached_dataset(key, connection=conn)
    row = connection.execute(
        """
            SELECT data FROM records WHERE rowid IN (
                SELECT rowid FROM records WHERE kind='dataset' AND id=?
                UNION ALL
                SELECT rowid FROM records WHERE kind='dataset' AND json_extract(data,'$.key')=?
            ) ORDER BY rowid DESC LIMIT 1
        """,
        (key, key),
    ).fetchone()
    return json.loads(row[0]) if row else None


def dataset(key, refresh=False):
    if not refresh:
        cached = cached_dataset(key)
        if cached:
            for record in cached["files"]:
                if record["role"] == "lc" and not present(record["sha256"]):
                    from .recycle import restore

                    restore(record)
                blob(record)
            return cached
    if key.startswith("tic-"):
        from .tess import download

        return download(key, refresh)
    return register(
        key, NAMES.get(key, key), [acquire(role, url) for role, url in products(key)]
    )


def imported(role, paths, name=None):
    if role not in ["image", "lc", "csv", "damit"] or (
        role != "image" and len(paths) != 1
    ):
        raise ValueError("Use a single light curve or an image sequence")
    return register(
        "local-" + uid(),
        name or Path(paths[0]).name,
        [acquire(role, local=p) for p in paths],
    )
