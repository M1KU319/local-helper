"""Alternative brains use the public ports through signed, offline requests."""
from __future__ import annotations
from privacy_decision import LOCAL

import json
import shutil
from copy import deepcopy

import pytest
from decision_fixture import Script, apply, packet, terminal

from local_helper import inference, runtime
from local_helper.contracts import Conflict, Reply, Task
from local_helper.secretary import AUDIT_CORRECT, kernel, ledger
from local_helper.secretary.client import follow
from test_agent_kernel import accepted, commit, create, head, lh, plan
from test_secretary import Lh, uid


def audit(h, conversation):
    with h.env.pool.connection() as conn:
        return ledger.head(conn, AUDIT_CORRECT, conversation + "/1")["payload"]


def send(c, text):
    conv = uid()
    answer = follow(c.send(conv, uid(), text))["end"]
    assert answer["type"] == "done", answer
    return conv, answer["message"]["text"]


class Tape:
    """Deliberately has neither an inference service nor settings nor an executor."""

    def __init__(self, choose):
        self.choose, self.calls, self.moves = choose, [], []

    @classmethod
    def batch(cls, callback):
        script = Script()
        query = {"keywords": [], "from": None, "to": None}
        return cls(lambda task: script.next(task.context, lambda: callback(task), query, task.feedback))

    def decide(self, task: Task, abort=None):
        json.dumps(task.context)
        self.calls.append(deepcopy(task))
        if task.name == "decide":
            move = self.choose(task)
            self.moves.append(deepcopy(move))
            return Reply(move)
        if task.name == "privacy":
            return Reply({k: [] for k in task.schema["properties"]})
        return Reply({
            "hush": LOCAL,
            "search": {"keywords": [], "from": None, "to": None},
            "answer": {"open": [], "points": [], "list": [], "answer": "本地响应"},
            "why": {"is": "没问这些", "n": []},
            "infer": {"followups": []},
            "supplement": {"publish": True},
            "kept": {"told": []},
            "scan": {"names": []},
        }[task.name])


def test_signed_agent_replacement(env, tmp_path):
    original = Lh(env, tmp_path)
    try:
        c = original.client()
        old = accepted(original, c.device_id)
        common = dict(tool="remember", starts=None, ends=None, replaces=None, version=None, values=[])
        saved = commit(original, old, plan(
            dict(common, kind="fact", line="模拟站标 821"),
            dict(common, kind="ban", line="禁止改名", deny=["rename"]),
        )).evidence["effects"]
        # 两个 Agent 在同一宿主时刻比较完整响应，含每次读取时核验的 ban_state 时间戳。
        original.now = original.app.now()
        before = c.memory()
    finally:
        original.stop()

    def choose(task):
        entries = {x["id"]: x for x in task.context["memory"]}
        assert entries[saved[1]["id"]]["deny"] == ["rename"]
        if task.context["user"] == "记录一次":
            return dict(plan(create(entries[saved[0]["id"]]["line"])).model_dump(), supplement=True)
        target = task.context["reminders"][0]
        # Mutating the offered view cannot undo the kernel's independently loaded ban.
        entries[saved[1]["id"]]["deny"].clear()
        return plan(dict(tool="rename", target=target["id"], version=target["version"], text="不可写")).model_dump()

    tape = Tape.batch(choose)
    h = Lh(env, tmp_path, assistant=runtime.Assistant(tape, "tape", runtime.Policy(context_mode="full"), url=None))
    try:
        h.now = original.now
        c.url = h.url
        assert h.ctx.vision is None and c.memory() == before
        conv, message = send(c, "记录一次")
        assert message.split("\n\n")[-1] == "> 本地响应" and "已建提醒" in message
        effect, = audit(h, conv)["outcome"]["effects"]
        assert head(h, effect["id"])["payload"]["text"] == "模拟站标 821"
        other, _ = send(c, "改名")
        denied = audit(h, other)
        assert denied["result"]["code"] == "forbidden"
        assert len(denied["found"]) == 1 and not denied["outcome"]["effects"]
        assert head(h, effect["id"])["payload"]["text"] == "模拟站标 821"
        assert c.memory() == before and not h.cloud.bodies
        h.wait(lambda: h.scalar("SELECT count(*) FROM records WHERE kind='audit.inferred'") >= 2)
        assert {"decide", "hush", "infer", "answer"} <= {t.name for t in tape.calls}
        assert [m.get("name", m["action"]) for m in tape.moves[:4]] == [
            "changes.apply", "personal.search", "history.explain", "answer"]
    finally:
        h.stop()


class PacketModel:
    """A fixture for a binary, non-streaming provider with no HTTP or OpenAI message format."""

    def __init__(self):
        self.requests = []
        self.moves = []

    def exchange(self, opcode, payload):
        assert isinstance(payload, bytes)
        if opcode == 1:
            assert "固定协议样例" in payload.decode()
        if opcode == 3:
            steps = packet(payload.decode())["input"]["steps"]
            move = apply(plan(create("备份带")).model_dump()) if not steps else (
                terminal() if steps[-1]["code"] == "ok" else terminal("finish"))
            self.moves.append(move)
            return json.dumps({"result": move}).encode(), 17
        value = {
            1: LOCAL,
            2: {"keywords": [], "from": None, "to": None},
            4: {"open": [], "points": [], "list": [], "answer": "已核验"},
            5: {"followups": []},
            6: {"is": "没问这些", "n": []},
            7: {"publish": True},
        }[opcode]
        return json.dumps({"result": value}).encode(), 17

    def infer(self, request, abort=None):
        self.requests.append(request)
        assert "result" in request.schema["properties"]
        opcode = {"hush": 1, "search": 2, "decide": 3, "answer": 4, "infer": 5, "why": 6, "supplement": 7}[request.task]
        payload, tokens = self.exchange(opcode, request.prompt.encode())
        return Reply(json.loads(payload), {"completion_tokens": tokens})


def test_alternate_protocol(env, tmp_path):
    root = tmp_path / "profiles"
    shutil.copytree(inference.PROFILES / "default", root / "default")
    (root / "packet").mkdir()
    (root / "packet/profile.toml").write_text(
        'version = 8\noutput = "wrapped"\n[tokens]\nanswer = 321\n[effort]\nanswer = "high"\n')
    (root / "packet/templates.toml").write_text('hush = "固定协议样例 {text}"\n')
    model = PacketModel()
    policy = inference.profile("packet", root)
    h = Lh(env, tmp_path, assistant=runtime.configured(model, "packet", policy, url=None))
    try:
        c = h.client()
        conv, answer = send(c, "存个提醒")
        assert h.ctx.vision is None and answer.split("\n\n")[-1] == "> 已核验" and "已建提醒" in answer
        a = audit(h, conv)
        event, = a["found"]
        assert event["raw"] == {"result": event["decision"]} == {"result": model.moves[0]}
        assert model.moves == [apply(plan(create("备份带")).model_dump()), terminal()]
        assert event["usage"]["completion_tokens"] == 17 and a["prompt"] == "decide-8"
        assert head(h, a["outcome"]["effects"][0]["id"])["payload"]["text"] == "备份带"
        h.wait(lambda: h.scalar("SELECT count(*) FROM records WHERE kind='audit.inferred'") == 1)
        final, = [r for r in model.requests if r.task == "answer"]
        assert final.stream and (final.tokens, final.effort) == (321, "high")
        assert not h.local.prompts and not h.cloud.bodies
        assert "固定协议样例" not in inference.profile(None).templates["hush"]
    finally:
        h.stop()


def test_refresh_after_concurrent_change(lh):
    # The synthetic source has no finished gateway turn. Explicitly request a local full view.
    from test_stage4_retrieval import policy
    policy(lh, context_mode="full")
    c = lh.client()
    rid = commit(lh, accepted(lh, c.device_id), plan(create("甲"))).evidence["effects"][0]["id"]
    first = head(lh, rid)["seq"]
    inputs = []

    def decide(prompt):
        data = json.loads(prompt.splitlines()[-1])
        item, = data["input"]["reminders"]
        inputs.append(item)
        if len(inputs) == 1:
            assert item["version"] == first and item["text"] == "甲"
            # Separate transaction after the first snapshot, before the proposed write.
            commit(lh, accepted(lh, c.device_id), plan(dict(tool="rename", target=rid, version=first, text="乙")))
            return plan(create("未提交"), dict(tool="cancel", target=rid, version=first)).model_dump()
        assert item["version"] > first and item["text"] == "乙"
        failure, = data["attempts"]
        assert failure["result"]["code"] == "stale"
        assert failure["refresh"] == {"target": rid, "version": item["version"]}
        return plan(dict(tool="rename", target=rid, version=item["version"], text="乙已核对")).model_dump()

    lh.local.plan = decide
    lh.cloud.answers.append(["处理完毕"])
    conv, _ = send(c, "按当前版本核对")
    stored = audit(lh, conv)
    assert [x["result"]["code"] for x in stored["found"]] == ["stale", "ok"]
    assert stored["found"][0]["raw"]["args"]["actions"][-1]["tool"] == "cancel"
    assert stored["found"][1]["raw"]["args"]["actions"][0]["tool"] == "rename"
    assert len(inputs) == 2 and stored["observed"] == [rid]
    assert head(lh, rid)["payload"]["text"] == "乙已核对"
    assert lh.scalar("SELECT count(DISTINCT ext_id) FROM records WHERE kind='chat.reminder'") == 1


def test_invalid_version_has_no_refresh_and_retries_are_bounded(lh):
    from test_stage4_retrieval import policy
    policy(lh, context_mode="full")
    c = lh.client()
    rid = commit(lh, accepted(lh, c.device_id), plan(create())).evidence["effects"][0]["id"]
    lh.local.plan = plan(dict(tool="cancel", target=rid, version=0)).model_dump()
    lh.cloud.answers.append(["未执行"])
    conv, _ = send(c, "检查一下")
    failed = audit(lh, conv)
    assert [e["result"]["code"] for e in failed["found"]] == ["invalid_version"] * 2
    assert all("refresh" not in e for e in failed["found"])
    first, retry, final = [packet(p)["input"] for p in lh.local.decisions]
    assert not first["steps"] and retry["steps"][0]["retryable"] is True
    assert [s["retryable"] for s in final["steps"]] == [True, False]
    assert lh.local.moves[-1] == terminal("finish")
    assert head(lh, rid)["payload"]["status"] == "active"


def test_refresh_is_never_a_new_deletion_epoch(lh):
    from local_helper import erase
    c = lh.client()
    old = c.remember("fact", "虚构的擦除样本")["id"]
    turn, snap = accepted(lh, c.device_id)
    assert old in snap.versions
    erase.execute(lh.env.pool, lh.env.ctx.blobs, erase.Scope(memory=old), by="测试",
                  screenpipe=None, memory_files=lh.app.memory_files())
    with pytest.raises(Conflict, match="erased") as error:
        kernel.snapshot(lh.app, turn, 5, "active", previous=snap)
    assert not error.value.result.retryable
    assert not lh.scalar("SELECT count(*) FROM records WHERE kind='chat.reminder'")


@pytest.mark.parametrize("status", [None, "clarify", "recorded"])
def test_unenforced_ban_gets_a_local_receipt(lh, status):
    c = lh.client()
    ban = dict(tool="remember", line="测试中的限制", kind="ban", enforcement=status, deny=None,
               starts=None, ends=None, replaces=None, version=None, values=[])
    lh.local.plan = plan(ban, *([] if status == "recorded" else [create()])).model_dump()
    lh.cloud.answers.append(["错误声称已生效"])
    conv, answer = send(c, "为此设置禁令")
    event = audit(lh, conv)
    assert not lh.cloud.bodies and "已生效" not in answer
    assert not lh.scalar("SELECT count(*) FROM chat_reminders")
    if status == "recorded":
        assert "仅保存" in event["outcome"]["lines"][0] and "尚不能自动强制执行" in answer
        assert event["outcome"]["effects"][0]["enforcement"] == status
    else:
        assert "未执行" in answer and event["result"]["code"] == "ban_scope_required"
        assert not event["outcome"]["effects"] and len(event["found"]) == 1
