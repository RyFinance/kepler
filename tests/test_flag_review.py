import sqlite3

from kepler import flag_review as review


def test_review_pairs_only_untested_distinct_completed_sectors():
    db = sqlite3.connect(":memory:")
    db.executescript("""
    CREATE TABLE auto_queue(seq,tic,sector,state,result);
    CREATE TABLE mcp_screens(fit);
    CREATE TABLE mcp_checks(fit,test,data);
    INSERT INTO auto_queue VALUES
     (1,1,1,'done','{"transit":"first","review":true}'),
     (2,1,2,'done','{"transit":"second"}'),
     (3,1,3,'done','{"transit":"third"}'),
     (4,1,4,'waiting','{}'),
     (5,2,5,'done','{"transit":"unrelated"}');
    INSERT INTO mcp_checks VALUES('first','tic-1-s3','{"sector":3}');
    """)
    assert review.sources(db) == [(1, 1, "first", None, 0)]
    assert list(review.pairs(db, 1, 1, "first")) == [(2, "second")]
    db.execute("INSERT INTO mcp_screens VALUES('first')")
    assert review.sources(db) == [(1, 1, "first", None, 1)]


def test_stream_review_is_resumable(tmp_path, monkeypatch):
    from kepler import autonomy as a
    from kepler import store as s

    monkeypatch.setattr(s, "ROOT", tmp_path)
    monkeypatch.setattr(review, "ready", lambda: True)
    monkeypatch.setattr(s, "get", lambda *args: {"summary": {"period_d": 1.25}})
    monkeypatch.setattr(
        s, "cached_dataset", lambda *args, **kwargs: {"files": [{"sha256": "foo"}]}
    )
    monkeypatch.setattr(s, "present", lambda value: True)
    monkeypatch.setattr(review.vetting, "screen", lambda *args: dict(warnings=[]))
    monkeypatch.setattr(
        review.vetting,
        "check",
        lambda tic, n, *args: dict(tic=tic, sector=n, state="Weak at fixed times"),
    )
    with a.db() as db:
        db.executescript("""
        INSERT INTO auto_queue(seq,tic,sector,target,state,result) VALUES
         (1,1,1,'{}','done','{"transit":"first","review":true}'),
         (2,1,2,'{}','done','{"transit":"second"}'),
         (3,1,3,'{}','error','{}');
        """)
    assert review.review() == {"screened": 1, "comparisons": 1}
    assert not review.review()
    with a.db() as db:
        assert db.execute("select count(*) from mcp_screens").fetchone() == (1,)
        assert db.execute("select fit,test from mcp_checks").fetchall() == [
            ("first", "second")
        ]
