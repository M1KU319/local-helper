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

def test_same_text_cannot_silently_drop_requested_mask(env):
    client, _ = scoped(env)
    args = dict(line="纸样标签为白帆七", kind="fact")
    saved = client.call("memory.write", args)
    mask = {"type": "号码", "value": "白帆七"}
    repeat = client.call("memory.write", dict(args, values=[mask]))
    item, = client.call("memory.list", {"ids": [saved.data["id"]]}).data["items"]
    assert saved.state == "confirmed"
    # Adding a mask must not falsely certify a pending review.
    assert repeat.state == "failed" and repeat.code == "mask_review_required"
    assert item["values"] is None and item["version"] == saved.data["version"]


def test_invalid_provider_evidence_cannot_confirm_or_disclose_extras(env):
    from stage5_service import Ticket, Venue
    from test_stage5_replay import FIRST, ORDER, OTHER, issue, proposed, register
    from local_helper.tool_schema import Verified

    class Internal(Ticket):
        confidential: str

    venue = Venue()
    _, token = issue(env)
    original = register(env, venue).client(token)
    key = proposed(env, original, token)
    venue.mode = "lost"
    assert original.call(FIRST, ORDER, key).state == "unknown"
    for payload in (Internal(hall="loft", provider="alpha", reserved=2, confidential="withheld"),
                    Ticket.model_construct(hall="loft")):
        venue.reconcile = lambda *a: Verified(payload)
        c = register(env, venue).client(token)
        receipt = c.result(key)
        assert receipt.state == "unknown" and receipt.data is None and "withheld" not in repr(receipt)
        assert c.call(OTHER, ORDER).code == "unresolved_effect"
    assert len(venue.requests) == 1
