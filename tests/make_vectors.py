"""生成 tests/vectors/lh1-python.json（docs/秘书接口.md 第 1.8 节）：python tests/make_vectors.py

pytest 重新生成一遍，和文件逐字节相同；Swift 那边（swift test）用它解请求、验签、解回答、解推送。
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
CONV = "6f9619ff-8b86-4011-b42d-00c04fc964ff"
MSG = "1c4e2f10-7b1a-4c3e-9d5f-2a6b8c0d1e3f"
DEVICE = "dev_9c41e07d2b5a3f86"
CREATED = 1796817600


def fixed(name: str) -> bytes:
    """一把固定的 P-256 私钥（32 字节），或一个固定的 nonce。"""
    return hashlib.sha256(f"lh-1 测试向量：{name}".encode()).digest()


def build() -> dict:
    gw_sk, sign_sk, push_sk, mac_sk = (fixed(n) for n in ("网关私钥", "设备签名私钥", "设备推送私钥", "Mac 推送发件私钥"))
    gw_pub, sign_pub, push_pub, mac_pub = (wire.p256_public(wire.p256_private(k)) for k in (gw_sk, sign_sk, push_sk, mac_sk))

    # 请求：一条 POST /v1/messages，问题里有中文
    envelope = {"method": "POST", "path": "/v1/messages",
                "body": {"conversation_id": CONV, "message_id": MSG, "text": "下周三我飞哪儿？几点的航班？"}}
    plaintext = wire.pad_envelope(envelope)
    req_eph = fixed("请求的临时私钥")
    body, _, _ = wire.seal_request(gw_pub, 1, [plaintext], eks=req_eph)
    headers = wire.signed_headers(body, wire.p256_private(sign_sk), DEVICE, CREATED, deterministic=True)
    headers = {k: headers[k] for k in ("content-type", "content-digest", "signature-input", "signature")}
    base = wire.signature_base(headers["content-digest"], headers["signature-input"])

    # 回答：入口那一半，用解请求得到的上下文导出
    _, ctx, enc = wire.open_request(body, wire.hpke_private(wire.KEM_P256, gw_sk))
    t = 1796817600123
    user = {"id": MSG, "conversation_id": CONV, "seq": 1201, "role": "user", "proactive": False,
            "text": envelope["body"]["text"], "created_ms": t, "device_id": DEVICE, "turn": 3, "reason": None,
            "reminder_id": None}
    answer = "你下周三的航班是 CA938，早上 9 点 20 分从伦敦起飞。"
    turn = {"conversation_id": CONV, "turn": 3, "question_message_id": MSG, "answer_message_id": f"{CONV}/3",
            "status": "done", "error": None, "error_code": None, "cloud_called": True, "started_ms": t,
            "ended_ms": t + 14000, "model": "gemini-4-carbon"}
    outgoing = {"model": "gemini-4-carbon", "messages": [
        {"role": "system", "content": "你是一个人的私人秘书……"},
        {"role": "user", "content": "我下周三飞哪儿？几点？\n\n查到的资料：\n- 12 月 8 日 21 点，在邮件里看到 <公司1> 的订票确认。"}]}
    objs = [{"status": 200},
            {"n": 0, "type": "accepted", "turn": 3, "message": user},
            {"n": 1, "type": "stage", "stage": "search", "t_ms": t + 5},
            {"n": 2, "type": "delta", "text": "你下周三的航班是 CA938，"},
            {"n": 3, "type": "delta", "text": "早上 9 点 20 分从伦敦起飞。"},
            {"n": 4, "type": "done", "turn": turn,
             "message": {"id": f"{CONV}/3", "conversation_id": CONV, "seq": 1205, "role": "assistant",
                         "proactive": False, "text": answer, "created_ms": t + 14000, "device_id": None, "turn": 3,
                         "reason": None, "reminder_id": None},
             "outgoing": outgoing, "took_ms": {"plan": 1200, "search": 30, "prepare": 7000, "cloud": 5800,
                                               "total": 14000}}]
    lines = [wire.line(o) for o in objs]
    chunks = [lines[0] + lines[1], lines[2], lines[3], lines[4] + lines[5], b""]   # 第 0 块是状态行连同 accepted
    sealer = wire.ResponseSealer(ctx, enc, nonce=fixed("response_nonce"))
    res = sealer.nonce_bytes + b"".join(sealer.chunk(c) for c in chunks[:-1]) + sealer.final(chunks[-1])

    # 推送：这一轮答完、发起的设备已断开时推给 iPhone
    push_plain = wire.push_plaintext("answer", CONV, f"{CONV}/3", "秘书", answer, t + 14000)
    push_eph = fixed("推送的临时私钥")
    push_enc, push_ct = wire.seal_push(push_pub, wire.p256_private(mac_sk), push_plain, eks=push_eph)

    return {
        "gateway": {"key_id": 1, "private_key": gw_sk.hex(), "key_config": wire.ohttp_keys([wire.key_config(1, gw_pub)]).hex()},
        "device": {"sign_private_key": sign_sk.hex(), "sign_public_key": sign_pub.hex(),
                   "push_private_key": push_sk.hex(), "push_public_key": push_pub.hex()},
        "mac_push": {"k": 1, "private_key": mac_sk.hex(), "public_key": mac_pub.hex()},
        "request": {"envelope": wire.dumps(envelope).decode(), "plaintext": plaintext.hex(),
                    "ephemeral_private_key": req_eph.hex(), "body": body.hex(), "headers": headers,
                    "signature_base": base},
        "response": {"export_secret": sealer.secret.hex(), "response_nonce": sealer.nonce_bytes.hex(),
                     "aead_key": sealer.key.hex(), "aead_nonce": sealer.aead_nonce.hex(),
                     "chunks": [c.hex() for c in chunks], "lines": [wire.dumps(o).decode() for o in objs],
                     "body": res.hex()},
        "push": {"plaintext": push_plain.hex(), "ephemeral_private_key": push_eph.hex(), "enc": push_enc.hex(),
                 "ciphertext": push_ct.hex(), "apns_payload": wire.apns_payload(1, push_enc, push_ct).decode()},
    }


def render() -> bytes:
    return (json.dumps(build(), ensure_ascii=False, indent=2) + "\n").encode()


if __name__ == "__main__":
    PATH.parent.mkdir(exist_ok=True)
    PATH.write_bytes(render())
    print(f"写好了 {PATH}")
