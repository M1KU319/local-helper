"""./do 在这台 Mac 上跑命令（errand/shell.mjs，工具 run）：真的跑，钥匙串换成假的（tests/test_errand_password.py 的 fakes）。关卡写的那一行由测试照约定写。"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from test_errand import ERRAND, NODE, copied, fake_model, home, start  # noqa: F401
from test_errand_browser import Tool
from test_errand_password import Fakes, fakes  # noqa: F401


@pytest.fixture
def sh(home: Path, tmp_path: Path, fakes: Fakes):  # noqa: F811
    (tmp_path / "run").mkdir()
    t = Tool(tmp_path / "run", home, ERRAND_BIN=str(fakes.bin))
    yield t
    if t.p.poll() is None:
        t.close()


def run(t: Tool, command: str, **more) -> tuple[bool, str]:
    return t.do("run", {"command": command, "why": "试一下", **more})


def book(t: Tool) -> list[dict]:
    """runs.jsonl 里的几行，不看时刻。"""
    return [{k: v for k, v in r.items() if k != "t_ms"} for r in t.rows("runs.jsonl")]


def ends(f: str | Path, what: str) -> bool:
    """等这个文件里写上 what。"""
    for _ in range(100):
        if Path(f).exists() and re.search(what, Path(f).read_text()):
            return True
        time.sleep(0.1)
    return False


@pytest.mark.parametrize("command,code,out", [("pwd; echo 好", 0, "好"), ("echo 错了 >&2; exit 3", 3, "错了"), ("ls 没有这个文件夹", 1, "No such file"), ("没有这条命令", 127, "not found"), ("read x; echo \"[$x]\"", 0, "[]"), ("true", 0, "没有输出"), ("kill -9 $$", 137, "没有输出"),
                                              ("if then", 1, "parse error"), ("env | grep -c ^ERRAND_", 1, "0"), ("echo a; exit 0; echo b", 0, "a")])
def test_what_the_command_did(sh: Tool, command: str, code: int, out: str) -> None:
    """真的跑了的都说做了、写明退出码，报错的输出也给；没有终端，等输入的马上读到头。环境里没有这件事自己的东西。"""
    bad, text = run(sh, command)
    said = "不知道：给关掉了，没跑完。" if code == 137 else f"做了：跑完了，退出码 {code}{'（最后那条管道一段一段是 0、1）' if '|' in command else ''}。"
    assert not bad and text.startswith(said) and out in text, text
    did = sh.did()
    assert (did["exit"], did["running"]) == (code, False) and set(did) == {"pass", "exit", "ms", "running", "output", "log"} and sh.marks() == {"t", "hand"}
    assert did["output"] == Path(did["log"]).read_text() and (command != "pwd; echo 好" or str(Path.home()) not in text)


def test_a_command_that_takes_long(sh: Tool) -> None:
    """到点还没跑完的不杀：说还在跑、输出在哪个文件；后来跑完了，那个文件最后写着退出码。"""
    bad, text = run(sh, "echo 开始; sleep 3; echo 结束; exit 4", wait=1)
    did = sh.did()
    assert not bad and text.startswith("不知道：还在跑（第 1 条") and "开始" in text and "output(n: 1)" in text and did["log"] not in text and (did["exit"], did["running"]) == (None, True), text
    assert "早" in run(sh, "echo 早")[1]                             # 前一个还在跑，后一个照样能跑
    text = sh.do("output", {"n": 1, "wait": 0})[1]
    assert text.startswith("第 1 条命令 echo 开始; sleep 3; echo 结束; exit 4：还在跑（进程") and "从上次以后没有新的输出" in text, text
    assert len(book(sh)) == 3 and book(sh)[0] == {"n": 1, "id": "t1", "pid": book(sh)[0]["pid"], "command": "echo 开始; sleep 3; echo 结束; exit 4"} and book(sh)[2] == {"n": 2, "code": 0}
    text = sh.do("output", {"n": "1", "wait": 20})[1]
    assert "：跑完了，退出码 4。从上次以后的输出：\n结束" in text and "开始" not in text.split("：跑完了")[1] and book(sh)[3] == {"n": 1, "code": 4}, text
    assert "没有新的输出" in sh.do("output", {"n": 1})[1] and "没有第 3 条命令。跑过的是第 1 到第 2 条" in sh.do("output", {"n": 3})[1]
    assert ends(did["log"], "结束\n\n〔跑完了，退出码 4〕")


def test_something_left_in_the_background(sh: Tool) -> None:
    """命令自己在后台另起了一个：命令完了就回话，不等那一个。"""
    t = time.monotonic()
    bad, text = run(sh, "(sleep 5; echo 晚的) & echo 早的")
    assert not bad and text.startswith("做了：跑完了，退出码 0。") and "早的" in text and time.monotonic() - t < 4
    assert ends(sh.did()["log"], "晚的")


def test_a_long_output(sh: Tool) -> None:
    """超过两万字的留头尾，中间写省了多少，全文在文件里；记账的最多 4,000 字。"""
    bad, text = run(sh, "seq 1 20000")
    did, all = sh.did(), "".join(f"{k}\n" for k in range(1, 20001))
    assert not bad and len(text) < 20300 and "\n1\n2\n3\n" in text and text.rstrip().endswith("19999\n20000") and f"中间省了 {len(all) - 20000} 字" in text and did["log"] in text
    assert Path(did["log"]).read_text() == all and len(did["output"]) <= 4000 and did["output"].startswith("1\n2\n") and did["output"].endswith("20000\n")


def test_no_password_comes_out(sh: Tool, fakes: Fakes) -> None:  # noqa: F811
    """存过的、他在对话里打的密码，命令的输出里出现了（原样的、十六进制、base64、网址编码，一半一半地出来）：回话、文件、记账的都抹掉。"""
    fakes.keep("https://a.example.com|lu", "Tr0ub&dor 密")
    (sh.d / "secrets.json").write_text(json.dumps([{"value": "chat-secret-9", "t_ms": 1}]))
    bad, text = run(sh, "printf 'x Tr0ub'; sleep 0.3; printf '&dor 密 y\\n'; printf 'Tr0ub&dor 密' | base64; printf 'Tr0ub&dor 密' | xxd -p; echo 'Tr0ub%26dor%20%E5%AF%86'; echo chat-secret-9; echo Tr0ub")
    everything = text + (sh.d / "did.jsonl").read_text() + Path(sh.did()["log"]).read_text()
    assert not bad and text.split("输出：\n")[1] == "x 〔密码〕 y\n〔密码〕\n〔密码〕\n〔密码〕\n〔密码〕\nTr0ub\n", text
    assert not re.search("Tr0ub.dor|VHIwdW|5472307562|chat-secret", everything)


def test_no_keychain_no_command(sh: Tool, fakes: Fakes) -> None:  # noqa: F811
    """钥匙串读不出来：认不出密码，命令不跑。"""
    fakes.broken()
    bad, text = run(sh, f"touch {sh.d}/ran")
    assert bad and text.startswith("没做：钥匙串出错") and not (sh.d / "ran").exists() and sh.marks() == {"t"}


def alive(what: str) -> bool:
    return subprocess.run(["pgrep", "-f", what], capture_output=True).returncode == 0


def test_stopped(sh: Tool) -> None:
    """他按了停：命令和它叫起来的一起关掉，说做到哪一步不知道。"""
    sh.send(9, "run", sh.gate("run", {"command": "sleep 7301 | cat", "why": "试"}))
    for _ in range(100):
        if alive("sleep 7301"):
            break
        time.sleep(0.1)
    sh.stop(9)
    for _ in range(100):
        if not alive("sleep 7301"):
            break
        time.sleep(0.1)
    assert not alive("sleep 7301") and sh.marks() == {"t", "hand"}
    run(sh, "true")
    assert book(sh)[1] == {"n": 1, "killed": True}


def test_leaving_stops_what_still_runs(sh: Tool) -> None:
    """退出 ./do：还在跑的关掉。"""
    assert "还在跑" in run(sh, "sleep 7302; echo 不该到这里", wait=1)[1] and alive("sleep 7302")
    sh.close()
    assert not alive("sleep 7302") and book(sh)[1:] == [{"n": 1, "killed": True}]


def test_closing_the_window(sh: Tool) -> None:
    """关掉终端的窗口（SIGHUP）：和 /quit 一样，还在跑的全关掉，记下来；几样一起来也只退一次。"""
    for n in (7311, 7312):
        run(sh, f"sleep {n}; true", wait=1)
    sh.p.send_signal(signal.SIGHUP)
    sh.p.stdin.close()
    assert sh.p.wait(20) == 0 and not alive("sleep 7311") and not alive("sleep 7312") and book(sh)[2:] == [{"n": 1, "killed": True}, {"n": 2, "killed": True}]


def test_leaving_after_the_tool_was_started_again(sh: Tool, home: Path, fakes: Fakes) -> None:  # noqa: F811
    """工具进程断过一次又接上的：退出的时候，断以前起的也关（用 exec 起的、领头的没了组里还有的也认得出）。pid 已经是别人的了，不去碰它。"""
    for command in ("sleep 7313; true", "exec sleep 7314", "sleep 7315 & true"):
        run(sh, command, wait=1)
    other = subprocess.Popen(["/bin/sleep", "7316"], start_new_session=True)
    sh.p.kill()
    sh.p.wait()
    with (sh.d / "runs.jsonl").open("a") as f:                      # 第 3 条的领头跑完了，它在后台另起的还在：当它没记上尾；第 4 条的 pid 现在是别人的
        f.write(json.dumps({"n": 4, "id": "t4", "pid": other.pid, "command": "make", "t_ms": int(time.time() * 1000) - 3600000}) + "\n")
    rows = [r for r in sh.rows("runs.jsonl") if not (r["n"] == 3 and "code" in r)]
    (sh.d / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    t = Tool(sh.d, home, ERRAND_BIN=str(fakes.bin))
    t.close()
    try:
        assert [n for n in (7313, 7314, 7315) if alive(f"sleep {n}")] == [] and other.poll() is None and book(t)[-3:] == [{"n": n, "killed": True} for n in (1, 2, 3)]
    finally:
        other.kill()
        other.wait()


def test_what_the_gate_sees_running(sh: Tool) -> None:
    """他说停，关卡要认得出还在跑的：平常起的、用 exec 起的、领头的没了组里还有的都算；跑完了的不算，pid 已经是别人的了也不算。"""
    for command in ("sleep 7321; true", "exec sleep 7322", "cd /tmp && exec sleep 7323", "sleep 7324 & true", "true"):
        run(sh, command, wait=1)
    other = subprocess.Popen(["/bin/sleep", "7325"], start_new_session=True)
    rows = [r for r in sh.rows("runs.jsonl") if not (r["n"] == 4 and "code" in r)] + [{"n": 6, "id": "t6", "pid": other.pid, "command": "make", "t_ms": int(time.time() * 1000) - 3600000}]
    (sh.d / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    p = subprocess.run([sys.executable, "-c", "import gate; print([r['n'] for r in gate.running()])"], cwd=ERRAND, env={**os.environ, "ERRAND_RUN": str(sh.d)}, capture_output=True, text=True)
    os.killpg(next(r["pid"] for r in rows if r["n"] == 4), signal.SIGTERM)
    other.kill()
    other.wait()
    assert p.stdout == "[1, 2, 3, 4]\n", p.stderr


def test_the_folder_is_gone(sh: Tool) -> None:
    """文件夹已经彻底删除了：还在打字的那条接着跑，工具不崩；退出的时候每一条都关掉。"""
    run(sh, "for i in $(seq 1 7317); do echo $i; sleep 0.2; done", wait=1)
    for n in (7318, 7319):
        run(sh, f"sleep {n}; true", wait=1)
    shutil.rmtree(sh.d)
    time.sleep(1)
    assert sh.p.poll() is None and alive("seq 1 7317")
    sh.p.stdin.close()
    assert sh.p.wait(20) == 0 and [x for x in ("seq 1 7317", "sleep 7318", "sleep 7319") if alive(x)] == [] and not sh.d.exists()


def test_a_line_cut_in_half(sh: Tool) -> None:
    """runs.jsonl 写了半行就断了：读的时候不算，接着写先截掉。"""
    run(sh, "echo 一")
    with (sh.d / "runs.jsonl").open("a") as f:
        f.write('{"n":2,"id":"t2","pid":123,"comm')
    assert "没有第 2 条命令" in sh.do("output", {"n": 2})[1]
    run(sh, "echo 二")
    assert [r["n"] for r in book(sh)] == [1, 1, 2, 2] and "二" in sh.do("output", {"n": 2})[1]


def test_no_call_holds_on_for_long(sh: Tool) -> None:
    """要它等 10 分钟，也是 20 秒就回话：Qwen Code 等工具都做完才把他新打的「停下来」交给钩子。"""
    at = time.monotonic()
    bad, text = run(sh, "sleep 7320", wait=600)
    assert "还在跑" in text and "别的事可以先做" in text and 19 < time.monotonic() - at < 25, text
    at = time.monotonic()
    assert "还在跑" in sh.do("output", {"n": 1, "wait": 600})[1] and 19 < time.monotonic() - at < 25


def test_a_group_closed_by_the_gate(sh: Tool) -> None:
    """他说停，关卡照 runs.jsonl 里的 pid 整组关：记成给关掉的，再看它也照实说。"""
    run(sh, "echo 开始; sleep 7303; echo 不该到这里", wait=1)
    os.killpg(book(sh)[0]["pid"], signal.SIGTERM)
    text = sh.do("output", {"n": 1})[1]
    assert "：给关掉了，没跑完。" in text and not alive("sleep 7303") and book(sh)[1:] == [{"n": 1, "killed": True}], text


@pytest.mark.parametrize("command,code,codes", [("ls 没有这个 2>&1 | tail -5", 0, [1, 0]), ("yes | head -1", 0, [141, 0]), ("false | (exit 4)", 4, [1, 4]), ("ls 没有这个 | cat; exit 3", 3, [1, 0]), ("echo a | cat", 0, None), ("false", 1, None),
                                                ("exec echo a", 0, None), ("# 说明\necho a | grep b | cat", 0, [0, 1, 0])])
def test_every_piece_of_the_last_pipe(sh: Tool, command: str, code: int, codes: list | None) -> None:
    """退出码只是最后一段的：前面哪一段没成，也说出来；都成了的、只有一段的不说。"""
    text = run(sh, command)[1]
    assert text.startswith(f"做了：跑完了，退出码 {code}" + (f"（最后那条管道一段一段是 {'、'.join(map(str, codes))}" if codes else "。")), text
    assert book(sh)[1] == {"n": 1, "code": code} | ({"codes": codes} if codes else {}) and not list(sh.d.glob("*.codes"))


def test_the_tool_started_again(sh: Tool, home: Path, fakes: Fakes) -> None:  # noqa: F811
    """工具进程断了重起：命令接着往后数，前面跑完的查得到，没跑完的照实说收不到了。"""
    run(sh, "echo 第一次")
    run(sh, "sleep 4", wait=1)
    sh.p.kill()
    t = Tool(sh.d, home, ERRAND_BIN=str(fakes.bin))
    t.n = 9
    assert "第二次" in run(t, "echo 第二次")[1] and (sh.d / "run-1.log").read_text() == "第一次\n" and book(t)[-1] == {"n": 3, "code": 0}
    assert "：跑完了，退出码 0。从上次以后的输出：\n第一次" in t.do("output", {"n": 1})[1] and "不知道跑完了没有：工具中间断过一次" in t.do("output", {"n": 2})[1]
    t.close()


def test_sudo_asks_in_a_box(sh: Tool, fakes: Fakes) -> None:  # noqa: F811
    """sudo -A 叫的是弹框的小脚本：框里写着是哪一条命令要的，密码只从标准输出给 sudo。"""
    fakes.answers("开机密码")
    bad, text = run(sh, 'v=$("$SUDO_ASKPASS" "Password:"); [ "$v" = "ok开机密码" ] && echo 给了 ${#v}')
    assert not bad and "给了 6" in text and any('SUDO_ASKPASS" "Password:"' in x for x in fakes.boxes()), (text, fakes.boxes())


def test_nobody_answers_the_sudo_box(sh: Tool, fakes: Fakes) -> None:  # noqa: F811
    """两个框的脚本都读得懂（只编译，不弹）；开机密码那个没人理当取消，不给 sudo 一个空的再弹两次。"""
    run(sh, "true")
    line = (sh.d / "askpass.sh").read_text().split("\n")[1]
    secret = re.search("const BOX = `([^`]+)`", (Path(__file__).parent.parent / "errand/secret.mjs").read_text())[1]
    for text in ("\n".join(re.findall("-e '([^']*)'", line)), secret):
        subprocess.run(["/usr/bin/osacompile", "-o", sh.d / "box.scpt", "-e", text], check=True)
        assert text.split("\n")[1].strip() == "activate" and "giving up after 600" in text
    assert "if gave up of r then error number -128" in line


@pytest.mark.parametrize("his", [{"https_proxy": "http://127.0.0.1:7890", "HTTP_PROXY": "http://127.0.0.1:7890", "NO_PROXY": "a.example.com, b", "all_proxy": ""}, {}], ids=["开着代理", "没有代理"])
def test_his_own_environment(tmp_path: Path, fakes: Fakes, his: dict, monkeypatch) -> None:  # noqa: F811
    """./do 自己不走代理、建的文件只给他自己看；他叫跑的命令用他平时的：代理、NO_PROXY、umask、PATH 都是进来时的样子，./do 自己的变量不带。"""
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(k, raising=False)
        monkeypatch.delenv(k.lower(), raising=False)
    go = "import('./shell.mjs').then((m) => m.run({ command: 'umask; env' }, { signal: new AbortController().signal, began() {} })).then((r) => require('fs').copyFileSync(r.did.log, process.env.ERRAND_RUN + '/env.txt'))"
    copied(tmp_path / "do", f'echo "$NO_PROXY|$https_proxy|$(umask)" > "$ERRAND_RUN/do.txt"; {NODE} -e "{go}" || exit 9')
    model = fake_model(monkeypatch)
    p = start(tmp_path / "do", "试一下", ERRAND_BIN=str(fakes.bin), **his)
    assert p.communicate(timeout=60)[1] == "" and p.returncode == 0
    model.shutdown()
    d = next((tmp_path / "do/data/errand").iterdir())
    mask, *lines = (d / "env.txt").read_text().split("\n")
    env = dict(x.split("=", 1) for x in lines if "=" in x)
    assert (d / "do.txt").read_text() == "*||0077\n" and mask == "022"
    assert {k: v for k, v in env.items() if "proxy" in k.lower()} == his and env["PATH"].startswith(f"{tmp_path / 'do'}:") and not [k for k in env if k.startswith("ERRAND_") or k in ("CLI_TITLE", "QWEN_RUNTIME_DIR")]


def test_stopped_before_it_started(sh: Tool, fakes: Fakes) -> None:  # noqa: F811
    """还在问钥匙串（认密码）的时候他按了停：说没做，后来也真的没跑。"""
    slow = fakes.bin / "security"
    slow.write_text(slow.read_text().replace("import ", "import time; time.sleep(2)\nimport ", 1))
    sh.send(7, "run", sh.gate("run", {"command": f"touch {sh.d}/ran", "why": "试一下"}))
    time.sleep(1)
    sh.stop(7)
    time.sleep(3)
    assert not (sh.d / "ran").exists() and "hand" not in sh.marks()


WIFI = """#!/bin/sh
case "$*" in
*" -wa Home"*|*"-s Home -w") echo 一回 >> "%s"; printf '%%s\\n' '%s';;
*" -ga Home"*) echo 一回 >> "%s"; echo 'keychain: "x"'; echo 'password: "%s"' >&2;;
*missing*) echo "security: not found" >&2; exit 44;;
*-swg*) echo "一条叫 wg 的，没有密码";;
*) exec "%s" "$@";;
esac
"""
AWAY, FIND = 'Light "house\\42 %s', "find-generic-password"
SAID = f'password: "{AWAY}"\n'


@pytest.mark.parametrize("command,code,shown,kept", [
    (f"security {FIND} -wa Home", 0, f"{AWAY}\n", True), (f"echo Home; /usr/bin/security {FIND} -s Home -w; echo $?", 0, f"Home\n{AWAY}\n0\n", True), (f'echo "Wi-Fi：$(security {FIND} -wa Home)"', 0, f"Wi-Fi：{AWAY}\n", True),
    (f"security {FIND} -wa Home > wifi.txt; cat wifi.txt", 0, f"{AWAY}\n", True), (f"security {FIND} -wa Home | cut -c1-5", 0, "Light\n", True), (f"sudo -A security {FIND} -wa Home", 0, f"{AWAY}\n", True), (f"set -e; security {FIND} -wa Home; echo 好", 0, f"{AWAY}\n好\n", True),
    (f"security {FIND} -ga Home; echo $?", 0, f'keychain: "x"\n{SAID}0\n', True), (f"security {FIND} -ga Home 2>&1 | grep ^pass", 0, SAID, True), (f"security {FIND} -ga Home 2>/dev/null", 0, 'keychain: "x"\n', True),
    (f"security {FIND} -wa missing", 44, "security: not found\n", False), (f"security {FIND} -ga missing", 44, "security: not found\n", False), (f"security {FIND} -swg", 0, "一条叫 wg 的，没有密码\n", False), ("sudo -A echo 好", 0, "好\n", False),
    ("security() { echo 我的 $1 }; security 甲; function sudo { echo 也是 }; sudo ls", 0, "我的 甲\n也是\n", False), ("alias security='echo 别名' sudo='echo 别的'; eval 'security 甲; sudo 乙'", 0, "别名 甲\n别的 乙\n", False), ("echo a\n没有这条命令", 127, "a\nzsh:2: command not found: 没有这条命令\n", False)])
def test_a_password_printed_from_the_keychain(sh: Tool, home: Path, fakes: Fakes, command: str, code: int, shown: str, kept: bool) -> None:  # noqa: F811
    """他叫看家里 Wi-Fi 的密码：给模型看的、退出码、报错的行号都和平常一样，只问钥匙串一回；密码另记一份给关卡抹，夹在别的字里打出来的、存进文件的也记得到。他自己定义了 security、sudo 的照他的。"""
    times = fakes.d / "times"
    (fakes.bin / "security").rename(fakes.bin / "real")
    (fakes.bin / "security").write_text(WIFI % (times, AWAY, times, AWAY, fakes.bin / "real"))
    (fakes.bin / "sudo").write_text('#!/bin/sh\nshift\nexec "$@"\n')
    for name in ("security", "sudo"):
        (fakes.bin / name).chmod(0o755)
    text = run(sh, f"PATH={fakes.bin}:$PATH; cd {home}; {command}")[1]
    assert text.startswith(f"做了：跑完了，退出码 {code}。") and text.endswith(f"。输出：\n{shown}"), text
    assert [r["value"] for r in sh.rows("printed.jsonl")] == [AWAY] * kept and (times.read_text() if times.exists() else "") == "一回\n" * kept
    ask = f"import gate; print(gate.covered({AWAY!r}, gate.masks()))"
    masked = subprocess.run([sys.executable, "-c", ask], cwd=ERRAND, env={**os.environ, "ERRAND_RUN": str(sh.d), "ERRAND_BIN": str(fakes.bin)}, capture_output=True, text=True)
    assert masked.stdout == ("〔密码〕" if kept else AWAY) + "\n", masked.stderr
    if kept:
        assert (sh.d / "printed.jsonl").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("command", ["nohup sleep 7331 >/dev/null 2>&1 &", "(sleep 7331 >/dev/null 2>&1 &); echo ok"])
def test_a_service_left_in_the_background(sh: Tool, command: str) -> None:
    """它起了一个服务留着：这条命令马上就算跑完了；退出 ./do，服务还在。"""
    run(sh, "true")
    run(sh, command)
    did = sh.did()
    assert (did["exit"], did["running"]) == (0, False) and did["ms"] < 1500 and "：跑完了，退出码 0。" in sh.do("output", {"n": 2})[1]
    sh.close()
    try:
        assert alive("sleep 7331")
    finally:
        subprocess.run(["/usr/bin/pkill", "-f", "sleep 7331"])
