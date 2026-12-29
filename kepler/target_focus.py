"""Run independent cached photometry tasks on existing instances, retaining provenance."""

import io
import json
import uuid
import zipfile

import numpy as np
from astropy.io import fits

from . import autonomy as a
from . import store

from .local_focus import EXPORTS, PROFILE, TIC

ROOT = EXPORTS / PROFILE.get("folder", "focus")


def make_plan(tic, period, epoch, duration, workers, sectors):
    if (
        not workers
        or not sectors
        or not (
            0 < duration < period / 8 and np.isfinite(epoch) and np.isfinite(period)
        )
    ):
        raise ValueError("Need active workers, cached sectors and a valid ephemeris")
    tasks = [(n, flux) for n in sectors for flux in ("PDCSAP_FLUX", "SAP_FLUX")]
    if tic == TIC:
        tasks.extend(
            (n, "QLP") for n in PROFILE.get("qlp", []) if (ROOT / f"qlp{n}.fits").is_file()
        )
        edge = PROFILE.get("edge")
        if edge and (ROOT / f"free/s{edge}.zip").is_file():
            tasks.append((edge, "edge"))
    return dict(
        token=uuid.uuid4().hex,
        tic=tic,
        period=period,
        epoch=epoch,
        duration=duration,
        jobs=[
            dict(sector=n, method=m, worker=workers[i % len(workers)])
            for i, (n, m) in enumerate(tasks)
        ],
    )


def start(tic, period, epoch, duration):
    db = a.reader()
    ids = [
        r[0]
        for r in db.execute(
            "select id from search_instances where state='active' order by id"
        )
    ]
    sectors = [
        r[0]
        for r in db.execute(
            """select sector from auto_queue where tic=? and state='done'
    and json_extract(result,'$.recycled') is null order by sector""",
            (tic,),
        )
    ]
    plan = make_plan(tic, period, epoch, duration, ids, sectors)
    a.put(target_focus=plan)
    return plan


def read(tic, sector, method):
    if method in ("QLP", "edge"):
        if tic != TIC:
            raise ValueError("External input unavailable")
        if method == "edge":
            path = ROOT / f"free/s{int(sector)}.zip"
            with zipfile.ZipFile(path) as z:
                (entry,) = z.infolist()
                if entry.file_size > 12000000 or sector != PROFILE.get("edge"):
                    raise ValueError("Unexpected cutout")
                data = io.BytesIO(z.read(entry))
        else:
            path = ROOT / f"qlp{sector}.fits"
            data = path
        digest = store.sha(path)
    else:
        ds = store.cached_dataset(f"tic-{tic}-s{sector}")
        if not ds:
            raise ValueError("No cached observation")
        rec = ds["files"][0]
        data = store.blob(rec)
        digest = rec["sha256"]
    with fits.open(data, memmap=False) as hd:
        if int(hd[0].header["SECTOR"]) != sector:
            raise ValueError("Sector mismatch")
        d = hd[1].data
        h = hd[1].header
        t = d["TIME"] + h["BJDREFI"] + h.get("BJDREFF", 0)
        if method == "edge":
            from astropy.wcs import WCS

            xy = WCS(hd[2].header, naxis=2).all_world2pix(
                [PROFILE["position"]], 0
            )[0]
            if not np.all(abs(xy - 2) < 0.6):
                raise ValueError("Cutout coordinates changed")
            f = d["FLUX"][:, 1:4, 3:5].astype(float).sum((1, 2))
        else:
            if int(hd[0].header["TICID"]) != tic:
                raise ValueError("TIC mismatch")
            col = (
                ("DET_FLUX" if "DET_FLUX" in d.names else "KSPSAP_FLUX")
                if method == "QLP"
                else method
            )
            f = d[col].astype(float)
        good = (d["QUALITY"] == 0) & np.isfinite(t + f) & (f > 0)
        return t[good], f[good], digest


def depths(t, f, period, epoch, duration):
    if len(t) < 20 or np.any(np.diff(t) <= 0):
        raise ValueError("Insufficient ordered data")

    def measure(shift):
        values = []
        for j in range(
            int(np.floor((t[0] - epoch) / period)) - 1,
            int(np.ceil((t[-1] - epoch) / period)) + 1,
        ):
            mid = epoch + (j + shift) * period
            b, c, i, k, right_start, r = np.searchsorted(
                t, mid + duration * np.array([-2.5, -1, -0.5, 0.5, 1, 2.5])
            )
            if min(c - b, k - i, r - right_start) < max(
                3, 0.45 * duration / np.median(np.diff(t))
            ):
                continue
            base = (np.median(f[b:c]) + np.median(f[right_start:r])) / 2
            values.append(
                dict(cycle=j, ppm=round(1e6 * (1 - np.median(f[i:k]) / base)))
            )
        return values

    def med(v):
        return round(np.median([e["ppm"] for e in v])) if v else None

    primary = measure(0)
    control = [
        med(measure(x))
        for x in np.arange(1, 200) / 200
        if min(x, 1 - x) * period > 3 * duration
    ]
    valid = [x for x in control if x is not None]
    return dict(
        events=primary,
        primary=med(primary),
        half=med(measure(0.5)),
        controls=len(valid),
        at_least_as_deep=sum(x >= med(primary) for x in valid) if primary else None,
    )


def results(plan):
    return [a.get(f"focus_{plan['token']}_{i}") for i in range(len(plan["jobs"]))]


def step(worker):
    plan = a.get("target_focus")
    if not plan:
        return False
    from .instances import status

    for i, job in enumerate(plan["jobs"]):
        if job["worker"] != worker:
            continue
        key = f"focus_{plan['token']}_{i}"
        if a.get(key):
            continue
        status(
            worker, f"Focus · TIC {plan['tic']} · S{job['sector']} · {job['method']}"
        )
        try:
            t, f, digest = read(plan["tic"], job["sector"], job["method"])
            result = dict(
                sha256=digest,
                **depths(t, f, plan["period"], plan["epoch"], plan["duration"]),
            )
        except Exception as exc:
            result = dict(error=str(exc)[:180])
        a.put(**{key: dict(**job, **result)})
        return True
    return False


def selected(tic, period):
    if tic == TIC and abs(period - PROFILE["period"]) < 0.04:
        return start(tic, PROFILE["period"], PROFILE["epoch"], PROFILE["duration"])
    row = (
        a.reader()
        .execute(
            """select spec from expert_cases where tic=? and state='inspect'
        order by abs(period-?) limit 1""",
            (tic, period),
        )
        .fetchone()
    )
    if not row:
        raise ValueError("No vetted ephemeris available")
    f = json.loads(row[0])["fit"]
    return start(tic, f["period_d"], f["epoch_bjd_tdb"], f["duration_h"] / 24)
