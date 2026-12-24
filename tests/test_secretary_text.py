"""数据库存不下的字：真的空字符、落单的代理项（半个表情）。两个入口都拒掉，不出 500，不存；文字里写着反斜杠 u0000 六个字符的一句话是平常的话，照收。
话是编的。"""

from __future__ import annotations

import json

import pytest
from test_secretary import lh, uid  # noqa: F401 —— lh 是夹具

from local_helper import auth
from local_helper.secretary import wire
from local_helper.secretary.client import ApiError, follow

LITERAL = r"代码里写 \u0000 表示空字符，\ud83d 是半个表情"
BAD = ["a\0b", "半个表情 \ud83d", "\udc00"]


@pytest.fixture()
def escaped(monkeypatch):
    """照 App 的写法：半个表情在 JSON 里写成 \\ud83d（参考客户端平时直接写 UTF-8，写不出它）。"""
    monkeypatch.setattr(wire, "dumps", lambda obj: json.dumps(obj, separators=(",", ":")).encode())


def rec(ext_id: str, **payload) -> dict:
    return {"source": "iphone:notes", "kind": "note", "ext_id": ext_id, "t_event_ms": 1_790_000_000_000, "payload": payload}


def test_words_about_an_empty_character_are_ordinary_words(lh, env):      # noqa: F811
    c = lh.client()
    assert c.upload([rec("n1", text=LITERAL)])["new"] == 1
    assert env.scalar("SELECT payload->>'text' FROM records WHERE ext_id = 'n1'") == LITERAL
    lh.cloud.answers.append(["好。"])
    assert follow(c.send(uid(), uid(), LITERAL))["end"]["type"] == "done"


@pytest.mark.parametrize("payload", [*({"text": x} for x in BAD), {"a": [{"b": "x\0"}]}, {"键\0": 1}, {"键\ud83d": 1}])
def test_a_record_that_cannot_be_stored_is_refused(lh, env, escaped, payload):      # noqa: F811
    c = lh.client()
    try:
        c.upload([rec("n1", **payload)])
    except ApiError as e:
        assert (e.status, e.body["error"]) == (422, "bad_batch")
    assert env.scalar("SELECT count(*) FROM records WHERE source_id = 'iphone:notes'") == 0


@pytest.mark.parametrize("text", BAD)
def test_a_message_that_cannot_be_stored_is_refused(lh, env, escaped, text):      # noqa: F811
    c = lh.client()
    with pytest.raises(ApiError) as e:
        list(c.send(uid(), uid(), text))
    assert (e.value.status, e.value.body["error"]) == (400, "bad_request")
    with env.pool.connection() as conn, conn.transaction():
        token = auth.create_token(conn, auth.create_device(conn, "编的", "server"), ["chat"])
    r = env.http.post("/v1/gateway/ask", content=json.dumps({"text": text}), headers={
        "Authorization": f"Bearer {token}", "content-type": "application/json"})
    assert r.status_code == 422
    assert env.scalar("SELECT count(*) FROM records WHERE kind IN ('chat.message', 'gateway.turn')") == 0
