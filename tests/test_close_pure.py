"""Boot the dedicated local host without a model, Agent, browser or remote mail dependency."""

import json
from pathlib import Path
import subprocess
import sys


def exercise(data):
    blocked = {"local_helper." + name for name in (
        "agent", "runtime", "inference", "gateway", "reference", "secretary.server",
        "models", "vision", "cloud", "embedder", "transcribe", "projections.worker",
        "agent_tools", "browser_tools", "gmail", "mcp_server",
    )} | {"errand", "googleapiclient", "mcp"}
    attempts = []

    class Forbid:
        def find_spec(self, fullname, path, target=None):
            if fullname in blocked:
                attempts.append(fullname)
                raise ModuleNotFoundError(fullname)

    assert blocked.isdisjoint(sys.modules)
    sys.meta_path.insert(0, Forbid())
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

    from fastapi.testclient import TestClient
    from local_helper import mail_tools
    from local_helper.api import create_tools_app
    from local_helper.blobstore import BlobStore
    from local_helper.config import Settings
    from local_helper.tool_client import Client

    settings = Settings(**data["settings"])
    store = BlobStore(settings.blob_dir)
    mailbox = frozenset(name for name in data["names"] if name.startswith("mail."))
    box = mail_tools.Account("box", data["device"], mailbox, data["source"], data["collector"])
    app = create_tools_app(settings, store, accounts=lambda: (box,))
    with TestClient(app) as http:
        assert http.get("/v1/tools").status_code == 401
        assert http.post("/v1/gateway/ask", json={}).status_code == 404
        assert http.get("/v1/records").status_code == 404
        client = Client("", data["token"], http=http)
        assert {row["name"] for row in client.list_tools()} == set(data["names"])
        for name in data["names"]:
            desc = client.describe_tool(name)
            assert desc["name"] == name and desc["input"]["additionalProperties"] is False
            assert desc["evidence"] and set(desc["evidence"]) <= desc["output"]["properties"].keys()

        def ok(name, **args):
            result = client.call(name, args)
            assert (result.state, result.code) == ("confirmed", "ok"), result
            assert client.status(result.operation_id).state == "confirmed"
            return result

        for name in data["external"]:
            assert client.call(name, {}).code == "tool_unavailable"
        assert ok("mail.accounts").data["accounts"] == [dict(id="box", provider="local", restricted=True)]
        assert client.call("mail.read", {"account": "other", "id": data["mail"]}).code == "mail_unauthorized"
        mail, = ok("mail.search", account="box", q="签收单").data["messages"]
        assert mail["id"] == data["mail"]
        letter = ok("mail.read", account="box", id=mail["id"]).data
        assert letter["header"]["id"] == mail["id"] and "合成签收单" in letter["body"]
        assert letter["provider"] == "local" and letter["revision"]

        assert client.call("reminders.cancel", {}).code == "scope_denied"
        create = dict(text="检查图样", schedule=dict(at="2045-10-21T09:00:00", zone="UTC"))
        reminder = ok("reminders.create", **create)
        item, = ok("reminders.list", ids=[reminder.data["id"]]).data["items"]
        assert item["text"] == create["text"] and item["version"] == reminder.data["version"]
        fact = ok("memory.write", kind="fact", line="合成批次甲")
        entry, = ok("memory.list", ids=[fact.data["id"]]).data["items"]
        assert entry["line"] == "合成批次甲" and entry["version"] == fact.data["version"]
        assert "合成批次甲" in Path(settings.about_me).read_text()

        # Raw archive grants cannot reach the mailbox, chat or personal ledger.
        source, = ok("records.sources").data["items"]
        assert (source["source"], source["kind"]) == ("iphone:notes", "note")
        scope = dict(source=source["source"], kind=source["kind"])
        note, = ok("records.list", **scope).data["items"]
        hit, = ok("records.search", **scope, query=dict(text="画册")).data["items"]
        assert hit["seq"] == note["seq"] and hit["ext_id"] == "album"
        assert ok("records.read", **scope, seq=hit["seq"]).data["payload"]["text"] == "合成画册"
        assert client.call("records.list", dict(source=data["source"], kind="email")).code == "scope_denied"
        # A precomputed vector is accepted, without trying to create or load a missing index.
        near = dict(**scope, query=dict(space="absent", vector=[1.0, 0.0]))
        assert client.call("records.search", near).code == "vector_unavailable"

    with TestClient(create_tools_app(settings, store)) as http:
        # Missing mail configuration removes mail.* even when the same token still grants it.
        resumed = Client("", data["token"], http=http)
        assert {row["name"] for row in resumed.list_tools()} == set(data["names"]) - mailbox
        assert resumed.call("mail.read", {"account": "box", "id": data["mail"]}).code == "tool_unavailable"
        for original in (reminder, fact):
            recovered = resumed.result(original.operation_id)
            assert recovered.replayed and recovered.state == "confirmed" and recovered.data == original.data
        replay = resumed.call("reminders.create", create, reminder.operation_id)
        assert replay.replayed and replay.data == reminder.data
    assert not attempts and blocked.isdisjoint(sys.modules), attempts


if __name__ == "__main__":
    exercise(json.load(sys.stdin))
else:
    from conftest import email_record, make_eml, note
    from local_helper import auth, operations
    from local_helper.projections import run_all
    from local_helper.projections.search import SearchProjector

    def test_pure_host_without_any_inference_import(env):
        mail, blobs = email_record(env.w, make_eml("领件", "合成签收单"))
        env.w.upload([mail, note("album", "合成画册")], blobs)
        run_all(env.pool, env.ctx, [SearchProjector()])
        collector = env.scalar("SELECT device_id FROM sources WHERE source_id=%s", mail["source"])
        names = ["mail.accounts", "mail.search", "mail.read", "records.sources", "records.list",
                 "records.read", "records.search", "reminders.create", "reminders.list", "memory.write", "memory.list"]
        external = ["browser.open", "browser.fill", "gmail.read", "time.convert"]
        with env.pool.connection() as conn:
            device = auth.create_device(conn, "pure host", "server")
            token = auth.create_token(conn, device, ["tools:read", "tools:write"])
            operations.grant(conn, token, tools=names + external, local_only=False)
        settings = {k: getattr(env.http.app.state.settings, k) for k in ("dsn", "blob_dir", "about_me", "habits")}
        data = dict(settings=settings, device=device, token=token, source=mail["source"], collector=collector,
                    mail=mail["ext_id"], names=names, external=external)
        subprocess.run([sys.executable, "-I", "-B", __file__], text=True, input=json.dumps(data), check=True, timeout=45)
        assert env.scalar("SELECT count(*) FROM chat_turns") == env.embedder.texts_embedded == 0
        assert env.scalar("SELECT count(*) FROM records WHERE kind IN ('chat.message','gateway.turn')") == 0
        for kind in ("chat.reminder", "chat.fact"):
            assert env.scalar("SELECT count(*) FROM records WHERE kind=%s", kind) == 1
