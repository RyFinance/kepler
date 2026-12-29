"""Install or remove this checkout's per-user macOS survey timer."""

import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path

FIELDS = "--fields" in sys.argv
LABEL = "org.keplerresearch.fields" if FIELDS else "org.keplerresearch.survey"
REPORTS = "--reports" in sys.argv
if REPORTS:
    LABEL = "org.keplerresearch.reports"
CLEANUP = "--cleanup" in sys.argv
if CLEANUP:
    LABEL = "org.keplerresearch.cleanup"
RESEARCH = "--research" in sys.argv
if RESEARCH:
    LABEL = "org.keplerresearch.research"
DISTANT = "--distant" in sys.argv
if DISTANT:
    LABEL = "org.keplerresearch.distant"
ROOT = Path(__file__).resolve().parents[1]
DOMAIN = f"gui/{os.getuid()}"
PLIST = Path.home() / "Library" / "LaunchAgents" / (LABEL + ".plist")


def configure(action):
    if action not in ("install", "remove"):
        raise ValueError("Use install or remove")
    if PLIST.exists():
        current = plistlib.loads(PLIST.read_bytes())
        if current.get("WorkingDirectory") != str(ROOT):
            raise ValueError("Different checkout already configured")
        subprocess.run(
            ["launchctl", "bootout", DOMAIN + "/" + LABEL],
            check=False,
            capture_output=True,
        )
        PLIST.unlink()
    if action == "install":
        env = {
            k: "1"
            for k in (
                "OPENBLAS_NUM_THREADS",
                "OMP_NUM_THREADS",
                "VECLIB_MAXIMUM_THREADS",
            )
        }
        if os.environ.get("KEPLER_HOME"):
            env["KEPLER_HOME"] = str(Path(os.environ["KEPLER_HOME"]).resolve())
        job = dict(
            Label=LABEL,
            WorkingDirectory=str(ROOT),
            ProgramArguments=[sys.executable, "-m", "kepler.distant_worker", "tick"]
            if DISTANT
            else [sys.executable, "-u", "-m", "kepler.research"]
            if RESEARCH
            else [sys.executable, "-u", "-m", "kepler.cycle"]
            if CLEANUP
            else [sys.executable, "-m", "kepler.survey_reports"]
            if REPORTS
            else [sys.executable, "-m", "kepler.field_worker"]
            if FIELDS
            else [sys.executable, "-m", "kepler.cli", "auto", "tick"],
            StartInterval=900 if DISTANT else 60 if RESEARCH else 30 if CLEANUP else 300 if REPORTS else 60,
            RunAtLoad=True,
            # Background disk throttling can stall readers for minutes and pin the WAL.
            # Keep the nice CPU priority, but allow SQLite reads to finish promptly.
            ProcessType="Standard",
            Nice=2 if CLEANUP else 10,
            EnvironmentVariables=env,
        )
        PLIST.parent.mkdir(parents=True, exist_ok=True)
        PLIST.write_bytes(plistlib.dumps(job))
        # bootout may still be unregistering the previous process.
        for attempt in range(5):
            result = subprocess.run(
                ["launchctl", "bootstrap", DOMAIN, str(PLIST)], capture_output=True
            )
            if not result.returncode:
                break
            if attempt == 4 or result.returncode != 5:
                raise RuntimeError(result.stderr.decode(errors="replace"))
            time.sleep(0.5 * (attempt + 1))


if __name__ == "__main__":
    configure(sys.argv[1])
