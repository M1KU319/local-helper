"""Cross-check delegated reads against the host's live permissions. Synthetic HTTP only."""
from hashlib import sha256

from conftest import note
from test_stage5_archive import NOTES, reader
from test_stage5_local import scoped


def test_file_must_still_be_current_when_range_is_returned(env, monkeypatch):
    original = b"synthetic-only"
    key = sha256(original).hexdigest()
    row = note("live", "attachment", blobs=[{"sha256": key, "role": "attachment"}])
    env.w.upload([row], {key: (original, "application/octet-stream")})
    client = reader(env)
    first, = client.call("records.list", NOTES).data["items"]
    request = dict(**NOTES, seq=first["seq"], sha256=key)
    assert client.call("files.read", request).state == "confirmed"
    read = env.ctx.blobs.read_range

    def advance(*args):
        data = read(*args)
        env.w.upload([{**row, "payload": {}, "gone": True, "blobs": [], "t_captured_ms": 1_900_000_000_000}])
        return data

    monkeypatch.setattr(env.ctx.blobs, "read_range", advance)
    result = client.call("files.read", request)
    assert client.call("records.read", {**NOTES, "seq": first["seq"]}).code == "stale"
    assert result.state == "failed" and result.data is None, result


def test_create_only_grant_does_not_disclose_hidden_conflict_id(env):
    owner, _ = scoped(env)
    fact = dict(kind="fact", section="身份", line="合成数据甲")
    saved = owner.call("memory.write", fact).data
    create, _ = scoped(env, names=["memory.write"], targets=["memory"], scopes=["tools:write"])
    assert create.call("memory.write", dict(fact, line="合成数据乙")).state == "confirmed"
    other = create.call("memory.write", dict(fact, section="其他"))
    assert other.state == "failed" and saved["id"] not in str(other.evidence), other
    assert owner.call("memory.list", {"ids": [saved["id"]]}).data["items"][0]["version"] == saved["version"]
