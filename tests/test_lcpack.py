import hashlib

import numpy as np
import pytest
from astropy.io import fits

from kepler import lcpack, recycle
from kepler import store as s


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "ROOT", tmp_path)
    f = tmp_path / "raw"
    fits.HDUList(
        [
            fits.PrimaryHDU(),
            fits.BinTableHDU.from_columns(
                [
                    fits.Column(
                        name="TIME", format="D", array=np.arange(20000) * 0.002
                    ),
                    fits.Column(name="FLUX", format="E", array=np.full(20000, np.nan)),
                    fits.Column(name="QUALITY", format="J", array=np.arange(20000)),
                ]
            ),
        ]
    ).writeto(f, checksum=True)
    data = f.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    f.rename(tmp_path / digest)
    (tmp_path / digest).chmod(0o444)
    return data, digest


def test_lossless(sample):
    raw, key = sample
    rec = dict(role="lc", sha256=key)
    assert lcpack.pack(key) > 0 and not (s.ROOT / key).exists()
    assert s.present(key)
    recycle.restore(rec)
    path = s.blob(rec)
    assert path.read_bytes() == raw
    with fits.open(s.blob(rec)) as hd:
        assert hd[1].verify_checksum() == 1 and hd[1].data["QUALITY"][-1] == 19999
    assert lcpack.pack(key) == 0


def test_keep_on_failure(sample, monkeypatch):
    raw, key = sample
    monkeypatch.setattr(lcpack, "decode", lambda *args: b"corrupt")
    with pytest.raises(ValueError):
        lcpack.pack(key)
    assert (s.ROOT / key).read_bytes() == raw


def test_shared(sample):
    raw, key = sample
    (s.ROOT / "link").hardlink_to(s.ROOT / key)
    assert lcpack.pack(key) == 0
    assert (s.ROOT / key).read_bytes() == raw


@pytest.mark.parametrize("width", [16, 100, 104])
def test_all_bits(width):
    raw = np.random.default_rng(123).bytes(227 * width)
    assert lcpack.transpose(lcpack.transpose(raw, 227, width), 227, width, True) == raw


def test_v1_upgrade(sample):
    import zlib

    raw, key = sample
    _, start, rows, width = lcpack.HEADER.unpack_from(lcpack.encode(raw))
    end = start + rows * width
    u = np.frombuffer(raw[start:end], ">u4").reshape(rows, -1)
    delta = np.empty_like(u)
    delta[0] = u[0]
    np.subtract(u[1:], u[:-1], out=delta[1:])
    payload = raw[:start] + delta.view("u1").T.tobytes() + raw[end:]
    old = lcpack.HEADER.pack(b"KLC1", start, rows, width) + zlib.compress(payload, 2)
    path = lcpack.archive(key)
    path.parent.mkdir(parents=True)
    path.write_bytes(old)
    assert lcpack.decode(old, key) == raw
    assert lcpack.upgrade(key) >= 0
    assert lcpack.decode(path.read_bytes(), key) == raw


def test_recompress(sample):
    raw, key = sample
    assert lcpack.pack(key) > 0
    assert lcpack.optimize(key) >= 0
    assert lcpack.decode(lcpack.archive(key).read_bytes(), key) == raw


def test_recompression_rejects_invalid_stream(sample):
    import zlib

    raw, key = sample
    path = lcpack.archive(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = lcpack.encode(raw)
    payload = zlib.decompress(data[lcpack.HEADER.size :])
    original = data[:lcpack.HEADER.size] + zlib.compress(payload, 0)
    path.write_bytes(original)
    with pytest.raises(ValueError, match="checksum mismatch"):
        lcpack.optimize(key, compressor=lambda buf, level: zlib.compress(bytes(len(buf))))
    assert path.read_bytes() == original
