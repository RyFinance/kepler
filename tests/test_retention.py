import gzip
import json
from types import SimpleNamespace

import pytest

from kepler import autonomy as a
from kepler import compact, lab, retention, split_review, stellar, tess
from kepler import store as s


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "ROOT", tmp_path)
    a.put(enabled=True)
    return tmp_path


def test_history_and_connection_lifetime(home):
    import sqlite3

    s.save(
        "one",
        "run",
        dict(id="one", dataset="A", name="Test", engine="flare", started="now"),
    )
    one = s.run_headers()
    s.save(
        "two",
        "run",
        dict(id="two", dataset="A", name="Test", engine="transit", started="now"),
    )
    assert s.latest_run("A") == "two"
    assert [row[1] for row in s.run_headers(one[0][0])] == ["two"]
    assert s.count("run") == 2
    with s.db() as db:
        db.execute("select 1")
    with pytest.raises(sqlite3.ProgrammingError):
        db.execute("select 1")


def test_storage_and_legacy_rest(home):
    assert (
        compact.size(
            SimpleNamespace(st_size=8192, st_flags=compact.COMPRESSED, st_blocks=4)
        )
        == 2048
    )
    assert compact.size(SimpleNamespace(st_size=900, st_flags=0)) == 900
    with a.db() as db:
        db.execute("INSERT OR REPLACE INTO auto_settings VALUES('download_rest','')")
    a._schemas.discard(str(home))
    assert a.get("download_rest") == ""
    baseline = a.usage()
    (home / "raw").write_bytes(b"1" * 256)
    assert a.usage() == baseline + 256


def test_missing_manifest_self_heals(home, monkeypatch):
    url = "https://archive.stsci.edu/missions/tess/download_scripts/sector/tesscurl_sector_31_lc.sh"
    s.save("old", "tess-index", dict(source=url, sha256="0" * 64))
    data = b"tess1234567890123-s0031-0000000000000007-0123-s_lc.fits"
    calls = []

    def acquire(role, url):
        calls.append(role)
        if role == "lc":
            raise OSError("end of test")
        import hashlib

        digest = hashlib.sha256(data).hexdigest()
        (home / digest).write_bytes(data)
        return dict(source=url, sha256=digest)

    monkeypatch.setattr(s, "acquire", acquire)
    for _ in range(2):
        with pytest.raises(OSError, match="end of test"):
            tess.download("tic-7-s31")
    assert calls == ["index", "lc", "lc"]


def setup_fit(home, monkeypatch):
    rid = "a" * 16
    src = home / "source"
    src.write_bytes(b"photometry")
    digest = s.sha(src)
    src.rename(home / digest)
    doc = dict(
        id=rid,
        engine="transit",
        question="Nearby survey S31 • transit",
        key="tic-7-s31",
        manifest=[dict(sha256=digest, role="lc")],
        effective_parameters={},
        result=dict(period_d=1.1, table=[1, 2], periodogram=[3, 4]),
    )
    path = home / (rid + ".json.gz")
    path.write_bytes(gzip.compress(s.dumps(doc).encode()))
    s.save(rid, "run", dict(doc, sha256=s.sha(path)))
    with a.db() as db:
        split_review.initialize(db)
        result = dict(review=False, transit=rid, stellar="b" * 16, bursts=0, score=4)
        db.execute(
            """INSERT INTO auto_queue(seq,sector,tic,target,state,result,attempted)
        VALUES(1,31,7,?,'done',?,datetime('now','-7 hours'))""",
            (json.dumps(dict(known=[])), s.dumps(result)),
        )
        for low in (0.3, 1.0):
            db.execute(
                "INSERT INTO split_reviews VALUES(?,?,7,31,0,1,'weak','{}')", (rid, low)
            )
        row = retention.candidates(db, 1)[0]
    monkeypatch.setattr(stellar, "photometry", lambda p: (1, 2, 3, {}))
    monkeypatch.setattr(stellar, "analyze", lambda *args: doc["result"])
    return row, doc, path


def test_reopened_output_exact_and_source_verified(home, monkeypatch):
    row, doc, path = setup_fit(home, monkeypatch)
    assert retention.retire(row, "transit") > 0 and not path.exists()
    assert lab.load(doc["id"]) == doc
    (home / doc["manifest"][0]["sha256"]).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="Corrupt object"):
        lab.load(doc["id"])


def test_never_remove_mismatch_or_paused(home, monkeypatch):
    row, doc, path = setup_fit(home, monkeypatch)
    a.put(enabled=False)
    assert retention.retire(row, "transit") == 0 and path.exists()
    a.put(enabled=True)
    monkeypatch.setattr(
        stellar, "analyze", lambda *args: dict(table=[], periodogram=[])
    )
    with pytest.raises(ValueError, match="differs"):
        retention.retire(row, "transit")
    assert path.exists()


@pytest.mark.parametrize(
    "change",
    ["review", "burst", "ambiguous", "active", "other_sector", "recent", "unmatched"],
)
def test_exclusions(home, monkeypatch, change):
    row, doc, path = setup_fit(home, monkeypatch)
    with a.db() as db:
        db.execute(
            {
                "review": "UPDATE auto_queue SET result=json_set(result,'$.review',1)",
                "burst": "UPDATE auto_queue SET result=json_set(result,'$.bursts',1)",
                "ambiguous": "UPDATE split_reviews SET state='recheck' WHERE low=1",
                "active": "UPDATE auto_queue SET state='running'",
                "other_sector": "INSERT INTO auto_queue(tic,sector,target) VALUES(7,32,'{}')",
                "recent": "UPDATE auto_queue SET attempted=datetime('now')",
                "unmatched": "UPDATE auto_queue SET result=json_set(result,'$.unmatched',1)",
            }[change]
        )
        assert not retention.candidates(db, 2)
    assert path.exists()
