"""Catch up on immutable restored light curves under the normal survey guards."""

import json
import os
import time
from pathlib import Path

from kepler import compact


def main():
    os.nice(12)
    result = compact.catch_up(full=True)
    if result:
        print(result, flush=True)
        Path(f"exports/compact-restored-{int(time.time())}.json").write_text(
            json.dumps(result)
        )


if __name__ == "__main__":
    main()
