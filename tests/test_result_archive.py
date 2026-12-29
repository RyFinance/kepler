import gzip
import hashlib
import sqlite3

import pytest

from kepler import lab, retention
from kepler import result_archive as archive
from kepler import store as s


def test_archive_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "ROOT", tmp_path)
    rid = "b" * 16
    doc = gzip.compress(b'{"plot_digest":"same","other":3}')
    sha = hashlib.sha256(doc).hexdigest()
    path = tmp_path / (rid + ".json.gz")
    path.write_bytes(doc)
    monkeypatch.setattr(s, "get", lambda *args: {"sha256": sha, "compact_plots": True})
    monkeypatch.setattr(retention, "rebuild", lambda body, digest: (body, digest))
    normal = lab.load(rid)
    with sqlite3.connect(archive.location()) as db:
        db.execute("CREATE TABLE documents(run TEXT PRIMARY KEY,body BLOB NOT NULL)")
        assert archive.pack(db, [(rid, "wrong")]) == 0
        assert archive.pack(db, [(rid, sha)]) == 1
        assert not path.exists()
        assert archive.read(rid, sha) == doc
        assert normal == lab.load(rid)
        db.execute("UPDATE documents SET body=?", (b"corrupt",))
        db.commit()
        with pytest.raises(ValueError):
            lab.load(rid)
        path.write_bytes(doc)
        assert archive.pack(db, [(rid, sha)]) == 0
        assert path.read_bytes() == doc
