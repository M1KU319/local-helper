"""5.5 的入口边界。只读项目文件，构造路由时不连数据库或启动服务。"""
from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import Mock

import pytest

from local_helper import api, capture, cli
from local_helper.config import Settings
from local_helper.secretary import server

ROOT = Path(__file__).resolve().parents[1]


def test_archive_and_paired_routes_are_closed(monkeypatch, tmp_path):
    pool = Mock()
    monkeypatch.setattr(api, "make_pool", lambda _dsn: pool)
    app = api.create_app(Settings(blob_dir=str(tmp_path)))
    assert not pool.mock_calls
    assert {(method, r.path) for r in app.routes for method in r.methods} == {
        ("GET", "/healthz"), ("POST", "/v1/exchange"), ("PUT", "/v1/batches/sha256:{sha}"),
        ("GET", "/v1/records"), ("GET", "/v1/records/{seq}"), ("GET", "/v1/blobs/sha256:{sha}"),
        ("GET", "/v1/status"), ("GET", "/v1/coverage"),
    }
    assert {(method, path.pattern) for method, path, _ in server.ROUTES} == {
        ("POST", "/v1/pair"), ("POST", "/v1/hello"), ("POST", "/v1/batches"),
        ("POST", "/v1/blobs/held"), ("PUT", "/v1/blobs/sha256:([0-9a-f]{64})"), ("POST", "/v1/memos"),
    }


def test_five_five_has_no_implicit_collectors():
    assert not (ROOT / "local_helper/secretary/client.py").exists()  # 配对客户端只保留离线测试版本
    assert {p.stem for p in (ROOT / "collectors").glob("*.py")} == {"__init__", "desktop", "foreground", "manual"}
    assert {p.stem for p in (ROOT / "launchd").glob("*.plist")} == {"local-helper.api", "local-helper.secretary"}
    assert capture.PAIRS == {
        ("iphone:location", "location.visit"), ("iphone:voice", "voice.memo"),
        *((f"{device}:manual", kind) for device in ("iphone", "mac") for kind in ("owner.note", "owner.correction")),
        *((f"{device}:activity", kind) for device in ("mac", "windows") for kind in ("activity.interval", "activity.gap")),
    }


def test_app_cannot_reenable_the_old_launch_shortcuts():
    # 旧联调参数可以跳过删除确认、自动配对，或者把真实记录写进演示日志。只查产品代码，不含生成测试向量的命令。
    sources = ROOT / "app/SecretaryKit/Sources"
    dirs = (ROOT / "app/Secretary", sources / "SecretaryUI", sources / "SecretaryCollect")
    for folder in dirs:
        assert folder.is_dir()
        for path in folder.rglob("*.swift"):
            text = path.read_text(encoding="utf-8")
            for old in ("LHVoiceDelete", "LHVoiceFile", "LHPairLine", "LHNote", "LHCollect", "LHShot", "fake-mac.jsonl", "Collector.erase(root:"):
                assert old not in text, (path, old)


def test_archive_never_imports_a_collector_or_model_backend():
    # 只检查直接依赖，不把静态检查当成运行时隔离机制。
    forbidden = {"collectors", "openai", "anthropic", "ollama", "imaplib", "smtplib", "mcp", "transformers"}
    for path in (ROOT / "local_helper").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imports = {alias.name.partition(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for alias in n.names}
        imports.update((n.module or "").partition(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom))
        assert not imports.intersection(forbidden), path


@pytest.mark.parametrize("command", ["ask", "model", "destination", "replay", "agent", "chat", "tools", "mail", "collect"])
def test_retired_commands_are_rejected_before_opening_a_connection(monkeypatch, command):
    monkeypatch.setattr(cli, "make_pool", lambda *a, **kw: pytest.fail("unexpected connection"))
    with pytest.raises(SystemExit) as result:
        cli.main([command])
    assert result.value.code == 2
