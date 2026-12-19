"""Install or remove this checkout's per-user macOS survey timer."""

import os
import plistlib
import subprocess
import sys
from pathlib import Path

FIELDS = "--fields" in sys.argv
LABEL = "org.keplerresearch.fields" if FIELDS else "org.keplerresearch.survey"
REPORTS = "--reports" in sys.argv
if REPORTS:
    LABEL = "org.keplerresearch.reports"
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
            ProgramArguments=[sys.executable, "-m", "kepler.survey_reports"]
            if REPORTS
            else [sys.executable, "-m", "kepler.field_worker"]
            if FIELDS
            else [sys.executable, "-m", "kepler.cli", "auto", "tick"],
            StartInterval=300 if REPORTS else 60,
            RunAtLoad=True,
            ProcessType="Background",
            Nice=10,
            EnvironmentVariables=env,
        )
        PLIST.parent.mkdir(parents=True, exist_ok=True)
        PLIST.write_bytes(plistlib.dumps(job))
        subprocess.run(["launchctl", "bootstrap", DOMAIN, str(PLIST)], check=True)


if __name__ == "__main__":
    configure(sys.argv[1])
