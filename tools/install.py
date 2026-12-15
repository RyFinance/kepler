"""Install a small local macOS launcher backed by a pinned checkout."""

import argparse
import plistlib
import shlex
import sys
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument(
    "--atlas", action="store_true", help="Install a separate shortcut to the 3D Atlas"
)
args = parser.parse_args()
name = "Kepler Atlas" if args.atlas else "Kepler"
command = "universe" if args.atlas else "desktop"
root = Path(__file__).resolve().parents[1]
app = Path.home() / "Applications" / f"{name}.app" / "Contents"
if sys.platform != "darwin":
    raise SystemExit("The launcher requires macOS")
if app.exists() and not (app / "MacOS/kepler-local").is_file():
    raise SystemExit(f"A different {name}.app is installed")
(app / "MacOS").mkdir(parents=True, exist_ok=True)
(app / "Info.plist").write_bytes(
    plistlib.dumps(
        dict(
            CFBundleExecutable="kepler-local",
            CFBundleIdentifier="org.keplerworkstation.local"
            + (".atlas" if args.atlas else ""),
            CFBundleName=name,
            CFBundlePackageType="APPL",
            CFBundleVersion="1",
            CFBundleShortVersionString="0.1.0",
            NSHighResolutionCapable=True,
        )
    )
)
launcher = app / "MacOS/kepler-local"
launcher.write_text(
    "#!/bin/sh\ncd "
    + shlex.quote(str(root))
    + f" || exit 1\nexec .venv/bin/python -m kepler.cli {command}\n"
)
launcher.chmod(0o755)
print(app.parent)
