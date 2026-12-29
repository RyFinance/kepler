"""Install a small local macOS launcher backed by a pinned checkout."""

import plistlib
import shlex
import sys
import tomllib
from pathlib import Path

name = "Kepler"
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
            CFBundleIdentifier="org.keplerworkstation.local",
            CFBundleName=name,
            CFBundlePackageType="APPL",
            CFBundleVersion="2",
            CFBundleShortVersionString=tomllib.loads(
                (root / "pyproject.toml").read_text()
            )["project"]["version"],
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
# Retire only the unmodified launcher created for this specific checkout.
old = app.parent.with_name("Kepler Atlas.app")
stub = old / "Contents/MacOS/kepler-local"
if (
    stub.is_file()
    and not old.is_symlink()
    and stub.read_bytes()
    == launcher.read_bytes().replace(b"kepler.cli desktop", b"kepler.cli universe")
):
    import shutil
    import tempfile

    backup = Path(tempfile.mkdtemp(prefix=".Kepler-launcher-", dir=app.parent.parent))
    shutil.move(str(old), str(backup / "Atlas.backup"))
    print("Previous shortcut backed up at", backup)
print(app.parent)
