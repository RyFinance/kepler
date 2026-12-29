import numpy as np
import pytest

from kepler import followup_report as brief
from kepler import spectra_search as ss
from kepler import target_focus as f


def test_plan(tmp_path, monkeypatch):
    monkeypatch.setattr(f, "TIC", 12345)
    monkeypatch.setattr(f, "PROFILE", {"edge": 66, "qlp": [12, 38, 39, 65]})
    monkeypatch.setattr(f, "ROOT", tmp_path)
    for n in [12, 38, 39, 65]:
        (tmp_path / f"qlp{n}.fits").touch()
    (tmp_path / "free").mkdir()
    (tmp_path / "free/s66.zip").touch()
    p = f.make_plan(12345, 8.8, 2460000, 0.1, range(1, 14), range(99, 103))
    assert [r["worker"] for r in p["jobs"]] == list(range(1, 14))
    assert len(f.make_plan(7, 8.8, 2460000, 0.1, [2], [99, 100])["jobs"]) == 4
    with pytest.raises(ValueError):
        f.make_plan(12, 8, 1, 0.1, [], [1])


def test_recover():
    t = np.arange(0, 20, 0.002)
    y = np.where(abs((t - 1 + 1.5) % 3 - 1.5) < 0.05, 0.995, 1)
    r = f.depths(t, y, 3, 1, 0.1)
    assert r["primary"] == 5000 and r["half"] == 0 and r["at_least_as_deep"] == 0
    assert f.depths(t[t < 0.55], y[t < 0.55], 3, 1, 0.1)["primary"] is None


def test_queries():
    assert ss.parse("ra,dec\n", "csv") == []
    with pytest.raises(ValueError):
        ss.parse("<html>503</html>", "csv")
    with pytest.raises(ValueError):
        ss.parse("#error", "tsv")
    assert len(ss.parse("#Table\n#Column\n---\t---\n1\t2\n", "tsv")) == 1
    assert len(list(ss.searches(231, -65))) == 9
    assert abs(brief.mass_min(365.25, 1, 28.42) - 1) < 0.01
    with pytest.raises(ValueError):
        brief.mass_min(1, 1, 0)
