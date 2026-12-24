"""总账每一条记录里的 read：上一条记录以后它查到过什么（errand/read.py，gate.py 的 ledger）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from test_errand import ERRAND, Run, T, empty, inbox  # noqa: F401  fixture 带进来：往假的收件口记、叫假的模型
from test_errand_check import got, opened, run  # noqa: F401

sys.path.insert(0, str(ERRAND))
import read

HOME = str(Path.home())


@pytest.mark.parametrize(("tool", "a", "shown", "want"), [
    ("about_me", {}, '{"facts": [{"id": "f3"}, {"id": "f9"}]}', ["f3", "f9"]),
    ("my_habits", {}, '{"habits": [{"id": "h1"}]}', ["h1"]),
    ("search", {"q": "驾照"}, '{"results":[{"seq":71,"text":"写着 \\"seq\\": 5"},{"seq":72,"text":""},{"seq":71,"text":""}],"more":null}', ["r71", "r72"]),
    ("search", {"q": "驾照"}, '{"results": [{"seq": 71, "text": "前面\n... [中间截掉了] ...\n, {"seq": 90, "text": "后面"}]}', ["r71", "r90"]),
    ("search", {"q": "没有的"}, '{"results": []}', []),
    ("get_record", {"seq": 71}, "截断了", ["r71"]),
    ("screen_timeline", {"start": "x"}, '{"segments": [{"app": "Mail", "seqs": "250-270,300"}, {"seqs": "301"}]}', ["r250-270", "r300", "r301"]),
    ("screen_summaries", {"start": "2026-12-08"}, "{}", ["screen:2026-12-08/"]),
    ("status", {}, "{}", []),
    ("read_file", {"file_path": "/tmp/a.txt"}, "字", ["file:/tmp/a.txt"]),
    ("read_file", {"file_path": "/tmp/a.png"}, None, ["file:/tmp/a.png"]),
    ("grep_search", {"pattern": "x"}, "没有", ["file:/work/"]),
    ("glob", {"pattern": "*", "path": "/tmp/b"}, "", ["file:/tmp/b"]),
    ("glob", {"pattern": "*", "path": "b"}, "", ["file:/work/b"]),
    ("run", {"command": "cat ~/a.txt", "why": "x"}, "", [f"file:{HOME}/a.txt"]),
    ("run", {"command": "brew install jq", "why": "x"}, "", ["run:t5"]),
    ("look", {}, "网页", []),
])
def test_what_one_call_showed(tool: str, a: dict, shown: str | None, want: list[str]) -> None:
    assert read.seen(tool, a, shown, "t5", "/work") == want


@pytest.mark.parametrize(("command", "want"), [
    ("cat /tmp/a.txt", ["/tmp/a.txt"]), ("head -n 20 '/tmp/a b.txt' | wc -l", ["/tmp/a b.txt"]), ("ls -la ~", [HOME]), ("cat ~/a.txt; tail -5 /tmp/b", [f"{HOME}/a.txt", "/tmp/b"]),
    ("date", []), ("pwd && which jq", []),
    # 说不清的
    ("cat a.txt", None), ("ls", None), ("cat /tmp/*.txt", None), ("cat $X", None), ("cat ~别人/a", None), ("grep x /tmp/a", None), ("find ~ -name a", None), ("cd /tmp && cat a", None), ("python3 -c 'open(\"/tmp/a\")'", None),
    ("cat /tmp/a > /tmp/b", None), ("cat '/tmp/a", None),
])
def test_which_files_a_command_read(command: str, want: list[str] | None) -> None:
    assert read.files(command) == want


def test_every_record_says_what_was_read_since_the_last(run: Run) -> None:  # noqa: F811
    opened(run)
    look = lambda tool, args, text: (run.pre(tool, args), run.post(tool, args, f"t{run.n}", text))          # noqa: E731
    look("mcp__local-helper__search", {"q": "驾照"}, json.dumps({"results": [{"seq": 71, "text": "驾照号 D88213345"}, {"seq": 72, "text": "别的"}]}))
    look("read_file", {"file_path": "/tmp/家里.txt"}, "妈妈：丁兰")
    run.put("e1", T, "驾照号码")
    assert run.filled("e1", "D88213345", "found", "驾照号 D88213345")[0] == "allow"
    here = ["r71", "r72", "file:/tmp/家里.txt"]
    mine = [r["payload"] for r in got("errand.step") if r["payload"]["do"] == "fill"]
    assert [(p["state"], p["read"]) for p in mine] == [("doing", here), ("done", here)]                       # 后一版带上前一版的
    run.finish("填好了")
    assert got("errand.said")[0]["payload"]["read"] == []
    assert all(isinstance(r["payload"]["read"], list) for k in ("said", "step", "page", "needs", "verdict", "reply") for r in got(f"errand.{k}"))
    assert not any(r["payload"]["read"] for r in got("errand.reply"))                                          # 已经算进前面那一条的，不再算
    # 每一步都带 kind，每一段话都带这两样：没有的写空的，不省掉
    assert all("kind" in r["payload"] for r in got("errand.step")) and all({"unfounded", "unsourced"} <= r["payload"].keys() for r in got("errand.reply"))
