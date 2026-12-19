"""Keep instance workers and extra low-priority survey scanners alive."""

import fcntl
import os
import subprocess
import sys
import time
from pathlib import Path

from kepler import autonomy as a
from kepler import instances
from kepler import store as s

ROOT = Path(__file__).resolve().parents[1]
SELF = Path(__file__).resolve()
LOG = ROOT / "agent-ms" / "supervise.log"
CHILD_LOG = ROOT / "agent-ms" / "scan_helpers.log"
SLOTS = int(os.environ.get("KEPLER_SCAN_HELPERS", "3"))


def log(message):
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}", flush=True)


def child_env():
    env = dict(
        os.environ,
        PYTHONPATH=str(ROOT),
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
        VECLIB_MAXIMUM_THREADS="1",
    )
    return env


def scan_helper(slot):
    if not a.get("enabled"):
        return None
    lockdir = s.ROOT / "helpers"
    lockdir.mkdir(parents=True, exist_ok=True)
    path = lockdir / f"scan-{slot}.lock"
    with path.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return None
        fd = handle.fileno()
        CHILD_LOG.parent.mkdir(parents=True, exist_ok=True)
        with CHILD_LOG.open("ab") as logfile:
            process = subprocess.Popen(
                [sys.executable, "-m", "kepler.cli", "auto", "helper"],
                cwd=str(ROOT),
                env=child_env(),
                pass_fds=(fd,),
                stdin=subprocess.DEVNULL,
                stdout=logfile,
                stderr=logfile,
                start_new_session=True,
            )
        return process.pid


def main():
    log(f"supervisor start pid={os.getpid()} helper_slots={SLOTS}")
    while True:
        try:
            instances.ensure_running()
        except Exception as exc:
            log(f"instance supervisor error: {type(exc).__name__} {str(exc)[:160]}")
        for slot in range(SLOTS):
            try:
                pid = scan_helper(slot)
                if pid is not None:
                    log(f"spawned scan helper {slot} pid={pid}")
            except Exception as exc:
                log(
                    f"scan helper {slot} check error: "
                    f"{type(exc).__name__} {str(exc)[:160]}"
                )
        time.sleep(20)


if __name__ == "__main__":
    main()
