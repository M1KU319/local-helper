"""秘书 App 和入口之间的字节格式（docs/秘书接口.md 第 1、2.1、4.3 节）。入口、参考客户端、测试向量都用这一份。

  · 分块 OHTTP（draft-ietf-ohai-chunked-ohttp-08 第 4–6 节，建立在 RFC 9458 上）：封请求、解请求、分块加密回答、边收边解回答。
    对算法和标签通用：测试拿 RFC 9458 附录 A、草案附录 A 的例子（X25519、AES-128-GCM、BHTTP 的标签）对拍；
    lh-1 只用 P-256 / HKDF-SHA256 / AES-256-GCM 和下面的几个标签。
  · 设备签名：RFC 9421 的固定用法（三个头整条匹配正则、四行底稿、r‖s 共 64 字节）。
  · 里面的 JSON：请求信封补空格到 1024 字节的整数倍；回答每行连 \\n 补到 256 字节的整数倍。
  · 推送：HPKE auth 模式，明文补到正好 1024 字节。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import struct

from cryptography.hazmat.primitives import hashes, hmac
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature, encode_dss_signature
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDFExpand
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pyhpke import AEADId, CipherSuite, KDFId, KEMId, KEMKey, KEMKeyInterface, KEMKeyPair, OpenError

# 自定的字符串（第 1 节“用了什么”）
REQ_TYPE = "application/x-lh-1-req"
RES_TYPE = "application/x-lh-1-res"
REQ_LABEL = b"application/x-lh-1 chunked request"
RES_LABEL = b"application/x-lh-1 chunked response"
PUSH_INFO = b"lh push 1"
TAG = "lh-1"

KEM_P256, KEM_X25519, KDF_SHA256, AEAD_AES128, AEAD_AES256 = 0x0010, 0x0020, 0x0001, 0x0001, 0x0002
LH1 = (KEM_P256, KDF_SHA256, AEAD_AES256)
MAX_BODY = 1 << 20          # 外层正文最多 1 MiB
REQ_HEAD = 73               # 请求正文：7 字节头 + 65 字节 enc + 1 字节 00（唯一的一块就是最后一块）
REQ_BLOCK, LINE_BLOCK, PUSH_BYTES, CHUNK_MAX = 1024, 256, 1024, 16384
NN = 12                     # AES-GCM 的 nonce 长度

_KEMS = {KEM_P256: (KEMId.DHKEM_P256_HKDF_SHA256, 65), KEM_X25519: (KEMId.DHKEM_X25519_HKDF_SHA256, 32)}
_KDFS = {KDF_SHA256: KDFId.HKDF_SHA256}
_AEADS = {AEAD_AES128: (AEADId.AES128_GCM, 16), AEAD_AES256: (AEADId.AES256_GCM, 32)}

Open = OpenError            # 解不开（被改、被换顺序、被截断、拼进了别的回答）


class Incomplete(Exception):
    """回答没收到用 "final" 解开的最后一块。"""


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def unb64(text: str) -> bytes:
    return base64.b64decode(text, validate=True)


def dumps(obj) -> bytes:
    """JSON，UTF-8，中文不转义，不换行。"""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


# ───────────── 变长整数（RFC 9000 第 16 节）─────────────

def varint(v: int) -> bytes:
    """最短的写法。"""
    if v < 1 << 6:
        return bytes([v])
    if v < 1 << 14:
        return struct.pack(">H", 0x4000 | v)
    if v < 1 << 30:
        return struct.pack(">I", 0x8000_0000 | v)
    return struct.pack(">Q", 0xC000_0000_0000_0000 | v)


def varint_len(first: int) -> int:
    return 1 << (first >> 6)


def read_varint(buf: bytes | bytearray, pos: int) -> tuple[int, int]:
    """返回（值，下一个位置）。接受所有合法写法。"""
    n = varint_len(buf[pos])
    if pos + n > len(buf):
        raise IndexError("变长整数不完整")
    v = buf[pos] & 0x3F
    for b in buf[pos + 1:pos + n]:
        v = (v << 8) | b
    return v, pos + n


# ───────────── 钥匙 ─────────────

def p256_private(raw: bytes) -> ec.EllipticCurvePrivateKey:
    return ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())


def p256_raw(sk: ec.EllipticCurvePrivateKey) -> bytes:
    return sk.private_numbers().private_value.to_bytes(32, "big")


def p256_public(key: ec.EllipticCurvePrivateKey | ec.EllipticCurvePublicKey) -> bytes:
    """65 字节，04 开头（CryptoKit 的 x963Representation）。"""
    pub = key.public_key() if isinstance(key, ec.EllipticCurvePrivateKey) else key
    return pub.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)


def p256_load_public(raw: bytes) -> ec.EllipticCurvePublicKey:
    """不是 P-256 曲线上的点就抛 ValueError。"""
    if len(raw) != 65 or raw[0] != 4:
        raise ValueError("公钥要 65 字节、04 开头")
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)


def _private(kem: int, raw: bytes):
    return p256_private(raw) if kem == KEM_P256 else X25519PrivateKey.from_private_bytes(raw)


def hpke_private(kem: int, raw: bytes) -> KEMKeyInterface:
    return KEMKey.from_pyca_cryptography_key(_private(kem, raw))


def hpke_keypair(kem: int, raw: bytes) -> KEMKeyPair:
    sk = _private(kem, raw)
    return KEMKeyPair(KEMKey.from_pyca_cryptography_key(sk), KEMKey.from_pyca_cryptography_key(sk.public_key()))


def suite(ids: tuple[int, int, int] = LH1) -> CipherSuite:
    kem, kdf, aead = ids
    return CipherSuite.new(_KEMS[kem][0], _KDFS[kdf], _AEADS[aead][0])


def key_config(key_id: int, pub: bytes, kem: int = KEM_P256,
               algs: tuple[tuple[int, int], ...] = ((KDF_SHA256, AEAD_AES256),)) -> bytes:
    """一把钥匙的配置（RFC 9458 第 3 节）：key_id、KEM、公钥、算法列表。"""
    return (struct.pack(">BH", key_id, kem) + pub + struct.pack(">H", 4 * len(algs))
            + b"".join(struct.pack(">HH", *a) for a in algs))


def ohttp_keys(configs: list[bytes]) -> bytes:
    """application/ohttp-keys：每把前面写两字节长度，接在一起。"""
    return b"".join(struct.pack(">H", len(c)) + c for c in configs)


def parse_ohttp_keys(data: bytes) -> list[dict]:
    """[{key_id, kem, pub, algs}]，按原顺序。长度对不上、算法不是 lh-1 这一套就抛 ValueError（整张丢掉）。"""
    out, pos = [], 0
    while pos < len(data):
        if pos + 2 > len(data):
            raise ValueError("ohttp_keys 长度对不上")
        (n,), pos = struct.unpack(">H", data[pos:pos + 2]), pos + 2
        c, pos = data[pos:pos + n], pos + n
        if len(c) != n or n < 3:
            raise ValueError("ohttp_keys 长度对不上")
        key_id, kem = struct.unpack(">BH", c[:3])
        if kem != KEM_P256 or n != 3 + 65 + 2 + 4:
            raise ValueError("ohttp_keys 里的算法不是 P-256 / HKDF-SHA256 / AES-256-GCM")
        pub = c[3:68]
        (alen,) = struct.unpack(">H", c[68:70])
        algs = [struct.unpack(">HH", c[70 + i:74 + i]) for i in range(0, alen, 4)]
        if alen != 4 or algs != [(KDF_SHA256, AEAD_AES256)]:
            raise ValueError("ohttp_keys 里的算法不是 P-256 / HKDF-SHA256 / AES-256-GCM")
        out.append({"key_id": key_id, "kem": kem, "pub": pub, "algs": algs})
    if not out:
        raise ValueError("ohttp_keys 是空的")
    return out


# ───────────── 请求（分块 OHTTP 第 4、6.1 节）─────────────

def header(key_id: int, ids: tuple[int, int, int] = LH1) -> bytes:
    return struct.pack(">BHHH", key_id, *ids)


def seal_request(pkr: bytes, key_id: int, chunks: list[bytes], *, ids: tuple[int, int, int] = LH1,
                 label: bytes = REQ_LABEL, eks: bytes | None = None):
    """客户端：封一条请求。chunks 的最后一项是最后一块（lh-1 只发这一块）。eks 指定临时私钥，只在生成测试向量时用。
    返回（正文，HPKE 上下文，enc）；上下文留着解回答。"""
    s = suite(ids)
    hdr = header(key_id, ids)
    pair = hpke_keypair(ids[0], eks) if eks is not None else None
    enc, ctx = s.create_sender_context(s.kem.deserialize_public_key(pkr), info=label + b"\x00" + hdr, eks=pair)
    out = bytearray(hdr + enc)
    for c in chunks[:-1]:
        ct = ctx.seal(c, b"")
        out += varint(len(ct)) + ct
    out += b"\x00" + ctx.seal(chunks[-1], b"final")
    return bytes(out), ctx, enc


def request_ids(body: bytes) -> tuple[int, tuple[int, int, int]]:
    """正文头里的 key_id 和三个算法编号。"""
    key_id, kem, kdf, aead = struct.unpack(">BHHH", body[:7])
    return key_id, (kem, kdf, aead)


def open_request(body: bytes, skr: KEMKeyInterface, *, label: bytes = REQ_LABEL):
    """入口：解一条请求（任意块数）。返回（明文，HPKE 上下文，enc）。解不开抛 Open；格式不对抛 ValueError、IndexError。"""
    _, ids = request_ids(body)
    nenc = _KEMS[ids[0]][1]
    enc, rest = body[7:7 + nenc], body[7 + nenc:]
    ctx = suite(ids).create_recipient_context(enc, skr, info=label + b"\x00" + body[:7])
    out, pos = [], 0
    while True:
        n, pos = read_varint(rest, pos)
        if n == 0:
            out.append(ctx.open(rest[pos:], b"final"))
            return b"".join(out), ctx, enc
        if pos + n > len(rest):
            raise IndexError("块不完整")
        pt = ctx.open(rest[pos:pos + n], b"")
        if not pt:
            raise Open("不是最后的块不能是空的")
        out.append(pt)
        pos += n


# ───────────── 回答（分块 OHTTP 第 5、6.2 节）─────────────

def response_keys(ctx, enc: bytes, nonce: bytes, *, aead: int = AEAD_AES256,
                  label: bytes = RES_LABEL) -> tuple[bytes, bytes, bytes]:
    """（导出的 secret，aead_key，aead_nonce）。"""
    nk = _AEADS[aead][1]
    secret = ctx.export(label, max(NN, nk))
    h = hmac.HMAC(enc + nonce, hashes.SHA256())       # HKDF-Extract(salt = enc ‖ response_nonce, ikm = secret)
    h.update(secret)
    prk = h.finalize()
    return (secret, HKDFExpand(hashes.SHA256(), nk, b"key").derive(prk),
            HKDFExpand(hashes.SHA256(), NN, b"nonce").derive(prk))


class _Chunks:
    def __init__(self, key: bytes, aead_nonce: bytes):
        self._aead, self._nonce, self.i = AESGCM(key), int.from_bytes(aead_nonce, "big"), 0

    def nonce(self) -> bytes:
        n = (self._nonce ^ self.i).to_bytes(NN, "big")      # aead_nonce XOR i（12 字节大端）
        self.i += 1
        return n


class ResponseSealer(_Chunks):
    """入口：分块加密回答。正文 = nonce ‖ chunk() … ‖ final()。nonce 不给就随机生成（只有测试向量指定）。"""

    def __init__(self, ctx, enc: bytes, *, nonce: bytes | None = None, aead: int = AEAD_AES256,
                 label: bytes = RES_LABEL):
        self.nonce_bytes = nonce if nonce is not None else os.urandom(max(NN, _AEADS[aead][1]))
        self.secret, self.key, self.aead_nonce = response_keys(ctx, enc, self.nonce_bytes, aead=aead, label=label)
        super().__init__(self.key, self.aead_nonce)

    def chunk(self, pt: bytes) -> bytes:
        if not pt:
            raise ValueError("不是最后的块不能是空的")
        ct = self._aead.encrypt(self.nonce(), pt, b"")
        return varint(len(ct)) + ct

    def final(self, pt: bytes = b"") -> bytes:
        return b"\x00" + self._aead.encrypt(self.nonce(), pt, b"final")


class ResponseOpener(_Chunks):
    """客户端：边收边解回答。feed() 返回新解开的明文；close() 在正文收完后解最后一块。
    任何一块解不开抛 Open，整条作废；没收到最后一块就结束，close() 抛 Incomplete。"""

    def __init__(self, ctx, enc: bytes, *, aead: int = AEAD_AES256, label: bytes = RES_LABEL):
        self.ctx, self.enc, self.aead, self.label = ctx, enc, aead, label
        self.buf, self.final, self.done = bytearray(), False, False
        self.nlen = max(NN, _AEADS[aead][1])
        self.secret: bytes | None = None

    def feed(self, data: bytes) -> bytes:
        self.buf += data
        if self.secret is None:
            if len(self.buf) < self.nlen:
                return b""
            self.secret, key, aead_nonce = response_keys(self.ctx, self.enc, bytes(self.buf[:self.nlen]),
                                                         aead=self.aead, label=self.label)
            super().__init__(key, aead_nonce)
            del self.buf[:self.nlen]
        out = []
        while not self.final and self.buf and len(self.buf) >= varint_len(self.buf[0]):
            n, pos = read_varint(self.buf, 0)
            if n == 0:
                self.final = True
                del self.buf[:pos]
                break
            if len(self.buf) < pos + n:
                break
            pt = self._open(bytes(self.buf[pos:pos + n]), b"")
            if not pt:
                raise Open("不是最后的块不能是空的")
            out.append(pt)
            del self.buf[:pos + n]
        return b"".join(out)

    def close(self) -> bytes:
        if not self.final:
            raise Incomplete("没收到最后一块")
        self.done = True
        return self._open(bytes(self.buf), b"final")

    def _open(self, ct: bytes, aad: bytes) -> bytes:
        try:
            return self._aead.decrypt(self.nonce(), ct, aad)
        except Exception as e:  # cryptography 的 InvalidTag
            raise Open(f"第 {self.i - 1} 块解不开") from e


# ───────────── 里面的 JSON（第 1.5 节）─────────────

def pad_envelope(obj: dict) -> bytes:
    raw = dumps(obj)
    return raw + b" " * (-len(raw) % REQ_BLOCK)


def line(obj: dict) -> bytes:
    """回答的一行：JSON，补空格，连 \\n 是 256 字节的整数倍。"""
    raw = dumps(obj)
    return raw + b" " * (-(len(raw) + 1) % LINE_BLOCK) + b"\n"


# ───────────── 设备签名（第 1.2 节）─────────────

DIGEST_RE = re.compile(r"sha-256=:([A-Za-z0-9+/]{43}=):")
INPUT_RE = re.compile(r'lh=\("@method" "@path" "content-digest"\);created=([1-9][0-9]{9});'
                      r'keyid="(dev_[0-9a-f]{16}|pair)";alg="ecdsa-p256-sha256";tag="lh-1"')
SIG_RE = re.compile(r"lh=:([A-Za-z0-9+/]{86}==):")


def content_digest(body: bytes) -> str:
    return f"sha-256=:{b64(hashlib.sha256(body).digest())}:"


def signature_input(created: int, keyid: str) -> str:
    return (f'lh=("@method" "@path" "content-digest");created={created};keyid="{keyid}";'
            f'alg="ecdsa-p256-sha256";tag="{TAG}"')


def signature_base(digest: str, sig_input: str) -> str:
    """四行，每行后面一个 \\n，最后一行没有。第三、四行用收到的头的原文。"""
    return ('"@method": POST\n"@path": /lh\n'
            f'"content-digest": {digest}\n'
            f'"@signature-params": {sig_input[3:]}')


def sign(sk: ec.EllipticCurvePrivateKey, base: str, *, deterministic: bool = False) -> bytes:
    """ECDSA P-256 + SHA-256，r‖s 各 32 字节。deterministic（RFC 6979）只在生成测试向量时用。"""
    r, s = decode_dss_signature(sk.sign(base.encode("ascii"),
                                        ec.ECDSA(hashes.SHA256(), deterministic_signing=deterministic)))
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def verify(pub: bytes, base: str, sig: bytes) -> None:
    """不对就抛 cryptography 的 InvalidSignature。"""
    der = encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big"))
    p256_load_public(pub).verify(der, base.encode("ascii"), ec.ECDSA(hashes.SHA256()))


def signed_headers(body: bytes, sk: ec.EllipticCurvePrivateKey, keyid: str, created: int, *,
                   deterministic: bool = False) -> dict[str, str]:
    """外层请求要带的头（第 1.1 节），App 显式写的四个也在里面。"""
    digest, sig_input = content_digest(body), signature_input(created, keyid)
    sig = sign(sk, signature_base(digest, sig_input), deterministic=deterministic)
    return {"content-type": REQ_TYPE, "user-agent": "lh", "accept": "*/*", "accept-language": "en",
            "accept-encoding": "identity", "content-digest": digest, "signature-input": sig_input,
            "signature": f"lh=:{b64(sig)}:"}


# ───────────── 推送（第 4.2、4.3 节）─────────────

def _fit(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n - 1] + "…"


def push_plaintext(type_: str, conversation_id: str, message_id: str, title: str, body: str, t_ms: int) -> bytes:
    """正好 1024 字节：装不下就从 body 末尾按码位截短、加“…”。"""
    title, body = _fit(title, 30), _fit(body, 200)
    keep = len(body)
    while True:
        b = body if keep == len(body) else body[:keep] + "…"
        raw = dumps({"v": 1, "type": type_, "conversation_id": conversation_id, "message_id": message_id,
                     "title": title, "body": b, "t_ms": t_ms})
        if len(raw) <= PUSH_BYTES:
            return raw + b" " * (PUSH_BYTES - len(raw))
        keep -= 1


def seal_push(device_pub: bytes, mac_sk: ec.EllipticCurvePrivateKey, plaintext: bytes, *,
              eks: bytes | None = None) -> tuple[bytes, bytes]:
    """HPKE auth 模式：收件人是这台 iPhone 的推送公钥，发件人认证钥匙是 Mac 的推送发件私钥。返回（enc，密文）。"""
    s = suite()
    enc, ctx = s.create_sender_context(s.kem.deserialize_public_key(device_pub), info=PUSH_INFO,
                                       sks=KEMKey.from_pyca_cryptography_key(mac_sk),
                                       eks=hpke_keypair(KEM_P256, eks) if eks is not None else None)
    return enc, ctx.seal(plaintext, b"")


def open_push(device_sk: bytes, mac_pub: bytes, enc: bytes, ct: bytes) -> bytes:
    """通知扩展那一半（参考客户端和测试用）。"""
    s = suite()
    ctx = s.create_recipient_context(enc, hpke_private(KEM_P256, device_sk), info=PUSH_INFO,
                                     pks=s.kem.deserialize_public_key(mac_pub))
    return ctx.open(ct, b"")


def apns_payload(k: int, enc: bytes, ct: bytes) -> bytes:
    """发给 Apple 的 JSON。aps.alert 是解不开时的占位字，Apple 看得到。"""
    return dumps({"aps": {"alert": {"title": "秘书", "body": "有新消息"}, "mutable-content": 1, "sound": "default"},
                  "lh": {"v": 1, "k": k, "e": b64(enc), "c": b64(ct)}})
