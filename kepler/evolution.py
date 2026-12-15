"""A small controlled registry for BLS detrending policies. No self-modifying code."""

from importlib.metadata import version

from . import lab
from . import store as s


def active():
    history = s.listing("promotion")
    if not history:
        return dict(window=1.2, id="baseline")
    return history[0]


def evaluate(config):
    # One fixed candidate. An independent set of astronomical objects is mandatory
    # for any promotion. Period labels come only from the matched public catalogue.
    train = set(config["development"])
    valid = set(config["validation"])
    if not train or not valid or train & valid:
        raise ValueError("Require disjoint development and validation objects")
    if not train | valid <= set(s.STARS):
        raise ValueError("Use canonical archive aliases only")
    window = float(config["window"])
    if not 0 <= window <= 5:
        raise ValueError("Window outside 0–5 days")
    incumbent = active()
    rows = []
    for key in sorted(train | valid):
        ds = s.dataset(key)
        pair = []
        for w in [incumbent["window"], window]:
            m = lab.run(
                "transit",
                ds["id"],
                dict(window=w),
                question="Compare frozen detrending windows",
                stage="development" if key in train else "validation",
            )
            r = lab.load(m["id"])["result"]
            pair.append(
                dict(
                    id=m["id"],
                    relative_error=abs(r["period_delta_d"])
                    / r["catalogue"]["pl_orbper"],
                    flags=r["flags"],
                    events=r["events_sampled"],
                )
            )
        rows.append(
            dict(
                key=key,
                split="development" if key in train else "validation",
                baseline=pair[0],
                candidate=pair[1],
            )
        )
    # The built-in tutorial stars are development data. Never authorize their reuse
    # as unseen evidence. Keep the gate conservative even for future datasets.
    eligible = not valid.intersection({"wasp18", "tres2", "hatp7"}) and len(valid) >= 5
    passed = all(
        a["candidate"]["relative_error"] <= a["baseline"]["relative_error"]
        and a["candidate"]["events"] >= 3
        and not set(a["candidate"]["flags"]) - set(a["baseline"]["flags"])
        for a in rows
    )
    improved = any(
        a["candidate"]["relative_error"] < a["baseline"]["relative_error"]
        for a in rows
        if a["split"] == "validation"
    )
    ident = s.uid()
    return s.save(
        ident,
        "evaluation",
        dict(
            id=ident,
            window=window,
            incumbent=incumbent["id"],
            version=version("kepler-workstation"),
            rows=rows,
            eligible=eligible,
            passed=passed,
            improved=improved,
            can_promote=eligible and passed and improved,
            created=s.now(),
        ),
    )


def promote(ident):
    candidate = s.get(ident, "evaluation")
    if (
        not candidate["can_promote"]
        or candidate["incumbent"] != active()["id"]
        or candidate["version"] != version("kepler-workstation")
    ):
        raise ValueError("Ineligible, stale, or insufficient independent evidence")
    return s.save(
        s.uid(),
        "promotion",
        dict(
            id=ident,
            window=candidate["window"],
            created=s.now(),
            previous=active()["id"],
        ),
    )


def rollback():
    last = active()
    if last["id"] == "baseline":
        raise ValueError("Already at baseline")
    prev = last["previous"]
    record = next(
        (r for r in s.listing("promotion") if r["id"] == prev),
        dict(window=1.2, id="baseline"),
    )
    return s.save(
        s.uid(), "promotion", dict(**record, rolled_back=last["id"], when=s.now())
    )
