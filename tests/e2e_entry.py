"""秘书 App 联调用的入口：真的入口代码（local_helper/secretary/server.py），单独的库，假的本地模型和云端。资料全是编的。

  python tests/e2e_entry.py                         起：清空并重建库 local_helper_e2e，起假本地模型（8095）、假云端（8094）、
                                                    入口（8092），打出一行配对文字；Ctrl-C 停
  python tests/e2e_entry.py --no-cloud              同上，但不配云端的 key：每一轮只在本机答（没有外部地址、没有 key 的 Mac 就是这样）
  python tests/e2e_entry.py pair                    再要一行配对文字（配对码 15 分钟、一次性）
  python tests/e2e_entry.py devices | revoke dev_…  其余照 local-helper secretary …，都指向联调库

让四种主动消息一分钟之内出来（另开一个终端；入口一直开着）：
  1. 提醒到点（reason reminder）：
       python tests/e2e_entry.py remind --in 10s 交房租              10 秒后发在“秘书”对话；-c 对话编号 就发在那个对话
     或者在 App 里说“10 分钟后提醒我交房租”，再用 due 提醒编号 把它改成马上到点。
  2. 跟进到点（reason followup）：在 App 里说“明天下午面试，有点紧张”，秘书记下一条跟进
     （提醒列表里 origin 是 inferred，文字“面试怎么样了”），然后：
       python tests/e2e_entry.py due                    把最新一条秘书记下的跟进改成马上到点，打出它的编号
                                                        （due 提醒编号：改指定的那条，明说的提醒也行）
       python tests/e2e_entry.py beat                   让入口马上跑一次心跳：跟进到点了，发一条消息
  3. 看清单发现了事（reason heartbeat）：
       python tests/e2e_entry.py check 每小时：快递到了没有    往联调用的检查清单里加一条（演示条目，假模型说“快递到了”）
       python tests/e2e_entry.py beat
  4. 后台出问题（reason job_failed）：
       python tests/e2e_entry.py check --bad            往清单里加一行认不出的
       python tests/e2e_entry.py beat                   清单写错了：在“秘书”对话里报一条 job_failed
       python tests/e2e_entry.py check --reset          清单改回只有说明的样子；再 beat，那一条变成好了的
  5. 重复的提醒：
       python tests/e2e_entry.py remind --in 20s --repeat 30s 喝水
                                                        20 秒后第一次，之后每 30 秒一次（--repeat 还能写 daily、weekdays、
                                                        weekly、monthly、10m、2h、2d、1w；--until 2026-12-20T23:59 到时停）
     App 里看：提醒列表只有一行，repeat.text 是“每 30 秒”，due_ms 是下一次；每次到点来一条 reason reminder 的消息。
       secretary-cli reminder 提醒编号 done             标完成：只管已经到点的这一次，下一次照常来
       secretary-cli reminder 提醒编号 cancel           取消：整条取消，以后都不再来
     也可以在 App 里说“每天早上 8 点提醒我吃药”“工作日 18 点提醒我打卡”“这周每天晚上 10 点提醒我背单词”；
     “每天早晚8点提醒我量血压”建两条（每天 08:00、每天 20:00）。
     跳过下一次（App 上单独的按钮）：PATCH /v1/reminders/{id} 带 {"skip":"next","due_ms":界面上看到的那一次}；再点一次“完成”不会跳过（见 docs/秘书接口.md 3.4）。
替你定的事（docs/秘书后台.md「它会替你定哪些事」，App 的“它替你定的”页、提醒和主动消息下的“为什么”）：
  python tests/e2e_entry.py decisions               在“秘书”对话里写几条编的提醒和它们的决定记录，每种一条以上：明说的
                                                    （时间照说的、没说几点补 9:00）、口述备忘里听出来的、秘书自己记下的跟进、
                                                    没说清时间先问、备忘里的时刻已过、压住没说（时段、名额）、悄悄标完成。
                                                    口述备忘是编的（没有录音，erase-memo 删不到）。名额压住的那条已经到点，
                                                    下一次 beat 会发出来，消息下的“为什么”里看得到压住的那条
  看清单的两种走真的心跳：check 每小时：快递到了没有 → beat（说了，“告诉了你”）→ 再 beat（没什么要说，列表里按天合成一条）
手机采集（docs/秘书接口.md 第 3.6 节，App 经加密层 POST /v1/batches 送来）：
  python tests/e2e_entry.py collected               联调库里收到了什么：按来源、种类数条数；再把时间序列、事件（邮件的、
                                                    日历的）、口述备忘的文字、检索这几个投影器跑到最新，打出各投影出多少。
                                                    日历进事件，锻炼、到访不进；删掉的（gone）时间序列里的点清掉。
                                                    还打出收到的文件（个数、总字节数、传到一半的、传完还没有记录引用的）
                                                    和口述备忘的条数。传到一半一天没下文的、传完一天没有记录引用的，
                                                    入口每小时清一次（起的时候也清）。
                                                    口述备忘用真的模型（data/models，docs/语音转文字.md）当场转成文字，
                                                    转完再跑一遍检索、向量（本机 Ollama）；打出转了几条、没转成几条、每条的秒数、段数、字数、用时。
                                                    转好的备忘用下方的合成台词回放；不做自由口述识别。
                                                    手机取文字：POST /v1/memos（3.8）
彻底删除（docs/删除.md；App 看同步后本机那一份没了、往已删的对话里发消息回 410 erased，见 docs/秘书接口.md 3.2、3.5）：
  python tests/e2e_entry.py erase                   列出联调库里的对话：编号、建的时间、几轮（不打标题）
  python tests/e2e_entry.py erase 对话编号          彻底删这个对话：走真的删除代码（和 local-helper erase conversation --id
                                                    … --execute 一样），只对联调库。打出删了几条。之后 App 同步会收到一条
                                                    type 是 erased 的条目；“秘书”对话的编号是 inbox
  python tests/e2e_entry.py erase-memo 备忘编号     彻底删一条口述备忘（按它开始录的那一刻删一个 1 毫秒的窗，来源
                                                    iphone:voice）：从它筛出来的提醒、跟进、“记下了什么”一起删；
                                                    同步的 erased 里 memos 有它，POST /v1/memos 回 erased

  - beat 不看时段；跟进和清单的消息合起来每天最多 3 条（名额满了 beat 会打出来）；清单写错了（job_failed）
    没改好以前只报一次。
    要从头再来：Ctrl-C 后重新起（库和临时目录都重建）。
  - 消息都从同步里出来（GET /v1/sync），iPhone 收推送要配 APNs（联调入口没配，不发推送）。

- 钥匙、文件库、日记、词典都在 $TMPDIR/local-helper-e2e/，每次起时重建。词典是编的。
- 向量模型用本机的 Ollama：只从 .env 里读 LOCAL_HELPER_EMBED_URL、LOCAL_HELPER_EMBED_MODEL 两行。
- 配对文字里的 url 和 local 都是 http://127.0.0.1:8092/lh。
- Mac 版 App 配对连的套接字在 ~/Library/Application Support/bid.smarttally.secretary.test/pair.sock：测试构建的那份 App
  （`make -C app mac` 编的，bundle id 就是这个）找到的就是这个入口，编出来叫 local-helper-test.app：里面全是编的，
  屏幕记录的搬运器照这个名字丢掉它的窗口。`-LHPair YES` 启动它就自己配上，不问通知的权限；`open -g -j` 起不露窗口。
- 假本地模型使用结构化演示台词。逐字输入前面的提醒、跟进，或以下几组，每句一轮。
  时间由演示夹具给出，改动使用真实交付的唯一目标编号和版本。重复目标不代选。未列入的输入走模拟问答。
  「明天提醒我交房租」→「交房租那个不用了，因为已经交了」
  「后天提醒我交水费」→「交水费那个改到后天 10 点，因为 9 点在开会」或「交水费那个改成交电费」
  「我妈叫林晓雨」「我对花生过敏」「以后没说几点的提醒都定在上午 10 点」。只记了一条时「不是这个意思」撤销它。
  「蓝湖诊所几点开门，白鹭呢，Raycast 呢」演示名字判断。「我的降压药该什么时候吃」演示隐私询问。
  口述备忘示例「明天下午三点去看牙」。跟进示例「明天下午面试，有点紧张」。
- 假云端：OpenAI 格式的流式接口，把发来的问题里的代号写进一段编好的回答，每 0.15 秒吐 5 个字；
  问题里有“慢”字就每 0.8 秒吐一段（测断线、停止）。假本地模型只在本机答的那一步也这样吐。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import basalt
from decision_fixture import call, packet, terminal
from privacy_decision import LOCAL as LOCAL_ONLY, ORDINARY
from private import private

DSN = "postgresql://local_helper_test:local_helper_test@127.0.0.1:5432/local_helper_e2e"
ENTRY, CLOUD, LOCAL = 8092, 8094, 8095
URL = f"http://127.0.0.1:{ENTRY}/lh"
DICTIONARY = """# 词典（联调用，全是编的）

## 你

- 测试用户

## 人物

- 林晓雨 | Lin Xiaoyu
- 周明

## 公司

- 青石科技
"""
NAMES = [("林晓雨", "人物"), ("Lin Xiaoyu", "人物"), ("周明", "人物"), ("青石科技", "公司"), ("杭州", "地点"),
         ("蓝湖诊所", "机构"), ("白鹭", "项目"), ("Raycast", "其他")]           # 后三个不在词典里：给“哪些名字是隐私”用


def embed_settings() -> dict[str, str]:
    """.env 里只读向量模型的两行。"""
    out = {}
    config = testdb.home() / ".env"
    if not config.exists():
        return out
    for line in config.read_text().splitlines():
        key, _, value = line.partition("=")
        if key.strip() in ("LOCAL_HELPER_EMBED_URL", "LOCAL_HELPER_EMBED_MODEL"):
            out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def env() -> dict[str, str]:
    """入口和 local-helper secretary … 都从这些环境变量读设置。"""
    return {
        **embed_settings(),
        "LOCAL_HELPER_DSN": DSN,
        "LOCAL_HELPER_BLOB_DIR": str(TMP / "archive"),
        "LOCAL_HELPER_DIARY_DIR": str(TMP / "总结"),
        "LOCAL_HELPER_DICTIONARY": str(TMP / "词典.md"),
        "LOCAL_HELPER_CHECKLIST": str(TMP / "检查清单.md"),
        "LOCAL_HELPER_ABOUT_ME": str(TMP / "关于我.md"),
        "LOCAL_HELPER_HABITS": str(TMP / "我的习惯.md"),
        "LOCAL_HELPER_SECRETARY_DIR": str(TMP / "secretary"),
        "LOCAL_HELPER_ERRAND_DIR": str(TMP / "errand"),
        "LOCAL_HELPER_ERASE_RULES": str(TMP / "删除规则.md"),
        "LOCAL_HELPER_MODELS_DIR": str(testdb.ROOT / "data" / "models"),
        "LOCAL_HELPER_SECRETARY_URL": URL,
        "LOCAL_HELPER_SECRETARY_LOCAL_URL": URL,
        "LOCAL_HELPER_PAIR_SOCKET": str(PAIR_SOCKET),
        "LOCAL_HELPER_VISION_URL": f"http://127.0.0.1:{LOCAL}/v1",
        "LOCAL_HELPER_MODEL_CHOICE": str(TMP / "model-choice.json"),
        "LOCAL_HELPER_CLOUD_URL": f"http://127.0.0.1:{CLOUD}/v1",
        "LOCAL_HELPER_CLOUD_MODEL": "fake-cloud",
        "LOCAL_HELPER_CLOUD_KEY": "fake-key-not-real",
    }


# ───────────── 库和临时目录 ─────────────

def reset() -> None:
    testdb.create(DSN)
    testdb.reset(DSN)
    migrate(DSN)
    testdb.approve(DSN, f"http://127.0.0.1:{LOCAL}/v1", f"http://127.0.0.1:{CLOUD}/v1")
    shutil.rmtree(TMP, ignore_errors=True)
    for d in ("archive", "总结"):
        (TMP / d).mkdir(parents=True)
    (TMP / "secretary").mkdir(mode=0o700)          # 目录已有：入口不跑 tmutil（一次要好几秒）
    (TMP / "词典.md").write_text(DICTIONARY)
    (TMP / "model-choice.json").write_text('{"model": "fake-local"}')      # 没有这个文件就照主目录的 .env，那是真的型号


def pair_line() -> str:
    s = Settings.from_env()
    pool = make_pool(s.dsn, max_size=1)
    try:
        return pairing.invite(pool, s, Keys(s.secretary_dir))
    finally:
        pool.close()


# ───────────── 假的本地模型（8095）─────────────

def at_hour(start: datetime, days: int, hour: int) -> datetime:
    return (start + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)


def schedule(at: datetime, repeat=None, until=None) -> dict:
    return dict(at=at.isoformat(), zone=at.tzinfo.key, repeat=repeat, until=until and until.isoformat())


def replay(view: dict) -> dict:
    """Exact sample turns only. The signed host still checks permission, version and actual receipts."""
    steps = view["steps"]
    if steps:
        if steps[-1]["name"] == "changes.apply" or steps[-1]["state"] == "failed":
            return terminal("finish")
        if steps[-1]["name"] != "catalog.read":
            return call("history.explain", {}) if steps[-1]["name"] == "personal.search" else terminal()

    now = datetime.fromisoformat(view["now"]).astimezone(ZoneInfo(view["zone"]))
    sample = view["user"]
    singles = {
        "10 分钟后提醒我交房租": ("交房租", now + timedelta(minutes=10)),
        "明天提醒我交房租": ("交房租", at_hour(now, 1, 9)),
        "后天提醒我交水费": ("交水费", at_hour(now, 2, 9)),
    }
    weekly_end = at_hour(now, 6 - now.weekday(), 23).replace(minute=59)
    series = {
        "每天早上 8 点提醒我吃药": ("吃药", (8,), "daily", None),
        "工作日 18 点提醒我打卡": ("打卡", (18,), "weekdays", None),
        "这周每天晚上 10 点提醒我背单词": ("背单词", (22,), "daily", weekly_end),
        "每天早晚8点提醒我量血压": ("量血压", (8, 20), "daily", None),
    }
    facts = {
        "我妈叫林晓雨": dict(kind="fact", line="妈妈叫林晓雨", section="家人和朋友",
                         values=[dict(value="林晓雨", type="人物", who="妈妈")]),
        "我对花生过敏": dict(kind="fact", line="对花生过敏", section="健康", values=[]),
        "以后没说几点的提醒都定在上午 10 点": dict(kind="habit", line="没说几点的提醒都定在上午 10 点",
                                            values=[], rule={"kind": "time", "at": "10:00"}),
    }
    edits = {
        "交房租那个不用了，因为已经交了": ("交房租", dict(tool="cancel")),
        "交水费那个改到后天 10 点，因为 9 点在开会": ("交水费", dict(tool="move", scope="every",
                                                     schedule=schedule(at_hour(now, 2, 10)))),
        "交水费那个改成交电费": ("交水费", dict(tool="rename", text="交电费")),
        "不是这个意思": (None, dict(tool="forget")),
    }
    if sample in singles:
        text, first = singles[sample]
        actions = [dict(tool="remind", text=text, schedule=schedule(first))]
    elif sample in series:
        text, hours, repeat, end = series[sample]
        actions = []
        for hour in hours:
            first = at_hour(now, 0, hour)
            while first <= now or (repeat == "weekdays" and first.weekday() >= 5):
                first += timedelta(days=1)
            if end and first > end:
                return terminal("question", text="本周的演示时刻已过。需要改到下周吗？")
            actions.append(dict(tool="remind", text=text, schedule=schedule(first, repeat, end)))
    elif sample in facts:
        actions = [dict(tool="remember", replaces=None, version=None, starts=None, ends=None, **facts[sample])]
    elif sample in edits:
        name, change = edits[sample]
        if not steps:
            return call("catalog.read", dict(resource="memory" if name is None else "reminders", contains=name))
        rows = [x for x in view["page"]["items"] if name is None or x["text"] == name]
        if len(rows) != 1 or view["page"]["next"]:
            return terminal("question", text="演示需要一条可操作的记录。请在列表里选择。")
        actions = [dict(change, target=rows[0]["id"], version=rows[0]["version"])]
    else:
        return call("personal.search", {"keywords": [], "from": None, "to": None, "delivery": "answer"})
    return call("changes.apply", {"actions": actions})


def background(view: dict, kind: str) -> dict:
    zone = ZoneInfo(view["zone"])
    items = []
    for i, segment in enumerate(view["segments"]):
        if kind == "followups" and segment["text"] == "明天下午面试，有点紧张":
            now = datetime.fromisoformat(view["now"]).astimezone(zone)
            items.append(dict(segment=i, what="面试怎么样了", when=at_hour(now, 2, 9).isoformat()))
        if kind == "reminders" and segment["text"] == "明天下午三点去看牙":
            start = datetime.fromisoformat(segment["at"]).astimezone(zone)
            items.append(dict(segment=i, origin="heard", text="去看牙", schedule=schedule(at_hour(start, 1, 15))))
    return {kind: items}


def cut(text: str) -> list[str]:
    return [text[i:i + 5] for i in range(0, len(text), 5)]


def stream(h: BaseHTTPRequestHandler, pieces: list[str], pace: float, usage: dict) -> None:
    """OpenAI 格式的流式回答，每隔 pace 秒一块；入口停止了这一轮、断开了就停下。"""
    def event(obj: dict) -> None:
        h.wfile.write(f"data: {json.dumps(obj, ensure_ascii=False)}\n\n".encode())
        h.wfile.flush()
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream")
    h.end_headers()
    try:
        for p in pieces:
            event({"choices": [{"index": 0, "delta": {"content": p}}]})
            time.sleep(pace)
        event({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        event({"choices": [], "usage": usage})
        h.wfile.write(b"data: [DONE]\n\n")
    except (BrokenPipeError, ConnectionResetError):
        pass


def fake_answer(prompt: str, form: dict) -> dict:
    """Replay default-profile responses against the actual request schema."""
    if "action" in form and "name" in form:
        return replay(packet(prompt)["input"])
    if "actions" in form:
        return {"actions": []}
    for key in ("reminders", "followups"):
        if key in form:
            return background(packet(prompt)["input"], key)
    if "topics" in form:
        source = prompt.split("<<<\n", 1)[1].split("\n>>>", 1)[0]
        return LOCAL_ONLY if source == "就咱俩晓得" else ORDINARY
    if "publish" in form:
        return {"publish": True}
    if "keywords" in form:
        return {"keywords": [], "from": None, "to": None}
    if "words" in form:
        return {"words": []}
    if "done" in form:
        return {"done": False, "message": "上次你说的面试怎么样了？", "alert": "面试怎么样了"}
    if "tell" in form:
        item = prompt.split("「", 1)[1].split("」", 1)[0]
        said = prompt.split("这件事以前发给他的消息", 1)[1]
        tell = item == "快递到了没有" and "快递到驿站了" not in said
        return {"tell": tell, "message": "快递到驿站了，取件码 8-3-1022。" if tell else "",
                "alert": "快递到了" if tell else ""}
    if "is" in form:
        return {"is": "没问这些", "n": []}
    if "about" in form:
        return {"kind": "pattern", "about": None, "same": [], "until": None, "on": None, "but": None}
    if "names" in form:
        return {"names": []}
    if "told" in form:
        told, text = [x.split("\n>>>", 1)[0] for x in prompt.split("<<<\n")[1:]]
        rows = (line.split("：", 1) for line in told.splitlines())
        return {"told": [n for n, x in rows if x in text or any(x[i:i + 4] in text for i in range(len(x) - 3))]}
    if "points" in form:
        question = prompt.split("他这次的问题：\n<<<\n", 1)[1].split("\n>>>", 1)[0]
        return {k: v for k, v in dict(points=[], open=[], list=[], other=False,
                                      answer=f"（模拟本机回答）你的问题是「{question}」。").items() if k in form}
    if "verdict" in form:
        if "what" not in form:
            return {"kind": "项目", "verdict": "隐私"}
        name = re.search(r"「(.+?)」", prompt).group(1)
        kind, verdict = {"白鹭": ("项目", "隐私"), "Raycast": ("软件", "公开")}.get(name, ("机构", "拿不准"))
        return {"what": "编的理由", "kind": kind, "verdict": verdict}
    if "tied" in form:
        return {"what": "大家都用的", "open": "知道", "tied": False}
    if "know" in form:
        return {"what": "大家都用的", "know": "知道"}
    if "level" in form:
        return {"what": "软件", "level": "不是地方"}
    if "use" in form:
        return {"what": "编的理由", "use": "看不出"}
    if "lines" in form:
        from local_helper.secretary import rules, standing

        body = prompt.split("<<<\n", 1)[1].split("\n>>>", 1)[0]
        extra = {"rule": rules.NONE, "terms": standing.NONE} if "- terms" in prompt else {}
        return {"lines": [{"id": x.split("：", 1)[0], "values": [], **extra} for x in body.splitlines()]}
    if "materials" in form:
        question = prompt.split("他这次的问题：\n<<<\n", 1)[1].split("\n>>>", 1)[0]
        ans = {"materials": [], "question": question,
               "entities": [{"text": n, "type": t} for n, t in NAMES if n in question]}
        if "facts" in form:
            ans["facts"] = []
        return ans
    if form and all(n.isdecimal() for n in form):
        if next(iter(form.values()))["type"] == "array":
            return private({"血压|降压药|体检": "健康", "工资|存款": "钱", "签证": "身份和居留"})(prompt)
        return {n: "平常的词" for n in form}
    raise ValueError("未配置的联调响应格式")


class Local(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/v1/status":
            self.reply(basalt.status("fake-local"))
        elif self.path == "/v1/models":
            models = basalt.listing("fake-local", "fake-local")
            self.reply({"data": [x for x in models["data"] if x["id"] == "fake-local"]})
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/tokenize":
            return self.reply({"tokens": list(range(len(body["content"])))})
        prompt = body["messages"][-1]["content"][-1]["text"]
        ans = ({"answer": "1"} if body["max_tokens"] == 1 else
               fake_answer(prompt, body["response_format"]["json_schema"]["schema"]["properties"]))
        text, usage = json.dumps(ans, ensure_ascii=False), {"prompt_tokens": len(prompt), "completion_tokens": 40}
        if '"answer": "' in text:                                    # 只在本机答：回答以前的几项一块给，回答和云端一样慢慢写
            head, tail = text.split('"answer": "', 1)
            stream(self, [head + '"answer": "', *cut(tail)], 0.8 if "慢" in prompt else 0.15, usage)
        else:
            stream(self, [text], 0, usage)

    def reply(self, obj: dict) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:
        pass


# ───────────── 假的云端（8094）─────────────

class Cloud(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        question = body["messages"][-1]["content"]
        codes = re.findall(r"<[^<>\s]{1,8}?[0-9]+>", question)
        person = next((c for c in codes if c.startswith("<人物")), "你的同事")
        company = next((c for c in codes if c.startswith("<公司")), "公司")
        answer = (f"我查了你最近几天的记录：\n\n- **周三下午**你和{person}开过一次会，讨论{company}第二季度的预算。\n"
                  f"- 会后你在改《预算表 v3》，最后一次保存是 **16:42**。\n\n要我把这几件事整理成提醒吗？")
        stream(self, cut(answer), 0.8 if "慢" in question else 0.15,        # 代号会被切开：入口要等到 > 再整体换回
               {"prompt_tokens": len(json.dumps(body)), "completion_tokens": len(answer)})

    def log_message(self, *args) -> None:
        pass


# ───────────── 起 ─────────────

def serve() -> None:
    import logging

    import plists
    import uvicorn

    from local_helper.secretary.server import Entrance

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    reset()
    for port, handler in ((LOCAL, Local), (CLOUD, Cloud)):
        server = ThreadingHTTPServer(("127.0.0.1", port), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    app = Entrance(Settings.from_env())
    server = uvicorn.Server(plists.config("secretary", app, port=ENTRY, log_level="warning"))

    def announce() -> None:
        while not server.started:
            time.sleep(0.05)
        print(f"联调入口起来了：{URL}（库 local_helper_e2e，临时目录 {TMP}）")
        print("配对文字：")
        print(pair_line(), flush=True)
    threading.Thread(target=announce, daemon=True).start()
    server.run()


def due(rid: str | None) -> None:
    """一条还没发、还没完成的提醒改成马上到点（照入口改提醒的做法写一个新版本）。不给编号：最新一条秘书记下的跟进。"""
    from local_helper.blobstore import BlobStore
    from local_helper.secretary import REMINDER, SERVER, ledger

    s = Settings.from_env()
    pool = make_pool(s.dsn, max_size=1)
    try:
        with pool.connection() as conn:
            row = conn.execute("SELECT reminder_id FROM chat_reminders WHERE status = 'active' AND fired_ms IS NULL"
                               " AND (reminder_id = %s OR (%s::text IS NULL AND origin = 'inferred'))"
                               " ORDER BY record_seq DESC LIMIT 1", (rid, rid)).fetchone()
            if row is None:
                print("没有这样的提醒（还没发、还没完成的）：先在 App 里说“明天下午面试，有点紧张”，秘书会记下一条跟进")
                sys.exit(1)
            p, t = ledger.head(conn, REMINDER, row["reminder_id"])["payload"], ledger.now_ms()
            ledger.append(conn, BlobStore(s.blob_dir), SERVER, [ledger.record(REMINDER, p["reminder_id"], {**p, "due_ms": t}, t)],
                          s.max_batch_bytes)
    finally:
        pool.close()
    print(f"提醒 {p['reminder_id']}（{p['origin']}）「{p['text']}」改成马上到点。"
          + ("跟进要等心跳：python tests/e2e_entry.py beat" if p["origin"] == "inferred" else "明说的提醒入口马上就发"))


def check(arg: str) -> None:
    """改联调用的检查清单：加一条、加一行认不出的（--bad）、改回只有说明（--reset）。"""
    from local_helper.secretary.checklist import TEMPLATE

    path = TMP / "检查清单.md"
    if arg == "--reset" or not path.exists():
        path.write_text(TEMPLATE)
    if arg == "--bad":
        path.write_text(path.read_text() + "这一行认不出\n")
    elif arg != "--reset":
        path.write_text(path.read_text() + f"- {arg}\n")
    print(f"清单 {path}：\n" + path.read_text().split("## 清单\n", 1)[1].strip())


def collected() -> None:
    """联调库里手机送来的（来源 iphone:…）：每个来源、种类几条记录（几个编号、几个版本、几条删掉的）；
    时间序列、事件、口述备忘的文字、检索、向量里各投影出多少。只跑这几个投影器（联调入口自己只跑 chat）；
    向量用本机的 Ollama（.env 里的两行），不接看图模型。
    口述备忘：等着转的当场用真模型转完（一条一个子进程，和常驻的后台活一样），再跑一遍检索、向量，让转出的文字进去。
    只打条数：App 装在真手机上时送来的是真的日历、健康数据、录音。"""
    from local_helper.blobstore import BlobStore
    from local_helper.embedder import make_embedder
    from local_helper.projections import Ctx, run_all
    from local_helper.projections.registry import REGISTRY
    from local_helper.projections.voice import VoiceWorker

    s = Settings.from_env()
    pool = make_pool(s.dsn, max_size=2)
    try:
        ctx = Ctx(blobs=BlobStore(s.blob_dir), embedder=make_embedder(s), models=Path(s.models_dir),
                  dictionary=Path(s.dictionary))
        names = ("timeseries", "events_jsonld", "events_calendar", "voice_transcripts", "search", "vectors")
        run_all(pool, ctx, [p for p in REGISTRY if p.name in names])
        worker = VoiceWorker(pool, ctx, next(p for p in REGISTRY if p.name == "voice_transcripts"))
        while worker.step() == 0:       # 0：转了一条，还可能有；没有要转的返回等多久
            pass
        run_all(pool, ctx, [p for p in REGISTRY if p.name in ("search", "vectors")])
        with pool.connection() as conn:
            def show(title: str, sql: str) -> None:
                rows = conn.execute(sql).fetchall()
                print(title)
                for r in rows:
                    print("  " + "  ".join(str(v) for v in r.values()))
                if not rows:
                    print("  （没有）")
            show("总账（来源、种类、编号数、版本数、删掉的）：",
                 "SELECT source_id, kind, count(DISTINCT ext_id) AS ids, count(*) AS versions, count(*) FILTER (WHERE gone)"
                 " AS gone FROM records WHERE source_id LIKE 'iphone:%' GROUP BY 1, 2 ORDER BY 1, 2")
            show("时间序列（序列、点数）：", "SELECT series, count(*) FROM ts_points WHERE source_id LIKE 'iphone:%'"
                 " GROUP BY 1 ORDER BY 1")
            show("事件（种类、条数、有参与人的）：", "SELECT type, count(*) AS n, count(*) FILTER (WHERE data ? 'attendees')"
                 " AS with_attendees FROM events WHERE source_id LIKE 'iphone:%' GROUP BY 1 ORDER BY 1")
            show("检索（种类、记录数）：", "SELECT kind, count(DISTINCT ext_id) FROM search_docs WHERE source_id LIKE 'iphone:%'"
                 " GROUP BY 1 ORDER BY 1")
            show("向量（种类、记录数、块数）：", "SELECT kind, count(DISTINCT ext_id), count(*) FROM chunks WHERE source_id LIKE 'iphone:%'"
                 " GROUP BY 1 ORDER BY 1")
            show("文件（记录引用的：个数、总字节数；传到一半的：个数、已收字节数；传完还没有记录引用的：个数）：",
                 "SELECT (SELECT count(DISTINCT b.sha256) FROM blobs b JOIN record_blobs rb ON rb.sha256 = b.sha256"
                 "  JOIN records r ON r.seq = rb.record_seq WHERE r.source_id LIKE 'iphone:%') AS files,"
                 " (SELECT coalesce(sum(byte_size), 0) FROM blobs b WHERE b.sha256 IN (SELECT rb.sha256 FROM record_blobs rb"
                 "  JOIN records r ON r.seq = rb.record_seq WHERE r.source_id LIKE 'iphone:%')) AS bytes,"
                 " (SELECT count(*) FROM uploads) AS partial, (SELECT coalesce(sum(received), 0) FROM uploads) AS received,"
                 " (SELECT count(*) FROM uploaded) AS unreferenced")
            show("口述备忘（条数、带文字的、删掉的）：",
                 "SELECT count(DISTINCT ext_id) AS memos, count(DISTINCT ext_id) FILTER (WHERE payload ? 'transcript')"
                 " AS with_text, count(*) FILTER (WHERE gone) AS gone FROM records WHERE kind = 'voice.memo'")
            show("Mac 上转的文字（几条、转完的、没转成的、还等着的）：",
                 "SELECT count(*) AS memos, count(text) AS transcribed, count(error) AS failed,"
                 " count(*) FILTER (WHERE transcribed_at IS NULL) AS waiting FROM voice_transcripts")
            show("  每条（编号、记录、录音秒数、段数、字数（不算换行）、用时毫秒、没转成）：",
                 "SELECT ext_id, record_seq, round(audio_s::numeric, 1) AS audio_s, jsonb_array_length(segments) AS segments,"
                 " char_length(replace(text, E'\\n', '')) AS chars, took_ms, error IS NOT NULL AS failed"
                 " FROM voice_transcripts ORDER BY t_event")
            show("口述备忘筛出来的（筛过几条；建的提醒：明说的、听出来的；跟进；“记下了什么”几条）：",
                 "SELECT (SELECT count(*) FROM memo_screens) AS screened,"
                 " (SELECT count(*) FROM chat_reminders WHERE record_seq IN (SELECT seq FROM records WHERE payload ? 'memo')"
                 "  AND origin = 'asked') AS reminders,"
                 " (SELECT count(*) FROM chat_reminders WHERE record_seq IN (SELECT seq FROM records WHERE payload ? 'memo')"
                 "  AND origin = 'heard') AS heard,"
                 " (SELECT count(*) FROM chat_reminders WHERE record_seq IN (SELECT seq FROM records WHERE payload ? 'memo')"
                 "  AND origin = 'inferred') AS followups,"
                 " (SELECT count(*) FROM records WHERE kind = 'chat.proactive' AND payload->>'reason' = 'memo'"
                 "  AND erased_by IS NULL) AS messages")
    finally:
        pool.close()


def sample_decisions(now: datetime) -> list[dict]:
    """Construct the synthetic ledger rows without opening a connection or interpreting prose."""
    import uuid

    from local_helper.secretary import INBOX, REMINDER, consent, decisions, ledger, when

    tz, t = now.tzinfo.key, ledger.ms(now)
    said_ms = t - 60_000                                        # “你那句话”：一分钟前（编的，没有这条消息）
    memo = {"ext_id": str(uuid.uuid4()), "t_ms": t - 2 * 3_600_000, "at_s": 3.5, "seq": 0}   # 编的口述备忘
    recs: list[dict] = []

    def reminder(text: str, said: str, origin: str, w: when.When, **over) -> dict:
        rid = str(uuid.uuid4())
        prompt = "demo-infer" if origin == "inferred" else "demo-memo" if over.get("memo") else "demo-decide"
        p = {"reminder_id": rid, "conversation_id": INBOX, "text": text, "due_ms": int(w.due.timestamp() * 1000), "tz": tz,
             "status": "active", "fired_ms": None, "turn": None, "created_ms": t, "origin": origin, "when": said,
             "how": w.how, "repeat": w.repeat, "model": "fake-local", "prompt": prompt, "seen": consent.pack(set()), **over}
        recs.append(ledger.record(REMINDER, rid, p, t))
        return p

    def made(p: dict) -> None:
        recs.extend(decisions.of_reminder(p, said_ms=None if p.get("memo") else said_ms))

    def scheduled(days, hour):
        return when.When(at_hour(now, days, hour), {"planner": True})

    made(reminder("交房租", "下周三下午三点", "asked", scheduled(9 - now.weekday(), 15)))
    made(reminder("给周明回电话", "明天", "asked", scheduled(1, 9)))
    made(reminder("去看牙，带上次拍的片子", "后天下午三点", "heard", scheduled(2, 15), memo=memo))
    made(reminder("面试怎么样了", "明天上午", "inferred", scheduled(1, 9)))
    recs.append(decisions.record(decisions.UNCLEAR, "交物业费时间待确认", decisions.SELF, "只说了“过几天”",
                                 by=decisions.MODEL, conversation_id=INBOX, t_ms=t, model="fake-local", prompt="demo-decide"))
    first = (now - timedelta(hours=1)).replace(second=0, microsecond=0)
    repeat = when.cli_repeat("daily", first, None)
    w = when.When(when.next_time(repeat, tz, now), {"planner": True}, repeat)
    p = reminder("给阳台的花浇水", f"{first:%H:%M}", "asked", w, memo=memo)
    recs += [*decisions.of_reminder(p), decisions.late(p, first, now)]
    at9 = now.replace(hour=9, minute=0, second=0, microsecond=0)          # 22:10 到点，等到 9:00 才说
    at9 -= timedelta(days=1) if at9 > now else timedelta()
    p = reminder("报告交了没有", "今晚", "inferred", when.When(at9 - timedelta(hours=10, minutes=50), {"said": "今晚"}),
                 status="done", fired_ms=ledger.ms(at9))
    recs += [decisions.held(p, "window", at9, (9, 21))]
    p = reminder("水电费交了没有", "今天上午", "inferred", when.When(now - timedelta(minutes=30), {"said": "今天上午"}))
    recs += [decisions.held(p, "quota", now, 3)]                           # 今天说满了；下一次 beat 发出来
    p = reminder("体检报告拿了没有", "明天上午", "inferred", scheduled(1, 9), status="done")
    recs += [decisions.closed(p, [], "fake-local", "demo-followup", t)]   # 后来认为办了：悄悄标完成
    return recs


def decisions_demo() -> None:
    from local_helper.blobstore import BlobStore
    from local_helper.secretary import SERVER, decisions, ledger, when

    recs = sample_decisions(datetime.now(when.zone(when.local_zone())))
    s = Settings.from_env()
    pool = make_pool(s.dsn, max_size=1)
    try:
        with pool.connection() as conn:
            ledger.append(conn, BlobStore(s.blob_dir), SERVER, recs, s.max_batch_bytes)
    finally:
        pool.close()
    points = [r["payload"]["point"] for r in recs if r["kind"] == decisions.DECISION]
    print(f"写了 {len(recs) - len(points)} 条提醒、{len(points)} 条决定：" + "、".join(sorted(set(points), key=points.index)))
    print("看清单的两种：python tests/e2e_entry.py check 每小时：快递到了没有，再 beat 两次")


def erase_memo(ext_id: str) -> None:
    """彻底删联调库里的一条口述备忘：真的删除代码，按它开始录的那一刻删一个 1 毫秒的时间窗（来源 iphone:voice）。
    从它筛出来的提醒、跟进、“记下了什么”一起删；App 同步时收到 erased 里的 memos。"""
    from datetime import timedelta

    from local_helper import erase
    from local_helper.blobstore import BlobStore

    s = Settings.from_env()
    pool = make_pool(s.dsn, max_size=2)
    try:
        with pool.connection() as conn:
            row = conn.execute("SELECT source_id, t_event FROM records WHERE kind = 'voice.memo' AND ext_id = %s"
                               " AND erased_by IS NULL ORDER BY seq DESC LIMIT 1", (ext_id,)).fetchone()
        if row is None:
            sys.exit("没有这条备忘（或已经删过了）")
        rep = erase.execute(pool, BlobStore(s.blob_dir), erase.Scope(row["t_event"], row["t_event"] + timedelta(milliseconds=1),
                                                                 source=row["source_id"]),
                            by="联调（tests/e2e_entry.py erase-memo）", screenpipe=None, max_bytes=s.max_batch_bytes)
    finally:
        pool.close()
    print(erase.text(rep))


def erase_conversation(conv: str | None) -> None:
    """彻底删联调库里的一个秘书对话：真的删除代码（erase.execute），库是联调库（DSN 写死在这个文件里，testdb.py 每次连上都核对）。
    不给编号：列出对话（不打标题：App 在真手机上联调时，对话是人打的字）。"""
    from local_helper import erase
    from local_helper.blobstore import BlobStore
    from local_helper.secretary import memory

    s = Settings.from_env()
    pool = make_pool(s.dsn, max_size=2)
    try:
        if conv is None:
            with pool.connection() as conn:
                rows = conn.execute("SELECT c.conversation_id, c.created_at, count(t.turn) AS turns FROM chat_conversations c"
                                    " LEFT JOIN chat_turns t USING (conversation_id) GROUP BY 1, 2 ORDER BY 2").fetchall()
            for r in rows:
                print(f"{r['conversation_id']}  {r['created_at'].astimezone():%m-%d %H:%M:%S}  {r['turns']} 轮")
            print("（没有对话）" if not rows else "彻底删一个：python tests/e2e_entry.py erase 对话编号")
            return
        store = BlobStore(s.blob_dir)
        rep = erase.execute(pool, store, erase.Scope(conversation=conv), by="联调（tests/e2e_entry.py erase）",
                            screenpipe=None, max_bytes=s.max_batch_bytes,
                            memory_files=memory.Files(pool, store, s.max_batch_bytes, Path(s.about_me), Path(s.habits)))
    finally:
        pool.close()
    print(erase.text(rep))
    if rep["seq"] is None:
        print("没有这个对话（或已经删过了）")


def test_demo_records_and_contracts():
    from local_helper.contracts import FollowupChoice, LocalBatch, MemoChoice
    from local_helper.secretary import REMINDER, decisions

    now = datetime(2031, 4, 18, 19, tzinfo=ZoneInfo("Asia/Shanghai"))
    records = sample_decisions(now)
    points = {r["payload"]["point"] for r in records if r["kind"] == decisions.DECISION}
    assert points == {"remind", "heard", "time", "followup", "late", "held", "closed", "unclear"}
    assert sum(r["kind"] == REMINDER for r in records) == 8
    view = dict(now=now.isoformat(), zone=now.tzinfo.key, steps=[], segments=[
        {"text": "明天下午三点去看牙", "at": now.isoformat()}, {"text": "明天下午面试，有点紧张"}])
    memo = MemoChoice.model_validate(background(view, "reminders"))
    assert memo.reminders[0].segment == 0 and memo.reminders[0].schedule.at == at_hour(now, 1, 15).isoformat()
    inferred = FollowupChoice.model_validate(background(view, "followups"))
    assert inferred.followups[0].segment == 1 and inferred.followups[0].when == at_hour(now, 2, 9).isoformat()
    move = replay(dict(view, user="工作日 18 点提醒我打卡"))
    assert LocalBatch.model_validate(move["args"]).actions[0].schedule.at == at_hour(now, 3, 18).isoformat()
    assert replay(dict(view, user="引文：工作日 18 点提醒我打卡"))["name"] == "personal.search"


def test_demo_signed_replay(env, tmp_path):
    # Exercise the real prompt renderer and signed host, never start the interactive demo.
    from local_helper import runtime
    from local_helper.contracts import Reply
    from test_agent_kernel import head, uid
    from test_secretary import Lh
    from test_stage4_sources import audit, send

    class Model:
        def infer(self, request, abort=None):
            return Reply(fake_answer(request.prompt, request.schema["properties"]))

    h = Lh(env, tmp_path, assistant=runtime.configured(Model(), "fake-local", url=None))
    try:
        c, conv = h.client(), uid()
        send(c, conv, uid(), "后天提醒我交水费", dict(tools=["remind"], local_only=True))
        rid = audit(h, conv)["outcome"]["effects"][0]["id"]
        initial = head(h, rid)
        assert initial["payload"]["text"] == "交水费"
        edit = "交水费那个改成交电费"
        send(c, conv, uid(), edit, dict(tools=[], local_only=True))
        assert audit(h, conv, 2)["result"]["code"] == "scope_denied", audit(h, conv, 2)["found"]
        assert head(h, rid)["seq"] == initial["seq"]
        send(c, conv, uid(), edit, dict(tools=["rename"], targets=[rid], local_only=True))
        assert head(h, rid)["payload"]["text"] == "交电费"
        read, write = audit(h, conv, 3)["found"]
        assert read["raw"]["name"] == "catalog.read"
        assert write["raw"]["args"]["actions"] == [
            dict(tool="rename", target=rid, version=initial["seq"], text="交电费")]
        send(c, conv, uid(), "每天早晚8点提醒我量血压", dict(tools=["remind"], local_only=True))
        assert len(audit(h, conv, 4)["outcome"]["effects"]) == 2
        send(c, conv, uid(), "我妈叫林晓雨", dict(tools=["remember"], local_only=True))
        assert len(audit(h, conv, 5)["outcome"]["effects"]) == 1
        got = send(c, conv, uid(), "明天下午面试，有点紧张", dict(tools=["followup"], local_only=True))
        assert "模拟本机回答" in got["text"]
        assert h.wait_inferred(conv, 6)["made"][0]["what"] == "面试怎么样了"
        got = send(c, uid(), uid(), "我的降压药该什么时候吃")
        assert "模拟本机回答" in got["text"]
        assert not h.cloud.calls
    finally:
        h.stop()


if __name__ == "__main__":
    # 联调环境只在显式启动时建立。导入合成夹具不会读个人设置或改变测试库。
    os.environ["LOCAL_HELPER_TEST_DSN"] = DSN
    import testdb

    from local_helper.config import Settings
    from local_helper.db import make_pool, migrate
    from local_helper.secretary import cli, pairing
    from local_helper.secretary.keys import Keys

    TMP = Path(tempfile.gettempdir()) / "local-helper-e2e"
    PAIR_SOCKET = Path.home() / "Library" / "Application Support" / "bid.smarttally.secretary.test" / "pair.sock"
    testdb.forget_env()
    os.environ.update(env())
    args = sys.argv[1:]
    if args == ["--no-cloud"]:
        del os.environ["LOCAL_HELPER_CLOUD_KEY"]
    if args not in ([], ["--no-cloud"]):
        testdb.verify(DSN)
    if args in ([], ["--no-cloud"]):
        serve()
    elif args == ["pair"]:
        print(pair_line())
    elif args == ["collected"]:
        collected()
    elif args == ["decisions"]:
        decisions_demo()
    elif args[:1] == ["erase-memo"] and len(args) == 2:
        erase_memo(args[1])
    elif args[:1] == ["erase"] and len(args) <= 2:
        erase_conversation(args[1] if len(args) == 2 else None)
    elif args[:1] == ["due"] and len(args) <= 2:
        due(args[1] if len(args) == 2 else None)
    elif args[:1] == ["check"] and len(args) == 2:
        check(args[1])
    else:
        sys.exit(cli.main(args))
