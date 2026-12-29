"""Continuous survey with four preferential reviewers and bounded intake."""

import os
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

import numpy as np

from . import autonomy as a
from . import instances, recurrence, triage
from . import store as s

MIB = 1024**2
# SQLite, plots, compression scratch and measurements already in progress.
RESERVE = 320 * MIB
SLOT = 64 * MIB
WORKERS = 13
REVIEWERS = 4


def screen(fit):
    """Phase controls on the same sector. This is only a rejection screen."""
    table = fit["table"]
    t = np.asarray(table["bjd_tdb"])
    check = recurrence.check(t, table["raw_flux"], fit)
    span = np.ptp(t)
    return dict(
        state=check["state"],
        covered=check["covered"],
        higher=check["higher"],
        controls=check["controls"],
        adequate=bool(
            len(t) >= 500
            and span >= 10
            and len(t) * np.median(np.diff(t)) >= 0.55 * span
        ),
    )


@contextmanager
def reserve(limit, path):
    """Book transfer space before opening the network. Crashes release the locks."""
    with ExitStack() as leases:
        with instances.lock("intake", wait=True):
            state = a.storage_status()
            if state["download_wait"] or state["storage_limit"]:
                raise s.StorageHold("Intake on hold")
            available = (
                min(state["growth_headroom_gib"], state["disk_headroom_gib"]) * a.GIB
            )
            slots = int((available - RESERVE) // SLOT)
            needed = (limit + SLOT - 1) // SLOT
            # Count high-numbered leases too if the budget shrank during a transfer.
            busy = 0
            for slot in range(WORKERS + 2):
                name = f"workers/transfer-{slot}"
                if needed:
                    if leases.enter_context(instances.lock(name)):
                        needed -= 1
                    else:
                        busy += 1
                elif instances.busy(name):
                    busy += 1
            if needed or busy + (limit + SLOT - 1) // SLOT > slots:
                raise s.StorageHold("Waiting for transfer space")
        try:
            yield
        finally:
            # Account even for partial downloads between filesystem measurements.
            if path.exists():
                with instances.lock("intake", wait=True):
                    a.put(stream_bytes=a.get("stream_bytes", 0) + path.stat().st_size)


def step(identifier):
    db = a.reader()
    pending = len(
        db.execute(
            "SELECT seq FROM cache_sweep WHERE outcome IS NULL LIMIT 32"
        ).fetchall()
    )
    paused = a.get("downloads_paused", False)
    guard = "downloads paused" if paused else a.storage_status()["download_wait"]
    if not guard and a.get("archive_health", {}).get("until", 0) > time.time():
        guard = "archive retry cooldown"
    # Steal scans when caught up. Everyone drains the queue at the high watermark.
    saturated = pending >= 2 * WORKERS
    reviewers = min(WORKERS, max(REVIEWERS, (pending + 1) // 2))
    review = identifier > WORKERS - reviewers or saturated or guard
    if pending and review and triage.step(identifier):
        return True
    prefer_local = guard or (not pending and identifier == WORKERS)
    if a.get("stellar_followup", False) and prefer_local:
        from . import stellar_checks

        if stellar_checks.step(identifier):
            return True
    if not guard and not saturated and instances.scan_one(identifier):
        return True
    if pending and not review and triage.step(identifier):
        return True
    if not prefer_local and a.get("stellar_followup", False):
        from . import stellar_checks

        if stellar_checks.step(identifier):
            return True
    if guard:
        instances.status(
            identifier, "Downloads paused" if paused else f"Cached work · {guard}"
        )
    else:
        instances.status(identifier, "Waiting for survey work")
    return False


def release_studies(db):
    """A finished calibration no longer needs to pin an otherwise weak source."""
    db.execute("""CREATE INDEX IF NOT EXISTS sweep_study ON cache_sweep(seq)
                  WHERE tier='study' AND outcome='kept'""")
    return db.execute("""UPDATE cache_sweep SET outcome=NULL,tier='live',detail=NULL,worker=NULL
        WHERE seq IN (SELECT w.seq FROM cache_sweep w CROSS JOIN auto_queue q ON w.seq=q.seq
          JOIN rd_star r ON r.tic=q.tic JOIN rd_round b USING(family,num)
          WHERE w.tier='study' AND w.outcome='kept' AND b.decision IS NOT NULL
          AND q.state='done' AND json_extract(q.result,'$.recycled') IS NULL
          AND json_extract(q.result,'$.reactivated') IS NULL LIMIT 16)""").rowcount


def workspace_bytes(root):
    """Count the checkout once, excluding hard links already billed to the data store."""
    seen = set()

    def fail(exc):
        raise exc

    total = 0
    for folder, dirs, files in os.walk(root, onerror=fail):
        if Path(folder).resolve() == s.ROOT.resolve():
            dirs.clear()
            continue
        for name in files:
            try:
                info = os.lstat(os.path.join(folder, name))
            except FileNotFoundError:
                continue
            if info.st_nlink > 1:
                identity = info.st_dev, info.st_ino
                if identity in seen:
                    continue
                seen.add(identity)
                try:
                    peer = (s.ROOT / name).lstat()
                except FileNotFoundError:
                    pass
                else:
                    if identity == (peer.st_dev, peer.st_ino):
                        continue
            total += info.st_blocks * 512
    return total


def refresh_budget():
    """Reduce data intake if the checkout grows. Respect smaller user limits."""
    root = a.get("stream_workspace")
    if not root:
        return
    emergency = min(a.MAX_PROJECT, a.get("emergency_cap_bytes") or 30_000_000_000)
    try:
        extra = workspace_bytes(Path(root))
    except OSError:
        extra = None
    available = 0 if extra is None else max(0, emergency - extra)
    baseline = a.get("baseline", 0)
    current = a.get("growth_limit_gib", 3.5)
    prior = a.get("project_budget", {})
    configured = prior["configured"] if current == prior.get("applied") else current
    applied = min(configured, (available - baseline) / a.GIB)
    a.put(
        growth_limit_gib=applied,
        project_budget=dict(
            at=time.time(),
            workspace=extra,
            configured=configured,
            applied=applied,
            available=available,
        ),
    )


def maintain():
    """Called by the one-minute survey agent even while intake is on hold."""
    from . import fleet

    delay, reason = a.pace()
    if reason:
        return
    fleet.overnight(delay)
    refresh_budget()
    instances.ensure_running()
    if (
        a.get("stellar_followup", False)
        and a.storage_status()["growth_headroom_gib"] > 0.16
    ):
        from . import stellar_checks

        stellar_checks.plan()
        stellar_checks.validate_repeats()
    with a.db() as db:
        if triage.enabled(db):
            release_studies(db)
    wal = s.ROOT / "index.sqlite3-wal"
    if wal.exists() and wal.stat().st_size > 96 * MIB:
        with a.db() as db:
            db.execute("PRAGMA busy_timeout=100")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
