"""口述备忘转成文字以后（secretary/memos.py，docs/秘书后台.md「口述备忘」）：筛出提醒和跟进、在“秘书”对话里说一句
记下了什么；手机取自己传的备忘的文字（docs/秘书接口.md 第 3.8 节）；彻底删除时从它筛出来的东西一起删、手机那一份跟着删。
真的 uvicorn + 真的数据库 + 参考客户端；转写用假的（FakeAsr），本地模型、云端、APNs 是假服务。话全是编的。"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from test_secretary import FOLLOWUP, INFERRED, MEMO, Lh, uid
from test_voice import FakeAsr, projector

from local_helper import erase, transcribe
from local_helper.projections.voice import TRANSCRIPT, VoiceWorker
from local_helper.secretary import INBOX, heartbeat, memos, when
from local_helper.secretary.client import ApiError

SOURCE = "iphone:voice"


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    h.asr = FakeAsr()
    yield h
    h.stop()


def record(ext_id: str, sha: str, t: datetime, **payload) -> dict:
    t_ms = int(t.timestamp() * 1000)
    return {"source": SOURCE, "kind": "voice.memo", "ext_id": ext_id, "t_event_ms": t_ms, "t_event_end_ms": t_ms + 60_000,
            "tz_offset_min": int(t.astimezone().utcoffset().total_seconds() // 60), "t_captured_ms": t_ms + 61_000,
            "payload": {"duration_s": 60, "stop": "user", **payload},
            "blobs": [{"sha256": sha, "role": "original", "mime": "audio/aac", "name": f"{ext_id}.aac"}]}


def upload(lh, c, said, t: datetime, ext_id: str | None = None, sha: str | None = None, **payload) -> tuple[str, str]:
    """手机录了一条（录音是随便几个字节），传上去。said：Mac 上转出来的（一句一段，第 i 段从 1 + 5i 秒起）。
    返回（编号，录音的指纹）。"""
    sha = sha or c.put_file(os.urandom(3000), "audio/aac")
    ext_id = ext_id or uid()
    c.upload([record(ext_id, sha, t, **payload)])
    lh.asr.said[sha] = said
    lh.env.project()
    return ext_id, sha


def transcribe_all(lh) -> None:
    w = VoiceWorker(lh.env.pool, lh.env.ctx, projector(), run=lh.asr)
    while w.step() == 0:
        pass


def screened(lh, ext_id: str) -> None:
    lh.wait(lambda: lh.scalar("SELECT count(*) FROM memo_screens WHERE ext_id = %s", ext_id))
    time.sleep(0.2)
    lh.app.catch_up()


def reminders(lh) -> list[dict]:
    return lh.scalar("SELECT coalesce(json_agg(r ORDER BY due_ms), '[]') FROM chat_reminders r")


def memo_messages(lh) -> list[dict]:
    return lh.scalar("SELECT coalesce(json_agg(payload ORDER BY seq), '[]') FROM records WHERE kind = 'chat.proactive'"
                     " AND erased_by IS NULL")


def at(t: datetime, day: int, hh: int, mm: int = 0) -> datetime:
    return (t + timedelta(days=day)).replace(hour=hh, minute=mm, second=0, microsecond=0)


def test_a_memo_is_screened_once(lh, env):
    """转好了就筛：时间按说那句话的时刻算；提醒、跟进记在“秘书”对话里，带出处；说一句记下了什么（推送，不占名额）；
    全文不进对话、不发云端。转写表清空重转、换了版本录音没变：不再筛；录音换了：再筛。"""
    c = lh.client()
    c.push_token("ab" * 32)
    lh.local.answers[MEMO] = {"reminders": [{"type": 2, "what": "去看牙", "when": "明天下午三点", "repeat": None, "until": None}]}
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "一周后", "said": "下周一面试"}]}
    t = datetime.now().astimezone() - timedelta(hours=1)
    ext, sha = upload(lh, c, ["今天开完会了", "明天下午三点去看牙", "下周一面试，有点紧张"], t)
    transcribe_all(lh)
    screened(lh, ext)
    rs = reminders(lh)
    heard = next(r for r in rs if r["origin"] == "heard")  # 没说“提醒我”：是听出来的
    said = t + timedelta(seconds=6)                     # 第 2 段从 6 秒起
    assert heard["due_ms"] == int(at(said, 1, 15).timestamp() * 1000) and heard["conversation_id"] == INBOX
    inferred = next(r for r in rs if r["origin"] == "inferred")
    assert inferred["due_ms"] == int(when.bucket("一周后", t + timedelta(seconds=11)).due.timestamp() * 1000)
    # 同步：提醒带出处；一条 reason memo 的消息，在“秘书”对话里，说记下了什么，不带全文
    page = c.sync("0")
    objs = {i["reminder"]["origin"]: i["reminder"] for i in page["items"] if i["type"] == "reminder"}
    assert objs["heard"]["memo"] == {"ext_id": ext, "t_ms": int(t.timestamp() * 1000), "at_s": 6.0}
    assert objs["inferred"]["memo"]["at_s"] == 11.0                    # 第 3 段（说面试的那一段）从 11 秒起
    (msg,) = [i["message"] for i in page["items"] if i["type"] == "message"]
    assert (msg["reason"], msg["conversation_id"], msg["memo"]) == (
        "memo", INBOX, {"ext_id": ext, "t_ms": int(t.timestamp() * 1000), "at_s": None})
    assert "去看牙" in msg["text"] and "面试怎么样了" in msg["text"] and "开完会" not in msg["text"]
    assert lh.scalar("SELECT count(*) FROM records WHERE kind = 'chat.message'") == 0      # 不当成你的消息存
    assert lh.cloud.calls == 0                                                            # 不发云端
    lh.wait(lambda: lh.scalar("SELECT count(*) FROM records WHERE kind = 'push.sent'"))
    assert heartbeat.left(lh.app, datetime.now().astimezone(), heartbeat.DAILY) == heartbeat.DAILY        # 不占名额
    audit = lh.scalar("SELECT payload FROM records WHERE kind = 'audit.memo'")
    assert audit["memo"]["ext_id"] == ext and audit["chunks"] == 1 and len(audit["made"]) == 2
    # 转写表清空重转：不再筛
    calls = len(lh.local.asked(MEMO))
    with env.pool.connection() as conn:
        conn.execute("DELETE FROM voice_transcripts")
        conn.execute("UPDATE projections SET version = -1 WHERE name = 'voice_transcripts'")
    env.project()
    transcribe_all(lh)
    time.sleep(1)
    assert len(lh.local.asked(MEMO)) == calls and len(reminders(lh)) == 2
    # 换了版本（手机补送了一项）、录音没变：不再筛；录音换了：再筛
    c.upload([{**record(ext, sha, t, note="编的"), "t_captured_ms": int(time.time() * 1000)}])
    env.project()
    transcribe_all(lh)
    time.sleep(1)
    assert len(lh.local.asked(MEMO)) == calls
    new = c.put_file(os.urandom(3000), "audio/aac")
    lh.asr.said[new] = ["后天上午十点交报告"]
    lh.local.answers[MEMO] = {"reminders": [{"type": 2, "what": "交报告", "when": "后天上午十点", "repeat": None, "until": None}]}
    lh.local.answers[INFERRED] = {"followups": []}
    c.upload([{**record(ext, new, t), "t_captured_ms": int(time.time() * 1000) + 1}])
    env.project()
    transcribe_all(lh)
    lh.wait(lambda: lh.scalar("SELECT count(*) FROM memo_screens WHERE audio_sha256 = %s", new))
    lh.wait(lambda: len(reminders(lh)) == 3)


def test_nothing_found_says_nothing(lh, env):
    c = lh.client()
    ext, _ = upload(lh, c, ["今天天气不错"], datetime.now().astimezone())
    transcribe_all(lh)
    screened(lh, ext)
    assert memo_messages(lh) == [] and reminders(lh) == []
    assert lh.scalar("SELECT payload->'made' FROM records WHERE kind = 'audit.memo'") == []


def test_long_memo_late_and_overdue(lh, env):
    """长备忘分块筛，时间按那一段在录音里的位置算（录到第 90 分钟时已经过了半夜，“明天”是再后一天）；
    转写晚到、算出来的时刻已经过了：照建，一次性的记成已发（不再到点发一遍），重复的挪到现在以后，消息里说明已经过点了。"""
    c = lh.client()
    t = datetime(2026, 11, 1, 22, 30).astimezone()
    said = [f"第{i}段，说一些会上的事情，" + "嗯" * 300 for i in range(20)]
    said[18] = "对了，明天上午九点交报告，每天早上八点吃药"           # 第 19 段：从 91 秒起（假的转写每段 5 秒）

    def answer(prompt: str) -> dict:
        if "明天上午九点交报告" in prompt:
            return {"reminders": [{"type": 2, "what": "交报告", "when": "明天上午九点", "repeat": None, "until": None},
                                  {"type": 2, "what": "吃药", "when": "早上八点", "repeat": "每天", "until": None}]}
        return {"reminders": []}
    lh.local.answers[MEMO] = answer
    ext, _ = upload(lh, c, said, t)
    transcribe_all(lh)
    screened(lh, ext)
    audit = lh.scalar("SELECT payload FROM records WHERE kind = 'audit.memo'")
    assert audit["chunks"] == len(memos.chunks([{"start": 0, "text": s} for s in said])) > 1
    rs = {r["text"]: r for r in reminders(lh)}
    once, daily = rs["交报告"], rs["吃药"]
    assert once["due_ms"] == int(at(t + timedelta(seconds=91), 1, 9).timestamp() * 1000)
    assert once["fired_ms"] is not None                                   # 已经过点了：不再到点发一遍
    assert daily["due_ms"] > time.time() * 1000 and daily["fired_ms"] is None
    (msg,) = memo_messages(lh)
    assert "已经过点了" in msg["text"] and "已经过了" in msg["text"] and msg["summary"].endswith("2 件已经过点了")
    time.sleep(1)
    assert len(memo_messages(lh)) == 1                                    # 到点的提醒没有再发


def test_said_at_moves_with_the_segment(lh):
    """时间的参照：那几个字在哪一段，就从那一段的起始秒数算（录了一个半小时，过了半夜）。"""
    segs = [{"start": 0.0, "end": 3, "text": "开会"}, {"start": 5400.0, "end": 5403, "text": "明天上午九点交报告"}]
    chunk = memos.chunks(segs)[0]
    assert memos._said_at(chunk, {"what": "交报告", "when": "明天上午九点", "repeat": None}) == 5400.0
    assert memos._said_at(chunk, {"what": "别的", "when": None, "repeat": None}) == 0.0
    # 跟进的原话跨了两段（模型把相邻两段连着抄了）：看最前面那一截
    two = memos.chunks([{"start": 1.0, "end": 3, "text": "开会"}, {"start": 6.0, "end": 8, "text": "刚投了三份简历"},
                        {"start": 11.0, "end": 13, "text": "等通知吧"}])[0]
    assert memos._said_at(two, {"said": "刚投了三份简历\n等通知吧", "what": "简历有回复了吗"}) == 6.0
    assert memos._said_at(two, {"said": "刚投了三份简历，等通知吧", "what": "简历有回复了吗"}) == 6.0
    big = [{"start": float(i), "end": i + 1.0, "text": "字" * 700} for i in range(5)]
    assert [len(c) for c in memos.chunks(big)] == [2, 2, 1]


def test_followup_from_a_memo_looks_at_the_memo(lh, env):
    """从备忘推断的跟进到点：给本地模型看的原话是备忘里说那件事的几段；“记下了什么”那条不算后来提过。"""
    c = lh.client()
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午"}]}
    t = datetime.now().astimezone() - timedelta(hours=1)
    ext, _ = upload(lh, c, ["明天下午面试，有点紧张"], t)
    transcribe_all(lh)
    screened(lh, ext)
    (r,) = reminders(lh)
    lh.beat(datetime.fromtimestamp(r["due_ms"] / 1000).astimezone() + timedelta(hours=1))
    (prompt,) = lh.local.asked(FOLLOWUP)
    assert "在口述备忘里" in prompt and "明天下午面试，有点紧张" in prompt and "从你" not in prompt
    msgs = memo_messages(lh)
    assert [m["reason"] for m in msgs] == ["memo", "followup"]
    assert heartbeat.left(lh.app, lh.now, heartbeat.DAILY) == heartbeat.DAILY - 1          # 跟进照常占名额


def test_transcripts_for_the_phone(lh, env):
    """手机取自己传的备忘的文字：等着转、转好了（全文、各段）、没转成、手机上删了、不认识的；别的设备的当不认识。"""
    phone, mac = lh.client(), lh.client("macos", "Mac mini")
    t = datetime.now().astimezone()
    done, _ = upload(lh, phone, ["编的：周五交水电费"], t)
    bad_sha = phone.put_file(os.urandom(3000), "audio/aac")
    bad, _ = upload(lh, phone, ["x"], t, sha=bad_sha)
    lh.asr.said[bad_sha] = transcribe.Failed("编的：解不开")
    waiting, _ = upload(lh, phone, ["还没转"], t)
    transcribe_all(lh)
    upload(lh, phone, ["等着"], t, ext_id=waiting)                         # 同一条，新版本：又在等着
    with env.pool.connection() as conn:
        conn.execute("UPDATE voice_transcripts SET transcribed_at = NULL WHERE ext_id = %s", (waiting,))
    gone = uid()
    phone.upload([record(gone, phone.put_file(os.urandom(3000), "audio/aac"), t)])
    phone.upload([{**record(gone, "0" * 64, t), "payload": {}, "blobs": [], "gone": True,
                   "t_captured_ms": int(t.timestamp() * 1000) + 120_000}])
    env.project()
    stranger = uid()
    ids = [done, bad, waiting, gone, stranger]
    got = {m["ext_id"]: m for m in phone.call("POST", "/v1/memos", {"ext_ids": ids})["memos"]}
    assert [got[i]["status"] for i in ids] == ["done", "failed", "waiting", "gone", "unknown"]
    assert got[done]["text"] == "编的：周五交水电费" and got[done]["segments"] == [
        {"start": 1.0, "end": 4.0, "text": "编的：周五交水电费"}] and got[done]["transcribed_ms"] > 0
    assert set(got[bad]) == {"ext_id", "status"}
    assert [m["status"] for m in mac.call("POST", "/v1/memos", {"ext_ids": ids})["memos"]] == ["unknown"] * 5
    for body in ({"ext_ids": []}, {"ext_ids": [done, done]}, {"ext_ids": "x"}, {"ids": [done]},
                 {"ext_ids": [uid() for _ in range(memos.MAX_IDS + 1)]}):
        with pytest.raises(ApiError) as e:
            phone.call("POST", "/v1/memos", body)
        assert e.value.status == 400


def screen_one(lh, c, t=None, **kw) -> tuple[str, int]:
    """一条备忘：明天下午三点去看牙（建一条提醒）、面试（建一条跟进），筛完、跟进到点发过一条。返回（编号，那一版的 seq）。"""
    lh.local.answers[MEMO] = {"reminders": [{"type": 2, "what": "去看牙", "when": "明天下午三点", "repeat": None, "until": None}]}
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午"}]}
    t = t or datetime.now().astimezone() - timedelta(hours=1)
    ext, _ = upload(lh, c, ["编的：天王盖地虎", "明天下午三点去看牙", "明天下午面试"], t, **kw)
    transcribe_all(lh)
    screened(lh, ext)
    return ext, lh.scalar("SELECT max(seq) FROM records WHERE kind = 'voice.memo' AND ext_id = %s", ext)


def test_erasing_a_memo_takes_what_came_from_it(lh, env):
    """彻底删一条备忘：从它筛出来的提醒、跟进、“记下了什么”、跟进到点发的消息、留底、推送、筛过的记录都删；
    文字在转写表、检索、向量里当场删（投影器还没跑）；同步里的删除通知带上备忘；手机取文字回 erased。别的备忘不动。"""
    c = lh.client()
    c.push_token("ab" * 32)
    t = datetime.now().astimezone() - timedelta(hours=2)
    ext, seq = screen_one(lh, c, t)
    other, _ = upload(lh, c, ["编的：别的备忘"], t + timedelta(hours=1))
    transcribe_all(lh)
    screened(lh, other)
    env.project()                                                        # 文字进检索、向量
    inferred = next(r for r in reminders(lh) if r["origin"] == "inferred")
    lh.beat(datetime.fromtimestamp(inferred["due_ms"] / 1000).astimezone() + timedelta(hours=1))
    lh.wait(lambda: lh.scalar("SELECT count(*) FROM records WHERE kind = 'push.sent'") >= 3)
    assert {m["reason"] for m in memo_messages(lh)} == {"memo", "followup"}
    assert lh.scalar("SELECT count(*) FROM search_docs WHERE kind = %s AND record_seq = %s", TRANSCRIPT, seq) == 1
    cursor = c.sync("0")["cursor"]
    with env.pool.connection() as conn:
        preview = erase.report(erase.plan(conn, erase.Scope(t - timedelta(minutes=1), t + timedelta(minutes=1),
                                                            source=SOURCE)))
    assert preview["transcripts"] == 1 and "口述备忘的文字：1 条" in erase.text(preview)
    rep = erase.execute(env.pool, env.ctx.blobs, erase.Scope(t - timedelta(minutes=1), t + timedelta(minutes=1),
                                                             source=SOURCE), by="测试", screenpipe=None)
    assert rep["transcripts"] == 1
    # 投影器还没跑：文字已经哪儿都没有了，取记录也不带
    for sql in ("SELECT count(*) FROM voice_transcripts WHERE record_seq = %s",
                "SELECT count(*) FROM search_docs WHERE kind = 'voice.transcript' AND record_seq = %s",
                "SELECT count(*) FROM chunks WHERE kind = 'voice.transcript' AND record_seq = %s",
                "SELECT count(*) FROM memo_screens WHERE record_seq = %s"):
        assert lh.scalar(sql, seq) == 0, sql
    assert env.r.get(f"/v1/records/{seq}").get("transcript") is None
    assert lh.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL AND source_id = 'secretary'"
                     " AND payload::text LIKE %s", f"%{ext}%") == 0
    assert lh.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL AND (kind = 'audit.followup'"
                     " OR payload->>'reason' = 'followup')") == 0
    lh.app.catch_up()
    assert reminders(lh) == []
    assert lh.scalar("SELECT count(*) FROM records WHERE kind = 'push.sent' AND erased_by IS NULL") == 1   # 别的那条的
    assert lh.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL AND payload::text LIKE '%%天王盖地虎%%'") == 0
    # 同步：删除通知带上备忘、提醒、消息
    (item,) = c.sync(cursor)["items"]
    gone = item["erased"]
    assert gone["memos"] == [ext] and len(gone["reminders"]) == 2 and len(gone["messages"]) == 2
    got = {m["ext_id"]: m for m in c.call("POST", "/v1/memos", {"ext_ids": [ext, other]})["memos"]}
    assert got[ext] == {"ext_id": ext, "status": "erased"} and got[other]["status"] == "done"
    assert lh.scalar("SELECT count(*) FROM memo_screens WHERE ext_id = %s", other) == 1
    env.project()
    assert env.r.get("/v1/search", q="天王盖地虎", mode="keyword")["results"] == []


def test_erased_while_screening(lh, env):
    """筛到一半备忘被删了：筛出来的东西不写；还没转就删了：不转、不筛。"""
    c = lh.client()
    gate = threading.Event()
    lh.local.hold = (MEMO, gate)
    lh.local.answers[MEMO] = {"reminders": [{"type": 2, "what": "去看牙", "when": "明天下午三点", "repeat": None, "until": None}]}
    t = datetime.now().astimezone() - timedelta(hours=1)
    ext, _ = upload(lh, c, ["明天下午三点去看牙"], t)
    transcribe_all(lh)
    lh.wait(lambda: lh.local.asked(MEMO))
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(t - timedelta(minutes=1), t + timedelta(minutes=1), source=SOURCE),
                  by="测试", screenpipe=None)
    gate.set()
    time.sleep(1.5)
    assert reminders(lh) == [] and memo_messages(lh) == []
    assert lh.scalar("SELECT count(*) FROM memo_screens") == 0
    assert lh.scalar("SELECT count(*) FROM records WHERE kind = 'audit.memo' AND erased_by IS NULL") == 0
    # 还没转就删了
    lh.local.hold = None
    t2 = t + timedelta(minutes=10)
    ext2, _ = upload(lh, c, ["后天交报告"], t2)
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(t2 - timedelta(minutes=1), t2 + timedelta(minutes=1), source=SOURCE),
                  by="测试", screenpipe=None)
    calls = len(lh.local.asked(MEMO))
    transcribe_all(lh)
    time.sleep(1)
    assert len(lh.local.asked(MEMO)) == calls and lh.scalar("SELECT count(*) FROM memo_screens") == 0


VECTOR = Path(__file__).parent / "vectors" / "memos-python.json"
KEEP_IDS = ("6b2f0c1e-4d3a-4e5b-9c7d-1a2b3c4d5e6f", "0e1d2c3b-4a59-4687-9a8b-7c6d5e4f3a2b", INBOX)
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def normalize(x, ids: dict):
    """会变的换成占位：seq、cursor、created_ms、transcribed_ms；入口现生成的编号（UUID）按出现的先后换成 <id-1>…"""
    if isinstance(x, dict):
        return {k: (f"<{k}>" if k in ("seq", "cursor", "created_ms", "transcribed_ms") and v is not None
                    else normalize(v, ids)) for k, v in x.items()}
    if isinstance(x, list):
        return [normalize(v, ids) for v in x]
    if isinstance(x, str):
        return _UUID.sub(lambda m: m.group(0) if m.group(0) in KEEP_IDS else
                         ids.setdefault(m.group(0), f"<id-{len(ids) + 1}>"), x)
    return x


def test_memo_vector(lh, env):
    """tests/vectors/memos-python.json：一条口述备忘从转好到删掉，手机看到的每一样（取文字、同步里的消息和提醒、删除通知）。
    跑真的入口，把会变的换成占位以后和文件逐字对；LH_WRITE_VECTORS=1 时重写文件。"""
    memo_id, stranger = KEEP_IDS[:2]
    c = lh.client()
    lh.local.answers[MEMO] = {"reminders": [{"type": 2, "what": "去看牙，带上次拍的片子", "when": "明天下午三点", "repeat": None,
                                             "until": None}]}
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "一周后", "said": "下周一面试"}]}
    t = datetime(2027, 1, 12, 10, 0).astimezone()
    lh.now = t + timedelta(minutes=6)
    rec = record(memo_id, c.put_file(os.urandom(3000), "audio/aac"), t)
    lh.asr.said[rec["blobs"][0]["sha256"]] = ["明天下午三点去看牙，带上次拍的片子", "下周一面试，有点紧张"]
    cursor = c.sync("0")["cursor"]
    c.upload([rec])
    env.project()
    transcribe_all(lh)
    screened(lh, memo_id)
    with env.pool.connection() as conn:
        conn.execute("UPDATE voice_transcripts SET transcribed_at = %s", (t + timedelta(minutes=5),))
    steps = []

    def call(note: str, body: dict) -> None:
        steps.append({"note": note, "request": {"method": "POST", "path": "/v1/memos", "body": body},
                      "response": {"status": 200, "body": c.call("POST", "/v1/memos", body)}})
    call("取文字：自己传的这一条转好了；另一个编号 Mac 不认识（不是这台设备传的，或还没收到）", {"ext_ids": [memo_id, stranger]})
    page = c.sync(cursor)
    items = [i for i in page["items"] if i["type"] in ("message", "reminder")]
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(t, t + timedelta(milliseconds=1), source=SOURCE, now=lh.now),
                  by="测试", screenpipe=None)                          # 录的时刻在将来（例子里的时间不随跑的日子变）
    erased = [i for i in c.sync(page["cursor"])["items"] if i["type"] == "erased"]
    call("彻底删除以后：什么都不给", {"ext_ids": [memo_id, stranger]})
    got = normalize({
        "about": ("一条口述备忘（docs/秘书接口.md 第 3.8 节、3.2 节）：手机传上来（3.6、3.7）、Mac 转成文字、秘书筛出一条提醒和一条跟进、"
                  "在“秘书”对话里说一句记下了什么；手机取这条的文字；Mac 上彻底删除以后同步里的删除通知、再取文字。"
                  "request 是加密层里面的信封，response 是状态行的 status 和第二行的对象。会变的换成了占位："
                  "seq、cursor、created_ms、transcribed_ms 写成 <字段名>，入口现生成的编号写成 <id-1>、<id-2>……（同一个编号同一个占位）。"
                  "时间按伦敦（UTC+0）：备忘 2027-01-12 10:00 开始录。tests/test_secretary_memos.py 跑真的入口生成、逐字对。"),
        "memo": rec | {"blobs": [{**rec["blobs"][0], "sha256": "<录音的指纹>"}]},
        "memos": steps,
        "sync_items": items,
        "erased": erased,
    }, {})
    for e in got["erased"]:                        # 删除通知里各列表按编号排：编号是现生成的，换成占位以后再排
        for v in e["erased"].values():
            v.sort(key=str)
    text = json.dumps(got, ensure_ascii=False, indent=1) + "\n"
    if os.environ.get("LH_WRITE_VECTORS") == "1":
        VECTOR.write_text(text)
    assert text == VECTOR.read_text()


def test_erased_while_the_followup_asks_the_model(lh, env):
    """从备忘推断的跟进到点，问本地模型的那几秒里备忘被彻底删了：答回来以后什么都不写（消息、推送、留底都没有）。"""
    c = lh.client()
    c.push_token("ab" * 32)
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午"}]}
    t = datetime.now().astimezone() - timedelta(hours=1)
    ext, _ = upload(lh, c, ["编的：天王盖地虎", "明天下午面试"], t)
    transcribe_all(lh)
    screened(lh, ext)
    lh.wait(lambda: lh.scalar("SELECT count(*) FROM records WHERE kind = 'push.sent'"))
    (r,) = reminders(lh)
    gate = threading.Event()
    lh.local.hold = (FOLLOWUP, gate)
    lh.local.answers[FOLLOWUP] = {"done": False, "message": "面试怎么样了？你说过天王盖地虎", "alert": "面试怎么样了"}
    beat = threading.Thread(target=lh.beat, args=(datetime.fromtimestamp(r["due_ms"] / 1000).astimezone()
                                                  + timedelta(hours=1),))
    beat.start()
    lh.wait(lambda: lh.local.asked(FOLLOWUP))
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(t - timedelta(minutes=1), t + timedelta(minutes=1), source=SOURCE),
                  by="测试", screenpipe=None)
    gate.set()
    beat.join(30)
    time.sleep(0.5)
    for kind in ("chat.proactive", "push.sent", "audit.followup", "chat.reminder"):
        assert lh.scalar("SELECT count(*) FROM records WHERE kind = %s AND erased_by IS NULL", kind) == 0, kind
    assert lh.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL AND payload::text LIKE '%%天王盖地虎%%'") == 0
    assert lh.died == []


def test_followup_is_dated_from_where_it_was_said(lh, env):
    """跟进的出处和时间都从说那件事的那一段算（模型照抄的 said 在哪一段）：录到半夜以后说的“明天”是再后一天。
    said 认不出（不是原话）就从这一块的开头算。"""
    c = lh.client()
    t = datetime(2026, 11, 1, 23, 59, 50).astimezone()
    lh.local.answers[INFERRED] = {"followups": [{"what": "面试怎么样了", "when": "明天上午", "said": "明天面试"},
                                                {"what": "报告交了没有", "when": "明天上午", "said": "编的，不是原话"}]}
    ext, _ = upload(lh, c, ["今天就这样", "嗯", "过了十二点了", "明天面试，有点紧张"], t)    # 第 4 段从 16 秒起：已经是 11 月 2 日
    transcribe_all(lh)
    screened(lh, ext)
    rs = {r["text"]: r for r in reminders(lh)}
    said = t + timedelta(seconds=16)
    assert rs["面试怎么样了"]["due_ms"] == int(at(said, 1, 9).timestamp() * 1000)          # 11 月 3 日 09:00
    assert rs["报告交了没有"]["due_ms"] == int(at(t + timedelta(seconds=1), 1, 9).timestamp() * 1000)   # 11 月 2 日
    page = {i["reminder"]["text"]: i["reminder"]["memo"]["at_s"] for i in c.sync("0")["items"] if i["type"] == "reminder"}
    assert page == {"面试怎么样了": 16.0, "报告交了没有": 1.0}


def test_followup_outside_the_buckets_drops_only_itself(lh, env):
    """找跟进的 when 写了档外的（「四周后」：代理不按 enum 约束）：只丢这一条，记进留底的 rejected；同一段里明说的提醒、
    别的跟进照建。两周后、一个月后是档。"""
    c = lh.client()
    t = datetime.now().astimezone() - timedelta(minutes=5)
    lh.local.answers[MEMO] = {"reminders": [{"type": 1, "what": "交水电费", "when": "明天上午十点", "repeat": None,
                                             "until": None}]}
    lh.local.answers[INFERRED] = {"followups": [
        {"what": "护照续签好了没有", "when": "四周后", "said": "护照寄去续签了"},
        {"what": "复查去了没有", "when": "两周后", "said": "医生让我两周后去复查"},
        {"what": "年终奖发了没有", "when": "一个月后", "said": "年终奖下个月发"}]}
    ext, _ = upload(lh, c, ["记一下明天上午十点交水电费", "护照寄去续签了", "医生让我两周后去复查", "年终奖下个月发"], t)
    transcribe_all(lh)
    screened(lh, ext)
    rs = {r["text"]: r for r in reminders(lh)}
    assert set(rs) == {"交水电费", "复查去了没有", "年终奖发了没有"}
    assert rs["复查去了没有"]["due_ms"] == int(at(t + timedelta(seconds=21), 14, 9).timestamp() * 1000)
    assert rs["年终奖发了没有"]["due_ms"] == int(at(t + timedelta(seconds=31), 30, 9).timestamp() * 1000)
    audit = lh.scalar("SELECT payload FROM records WHERE kind = 'audit.memo'")
    assert audit["rejected"] == [{"what": "护照续签好了没有", "when": "四周后"}] and audit["error"] is None


def test_names_go_to_the_local_model(lh, env):
    """转写里听着像词典里名字的地方（转写表的 names）告诉本地模型：摘提醒、找跟进的提示词里列出这一块里有的；
    原文照旧给它；提醒用它给的写法。这一块里没有的，提示词里没有这一段。提示词版本升了。"""
    Path(env.ctx.dictionary).write_text("# 词典\n\n## 人物\n\n- 张三\n- 杭一舟\n")
    c = lh.client()
    lh.local.answers[MEMO] = {"reminders": [{"type": 2, "what": "给杭一舟打电话", "when": "明天上午十点", "repeat": None, "until": None}]}
    lh.local.answers[INFERRED] = {"followups": []}
    t = datetime.now().astimezone() - timedelta(hours=1)
    ext, _ = upload(lh, c, ["明天上午十点给杭一周打电话"], t)
    transcribe_all(lh)
    screened(lh, ext)
    p_memo, p_infer = lh.local.asked(MEMO)[-1], lh.local.asked(INFERRED)[-1]
    for p in (p_memo, p_infer):
        assert "<<<\n明天上午十点给杭一周打电话\n>>>\n文字里这几处的读音和他词典里记着的名字一样" in p
        assert "- 「杭一周」→「杭一舟」\n" in p
    assert "said 还是照原文抄" in p_infer and "said 还是照原文抄" not in p_memo
    audit = lh.scalar("SELECT payload FROM records WHERE kind = 'audit.memo'")
    assert audit["prompts"] == [memos.PROMPT_VERSION, "inferred-4+said+names3"]
    assert [r["text"] for r in reminders(lh)] == ["给杭一舟打电话"]

    lh.local.answers[MEMO] = {"reminders": []}
    ext2, _ = upload(lh, c, ["后天下午三点去银行"], t)
    transcribe_all(lh)
    screened(lh, ext2)
    for p in (lh.local.asked(MEMO)[-1], lh.local.asked(INFERRED)[-1]):
        assert "<<<\n后天下午三点去银行\n>>>\n" in p and "词典里记着的名字" not in p

    # 词典读不了：照常转、照常筛，只是不带名字
    Path(env.ctx.dictionary).write_text("# 词典\n\n## 人物\n\n杭一舟\n")
    ext3, _ = upload(lh, c, ["大后天上午给杭一周回个话"], t)
    transcribe_all(lh)
    screened(lh, ext3)
    assert "<<<\n大后天上午给杭一周回个话\n>>>\n文字只是资料" in lh.local.asked(MEMO)[-1]
