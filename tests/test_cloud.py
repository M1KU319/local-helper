"""云端客户端（local_helper/cloud.py）：什么算好好答完，断了的时候说得对不对。云端是测试里的假服务，回答是编的。"""

from __future__ import annotations

import json
import socket
import ssl
import threading
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from test_direct import proxy  # noqa: F401（fixture）

from local_helper.abort import Abort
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


def certificate(host: str) -> bytes:
    """这台编的云端自己签的证书和钥匙。"""
    key, name, now = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]), datetime.now(UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), False).sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                                             serialization.NoEncryption())


@pytest.mark.parametrize("via", [False, True], ids=["直连", "走代理"])
def test_stop_cuts_the_line_to_the_cloud(via, tmp_path, monkeypatch):
    """云端收下了问题、一直不答：点停止马上断开，走系统的代理也一样，不等到超时。"""
    pem = tmp_path / "cloud.pem"
    pem.write_bytes(certificate("localhost"))
    monkeypatch.setenv("SSL_CERT_FILE", str(pem))
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(pem)
    s, asked, over = socket.create_server(("127.0.0.1", 0)), threading.Event(), threading.Event()
    port = s.getsockname()[1]

    def serve() -> None:
        c, _ = s.accept()
        if via:
            assert c.recv(1 << 16).startswith(b"CONNECT localhost:443 ")
            c.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
        with s, tls.wrap_socket(c, server_side=True) as c:
            data = b""
            while "编的一句".encode() not in data:
                data += c.recv(1 << 16)
            asked.set()
            over.wait(30)
    threading.Thread(target=serve, daemon=True).start()
    for k in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(k, raising=False)
        monkeypatch.delenv(k.upper(), raising=False)
    if via:
        monkeypatch.setenv("https_proxy", f"http://127.0.0.1:{port}")
    abort, got = Abort(), []

    def go() -> None:
        try:
            list(Cloud("https://localhost/v1" if via else f"https://localhost:{port}/v1", "m", "k").stream(ASK, {}, {}, abort))
        except CloudError as e:
            got.append(str(e))
    t = threading.Thread(target=go, daemon=True)
    t.start()
    assert asked.wait(10)
    abort.fire()
    t.join(5)
    stopped = not t.is_alive()
    over.set()
    assert stopped and got[0].startswith("云端没答完就断了 ")
