"""Install a small local macOS launcher backed by a pinned checkout."""

import plistlib
import shlex
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
app = Path.home() / "Applications" / "Kepler.app" / "Contents"
if sys.platform != "darwin":
    raise SystemExit("The launcher requires macOS")
if app.exists() and not (app / "MacOS/kepler-local").is_file():
    raise SystemExit("A different Kepler.app is installed")
(app / "MacOS").mkdir(parents=True, exist_ok=True)
(app / "Info.plist").write_bytes(
    plistlib.dumps(
        dict(
            CFBundleExecutable="kepler-local",
            CFBundleIdentifier="org.keplerworkstation.local",
            CFBundleName="Kepler",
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
    + " || exit 1\nexec .venv/bin/python -m kepler.cli desktop\n"
)
launcher.chmod(0o755)
print(app.parent)
