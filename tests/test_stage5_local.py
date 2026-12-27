"""Ordinary scoped HTTP caller, existing signed host and the same isolated personal ledger."""
from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import uuid4

import httpx
import jsonschema
import pytest

from local_helper import auth, local_tools
from local_helper.contracts import Conflict
from local_helper.execution import grant
from local_helper.secretary import FACT, memory
from local_helper.tool_client import Client
from test_agent_kernel import lh
from test_authority import issue as signed, remember

AT = dict(at="2042-05-10T09:00:00", zone="UTC")
CREATE = dict(text="资料归档", schedule=AT)


def scoped(env, names=None, targets=None, scopes=("tools:read", "tools:write")):
    with env.pool.connection() as conn:
        dev = auth.create_device(conn, "test console", "server")
        token = auth.create_token(conn, dev, list(scopes))
        grant(conn, token, tools=names if names is not None else [t.name for t in local_tools.tools(env.ctx.blobs)],
              targets=targets)
    return Client("", token, http=env.http), dev


def checked(client, name, args):
    contract = client.describe_tool(name)
    jsonschema.validate(args, contract["input"])
    receipt = client.call(name, args)
    assert (receipt.state, receipt.code) == ("confirmed", "ok"), receipt
    jsonschema.validate(receipt.data, contract["output"])
    return receipt.data


def selected(c, target, resource="reminders"):
    item, = checked(c, resource + ".list", {"ids": [target], "status": "all"})["items"]
    assert item["current"] and item["id"] == target
    return item, dict(target=target, version=item["version"])


def test_ordinary_http_cycle_and_restart(env):
    c, _ = scoped(env)
    assert {x["name"] for x in c.list_tools()} == {t.name for t in local_tools.tools(env.ctx.blobs)}
    for tool in c.list_tools():
        desc = c.describe_tool(tool["name"])
        for form in ("input", "output"):
            jsonschema.Draft202012Validator.check_schema(desc[form])
            assert desc[form]["additionalProperties"] is False
        assert desc["errors"] and desc["evidence"]
        denied = c.call(tool["name"], {"authority": True})
        assert denied.code == "invalid_schema" and {"path": ["authority"], "error": "extra_forbidden"} in denied.evidence["fields"]
    assert env.scalar("SELECT count(*) FROM records") == 0
    spec = dict(text="蓝图标注", schedule=dict(**AT, repeat="daily", first_at="2042-05-10T14:00:00"))
    added = checked(c, "reminders.create", spec)
    rid = added["id"]
    first, args = selected(c, rid)
    assert first["text"] == spec["text"] and first["repeat"]
    assert first["due_ms"] == int(datetime(2042, 5, 10, 14, tzinfo=timezone.utc).timestamp() * 1000)
    checked(c, "reminders.skip", args)
    next_item, args = selected(c, rid)
    assert next_item["due_ms"] == int(datetime(2042, 5, 11, 9, tzinfo=timezone.utc).timestamp() * 1000)
    assert c.call("reminders.move", dict(**args, scope="every", schedule=AT)).code == "invalid_series"
    later = dict(at="2042-05-11T16:00:00", zone="UTC")
    checked(c, "reminders.move", dict(**args, scope="once", schedule=later))
    moved, args = selected(c, rid)
    assert moved["due_ms"] == int(datetime(2042, 5, 11, 16, tzinfo=timezone.utc).timestamp() * 1000)
    checked(c, "reminders.rename", dict(**args, text="归还借阅卷"))
    changed, args = selected(c, rid)
    assert changed["text"] == "归还借阅卷"
    second = checked(c, "reminders.create", CREATE)
    key = str(uuid4())
    final = c.call("reminders.cancel", args, key)
    assert final.state == "confirmed" and final.data["status"] == "cancelled"
    other = Client("", c.headers["Authorization"][7:], http=env.http)
    assert other.status(key).state == "confirmed"
    assert other.call("reminders.cancel", args, key).data == other.result(key).data == final.data
    assert other.call("reminders.cancel", {**args, "target": second["id"]}, key).code == "operation_conflict"
    assert [r["id"] for r in checked(other, "reminders.list", {})["items"]] == [second["id"]]
    assert selected(other, rid)[0]["status"] == "cancelled"
    assert env.scalar("SELECT count(*) FROM chat_turns") == env.embedder.texts_embedded == 0


def test_narrow_credential_cannot_grant_itself_raw_access_or_change_targets(env):
    master, _ = scoped(env)
    first, second = [master.call("reminders.create", dict(CREATE, text=t)).data for t in ("白板", "黑板")]
    c, device = scoped(env, targets=[first["id"]])
    assert c.call("reminders.list", {}).code == "target_required"
    assert c.call("reminders.list", {"ids": [first["id"], second["id"]]}).code == "scope_denied"
    assert c.call("reminders.create", CREATE).code == "scope_denied"
    for path in ("records", "blobs/sha256:" + "0" * 64, "status", "memory/facts"):
        assert env.http.get("/v1/" + path, headers=c.headers).status_code == 403
    forged = dict(name="reminders.list", args={}, operation_id=str(uuid4()), grant=True)
    assert env.http.post("/v1/tools/call", json=forged, headers=c.headers).status_code == 422
    only, _ = scoped(env, scopes=["tools:read"])
    assert all(tool["effect"] == "read" for tool in only.list_tools())
    assert only.call("reminders.create", CREATE).code == "scope_denied"
    with pytest.raises(Conflict, match="scope_denied"):
        only.describe_tool("reminders.cancel")
    _, args = selected(c, first["id"])
    with env.pool.connection() as conn:
        auth.revoke_device(conn, device)
    assert c.call("reminders.cancel", args).code == "revoked"
    assert len(master.call("reminders.list", {}).data["items"]) == 2


def test_read_versions_paging_and_filters(env):
    c, _ = scoped(env)
    for label in ("原案件", "第二件", "第三件"):
        checked(c, "reminders.create", dict(CREATE, text=label))
    filt = dict(limit=1, direction="asc", order="created")
    one = checked(c, "reminders.list", filt)
    req = dict(**filt, cursor=one["next"])
    assert one["items"][0]["text"] == "原案件"
    assert checked(c, "reminders.list", req)["items"][0]["text"] == "第二件"
    assert c.call("reminders.list", dict(req, contains="案件")).code == "invalid_cursor"
    other, _ = scoped(env)
    assert other.call("reminders.list", req).code == "invalid_cursor"
    item = checked(other, "reminders.list", {"versions": True})["items"][0]
    assert other.call("reminders.cancel", dict(target=item["id"], version=item["version"])).code == "not_found"
    checked(c, "reminders.create", CREATE)
    assert c.call("reminders.list", req).code == "stale_cursor"
    assert c.call("reminders.list", dict(before_ms=10, after_ms=10)).code == "invalid_interval"


def test_memory_schema_actual_persistence_and_existing_local_view(env):
    c, _ = scoped(env)
    line = "资料编号是青松甲"
    value = dict(type="号码", value="青松甲")
    fact = dict(kind="fact", line=line, values=[value])
    bad = c.call("memory.write", dict(fact, values=[dict(value, type="类型未定义")]))
    assert bad.code == "invalid_schema" and bad.evidence["fields"][0]["path"] == ["values", 0, "type"]
    assert c.call("memory.write", dict(fact, values=[dict(value, value="不存在")])).code == "invalid_private_value"
    assert c.call("memory.write", dict(fact, replaces="f30")).code == "missing_version"
    assert c.call("memory.list", {}).data["items"] == []
    done = checked(c, "memory.write", fact)
    entry, args = selected(c, done["id"], "memory")
    assert (entry["values"], entry["line"], entry["version"]) == ([value], line, done["version"])
    assert c.call("memory.forget", args).code == "protected_memory"
    assert line in Path(env.http.app.state.settings.about_me).read_text()
    with env.pool.connection() as conn:
        row, = memory.local_objs(conn, [memory.head(conn, FACT, entry["id"])])
        assert row["line"] == line and not row["may_tell_outside"]
        assert line not in json.dumps(conn.execute("SELECT * FROM tool_operations").fetchall(),
                                      ensure_ascii=False, default=str)
    preference = dict(kind="habit", line="每日开始批注的时间", rule=dict(kind="morning", at="08:45"))
    habit = checked(c, "memory.write", preference)
    assert selected(c, habit["id"], "memory")[0]["rule"] == preference["rule"]


def test_script_shares_signed_ban_and_can_withdraw_a_delivered_public_fact(lh, monkeypatch):
    c, _ = scoped(lh.env)
    monkeypatch.setattr(lh.app, "private_memory", lambda *a: False)
    device = lh.client().device_id
    public, = signed(lh, device, remember("早期合成数据"))
    _, args = selected(c, public["id"], "memory")
    gone = checked(c, "memory.forget", args)
    assert gone["status"] == "removed" and selected(c, public["id"], "memory")[0]["status"] == "removed"
    signed(lh, device, remember(kind="ban", deny=["remind"]))
    assert c.call("reminders.create", CREATE).code == "forbidden"
    assert c.call("reminders.list", {}).data["items"] == []


def test_transport_cannot_redirect_or_reissue_loss():
    for url in ("https://outside.invalid", "http://127.0.0.1@outside.invalid", "http://127.0.0.1/test"):
        with pytest.raises(ValueError):
            Client(url, "synthetic")
    calls = []

    def lost(request):
        calls.append(request.url)
        raise httpx.ReadTimeout("private-detail")

    with httpx.Client(base_url="http://127.0.0.1", transport=httpx.MockTransport(lost)) as http:
        c = Client("", "synthetic", http=http)
        result = c.call("reminders.create", CREATE)
        assert result.state == "unknown" and result.operation_id and "private-detail" not in repr(result)
    assert len(calls) == 1
