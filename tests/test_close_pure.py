"""Boot the tool-only ASGI app in a clean interpreter, with every inference import forbidden."""

import json
from pathlib import Path
import subprocess
import sys


def exercise(data):
    blocked = {"local_helper." + name for name in (
        "agent", "runtime", "inference", "gateway", "reference", "secretary.server",
        "models", "vision", "cloud", "embedder", "transcribe", "projections.worker",
    )}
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
    from errand.driver import BrowserUse
    from local_helper import browser_tools, mail_tools
    from local_helper.api import create_tools_app
    from local_helper.blobstore import BlobStore
    from local_helper.config import Settings
    from local_helper.tool_client import Client

    root = Path(data["root"])
    settings = Settings(**data["settings"])
    store = BlobStore(settings.blob_dir)
    run = root / "905-1011"
    driver = BrowserUse(run, node=Path(data["node"]), modules=root / "modules")
    events = []
    host = browser_tools.BrowserSession(run, "isolated", data["device"], events.extend, driver=driver)
    box = mail_tools.Account("box", data["device"], frozenset({"mail.read"}), data["source"], data["collector"])
    adapters = [*browser_tools.tools(host), *mail_tools.tools(store, lambda: (box,))]
    app = create_tools_app(settings, store, adapters=adapters)
    try:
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
                return result.data

            host.start("青岛。", target=data["url"])
            version = ok("browser.open", url=data["url"])["version"]
            page = ok("browser.observe")
            assert page["version"] == version and page["source"] == "untrusted_page"
            assert "home" in page["text"] and page["controls"][1]["ref"] == "e2"
            host.bind(version, {"e2": "entry"})
            assert ok("browser.fill", version=version, ref="e2", value="青岛", source="青岛", basis="said")["readback_match"]
            assert json.loads((run / "actions.json").read_text()) == [["open", data["url"]], ["fill", "e2", "青岛"]]
            assert any(event["kind"] == "errand.step" for event in events)

            assert client.call("mail.read", {"account": "other", "id": data["mail"]}).code == "mail_unauthorized"
            letter = ok("mail.read", account="box", id=data["mail"])
            assert letter["header"]["id"] == data["mail"] and "合成签收单" in letter["body"]
            assert client.call("reminders.cancel", {}).code == "scope_denied"
            reminder = ok("reminders.create", text="检查图样", schedule=dict(at="2045-10-21T09:00:00", zone="UTC"))
            item, = ok("reminders.list", ids=[reminder["id"]])["items"]
            assert item["text"] == "检查图样" and item["version"] == reminder["version"]
            fact = ok("memory.write", kind="fact", line="合成批次甲")
            entry, = ok("memory.list", ids=[fact["id"]])["items"]
            assert entry["line"] == "合成批次甲" and entry["version"] == fact["version"]
            assert "合成批次甲" in Path(settings.about_me).read_text()
            assert client.call("browser.open", {"url": data["url"]}).code == "local_only"
            assert len(json.loads((run / "actions.json").read_text())) == 2

            # Raw archive grants cannot reach the mailbox, chat or personal ledger.
            source, = ok("records.sources")["items"]
            assert (source["source"], source["kind"]) == ("iphone:notes", "note")
            scope = dict(source=source["source"], kind=source["kind"])
            note, = ok("records.list", **scope)["items"]
            assert ok("records.read", **scope, seq=note["seq"])["payload"]["text"] == "合成画册"
            # Accept precomputed vectors without loading a model, even if the index is absent.
            near = dict(**scope, query=dict(space="absent", vector=[1.0, 0.0]))
            assert client.call("records.search", near).code == "vector_unavailable"
    finally:
        host.close()
    assert not attempts and blocked.isdisjoint(sys.modules), attempts


if __name__ == "__main__":
    exercise(json.load(sys.stdin))
else:
    from conftest import email_record, make_eml, note
    from test_errand_form import browser  # noqa: F401
    from test_stage5_browser import NODE, URL, task  # noqa: F401
    from local_helper import auth, execution

    def test_pure_host_without_any_inference_import(env, tmp_path, task):  # noqa: F811
        # The fixture supplies only the synthetic Node runtime. No live account or browser.
        mail, blobs = email_record(env.w, make_eml("领件", "合成签收单"))
        env.w.upload([mail, note("album", "合成画册")], blobs)
        collector = env.scalar("SELECT device_id FROM sources WHERE source_id=%s", mail["source"])
        names = ["browser.open", "browser.observe", "browser.fill", "mail.read", "records.sources",
                 "records.list", "records.read", "records.search", "reminders.create", "reminders.list",
                 "memory.write", "memory.list"]
        with env.pool.connection() as conn:
            device = auth.create_device(conn, "pure host", "server")
            token = auth.create_token(conn, device, ["tools:read", "tools:write"])
            execution.grant(conn, token, tools=names, local_only=False)
        settings = {k: getattr(env.http.app.state.settings, k) for k in ("dsn", "blob_dir", "about_me", "habits")}
        data = dict(settings=settings, root=str(tmp_path), node=NODE, device=device, token=token, url=URL,
                    source=mail["source"], collector=collector, mail=mail["ext_id"], names=names)
        subprocess.run([sys.executable, "-I", "-B", __file__], text=True, input=json.dumps(data), check=True, timeout=45)
        assert env.scalar("SELECT count(*) FROM chat_turns") == env.embedder.texts_embedded == 0
        assert env.scalar("SELECT count(*) FROM records WHERE kind IN ('chat.message','gateway.turn')") == 0
