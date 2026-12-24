"""本地模型客户端：回答写得不成样子时报“回答的格式不对”（BadAnswer），不是别的错。"""

from __future__ import annotations

import json

import httpx
import pytest

from local_helper.vision import STRING, BadAnswer, ModelUnavailable, Rejected, Vision, asking, schema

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
    assert e.value.answer == '{"answer": "断在'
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


SECRET = "王芳的护照号"


@pytest.mark.parametrize("answer", [httpx.Response(200, json={"choices": [{"message": {"content": SECRET}}]}),
                                    httpx.Response(200, json={"choices": [{"message": {"content": f'["{SECRET}"]'}}]}),
                                    httpx.Response(200, json={"error": SECRET}), httpx.Response(200, text=SECRET),
                                    httpx.Response(400, text=SECRET), httpx.Response(500, text=SECRET),
                                    httpx.Response(200, content=f"data: {json.dumps({'error': SECRET}, ensure_ascii=False)}\n\n".encode()),
                                    httpx.Response(200, content=f"data: {json.dumps({'choices': [{'delta': {'content': SECRET}}]}, ensure_ascii=False)}\n\n".encode())])
@pytest.mark.parametrize("way", ["ask", "stream"])
def test_what_went_wrong_is_said_without_the_words(answer, way):
    """出错的话写进错误列、状态、日志，彻底删除清不到：里面没有模型答的、服务回的原文。原文在 answer 上，评测才看。"""
    v = Vision("http://x/v1", "m", transport=httpx.MockTransport(lambda r: httpx.Response(answer.status_code, content=answer.content)))
    with pytest.raises((BadAnswer, ModelUnavailable)) as e:
        v.ask([{"type": "text", "text": "问"}], schema=ANSWER) if way == "ask" else list(v.stream([{"type": "text", "text": "问"}], 10, {}, schema=ANSWER))
    assert SECRET not in str(e.value) and SECRET not in repr(e.value)
    if way == "ask":
        assert SECRET in json.dumps(e.value.answer, ensure_ascii=False) and SECRET in e.value.shown()


NOTHING = [{}, [], 3, {"choices": []}, {"choices": None}, {"choices": [{}]}, {"choices": [{"message": None}]}, {"choices": [{"message": {}}]},
           {"choices": [{"message": {"content": ["好"]}}]}]


@pytest.mark.parametrize("body", NOTHING)
def test_a_200_without_an_answer(body):
    """回了 200、里面没有回答：是这一件没问成；极小的请求也这样，是服务的事，不算在哪一件上。"""
    v = Vision("http://x/v1", "m", transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body)))
    ask = lambda v: v.ask([{"type": "text", "text": "问"}], schema=ANSWER)      # noqa: E731
    with pytest.raises(Rejected):
        ask(v)
    with pytest.raises(ModelUnavailable):
        asking(v, lambda: ask(v))
    ping = {"choices": [{"message": {"content": None}, "finish_reason": "length"}]}
    v = Vision("http://x/v1", "m", transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json=ping if json.loads(r.content)["max_tokens"] == 1 else body)))
    with pytest.raises(Rejected):
        asking(v, lambda: ask(v))


@pytest.mark.parametrize("line", ["{}", '{"choices": null}', '{"choices": [{"delta": null}]}', "[]", "3", '{"choi'])
def test_a_broken_piece_of_a_stream_is_a_broken_stream(line):
    body = f'data: {{"choices": [{{"delta": {{"content": "{{"}}}}]}}\n\ndata: {line}\n\ndata: [DONE]\n\n'
    v = Vision("http://x/v1", "m", transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body.encode())))
    with pytest.raises(ModelUnavailable, match="断了"):
        list(v.stream([{"type": "text", "text": "问"}], 10, {}, schema=ANSWER))
