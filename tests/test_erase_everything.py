"""彻底删除的总账：每一种留得下内容的都写进去、投影完，再让每一种“晚些才写”的都停在半路（在问模型、在等云端、在等 Apple），这时删；
删完让它们一个个醒过来接着写，再把删掉的每一条、每一个文件原样送一遍。最后扫遍库里每张表的每一列、文件夹里每个文件的字节：一个字都不许有。
真的入口、收件接口、数据库、ffmpeg，模型是假的，数据是编的：要删的字都带 kd7，办的那件事里填的是 陈桂芳、ZHANG。"""

from __future__ import annotations

import asyncio
import json
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path

from conftest import note
from late import Gate, Job, everywhere
from test_erase import fake_screenpipe
from test_erase_late import D, everything
from test_errand_ledger import do_it, ledger, lh, read_all  # noqa: F401 —— fixture
from test_screen_descriptions import QWEN, Clock, FakeModel, run, shot
from test_screen_descriptions import worker as describer
from test_secretary import CHECK, INFERRED, MEMO, REMEMBER, uid
from test_secretary_learn import remind
from test_voice import FakeAsr, memo, sha
from test_voice import worker as voice_worker

from local_helper import erase, ingest, secretary
from local_helper.blobstore import blob_key
from local_helper.projections.registry import REGISTRY
from local_helper.secretary import CORRECTION, FACT, HABIT, INBOX, SERVER, cli, kept, memory
from local_helper.secretary import ledger as book
from local_helper.secretary.client import follow
from local_helper.secretary.checklist import TEMPLATE

WORDS = ("kd7", "陈桂芳", "zhang")
ERRAND_2 = "2026-12-21-090000"


class Hold(threading.Event):
    """云端那一头等的：等到放行为止，不管叫它等几秒。"""

    def wait(self, timeout: float | None = None) -> bool:
        return super().wait(60)


def drain(w) -> None:
    """后台活一直做到没事可做。"""
    while w.step() == 0:
        pass


def sealed(env) -> list[dict]:
    """收过的每一条，照当初送来的样子。"""
    out = []
    for p in sorted((Path(env.ctx.blobs.root) / "inbox").rglob("*.jsonl*")):
        out += [json.loads(line) for line, r in ingest.batch_lines(p.read_bytes())[1] if r]
    return out


# 不在 erase.BY_RECORD 里的每一张表，彻底删除为什么不照 record_seq 清它
NOT_BY_RECORD = {
    # 清，用别的办法
    "records": "行留着，内容清空（erase._write）",
    "record_blobs": "照 erase.UNLINKED 去掉：只删图的时候全文文件要留着",
    "blobs": "没有记录在用的去掉（erase._write、drop_files）",
    "search_docs": "erase._unindex：连按 10 分钟算的那几种",
    "chunks": "erase._unindex",
    "embed_cache": "erase._unindex：别的地方没有同样一段字的才去掉",
    "name_texts": "name_scan.forget",
    "name_lines": "name_scan.forget：别的记录里都没有的行",
    "screen_segments": "被删的帧所在的 10 分钟当场重切（erase._clear_projected）",
    "screen_descriptions": "对不上新片段的去掉（erase._clear_projected）",
    "screen_summaries": "那一小时、那一天的去掉（erase._drop_summaries）",
    "erase_scopes": "对话的标题等晚到的都到了再清（erase.clear_titles）",
    "memory_exports": "记住的事的两个文件各版里有哪几条：被删的那几条的编号和摘要去掉（memory.forget）",
    # 没有内容：只有编号、时间、指纹、数字
    "chat_turns": "对话、轮次、消息的编号和状态",
    "screen_frame_video": "哪一帧在哪一段的第几帧",
    "batches": "封存的文件叫什么、几条；文件本身去掉那几行（erase._strip）",
    "record_seen": "“还是这样”的那几笔：什么时候、哪台设备、哪一批",
    "projections": "跟到哪儿了、错误的类型和行号（projections.where）",
    "projection_touches": "哪个来源的哪 10 分钟要重算",
    "sources": "来源的名字、收到哪儿了",
    "uploads": "传到一半的文件的指纹、多大",
    "uploaded": "传完的文件的指纹",
    "erase_files": "删除自己的：要动的文件",
    "diary_days": "删除自己的：要重写的日子",
    "errand_folders": "删除自己的：要删的文件夹",
    "erase_lists": "删除自己的：牵涉到的片段、消息的编号",
    "screenpipe_ranges": "删除自己的：要叫 Screenpipe 删的时间段",
    "erased_blobs": "删除自己的：删掉的文件的指纹",
    "tombstones": "删除自己的：拒收的编号",
    # 不是从记录来的
    "dictionary_copy": "docs/词典.md 上次完整的那一份：文件是他的，删除不动它；他从文件里删了哪一行，这里一分钟内跟着没有（dictionary.tend）",
    "devices": "设备", "tokens": "令牌的指纹", "pair_codes": "配对码的指纹", "push_tokens": "推送令牌", "seen_requests": "请求的指纹",
    "synonyms": "建表时写好的同义词", "schema_migrations": "升级到哪儿了",
}


def test_every_table_is_accounted_for(env):
    """库里的每一张表，要么一行出自一条记录、删除时照 record_seq 清（erase.BY_RECORD），要么在上面写明为什么不用。
    加了新表：想清楚里面有没有记录的内容，放进其中一边。"""
    with env.pool.connection() as conn:
        tables = {r["t"] for r in conn.execute("SELECT c.relname AS t FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                                               " WHERE c.relkind IN ('r', 'p', 'm') AND n.nspname = 'public'")}
    known = {*erase.BY_RECORD, *NOT_BY_RECORD}
    assert tables <= known, f"没说彻底删除怎么管这几张表：{sorted(tables - known)}"
    assert known <= tables, f"名单里写着、库里没有的表：{sorted(known - tables)}"
    assert not set(erase.BY_RECORD) & set(NOT_BY_RECORD)


# 秘书这一层写的每一种记录，彻底删除时怎么管
BY_KIND = {
    "chat.conversation": "删对话（“秘书”那个只清空，它自己留着）",
    "chat.message": "删对话、从某一轮起",
    "chat.proactive": "删对话；备忘、提醒、看清单、名字、“以后都这样吗”引出来的跟着那一样；说一条记住的事名字填不上的跟着那一条（erase._gave_up）",
    "chat.reminder": "删对话、从某一轮起；从备忘里来的跟着备忘。照习惯定的只记那条习惯的编号，不跟着习惯删",
    "push.sent": "跟着那条消息（erase._pushes）",
    "chat.decision": "跟着对话、轮次、备忘、提醒、记住的事、办的事；引着被删的记住的事那一句的（erase._quoting）；换掉了哪条只记编号；"
                     "发不发云端的那条里是什么事，擦成“已删”（erase._scrub）",
    "chat.fact": "erase memory；在被删的对话里说的那几版",
    "chat.habit": "同上",
    "chat.correction": "跟着它挂的那条决定、那一轮、它改的那条记住的事",
    "chat.learn": "跟着那处改动、那条决定、它记成的那条习惯；问发不发云端的跟着那个对话",
    "chat.consent": "不擦：哪一类、发不发、什么时候定的、谁定的（按钮、App、命令、一句话），出处只有编号；停它的那一句现查现写（consent._why），那一句删了就查不到。"
                    "删了他说过的话，他定的“不发”不能跟着没了",
    "audit.asked": "跟着那一轮", "audit.inferred": "跟着那一轮",
    "audit.remember": "跟着那一轮；记下、换掉、又说了一遍的只有编号，靠它找到备注里写着它们的那几轮（erase._noted）",
    "audit.correct": "跟着那一轮；留着的只留编号（erase._scrub）",
    "audit.told": "跟着那一轮；只有编号",
    "audit.typed": "他打的一句说没说别往外说：不擦，只有编号和答案；那一条删了，出自它的当没认过（consent._judged）。检查清单上的一行里抄着那几个字："
                   "不限来源的时间窗碰到它的一版，每一版、看它的每一次一起删（erase._line_checks）",
    "audit.followup": "跟着那条提醒", "audit.memo": "跟着备忘",
    "audit.learn": "跟着那处改动、那次问；归纳出来、和被删的习惯一字不差没问的也跟着它（erase._quoting）",
    "audit.check": "用到的资料删了，加 --turns 跟着删；它发的消息删了也跟着",
    "audit.beat": "不擦：后台哪里坏了、几条，写死的几句", "audit.weekly": "不擦：只有几个数",
    "voice.memo": "手机传来的，按时间删",
}

# 一轮问答（gateway.turn）里的每一样，这一轮删了整条清空。这一轮留着的时候：
SCRUBBED = {"local_note", "outgoing", "held", "memory", "points", "codes", "caught", "guessed", "scan", "sensitive", "entities",
            "error", "resent", "ask"}     # 删的提醒、记住的事，写在里面的那几行擦掉（gateway.scrub）；出错的原因只留类型
KEPT = {        # 他说的话、资料的原文、两边的回答：不动，预演里说有几轮，加 --turns 或者删对话才跟着删
    "question", "plan", "local_materials", "seen", "rewritten", "picked", "copied_question", "answer_raw", "answer", "local_answer", "local_raw"}
NO_WORDS = {    # 编号、类的名字、数字、写死的几句
    "conversation", "turn", "status", "error_code", "asked_by", "cloud_called", "answered_by", "models", "prompts", "usage", "took_ms", "remind_check",
    "found", "found_total", "opened", "missing", "freshness", "copied", "unknown_codes", "codes_in_links", "no_cloud", "removed", "refused",
    "stay", "paused", "heeded", "history", "shown", "from", "note_from", "unread", "withheld", "kept", "why", "why_of", "listed", "displayed"}


def test_every_kind_is_accounted_for():
    """秘书这一层加了新的一种记录：想清楚里面有没有他的话、跟着什么删，写进上面。"""
    kinds = {x for v in vars(secretary).values() for x in ([v] if isinstance(v, str) else []) if re.fullmatch(r"(chat|audit|push|voice)\.[a-z_]+", x)}
    assert kinds == BY_KIND.keys()


def test_every_field_of_a_turn_is_accounted_for(lh, env):     # noqa: F811
    """一轮的留底里加了新的一样：想清楚删了提醒、记住的事、资料以后里面还有没有它的字，写进上面。发了的、扣下的、重答了的、他说了别发的、没配云端的都走一遍。"""
    from test_secretary_consent import SENSITIVE, chat, click, mine
    lh.local.answers[SENSITIVE] = mine
    c, conv = lh.client(), uid()
    chat(lh, c, conv, "现在几点", cloud=["三点。"])
    chat(lh, c, conv, "我的降压药还剩几天")
    chat(lh, c, conv, "这件事别发给云端：我下午去哪")
    (q,) = [i["learn"] for i in c.sync("0")["items"] if i["type"] == "learn"]
    lh.cloud.answers.append(["三天。"])
    click(lh, c, q["id"], "once")
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'gateway.turn' AND payload->'resent'->>'state' = 'done'"))
    lh.app.cloud = None
    chat(lh, c, uid(), "几点了")
    with env.pool.connection() as conn:
        got = {k for r in conn.execute("SELECT DISTINCT jsonb_object_keys(payload) AS k FROM records WHERE kind = 'gateway.turn'") for k in [r["k"]]}
    assert {"held", "outgoing", "resent", "local_answer", "stay", "no_cloud"} <= got
    assert got <= SCRUBBED | KEPT | NO_WORDS, sorted(got - (SCRUBBED | KEPT | NO_WORDS))
    assert not SCRUBBED & KEPT and not (SCRUBBED | KEPT) & NO_WORDS


def test_nothing_is_left_and_nothing_comes_back(lh, env, tmp_path, monkeypatch, caplog):     # noqa: F811
    left = lambda: everywhere(env, WORDS, tmp_path)      # noqa: E731
    app, c = lh.app, lh.client()

    # ── 每一种都写进去 ──
    shared = [{"sha256": env.w.put_blob("两条都用的附件".encode(), "text/plain"), "role": "original", "mime": "text/plain"}]
    own = [{"sha256": env.w.put_blob(b"kd7attachment", "text/plain"), "role": "original", "mime": "text/plain", "name": "kd7.txt"}]
    everything(env)
    v1 = memo(env, "v2", D + "13:06:00", b"kd7recording" * 40, transcript="kd7phone")
    env.w.upload([v1, note("a1", "kd7withfile", D + "13:07:00", blobs=[*own, {**shared[0], "role": "attachment"}]), note("a2", "留下的附件", D + "14:41:00", blobs=shared),
                  shot(env, D + "14:35:00", "Claude", "Claude", "kd7later", "gray")])
    env.project()
    asr = FakeAsr()
    with env.pool.connection() as conn:
        asr.said = {r["sha256"]: ["kd7heard"] for r in conn.execute("SELECT b.sha256 FROM record_blobs b JOIN records r ON r.seq = b.record_seq WHERE r.kind = 'voice.memo'")}
    lh.local.answers[MEMO] = {"reminders": [{"type": 2, "what": "kd7dentist", "when": "明天下午三点", "repeat": None, "until": None}]}
    w = voice_worker(env, asr)
    drain(w)

    model = FakeModel(clock := Clock(D + "14:10:00"), loaded=QWEN)
    model.answers |= {"13:00:00": {"what": "kd7what", "details": ["kd7detail"], "entities": ["kd7entity"], "category": "工作"},
                      "2026-12-08 13:00–14:00": {"summary": "kd7hour", "blocks": [], "entities": []}}
    d = describer(env, model, clock)
    run(env, d)
    assert "kd7hour" in (env.ctx.diary / "2026-12-08.md").read_text()

    c.push_token("ab" * 32)
    lh.local.answers[REMEMBER] = lambda p: {"items": [
        {"type": "fact", "line": line, "section": "其他", "values": [], "same": None, "replaces": None, "rule": None}
        for word, line in (("kd7fact", "车牌是 kd7plate"), ("陈桂芳", "妈妈叫陈桂芳")) if word in p.split("他这次说的")[1]]}
    conv = uid()
    remind(lh, c, conv, "明天提醒我 kd7remind", "kd7remind", "明天")
    lh.local.remember, lh.local.keywords = True, ["kd7frame"]
    lh.cloud.answers.append(["记下了，", "kd7answer"])
    follow(c.send(conv, uid(), "记住 kd7fact"))
    lh.local.remember, lh.local.keywords = False, []
    (tmp_path / "检查清单.md").write_text(TEMPLATE.replace("## 清单\n", "## 清单\n\n- 每小时：快递到了没有\n"))
    lh.local.answers[CHECK] = {"tell": True, "message": "kd7check", "alert": "kd7alert"}
    lh.beat(datetime.now().astimezone().replace(hour=12))
    cli.remind(env.pool, lh.settings, "kd7told", within="1s")
    do_it(lh)
    read_all(lh)
    lh.wait(lambda: env.scalar("SELECT count(*) FROM records WHERE kind = 'push.sent' AND payload->>'alert_body' LIKE '%%kd7told%%'") and not app.pusher.tasks)
    env.project()
    was = left()
    assert {"records.payload", "record_blobs.name", "search_docs.title", "search_docs.body", "search_docs.tokens", "chunks.text", "events.title", "events.identifiers",
            "ts_points.attrs", "screen_segments.text", "screen_descriptions.what", "screen_summaries.summary", "voice_transcripts.text", "voice_transcripts.segments",
            "name_lines.line", "chat_conversations.title", "chat_reminders.text", "关于我.md", "总结/2026-12-08.md"} <= set(was), was
    assert env.scalar("SELECT count(*) FROM record_blobs WHERE role = 'payload'") == 1
    assert any(k.startswith("archive/inbox/") for k in was) and any(k.startswith("archive/blobs/") for k in was)

    # ── 晚些才写的，每一种都停在半路 ──
    late: dict[str, tuple[Gate, Job | None]] = {}
    at_hour, at_shot, at_voice, at_push, at_memo, at_errand, at_followup = (Gate() for _ in range(7))
    clock.set(D + "14:50:00")
    run(env, d)
    clock.set(D + "15:50:00")
    model.answers["2026-12-08 14:00–15:00"] = {"summary": "kd7latehour", "blocks": [], "entities": []}

    def slowly(m: FakeModel) -> None:           # 答好了、还没交出去；以后再问到，照那时的资料答（没有要删的字了）
        if m.calls[-1] == "hour" and m.answers.pop("2026-12-08 14:00–15:00", None):
            at_hour()
        if m.calls[-1] == "describe" and m.answers.pop("15:40:00", None):
            at_shot()
    model.after_chat = slowly
    late["小时的总结"] = at_hour, Job(drain, d)
    at_hour.reached()
    env.w.upload([shot(env, D + "15:40:00", "Claude", "Claude", "kd7open", "gray"), v3 := memo(env, "v3", D + "13:40:00")])
    env.project()
    model.answers["15:40:00"] = {"what": "kd7late", "details": [], "entities": [], "category": "工作"}
    late["看图描述"] = at_shot, Job(drain, describer(env, model, Clock(D + "16:30:00")))
    at_shot.reached()
    asr.said[sha(v3)], asr.during = ["kd7lateheard"], at_voice
    late["转写"] = at_voice, Job(drain, w)
    at_voice.reached()

    def parked(gate: Gate, word: str, first: dict, then: dict):
        return lambda p: (gate() or first) if word in p else then
    v4 = memo(env, "v4", D + "13:45:00", transcript="kd7lateword 去看牙")
    lh.local.answers[MEMO] = parked(at_memo, "kd7lateword", {"reminders": [{"type": 2, "what": "kd7latedentist", "when": "明天下午三点", "repeat": None, "until": None}]}, {"reminders": []})
    env.w.upload([v4])
    env.project()
    asr.during, asr.said[sha(v4)] = None, ["kd7lateword 去看牙"]
    late_transcript = voice_worker(env, asr)
    late_transcript.step()
    at_memo.reached()
    lh.local.answers[REMEMBER] = parked(at_errand, "kd7lateerrand", {"items": [{"type": "fact", "line": "kd7latefact", "section": "其他", "values": [], "same": None, "replaces": None,
                                                                               "rule": None}]}, {"items": []})
    env.w.upload([{"source": "mac:errand", "kind": "errand.said", "ext_id": f"{ERRAND_2}/s1", "t_event_ms": book.now_ms(),
                   "payload": {"errand": ERRAND_2, "session": "s", "turn": 0, "said": "kd7lateerrand", "typed": "kd7lateerrand"}}])
    at_errand.reached()
    lh.local.answers[INFERRED] = parked(at_followup, "kd7latetalk", {"followups": [{"what": "kd7latefollowup", "when": "明天上午"}]}, {"followups": []})
    monkeypatch.setattr(kept, "_to_compare", lambda *a: [])         # 有备忘停在没转成字的时候，别往外说的一查一律拦下（test_kept.py）；这里要发出去、答到一半
    conv2, conv3, hold = uid(), uid(), Hold()
    lh.cloud.answers.append(["kd7reply"])
    follow(c.send(conv2, uid(), "说起 kd7latetalk"))
    at_followup.reached()
    lh.cloud.answers.append(["前半句 kd7half", hold, "kd7rest"])
    stream = c.send(conv3, uid(), "问问 kd7asked")
    for ev in stream:
        if ev["type"] == "delta":
            break
    post = app.pusher.apns.post

    async def slow(*a, **kw):
        await asyncio.to_thread(at_push)
        return await post(*a, **kw)
    monkeypatch.setattr(app.pusher.apns, "post", slow)
    cli.remind(env.pool, lh.settings, "kd7latepush", within="1s")
    at_push.reached()

    # ── 删 ──
    old = sealed(env)
    with env.pool.connection() as conn:
        files = {r["sha256"]: (env.ctx.get_blob(r["sha256"]), r["mime"]) for r in conn.execute("SELECT sha256, mime FROM blobs").fetchall()}
        talks = [r["c"] for r in conn.execute("SELECT conversation_id AS c FROM chat_conversations")]
    assert {conv, conv2, conv3} <= set(talks)
    utc = lambda t: datetime.fromisoformat(f"{D}{t}+00:00")      # noqa: E731
    today = datetime.now().astimezone() - timedelta(hours=1)
    folders = {"diary": env.ctx.diary, "errands": Path(lh.settings.errand_dir), "memory_files": app.memory_files()}
    wipe = lambda s: erase.execute(env.pool, env.ctx.blobs, s, by="测试", screenpipe=fake_screenpipe([]), **folders)      # noqa: E731
    wipe(erase.Scope(utc("13:00"), utc("14:20"), turns=True))
    wipe(erase.Scope(utc("14:34"), utc("14:36"), turns=True))
    wipe(erase.Scope(utc("15:30"), utc("16:00"), turns=True))
    wipe(erase.Scope(today, source="mac:errand", turns=True))
    for x in {*talks, INBOX}:
        wipe(erase.Scope(conversation=x))
    with env.pool.connection() as conn:
        for e in memory.active(conn):
            wipe(erase.Scope(memory=e["memory_id"]))
    got = left()
    assert got == {}, got

    # ── 一个个醒过来 ──
    for name, (gate, job) in late.items():
        gate.go.set()
        job.done()
        assert left() == {}, name
    for name, gate in (("筛备忘", at_memo), ("读办的事", at_errand), ("找跟进", at_followup), ("推送", at_push)):
        gate.go.set()
    hold.set()
    assert follow(stream)["end"]["error"] == "erased"
    lh.wait(lambda: not app.pusher.tasks)
    app.catch_up()

    # ── 删掉的每一条、每个文件原样再送一遍 ──
    for data, mime in files.values():
        env.w.put_blob(data, mime)
    mine = [r for r in old if any(x in json.dumps(r, ensure_ascii=False).lower() for x in WORDS) or r["kind"].startswith(("screen.", "voice."))]
    outside = [r for r in mine if not ingest.local_only(r["source"], r["kind"])]
    # 记住的事按版本删（你亲手改过的那一版留着），不在拒收名单里；它们只由入口写，写之前拿着锁查（test_secretary_erase_late.py），没有人会原样再送
    inside = [r for r in mine if ingest.local_only(r["source"], r["kind"]) and r["kind"] not in (FACT, HABIT) and not (r["kind"] == CORRECTION and r["payload"]["where"]["by"] == "file")]
    assert len(outside) > 20 and len(inside) > 20
    env.w.upload(outside)
    with env.pool.connection() as conn, conn.transaction():
        book.append(conn, env.ctx.blobs, SERVER, inside, 1 << 26)

    model.after_chat, model.answers = None, {}
    lh.local.answers |= {MEMO: {"reminders": []}, REMEMBER: {"items": []}, INFERRED: {"followups": []}, CHECK: {"tell": False, "message": "", "alert": ""}}
    clock.set("2026-12-09T09:00:00")
    env.project()
    run(env, d)
    env.ctx.erase_rules, env.ctx.errands = tmp_path / "删除规则.md", Path(lh.settings.errand_dir)
    job = erase.RulesJob(env.pool, env.ctx, next(p for p in REGISTRY if p.name == "erase_rules"))
    with env.pool.connection() as conn:
        conn.execute("UPDATE blobs SET created_at = created_at - interval '2 hours'")             # 又传上来、没人用的：过一小时才扫
    for _ in range(3):
        job.step()
        env.project()
    lh.beat(datetime.now().astimezone().replace(hour=12) + timedelta(hours=3))
    app.catch_up()
    with env.pool.connection() as conn:
        assert not any(erase._pending(conn).values())
    got = left()
    with env.pool.connection() as conn:                                                             # 哪几条
        still = [(r["source_id"], r["kind"], r["ext_id"], str(r["payload"])[:300]) for r in conn.execute("SELECT * FROM records WHERE erased_by IS NULL ORDER BY seq").fetchall()
                 if any(w in str(r["payload"]).lower() for w in WORDS)]
    assert got == {}, "\n".join([str(got), *map(str, still)])
    assert not any(w in caplog.text.lower() for w in WORDS)

    # ── 别的照样在 ──
    assert {"records.payload", "search_docs.body"} <= set(everywhere(env, ["留下的"], tmp_path))
    assert env.ctx.get_blob(shared[0]["sha256"]) == "两条都用的附件".encode() and env.ctx.blobs.has(blob_key(shared[0]["sha256"]))
    assert not lh.died
