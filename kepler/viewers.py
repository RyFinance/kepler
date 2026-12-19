"""Control only previously registered local Kepler viewer processes on macOS."""

import json
import os
import subprocess
import sys
from pathlib import Path

from . import store as s


def identities(pids):
    if not pids or sys.platform != "darwin":
        return {}
    result = subprocess.run(
        [
            "/bin/ps",
            "-ww",
            "-p",
            ",".join(str(int(pid)) for pid in pids),
            "-o",
            "pid=,lstart=,command=",
        ],
        capture_output=True,
        text=True,
        timeout=3,
    )
    return {
        int(pid): text
        for pid, text in (line.split(None, 1) for line in result.stdout.splitlines())
    }


def registered():
    path = s.ROOT / "desktop-viewers.json"
    if sys.platform != "darwin" or not path.exists():
        return []
    records = json.loads(path.read_text())
    current = identities([row["pid"] for row in records])
    return [
        r
        for r in records
        if r["pid"] != os.getpid() and current.get(r["pid"]) == r["identity"]
    ]


def control(pids, action):
    actions = {
        "hide": "app.hide",
        "show": "app.unhide; app.activateWithOptions(3)",
        "close": "app.terminate",
    }
    if action not in actions:
        raise ValueError("Unknown viewer action")
    allowed = {row["pid"] for row in registered()}
    if not pids or not set(pids) <= allowed:
        raise ValueError("Window has already closed or changed")
    cwd = subprocess.check_output(
        ["/usr/sbin/lsof", "-a", "-p", ",".join(map(str, pids)), "-d", "cwd", "-Fn"],
        text=True,
        timeout=4,
    )
    paths = [Path(line[1:]) for line in cwd.splitlines() if line.startswith("n")]
    if len(paths) != len(pids) or any(
        path != Path(__file__).resolve().parents[1] for path in paths
    ):
        raise ValueError("Cannot verify viewer workspace")
    script = f"""ObjC.import("AppKit");
    for (const pid of {json.dumps(pids)}) {{
        const app = $.NSRunningApplication.runningApplicationWithProcessIdentifier(pid);
        if (app && app.processIdentifier === pid) {{ {actions[action]}; }}
    }}"""
    subprocess.run(
        ["/usr/bin/osascript", "-l", "JavaScript", "-e", script], check=True, timeout=4
    )
