"""本地模型客户端：回答写得不成样子时报“回答的格式不对”（BadAnswer），不是别的错。"""

from __future__ import annotations

import json

import httpx
import pytest

from local_helper.vision import STRING, BadAnswer, ModelUnavailable, Rejected, Vision, schema

ANSWER = schema(answer=STRING)


def vision(content, pieces: list | None = None) -> Vision:
    """ask 答 content；stream 一块一块吐 pieces。"""
    def handle(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content).get("stream"):
            lines = [json.dumps({"choices": [{"delta": {"content": p}}]}) for p in pieces] + ["[DONE]"]
            return httpx.Response(200, content="".join(f"data: {x}\n\n" for x in lines).encode())
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
    return Vision("http://x/v1", "m", transport=httpx.MockTransport(handle))


@pytest.mark.parametrize("content", [None, "", " \n", "[1]", '"好"', "null", '{"answer": "半'])
def test_an_answer_that_is_not_an_object_is_a_bad_answer(content):
    with pytest.raises(BadAnswer):
        vision(content).ask([{"type": "text", "text": "问"}], schema=ANSWER)


@pytest.mark.parametrize("status, error", [*((s, Rejected) for s in (400, 413, 422)),
                                           *((s, ModelUnavailable) for s in (401, 403, 404, 408, 409, 429, 500, 503))])
@pytest.mark.parametrize("way", ["ask", "stream"])
def test_a_refused_request_is_not_a_model_that_is_down(status, error, way):
    v = Vision("http://x/v1", "m", transport=httpx.MockTransport(lambda r: httpx.Response(status, text="no")))
    with pytest.raises(error, match=str(status)):
        if way == "ask":
            v.ask([{"type": "text", "text": "问"}], schema=ANSWER)
        else:
            list(v.stream([{"type": "text", "text": "问"}], 10, {}, schema=ANSWER))


def test_the_tiny_request_is_written_like_the_others():
    """极小的请求（ping）用的参数和平常的一样：服务不收哪个参数，它也不成，才分得出是服务的事。"""
    bodies = []
    v = Vision("http://x/v1", "m", transport=httpx.MockTransport(lambda r: bodies.append(json.loads(r.content)) or httpx.Response(
        200, json={"choices": [{"message": {"content": '{"answer": "1"}'}}]})))
    v.ping()
    v.ask([{"type": "text", "text": "问"}], 1, schema=ANSWER)
    tiny, usual = bodies
    assert tiny.pop("messages") != usual.pop("messages") and tiny == usual
    refusing = Vision("http://x/v1", "m", transport=httpx.MockTransport(lambda r: httpx.Response(400, text="no")))
    with pytest.raises(ModelUnavailable, match="400"):
        refusing.ping()


def test_an_answer_never_carries_what_the_database_cannot_hold():
    said = json.dumps({"answer": "坏\x00字\ud83d"})
    assert vision(said).ask([{"type": "text", "text": "问"}], schema=ANSWER)[0] == {"answer": "坏字\ufffd"}
    with pytest.raises(BadAnswer) as e:
        vision('{"answer": "断\x00在').ask([{"type": "text", "text": "问"}], schema=ANSWER)
    assert "\x00" not in str(e.value)
    assert stream('{"answer": "坏\\u0000', '字"}')[-1] == {"answer": "坏字"}


def stream(*pieces) -> list[dict]:
    return list(vision(None, list(pieces)).stream([{"type": "text", "text": "问"}], 10, {}, schema=ANSWER))


def test_other_line_separators_do_not_cut_a_stream():
    """回答里有 U+2028、U+0085，服务原样写出来：不丢字。一个字的几个字节分在两次收到的里面，也不坏。"""
    said = json.dumps({"answer": "甲\u2028乙\x85丙"}, ensure_ascii=False)
    body = "".join(f"data: {x}\r\n\n" for x in [*(json.dumps({"choices": [{"delta": {"content": c}}]}, ensure_ascii=False) for c in said), "[DONE]"]).encode()
    one = lambda: (body[i:i + 1] for i in range(len(body)))      # noqa: E731
    v = Vision("http://x/v1", "m", transport=httpx.MockTransport(lambda r: httpx.Response(200, content=one())))
    assert list(v.stream([{"type": "text", "text": "问"}], 10, {}, schema=ANSWER))[-1] == {"answer": "甲\u2028乙\x85丙"}


def test_blanks_before_the_answer_are_only_blanks():
    assert stream("\n", "  ", '{"answer": "好', '的"}') == [{"answer": "好"}, {"answer": "好的"}, {"answer": "好的"}]
    assert stream(None, '{"answer": "好"}')[-1] == {"answer": "好"}


@pytest.mark.parametrize("pieces", [(), ("\n",), (None, None), ("好的，", "我来答"), ("[1", "]"), ('{"answer": "半',)])
def test_a_stream_that_is_not_an_object_is_a_bad_answer(pieces):
    with pytest.raises(BadAnswer):
        stream(*pieces)
