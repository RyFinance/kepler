import numpy as np
import pytest

from kepler import vetting


def test_joint_grid_is_opt_in_and_recovers_a_period():
    parts = []
    rng = np.random.default_rng(91)
    for start in [0, 12]:
        t = start + np.arange(10 * 240) / 240
        y = rng.normal(0, 0.0004, t.size)
        y[abs((t - 0.3 + 0.85) % 1.7 - 0.85) < 0.035] -= 0.003
        parts.append((t, y, np.full_like(t, 0.0004)))
    reference = vetting.fit_parts(parts, 1.0, 3.0)
    assert reference == vetting.fit_parts(parts, 1.0, 3.0, coarse_stride=1)
    fast = vetting.fit_parts(parts, 1.0, 3.0, coarse_stride=4)
    for result in (reference, fast):
        assert abs(result["fit"]["period_d"] - 1.7) < 0.003
        assert result["fit"]["events"] >= 9
        assert result["ratio"] > 1
    with pytest.raises(ValueError, match="stride"):
        vetting.fit_parts(parts, 1.0, 3.0, coarse_stride=0)
    with pytest.raises(ValueError, match="non-overlapping"):
        vetting.fit_parts([parts[0], parts[0]], 1.0, 3.0, coarse_stride=4)


def test_memory_recovery_covers_available_roles():
    from kepler import instances, specialists

    sessions = [
        (i, "All periods", "paused" if i == 2 else "active") for i in range(1, 14)
    ]
    assert not instances.resident_ids(sessions, 29)
    first = instances.resident_ids(sessions, 30)
    assert first == {1, 3, 4, 5, 7}
    assert {specialists.role(i) for i in first} == set(specialists.ROLES)
    assert len(instances.resident_ids(sessions, 120)) == 6
    assert instances.resident_ids(sessions, 900) == set(range(1, 14)) - {2}
