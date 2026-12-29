"""Build optional local Rust accelerator without external crates."""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    compiler = shutil.which("rustc") or Path.home() / ".cargo/bin/rustc"
    with tempfile.TemporaryDirectory(dir=ROOT / "kepler") as tmp:
        lib = Path(tmp) / "_controls_native.so"
        subprocess.run(
            [
                compiler,
                "--edition=2021",
                "--crate-type=cdylib",
                "-C",
                "opt-level=3",
                "-C",
                "target-cpu=native",
                ROOT / "native/controls.rs",
                "-o",
                lib,
            ],
            check=True,
        )
        os.replace(lib, ROOT / "kepler" / lib.name)
