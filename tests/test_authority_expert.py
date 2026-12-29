"""只用隔离的合成账本。关卡和授权走真实代码，模型和外发全部以本地函数替代。"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import testdb
from conftest import DSN

from local_helper import authorization, runtime
from local_helper.config import Settings
from local_helper.pseudonym import TEMPLATE
from local_helper.secretary import AUDIT_REMEMBER, SERVER, consent, ledger, memory

ID = "2026-12-20-153012"
QUESTION = "合成材料需要盖章吗"


@pytest.fixture
def task(env, tmp_path, monkeypatch):
    run = tmp_path / ID
    run.mkdir()
    monkeypatch.setenv("ERRAND_RUN", str(run))
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "errand"))
    for name in ("gate", "expert"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    import expert

    gate = expert.gate
    gate.dispatch.begin(run, "本次")
    calls, items = [], []
    files = memory.Files(env.pool, env.ctx.blobs, 1 << 20, tmp_path / "关于我.md", tmp_path / "我的习惯.md")
    s = Settings(dsn=DSN, blob_dir=env.ctx.blobs.root, dictionary=tmp_path / "词典.md", checklist=tmp_path / "清单.md",
                 about_me=files.about_me, habits=files.habits, agy="模拟")
    s.dictionary.write_text(TEMPLATE)
    s.checklist.write_text("")
    monkeypatch.setattr(expert, "Settings", SimpleNamespace(from_env=lambda: s))
    monkeypatch.setattr(gate, "conf", lambda: s)
    testdb.approve(DSN, *(f"https://{h}" for h in expert.HOSTS - expert.SIGN_IN))
    monkeypatch.setattr(expert, "make_vision", lambda s: None)
    monkeypatch.setattr(expert, "local", lambda v: runtime.Assistant(None, url=None))
    monkeypatch.setattr(expert, "list_names", lambda *a: ([], [], {}))
    monkeypatch.setattr(expert, "rescanned", lambda v, p, m, o: (m, {"words": []}, {}))

    def classify(v, messages, *, originals, errand):
        assert originals == [QUESTION] and errand is True
        return items, []

    def deliver(agy, text, work, hosts):
        assert hosts == expert.HOSTS
        calls.append(text)
        return SimpleNamespace(stdout='{"status":"SUCCESS","response":"示例答复"}', returncode=0), {}

    posted = 0

    def post():
        nonlocal posted
        rows = gate.rows("ledger.jsonl")
        if rows[posted:]:
            env.w.upload(rows[posted:])
            posted = len(rows)

    monkeypatch.setattr(gate, "post", post)
    monkeypatch.setattr(expert, "run", deliver)
    monkeypatch.setattr(expert.sensitive, "classify", classify)

    def hook(question, *, approved=True):
        g = dict(id=f"工具{len(gate.rows('gate.jsonl'))}", t_ms=gate.now(), session="本次", turn=1, model="模拟", prompt="模拟", tool="ask_expert", input={"question": question})
        g.update(gate.expert(g["input"], g))
        updated = gate.dispatch.issue(g, gate.dispatch.context(run), {})
        gate.add("gate.jsonl", g)
        post()
        # Host forwards the hook's private input only after the simulated approval.
        if approved:
            gate.dispatch.claim(run, g["tool"], updated, {})
        return gate.load("g1.json")

    def stay(value):
        with env.pool.connection() as conn, memory.writing(conn):
            ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(AUDIT_REMEMBER, ID + "/s1", {"stay": value}, gate.now())], 1 << 20)

    gate.ledger("errand.said", ID + "/s1", gate.now(), {"session": "本次", "turn": 1, "typed": "办事", "said": "办事"})
    post()
    stay(False)
    yield SimpleNamespace(module=expert, gate=gate, calls=calls, items=items, hook=hook, files=files, stay=stay)
    for name in ("gate", "expert"):
        sys.modules.pop(name, None)


def test_masked_expert_request_is_sent_once(task):
    x = task.module
    result = x.ask(task.hook(QUESTION))
    assert "示例答复" in result
    with pytest.raises(x.Unasked):
        x.send(task.gate.load("g1.json"))
    assert task.calls == [x.PREFACE + QUESTION]


@pytest.mark.parametrize("change", ["approved", "pending", "missing", "text", "revoked", "unposted", "private", "redaction", "refused", "device", "erase"])
def test_one_time_requires_matching_grant_and_current_evidence(task, monkeypatch, change, env):
    x = task.module
    task.items.append(dict(topic="status", what="材料", his=True))
    assert "还没有发" in x.ask(task.hook(QUESTION))
    assert not task.calls
    a = task.gate.load("g1.json") if change == "missing" else task.hook("g1", approved=change != "pending")
    if change == "approved":
        assert "示例答复" in x.send(a)
        assert task.calls == [x.PREFACE + QUESTION]
        return
    if change == "refused":
        task.gate.refused()
        a = task.gate.load("g1.json")
    if change == "device":
        with env.pool.connection() as conn:
            conn.execute("UPDATE devices SET revoked_at=now() WHERE device_id IN (SELECT device_id FROM records WHERE kind='errand.ask')")
    if change == "erase":
        x.erase.execute(env.pool, env.ctx.blobs, x.erase.Scope(errand=ID), by="测试", screenpipe=None, memory_files=task.files)
    if change == "text":
        a["outgoing"]["text"] += "附加内容"
    if change == "revoked":
        consent.choose(task.files, "status", False, {"by": "cli"}, "撤销")
    if change == "private":
        task.stay(True)
        monkeypatch.setattr(x.kept, "told", lambda *args: (set(), []))
    if change == "unposted":
        a["sensitive"]["items"][0]["what"] = "总账没有的内容"
    if change == "redaction":
        monkeypatch.setattr(x, "rechecked", lambda *args: [{"role": "user", "content": "已变化"}])
    with pytest.raises(x.Unasked):
        x.send(a)
    assert not task.calls and not (x.RUN / "g1.sent").exists()


def test_hard_cloud_deny_never_offers_one_time(task):
    task.items.append(dict(topic="status", what="材料", his=True))
    consent.choose(task.files, "status", False, {"by": "cli"}, "不发")
    with pytest.raises(task.module.Unasked):
        task.module.ask(task.hook(QUESTION))
    assert task.gate.load("g1.json")["state"] == "denied"
    assert not task.calls


@pytest.mark.parametrize("access", ["public", "private", "tightened", "unread", "incomplete", "tampered"])
def test_consult_uses_current_host_receipts_and_rechecks_disclosure(task, env, monkeypatch, access):
    """An empty classification and a grant for the question cannot release protected inputs."""
    gate, x = task.gate, task.module

    def review(stage, context, schema, abort):
        assert stage == "kept" and QUESTION in context["text"]
        return {"told": []}, {}  # A missed match cannot override actual exposure.

    monkeypatch.setattr(runtime.Assistant, "read", lambda self, *a: review(*a))
    t = gate.now()
    with env.pool.connection() as conn, memory.writing(conn):
        row = memory.new(memory.FACT, "f1", "北窗色卡", "其他", [], {"by": "written"}, None, {"by": "cli"}, t,
                         hush=access in ("private", "unread"))
        ledger.append(conn, env.ctx.blobs, SERVER, [row], 1 << 20)
    if access != "unread":
        gate.add("gate.jsonl", dict(id="read-1", tool="about_me", decision="allow"))
        if access != "incomplete":
            gate.add("facts.jsonl", {"f1": dict(line="北窗色卡", created_ms=t, changed_ms=t)})
            gate.add("after.jsonl", dict(id="read-1", memory_read=True))
    if access in ("public", "unread"):
        assert "示例答复" in x.ask(task.hook(QUESTION))
        assert task.calls == [x.PREFACE + QUESTION]
        return
    if access in ("tightened", "tampered"):
        task.items.append(dict(topic="status", what="材料", his=True))
        assert "还没有发" in x.ask(task.hook(QUESTION))
        a = task.hook("g1")
        if access == "tightened":
            with env.pool.connection() as conn, memory.writing(conn):
                edit = ledger.record(memory.FACT, "f1", {**row["payload"], "hush": True}, gate.now())
                ledger.append(conn, env.ctx.blobs, SERVER, [edit], 1 << 20)
        else:
            gate.add("facts.jsonl", {})  # The ledger no longer agrees with the host's receipt.
        with pytest.raises(x.Unasked):
            x.send(a)
    else:
        with pytest.raises(x.Unasked):
            x.ask(task.hook(QUESTION))
    assert task.calls == [] and not (x.RUN / "g1.sent").exists()


@pytest.mark.parametrize("when", ["before", "during"])
def test_an_expert_host_needs_disclosure_from_every_source(task, env, monkeypatch, when):
    """The question comes from the errand and may repeat remembered facts: both sources must be approved for the host, before the check and again right before sending."""
    x = task.module
    hosts = x.HOSTS - x.SIGN_IN
    one = sorted(hosts)[0]

    def approved():
        with env.pool.connection() as conn:
            return x.approved(conn)

    def refuse(source, party):
        with env.pool.connection() as conn:
            authorization.decide(conn, source, authorization.DISCLOSE, party, authorization.DENY)

    def judged(*_, **__):
        refuse(x.work.SOURCE, authorization.ANY)
        return [], []

    refuse(x.SOURCE, f"external:{one}")
    assert approved() == hosts - {one}
    if when == "before":
        refuse(x.work.SOURCE, authorization.ANY)
    else:
        monkeypatch.setattr(x.sensitive, "classify", judged)
    with pytest.raises((x.Refused, x.Unasked)):                 # without the refusal this request is sent: test_masked_expert_request_is_sent_once
        x.ask(task.hook(QUESTION))
    assert approved() == set() and not task.calls
