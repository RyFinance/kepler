"""Prepare one week of on-demand TESS scanning with existing local manifests."""

from kepler import autonomy as a
from kepler import runway, survey


def main():
    state = a.storage_status()
    if (
        a.pace()[1]
        or state["download_wait"]
        or min(state["disk_headroom_gib"], state["growth_headroom_gib"]) < 1.01
    ):
        raise SystemExit("Insufficient storage headroom or resource guard active.")
    known, refs = survey.known()
    batch, count = runway.stage(known, refs)
    plan = runway.configure(start=True)
    print(
        f"Batch {batch} · {count:,} new queued observations · {plan['seconds']} seconds per slot"
    )


if __name__ == "__main__":
    main()
