"""生成 tests/vectors/lh1-python.json（docs/protocol.md）：python tests/make_vectors.py

pytest 重新生成一遍，和文件逐字节相同；Swift 那边（swift test）用它解请求、验签、解回答。
固定的钥匙、临时钥匙和 response_nonce 只在这个脚本里：每个都是一句固定的话的 SHA-256。签名用 RFC 6979 的确定性 ECDSA。
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from local_helper.secretary import wire  # noqa: E402

PATH = Path(__file__).resolve().parent / "vectors" / "lh1-python.json"
NOTE = "1c4e2f10-7b1a-4c3e-9d5f-2a6b8c0d1e3f"
DEVICE = "dev_9c41e07d2b5a3f86"
CREATED = 1796817600


def fixed(name: str) -> bytes:
    """一把固定的 P-256 私钥（32 字节），或一个固定的 nonce。"""
    return hashlib.sha256(f"lh-1 测试向量：{name}".encode()).digest()


def build() -> dict:
    gw_sk, sign_sk = (fixed(n) for n in ("网关私钥", "设备签名私钥"))
    gw_pub, sign_pub = (wire.p256_public(wire.p256_private(k)) for k in (gw_sk, sign_sk))

    # 使用现行收件格式，覆盖 UTF-8、整数时间和本人输入的引用。
    item = {"source": "iphone:manual", "kind": "owner.note", "ext_id": NOTE,
            "t_event_ms": CREATED * 1000, "t_captured_ms": CREATED * 1000 + 123,
            "tz_offset_min": 480, "payload": {"text": "晚上和同学聚餐。", "ref": "合影"}}
    envelope = {"method": "POST", "path": "/v1/batches", "body": {"records": [item]}}
    plaintext = wire.pad_envelope(envelope)
    req_eph = fixed("请求的临时私钥")
    body, _, _ = wire.seal_request(gw_pub, 1, [plaintext], eks=req_eph)
    headers = wire.signed_headers(body, wire.p256_private(sign_sk), DEVICE, CREATED, deterministic=True)
    headers = {k: headers[k] for k in ("content-type", "content-digest", "signature-input", "signature")}
    base = wire.signature_base(headers["content-digest"], headers["signature-input"])

    # 回答：入口那一半，用解请求得到的上下文导出
    _, ctx, enc = wire.open_request(body, wire.hpke_private(wire.KEM_P256, gw_sk))
    objs = [{"status": 200}, {"records": 1, "new": 1, "same": 0, "refused": 0}]
    data = b"".join(wire.line(o) for o in objs)
    chunks = [data[:117], data[117:290], data[290:], b""]  # 分块位置与 JSON 行的边界不同
    sealer = wire.ResponseSealer(ctx, enc, nonce=fixed("response_nonce"))
    res = sealer.nonce_bytes + b"".join(sealer.chunk(c) for c in chunks[:-1]) + sealer.final(chunks[-1])

    return {
        "gateway": {"key_id": 1, "private_key": gw_sk.hex(), "key_config": wire.ohttp_keys([wire.key_config(1, gw_pub)]).hex()},
        "device": {"sign_private_key": sign_sk.hex(), "sign_public_key": sign_pub.hex()},
        "request": {"envelope": wire.dumps(envelope).decode(), "plaintext": plaintext.hex(),
                    "ephemeral_private_key": req_eph.hex(), "body": body.hex(), "headers": headers,
                    "signature_base": base},
        "response": {"export_secret": sealer.secret.hex(), "response_nonce": sealer.nonce_bytes.hex(),
                     "aead_key": sealer.key.hex(), "aead_nonce": sealer.aead_nonce.hex(),
                     "chunks": [c.hex() for c in chunks], "lines": [wire.dumps(o).decode() for o in objs],
                     "body": res.hex()},
    }


def render() -> bytes:
    return (json.dumps(build(), ensure_ascii=False, indent=2) + "\n").encode()


if __name__ == "__main__":
    PATH.parent.mkdir(exist_ok=True)
    PATH.write_bytes(render())
    print(f"写好了 {PATH}")
