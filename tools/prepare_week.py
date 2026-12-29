"""Prepare one week of on-demand TESS scanning with existing local manifests."""

from kepler import autonomy as a
from kepler import runway


def main():
    state = a.storage_status()
    if (
        a.pace()[1]
        or state["download_wait"]
        or min(state["disk_headroom_gib"], state["growth_headroom_gib"]) < 1.01
    ):
        raise SystemExit("Insufficient storage headroom or resource guard active.")
    a.put(full_speed_refill=True)
    count = runway.replenish(force=True)
    queued, hourly, goal = runway.capacity(a.reader())
    print(
        f"Added {count:,} · {queued:,} queued · peak {hourly:,}/hour · seven-day target {goal:,} · full speed"
    )


if __name__ == "__main__":
    main()
