"""本地模型客户端：没问成的分得清是哪一种；回答写得不成样子时报“回答的格式不对”（BadAnswer），不是别的错。"""

from __future__ import annotations

import json

import httpx
import pytest
from conftest import VISION_MODEL, serving

from local_helper.vision import STRING, BadAnswer, CutOff, ModelUnavailable, Rejected, TooLong, Vision, asking, schema

ANSWER = schema(answer=STRING)
ASK = [{"type": "text", "text": "问"}]


def vision(handle) -> Vision:
    return Vision("http://x/v1", VISION_MODEL, transport=serving(handle))


def lines(*pieces, finish: str = "stop") -> str:
    """流式的回答，一块一块吐 pieces。"""
    chunks = [*({"choices": [{"delta": {"content": p}}]} for p in pieces), {"choices": [{"delta": {}, "finish_reason": finish}]}]
    return "".join(f"data: {x}\n\n" for x in [*map(json.dumps, chunks), "[DONE]"])


def said(*pieces, finish: str = "stop") -> Vision:
    return vision(lambda r: httpx.Response(200, content=lines(*pieces, finish=finish).encode()))


@pytest.mark.parametrize("content", [None, "", " \n", "[1]", '"好"', "null", '{"answer": "半'])
def test_an_answer_that_is_not_an_object_is_a_bad_answer(content):
    with pytest.raises(BadAnswer):
        said(content).ask(ASK, schema=ANSWER)


def test_an_answer_cut_short_says_so():
    """写到 max_tokens：说断在半截，哪怕写出来的那半截碰巧是完整的 JSON。"""
    for piece in ('{"answer": "半', '{"answer": "好"}', ""):
        with pytest.raises(CutOff):
            said(piece, finish="length").ask(ASK, schema=ANSWER)
        with pytest.raises(CutOff):
            list(said(piece, finish="length").stream(ASK, 10, {}, schema=ANSWER))


@pytest.mark.parametrize("status, error", [*((s, Rejected) for s in (400, 413, 422)),
                                           *((s, ModelUnavailable) for s in (401, 403, 404, 408, 409, 429, 500, 503))])
@pytest.mark.parametrize("way", ["ask", "stream"])
def test_a_refused_request_is_not_a_model_that_is_down(status, error, way):
    v = vision(lambda r: httpx.Response(status, text="no"))
    with pytest.raises(error, match=str(status)) as e:
        v.ask(ASK, schema=ANSWER) if way == "ask" else list(v.stream(ASK, 10, {}, schema=ANSWER))
    assert not isinstance(e.value, TooLong)


def test_the_tiny_request_is_written_like_the_others():
    """极小的请求（ping）用的参数和平常的一样：服务不收哪个参数，它也不成，才分得出是服务的事。"""
    bodies = []
    v = vision(lambda r: bodies.append(json.loads(r.content)) or httpx.Response(200, content=lines('{"answer": "1"}').encode()))
    v.ping()
    v.ask(ASK, 1, schema=ANSWER)
    tiny, usual = bodies
    assert tiny.pop("messages") != usual.pop("messages") and tiny == usual
    with pytest.raises(ModelUnavailable, match="400"):
        vision(lambda r: httpx.Response(400, text="no")).ping()


def test_an_answer_never_carries_what_the_database_cannot_hold():
    assert said(json.dumps({"answer": "坏\x00字\ud83d"})).ask(ASK, schema=ANSWER)[0] == {"answer": "坏字\ufffd"}
    with pytest.raises(BadAnswer) as e:
        said('{"answer": "断\x00在').ask(ASK, schema=ANSWER)
    assert e.value.answer == '{"answer": "断在'
    assert stream('{"answer": "坏\\u0000', '字"}')[-1] == {"answer": "坏字"}


def stream(*pieces) -> list[dict]:
    return list(said(*pieces).stream(ASK, 10, {}, schema=ANSWER))


def test_other_line_separators_do_not_cut_a_stream():
    """回答里有 U+2028、U+0085，服务原样写出来：不丢字。一个字的几个字节分在两次收到的里面，也不坏。"""
    ans = json.dumps({"answer": "甲\u2028乙\x85丙"}, ensure_ascii=False)
    body = "".join(f"data: {x}\r\n\n" for x in [*(json.dumps({"choices": [{"delta": {"content": c}}]}, ensure_ascii=False) for c in ans), "[DONE]"]).encode()
    v = vision(lambda r: httpx.Response(200, content=(body[i:i + 1] for i in range(len(body)))))
    assert list(v.stream(ASK, 10, {}, schema=ANSWER))[-1] == {"answer": "甲\u2028乙\x85丙"}


def test_blanks_before_the_answer_are_only_blanks():
    assert stream("\n", "  ", '{"answer": "好', '的"}') == [{"answer": "好"}, {"answer": "好的"}, {"answer": "好的"}]
    assert stream(None, '{"answer": "好"}')[-1] == {"answer": "好"}


@pytest.mark.parametrize("pieces", [(), ("\n",), (None, None), ("好的，", "我来答"), ("[1", "]"), ('{"answer": "半',)])
def test_a_stream_that_is_not_an_object_is_a_bad_answer(pieces):
    with pytest.raises(BadAnswer):
        stream(*pieces)


SECRET = "王芳的护照号"


@pytest.mark.parametrize("status, body", [(200, lines(SECRET)), (200, lines(f'["{SECRET}"]')), (400, SECRET), (500, SECRET),
                                          (200, f"data: {json.dumps({'error': SECRET}, ensure_ascii=False)}\n\n"),
                                          (200, f"data: {SECRET}\n\n")])
@pytest.mark.parametrize("way", ["ask", "stream"])
def test_what_went_wrong_is_said_without_the_words(status, body, way):
    """出错的话写进错误列、状态、日志，彻底删除清不到：里面没有模型答的、服务回的原文。原文在 answer 上，评测才看。"""
    v = vision(lambda r: httpx.Response(status, content=body.encode()))
    with pytest.raises((BadAnswer, ModelUnavailable)) as e:
        v.ask(ASK, schema=ANSWER) if way == "ask" else list(v.stream(ASK, 10, {}, schema=ANSWER))
    assert SECRET not in str(e.value) and SECRET not in repr(e.value)
    assert SECRET in e.value.answer and SECRET in e.value.shown()


@pytest.mark.parametrize("body", ["{}", "[]", '{"error": "x"}', "", ": keep-alive\n\n", *(f"data: {x}\n\ndata: [DONE]\n\n" for x in (
    "{}", '{"choices": null}', '{"choices": [{"delta": null}]}', "[]", "3", '{"choi'))])
def test_a_200_without_an_answer(body):
    """回了 200、里面没有回答、断在中间：没写完的不当写完的。只有这一件这样，是这一件没问成；极小的请求也这样，是服务的事，不算在哪一件上。"""
    broken = httpx.Response(200, content=body.encode()).content
    v = vision(lambda r: httpx.Response(200, content=broken))
    with pytest.raises(ModelUnavailable, match="断了"):
        list(v.stream(ASK, 10, {}, schema=ANSWER))
    with pytest.raises(ModelUnavailable, match="断了"):
        asking(v, lambda: v.ask(ASK, schema=ANSWER))
    v = vision(lambda r: httpx.Response(200, content=lines(finish="length").encode() if json.loads(r.content)["max_tokens"] == 1 else broken))
    with pytest.raises(Rejected):
        asking(v, lambda: v.ask(ASK, schema=ANSWER))


@pytest.mark.parametrize("broken", [lines('{"answer": "半', finish="length"), lines(""), lines('{"answer": "半'), lines("[1]")],
                         ids=["写到上限断了", "空的", "半截 JSON", "不是对象"])
def test_an_answer_that_cannot_be_used_is_asked_again(broken):
    """回答不能用：当场再问，一共 tries 次。次次都不行，抛的是它自己那一种。没说几次的只问一次。"""
    for tries, bad, times in ((3, 1, 2), (3, 2, 3), (3, 9, 3), (1, 1, 1)):
        came = []
        v = vision(lambda r: came.append(r) or httpx.Response(200, content=(broken if len(came) <= bad else lines('{"answer": "好"}')).encode()))
        if bad < tries:
            assert asking(v, lambda: v.ask(ASK, schema=ANSWER), tries)[0] == {"answer": "好"}
        else:
            with pytest.raises(BadAnswer) as e:
                asking(v, lambda: v.ask(ASK, schema=ANSWER), tries)
            assert not isinstance(e.value, Rejected)
        assert len(came) == times                                    # 模型好好的：不另发极小的请求
