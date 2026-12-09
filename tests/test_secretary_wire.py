"""秘书 App 的字节格式（local_helper/secretary/wire.py）：标准附录的例子、本仓库的测试向量、往返、被改被截、补长度。
不连数据库，不起服务。"""

from __future__ import annotations

import json

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from make_vectors import PATH, render

from local_helper.secretary import wire

h = bytes.fromhex


def x25519_pub(sk: bytes) -> bytes:
    return X25519PrivateKey.from_private_bytes(sk).public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


BHTTP_GET = h("00034745540568747470730b6578616d706c652e636f6d012f")
BHTTP_200 = h("0140c8")


# ───────────── 标准附录（X25519、AES-128-GCM、BHTTP 的标签：代码对算法和标签通用）─────────────

def test_rfc9458_appendix_a():
    sk = h("3c168975674b2fa8e465970b79c8dcf09f1c741626480bd4c6162fc5b6a98e1a")
    pub = x25519_pub(sk)
    ids = (wire.KEM_X25519, wire.KDF_SHA256, wire.AEAD_AES128)
    assert wire.key_config(1, pub, wire.KEM_X25519, ((1, 1), (1, 3))) == h(
        "01002031e1f05a740102115220e9af918f738674aec95f54db6e04eb705aae8e79815500080001000100010003")
    # 不分块的请求：hdr ‖ enc ‖ Seal("", 请求)
    s = wire.suite(ids)
    hdr = wire.header(1, ids)
    info = b"message/bhttp request\x00" + hdr
    assert info == h("6d6573736167652f626874747020726571756573740001002000010001")
    eks = h("bc51d5e930bda26589890ac7032f70ad12e4ecb37abb1b65b1256c9c48999c73")
    enc, ctx = s.create_sender_context(s.kem.deserialize_public_key(pub), info=info,
                                       eks=wire.hpke_keypair(wire.KEM_X25519, eks))
    assert enc == h("4b28f881333e7c164ffc499ad9796f877f4e1051ee6d31bad19dec96c208b472")
    assert hdr + enc + ctx.seal(BHTTP_GET, b"") == h(
        "010020000100014b28f881333e7c164ffc499ad9796f877f4e1051ee6d31bad19dec96c208b4726374e469135906992e1268c594d2"
        "a10c695d858c40a026e7965e7d86b83dd440b2c0185204b4d63525")
    # 回答：导出、Extract、Expand，和附录逐字节相同
    nonce = h("c789e7151fcba46158ca84b04464910d")
    secret, key, aead_nonce = wire.response_keys(ctx, enc, nonce, aead=wire.AEAD_AES128, label=b"message/bhttp response")
    assert (secret, key, aead_nonce) == (h("62d87a6ba569ee81014c2641f52bea36"), h("5d0172a080e428b16d298c4ea0db620d"),
                                         h("f6bf1aeb88d6df87007fa263"))
    assert nonce + AESGCM(key).encrypt(aead_nonce, BHTTP_200, b"") == h(
        "c789e7151fcba46158ca84b04464910d86f9013e404feea014e7be4a441f234f857fbd")


def test_chunked_ohttp_draft_08_appendix_a():
    sk = h("1c190d72acdbe4dbc69e680503bb781a932c70a12c8f3754434c67d8640d8698")
    ids = (wire.KEM_X25519, wire.KDF_SHA256, wire.AEAD_AES128)
    req_label, res_label = b"message/bhttp chunked request", b"message/bhttp chunked response"
    assert wire.key_config(1, x25519_pub(sk), wire.KEM_X25519, ((1, 1), (1, 3))) == h(
        "010020668eb21aace159803974a4c67f08b4152d29bed10735fd08f98ccdd6fe09570800080001000100010003")
    expected = h("01002000010001"
                 "8811eb457e100811c40a0aa71340a1b81d804bb986f736f2f566a7199761a032"
                 "1c2ad24942d4d692563012f2980c8fef437a336b9b2fc938ef77a5834f"
                 "1d2e33d8fd25577afe31bd1c79d094f76b6250ae6549b473ecd950501311"
                 "001c6c1395d0ef7c1022297966307b8a7f")
    # 客户端：12 字节、13 字节、空的最后一块
    body, cctx, cenc = wire.seal_request(x25519_pub(sk), 1, [BHTTP_GET[:12], BHTTP_GET[12:], b""], ids=ids,
                                         label=req_label,
                                         eks=h("b26d565f3f875ed480d1abced3d665159650c99174fd0b124ac4bda0c64ae324"))
    assert body == expected
    # 服务端：解开三块
    plain, sctx, senc = wire.open_request(expected, wire.hpke_private(wire.KEM_X25519, sk), label=req_label)
    assert plain == BHTTP_GET and senc == cenc
    # 回答：1 字节、2 字节、空的最后一块
    sealer = wire.ResponseSealer(sctx, senc, nonce=h("bcce7f4cb921309ba5d62edf1769ef09"), aead=wire.AEAD_AES128,
                                 label=res_label)
    assert (sealer.secret, sealer.key, sealer.aead_nonce) == (
        h("1d4484834ae36102a6ac42a5523454d9"), h("8209f78f2a1610d80c7125009b00aff0"), h("fead854635d2d5527d64f546"))
    res = sealer.nonce_bytes + sealer.chunk(BHTTP_200[:1]) + sealer.chunk(BHTTP_200[1:]) + sealer.final()
    assert res == h("bcce7f4cb921309ba5d62edf1769ef09" "1179bf1cc87fa0e2c02de4546945aa3d1e48"
                    "12b348b5bd4c594c16b6170b07b475845d1f32" "00ed9d8a796617a5b27265f4d73247f639")
    opener = wire.ResponseOpener(cctx, cenc, aead=wire.AEAD_AES128, label=res_label)
    assert b"".join(opener.feed(res[i:i + 5]) for i in range(0, len(res), 5)) + opener.close() == BHTTP_200


# ───────────── 本仓库的测试向量（Swift 那边读同一份）─────────────

def test_python_vectors_are_reproducible():
    assert render() == PATH.read_bytes()        # 改了格式就重新生成：python tests/make_vectors.py


def test_python_vectors_decode():
    v = json.loads(PATH.read_text())
    req, res, push = v["request"], v["response"], v["push"]
    gw = wire.hpke_private(wire.KEM_P256, h(v["gateway"]["private_key"]))
    keys = wire.parse_ohttp_keys(h(v["gateway"]["key_config"]))
    assert len(h(v["gateway"]["key_config"])) == 76 and keys[0]["key_id"] == 1
    assert keys[0]["pub"] == wire.p256_public(wire.p256_private(h(v["gateway"]["private_key"])))
    body = h(req["body"])
    assert (len(body) - 89) % 1024 == 0 and body[72] == 0
    plain, ctx, enc = wire.open_request(body, gw)
    assert plain == h(req["plaintext"]) and json.loads(plain) == json.loads(req["envelope"])
    assert plain.startswith(req["envelope"].encode()) and len(plain) % 1024 == 0
    # 签名：底稿四行，r‖s 64 字节
    hd = req["headers"]
    assert wire.signature_base(hd["content-digest"], hd["signature-input"]) == req["signature_base"]
    assert hd["content-digest"] == wire.content_digest(body)
    wire.verify(h(v["device"]["sign_public_key"]), req["signature_base"],
                wire.unb64(wire.SIG_RE.fullmatch(hd["signature"])[1]))
    # 回答：客户端那一半（发请求时的上下文）解，块和行都对得上
    client = wire.suite().create_sender_context(wire.suite().kem.deserialize_public_key(keys[0]["pub"]),
                                                info=wire.REQ_LABEL + b"\x00" + body[:7],
                                                eks=wire.hpke_keypair(wire.KEM_P256, h(req["ephemeral_private_key"])))
    assert client[0] == enc
    opener = wire.ResponseOpener(client[1], enc)
    raw = h(res["body"])
    got = [opener.feed(raw[:200]), opener.feed(raw[200:])]
    got.append(opener.close())
    assert opener.secret == h(res["export_secret"])
    assert b"".join(got) == b"".join(h(c) for c in res["chunks"])
    text = b"".join(h(c) for c in res["chunks"])
    assert [json.loads(x) for x in text.split(b"\n")[:-1]] == [json.loads(x) for x in res["lines"]]
    assert all(len(x) % 256 == 255 for x in text.split(b"\n")[:-1])
    # 推送：auth 模式，明文正好 1024 字节
    mac = v["mac_push"]
    p = wire.open_push(h(v["device"]["push_private_key"]), h(mac["public_key"]), h(push["enc"]), h(push["ciphertext"]))
    assert p == h(push["plaintext"]) and len(p) == 1024 and len(h(push["ciphertext"])) == 1040
    payload = json.loads(push["apns_payload"])
    assert payload["lh"] == {"v": 1, "k": mac["k"], "e": wire.b64(h(push["enc"])), "c": wire.b64(h(push["ciphertext"]))}
    assert payload["aps"]["alert"] == {"title": "秘书", "body": "有新消息"} and len(push["apns_payload"]) < 4096


# ───────────── 往返、被改、补长度 ─────────────

def lh1_pair():
    sk = ec.generate_private_key(ec.SECP256R1())
    return sk, wire.p256_public(sk), wire.KEMKey.from_pyca_cryptography_key(sk)


def roundtrip(chunks: list[bytes]):
    _, pub, hk = lh1_pair()
    body, cctx, cenc = wire.seal_request(pub, 7, [wire.pad_envelope({"method": "GET", "path": "/v1/sync", "body": {}})])
    _, sctx, senc = wire.open_request(body, hk)
    sealer = wire.ResponseSealer(sctx, senc)
    parts = [sealer.nonce_bytes] + [sealer.chunk(c) for c in chunks] + [sealer.final()]
    return parts, lambda: wire.ResponseOpener(cctx, cenc)


def open_all(opener, data: bytes) -> bytes:
    return opener.feed(data) + opener.close()


def test_request_and_response_roundtrip():
    parts, opener = roundtrip([b"a" * 16384, "中文".encode(), b"x"])
    assert open_all(opener(), b"".join(parts)) == b"a" * 16384 + "中文".encode() + b"x"
    o = opener()                                        # 一个字节一个字节地喂也一样
    data = b"".join(parts)
    assert b"".join(o.feed(data[i:i + 1]) for i in range(len(data))) + o.close() == b"a" * 16384 + "中文".encode() + b"x"


@pytest.mark.parametrize("how", ["flip", "swap", "drop", "truncate", "no_final", "other_answer"])
def test_any_broken_chunk_voids_the_whole_answer(how):
    parts, opener = roundtrip([b"one", b"two", b"three"])
    if how == "flip":
        p = bytearray(parts[2])
        p[-1] ^= 1
        parts[2] = bytes(p)
    elif how == "swap":
        parts[1], parts[2] = parts[2], parts[1]
    elif how == "drop":
        del parts[2]
    elif how == "truncate":
        parts[-1] = parts[-1][:-1]
    elif how == "no_final":
        del parts[-1]
    else:                                              # 拼进别的回答的一块
        other, _ = roundtrip([b"one", b"two", b"three"])
        parts[2] = other[2]
    with pytest.raises((wire.Open, wire.Incomplete)):
        open_all(opener(), b"".join(parts))


def test_request_tampering_fails():
    _, pub, hk = lh1_pair()
    body, _, _ = wire.seal_request(pub, 1, [wire.pad_envelope({"method": "POST", "path": "/v1/hello", "body": {}})])
    for i in (0, 3, 10, 72, len(body) - 1):             # 头、算法、enc、块标记、密文
        b = bytearray(body)
        b[i] ^= 1
        with pytest.raises((wire.Open, ValueError, IndexError, KeyError)):
            wire.open_request(bytes(b), hk)


def test_padding_sizes():
    for n in (1, 100, 1000, 1023, 1024, 1025, 3000):
        env = {"method": "POST", "path": "/v1/messages", "body": {"text": "字" * n}}
        raw = wire.dumps(env)
        padded = wire.pad_envelope(env)
        assert len(padded) % 1024 == 0 and padded.startswith(raw) and set(padded[len(raw):]) <= {0x20}
        assert json.loads(padded) == env
        _, pub, _ = lh1_pair()
        body, _, _ = wire.seal_request(pub, 1, [padded])
        assert len(body) - 89 == len(padded)
    exact = {"method": "GET", "path": "/v1/sync", "body": {"after": "0", "x": "y" * (1024 - 62)}}
    assert len(wire.dumps(exact)) == 1024 and wire.pad_envelope(exact) == wire.dumps(exact)    # 正好 1024：不补
    for n in (0, 200, 255, 256, 1000):
        ln = wire.line({"type": "delta", "text": "a" * n})
        assert len(ln) % 256 == 0 and ln.endswith(b"\n") and b"\n" not in ln[:-1]
        assert json.loads(ln) == {"type": "delta", "text": "a" * n}


def test_varint_encodings():
    for v in (0, 63, 64, 16383, 16384, (1 << 30) - 1, 1 << 30):
        enc = wire.varint(v)
        assert len(enc) == {0: 1, 63: 1, 64: 2, 16383: 2, 16384: 4}.get(v, 4 if v < 1 << 30 else 8)
        assert wire.read_varint(enc, 0) == (v, len(enc))
    # 所有合法写法都认（RFC 9000 第 16 节的例子）
    assert wire.read_varint(h("c2197c5eff14e88c"), 0)[0] == 151288809941952652
    assert wire.read_varint(h("9d7f3e7d"), 0)[0] == 494878333
    assert wire.read_varint(h("7bbd"), 0)[0] == 15293
    assert wire.read_varint(h("4025"), 0)[0] == 37 and wire.read_varint(h("25"), 0)[0] == 37


def test_ohttp_keys_format():
    _, pub1, _ = lh1_pair()
    _, pub2, _ = lh1_pair()
    data = wire.ohttp_keys([wire.key_config(2, pub2), wire.key_config(1, pub1)])
    assert len(data) == 152 and data[:3] == h("004a02")
    assert [(k["key_id"], k["pub"]) for k in wire.parse_ohttp_keys(data)] == [(2, pub2), (1, pub1)]
    for bad in (data[:-1], data + b"\x00", wire.ohttp_keys([wire.key_config(1, pub1, algs=((1, 1),))])):
        with pytest.raises(ValueError):
            wire.parse_ohttp_keys(bad)


def test_push_plaintext_is_always_1024_bytes():
    for body in ("短", "长" * 500, "😀" * 300, "\u0001" * 200):
        p = wire.push_plaintext("proactive", "c" * 36, "m" * 36, "秘书", body, 1796817600000)
        assert len(p) == 1024
        obj = json.loads(p)
        assert len(obj["body"]) <= 200 and (obj["body"] == body or obj["body"].endswith("…"))
    sk = ec.generate_private_key(ec.SECP256R1())
    mac = ec.generate_private_key(ec.SECP256R1())
    sizes = set()
    for body in ("短", "长" * 500):
        enc, ct = wire.seal_push(wire.p256_public(sk), mac, wire.push_plaintext("answer", "c", "m", "秘书", body, 0))
        assert len(enc) == 65 and len(ct) == 1040
        sizes.add(len(wire.apns_payload(1, enc, ct)))
        assert wire.open_push(wire.p256_raw(sk), wire.p256_public(mac), enc, ct)[:1] == b"{"
    assert len(sizes) == 1                              # Apple 看不出摘要长短
    with pytest.raises(wire.Open):                      # 别的 Mac 推送钥匙发的：auth 模式解不开
        enc, ct = wire.seal_push(wire.p256_public(sk), ec.generate_private_key(ec.SECP256R1()), b" " * 1024)
        wire.open_push(wire.p256_raw(sk), wire.p256_public(mac), enc, ct)
