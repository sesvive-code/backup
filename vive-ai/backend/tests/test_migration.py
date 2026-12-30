from hashlib import sha256

from app.business import LocalSnapshotAdapter, encoded


def test_local_adapter_hash_verifies_and_retries(tmp_path):
    adapter = LocalSnapshotAdapter()
    adapter.directory = tmp_path
    content = {"rate": "0.6000000"}
    digest = sha256(encoded(content).encode()).hexdigest()
    assert not adapter.verify(2, digest)["verified"]
    assert adapter.apply(2, content, digest)["verified"]
    assert adapter.apply(2, content, digest)["verified"]
    path = next(tmp_path.iterdir())
    path.write_text("damaged")
    assert not adapter.verify(2, digest)["verified"]
