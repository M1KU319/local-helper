"""云端客户端（local_helper/cloud.py）：什么算好好答完，断了的时候说得对不对。云端是测试里的假服务，回答是编的。"""

from __future__ import annotations

import json
import socket
import threading

import httpx
import pytest
from test_direct import proxy  # noqa: F401（fixture）

from local_helper.cloud import Cloud, CloudError

ASK = [{"role": "user", "content": "编的一句"}]


def said(*pieces: str, finish: str = "stop") -> bytes:
    """云端一块一块给这几段字，好好收尾。"""
    chunks = [{"choices": [{"index": 0, "delta": {"content": p}}]} for p in pieces] + [{"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}]
    return "".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks).encode() + b"data: [DONE]\n\n"


def ask(cloud: Cloud) -> tuple[list[str], str | None, bool]:
    """问一句：（吐出来的字，报的错，记的是发出去了没有）。"""
    got, state = [], {}
    try:
        for x in cloud.stream(ASK, {}, state):
            got.append(x)
    except CloudError as e:
        return got, str(e), state["called"]
    return got, None, state["called"]


def answering(*pieces: str) -> Cloud:
    return Cloud("https://cloud.example/v1", "m", "k", transport=httpx.MockTransport(lambda r: httpx.Response(200, content=said(*pieces))))


@pytest.mark.parametrize("pieces", [(" ",), ("\n", "\n\n"), (" \t", "\u3000", "\r\n"), ("",), ()], ids=["空格", "换行", "全角空格", "空的一块", "一块都没有"])
def test_nothing_but_blanks_is_no_answer(pieces):
    """云端说答完了，给的只有空白：和一个字都没答一样，是出错，不是一片空白的回答。"""
    assert ask(answering(*pieces))[1:] == ("云端一个字都没答", True)


def test_blanks_around_an_answer_are_kept():
    assert ask(answering("\n", " 三点", "\n")) == (["\n", " 三点", "\n"], None, True)


def serving(raw: bytes) -> tuple[Cloud, list[bytes]]:
    """真的连接：收下整个请求，回这几个字节，马上断开。"""
    s, got = socket.create_server(("127.0.0.1", 0)), []

    def one() -> None:
        c, _ = s.accept()
        with c, s:
            data = b""
            while b"\r\n\r\n" not in data or len(data.partition(b"\r\n\r\n")[2]) < int(data.lower().partition(b"content-length: ")[2].split(b"\r\n")[0]):
                data += c.recv(1 << 16)
            got.append(data)
            c.sendall(raw)
    threading.Thread(target=one, daemon=True).start()
    return Cloud(f"http://127.0.0.1:{s.getsockname()[1]}/v1", "m", "k"), got


HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: 100000\r\n\r\n"


@pytest.mark.parametrize("raw, got", [(b"", []), (b"HTTP/1.1 200", []), (HEAD, []), (HEAD + said("三点")[:60], []),
                                      (HEAD + said("三点", "半").partition(b"\n\n")[0] + b"\n\n", ["三点"])],
                         ids=["一个字节都没回", "回了半个头", "只回了头", "断在第一块里", "答了一半"])
def test_cut_off_after_the_question_was_sent(raw, got):
    """问的话已经发出去了，然后断开：说没答完就断了，不说连不上；记着发出去过。"""
    cloud, seen = serving(raw)
    pieces, error, called = ask(cloud)
    assert pieces == got and error.startswith("云端没答完就断了 ") and called and "编的一句".encode() in seen[0]


def test_never_reached(proxy):      # noqa: F811
    """没连上（没人听；代理自己断了，还没替我们连到那台）：说连不上，记着没发出去过。"""
    for url in ("http://127.0.0.1:9/v1", "https://cloud.example/v1"):
        got, error, called = ask(Cloud(url, "m", "k"))
        assert got == [] and error.startswith("连不上云端 ") and called is False, url
    assert proxy.got[0].startswith(b"CONNECT ") and "编的一句".encode() not in proxy.got[0]
