import pytest

from kepler.nearby_eb import parse, warnings


def test_known_offset():
    rows = parse(
        "source_id,ra,dec,frequency\n5873456876409748352,228.91493824,-63.37473971,0.5323650206328153\n",
        228.9148876,
        -63.3635404,
    )
    assert rows[0]["arcsec"] == pytest.approx(40.32, abs=0.02)
    for p in [1.880049, 3.760098, 0.9400245]:
        assert warnings(p, rows) == rows
    assert not warnings(2.1, rows)


def test_guard():
    for raw in ["", "<html>", "source_id,ra,dec,frequency\n1,0,0,0"]:
        with pytest.raises(ValueError):
            parse(raw, 0, 0)
    assert parse("source_id,ra,dec,frequency\n1,359.999,0,1\n2,2,0,1", 0, 0)[0][
        "arcsec"
    ] == pytest.approx(3.6)
