"""秘书 App 联调用的入口：真的入口代码（local_helper/secretary/server.py），单独的库，假的本地模型和云端。资料全是编的。

  python tests/e2e_entry.py                         起：清空并重建库 local_helper_e2e，起假本地模型（8095）、假云端（8094）、
                                                    入口（8092），打出一行配对文字；Ctrl-C 停
  python tests/e2e_entry.py --no-cloud              同上，但不配云端的 key：每一轮只在本机答（没有外部地址、没有 key 的 Mac 就是这样）
  python tests/e2e_entry.py pair                    再要一行配对文字（配对码 15 分钟、一次性）
  python tests/e2e_entry.py devices | revoke dev_…  其余照 local-helper secretary …，都指向联调库

让四种主动消息一分钟之内出来（另开一个终端；入口一直开着）：
  1. 提醒到点（reason reminder）：
       python tests/e2e_entry.py remind --in 10s 交房租              10 秒后发在“秘书”对话；-c 对话编号 就发在那个对话
     或者在 App 里说“10 分钟后提醒我……”，再用 due 提醒编号 把它改成马上到点。
  2. 跟进到点（reason followup）：在 App 里说一句带“面试”的话（如“明天下午面试，有点紧张”），秘书记下一条跟进
     （提醒列表里 origin 是 inferred，文字“面试怎么样了”），然后：
       python tests/e2e_entry.py due                    把最新一条秘书记下的跟进改成马上到点，打出它的编号
                                                        （due 提醒编号：改指定的那条，明说的提醒也行）
       python tests/e2e_entry.py beat                   让入口马上跑一次心跳：跟进到点了，发一条消息
  3. 看清单发现了事（reason heartbeat）：
       python tests/e2e_entry.py check 每小时：快递到了没有    往联调用的检查清单里加一条（带“快递”的，假模型说“快递到了”）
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
                                                    转好的备忘由联调入口照常筛（假本地模型：一句里有“明天下午三点”这类时间的
                                                    就是一件，那段话里没有“提醒我”就是听出来的；“面试”记一条跟进），在“秘书”
                                                    对话里说一句记下了什么；打出筛过几条、建了几条提醒（明说的、听出来的）和跟进。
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
- 假本地模型：定查什么 → 什么都不查，问题里有“提醒”“叫我”就判断为要提醒；挑资料改写 → 问题原样、认出编的几个名字；
  摘提醒 → 用正则摘“提醒我”后面的事、“明天上午 9 点”“10 分钟后”“早晚8点”“早上7点和晚上10点”这类时间、“每天”“每周一”
  “工作日”这类重复和“这周”“月底”这类截止；找跟进 → 话里有“面试”就记一条明天上午的；
  到点的跟进 → 没办，问一句；看检查清单 → 条目里有“快递”、以前没说过就说“快递到驿站了”，别的不说。
  检查清单在临时目录里（check 改它）。
  记住的事（docs/秘书后台.md「它记住什么」）：话里有“记住”“我妈叫”“过敏”“以后都”就摘：「我妈叫某某」「我对某某过敏」
  记成关于你，「以后……」记成习惯；那一轮下面出“记下了”，同步里有 type 是 memory 的条目，PATCH /v1/memory/编号 撤销。
  关于我.md、我的习惯.md 在临时目录里，改了下一轮读回；亲手写的行，假模型说没有要换代号的值；
  「没说几点的提醒都定在（早上/上午）N 点」认成管着默认钟点的习惯。
  学你改的（docs/秘书后台.md「它怎么学」）：同一个对话里「明天提醒我交房租」→「交房租那个不用了，因为已经交了」取消（那一轮
  下面出“改了”，同步里有 type 是 correction 的条目，secretary-cli unfix 编号 改回去）；「后天提醒我交水费」→
  「交水费那个改到后天 10 点，因为 9 点在开会」改时间（算它定错了、带了原因）→ beat 在“秘书”对话里问“你把周六的“交水费”从 09:00 改到 10:00，
  说“9 点在开会”。以后都这样吗：周六没说几点的提醒都定在上午 10 点（别的日子的还照上午 9 点）”（照后天是星期几）→ secretary-cli learn 编号 yes|no|edit 一句 → 之后那个星期几的「提醒我…」定在 10:00（按你的习惯）。
  哪些名字是隐私（docs/秘书后台.md「哪些名字是隐私」）：说一句“蓝湖诊所几点开门，白鹭呢，Raycast 呢”→ 一分钟内（入口模型空着就判）：白鹭当隐私、
  Raycast 公开、蓝湖诊所拿不准（看临时目录里的词典，“它替你定的”里各一条）→ 再说一句带“蓝湖诊所”的：答完在同一个对话里
  问一句（reason name，带那张“以后都这样吗”的卡）→ 是 / 不是 当场改词典；改一下再记（话里有“开源”“谁都”就当公开）→ 一分钟内归类。
  「交水费那个改成交电费」改内容（不问以后都这样吗）。「不是这个意思」撤销这个对话里最新记下的一条。只说哪天（「明天」「后天」）的入口补 9 点。
  他本人的私事发不发云端（docs/秘书后台.md「他本人的私事」）：问一句带“血压”“降压药”“体检”的（认成你的健康），带“工资”“存款”的
  （钱），带“签证”的（身份和居留），如“我的降压药该什么时候吃”→ 这一轮不发云端，假模型在本机答一句；答完在同一个对话里来一张
  卡片（reason cloud）：这次发 / 这类以后都发 / 这类不发。点了发的，假云端重答，那一轮的回答换成云端的；以后都发、不发的
  存成这一类的授权，下一次照它办、不再问。看、改授权：python tests/e2e_entry.py consent [health on|off|ask]。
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DSN = "postgresql://local_helper_test:local_helper_test@127.0.0.1:5432/local_helper_e2e"
os.environ["LOCAL_HELPER_TEST_DSN"] = DSN       # 联调只用这一个库，不看终端里设的

import basalt  # noqa: E402
import testdb  # noqa: E402
from private import private  # noqa: E402

ENTRY, CLOUD, LOCAL = 8092, 8094, 8095
TMP = Path(tempfile.gettempdir()) / "local-helper-e2e"
URL = f"http://127.0.0.1:{ENTRY}/lh"
PAIR_SOCKET = Path.home() / "Library" / "Application Support" / "bid.smarttally.secretary.test" / "pair.sock"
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
    for line in (testdb.home() / ".env").read_text().splitlines():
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


testdb.forget_env()             # 这个终端里要是读进过 .env：正式的推送钥匙、文件库那些都不带进来
os.environ.update(env())
if sys.argv[1:] == ["--no-cloud"]:
    del os.environ["LOCAL_HELPER_CLOUD_KEY"]

from local_helper.config import Settings  # noqa: E402
from local_helper.db import make_pool, migrate  # noqa: E402
from local_helper.secretary import cli, pairing  # noqa: E402
from local_helper.secretary.keys import Keys  # noqa: E402


# ───────────── 库和临时目录 ─────────────

def reset() -> None:
    testdb.create(DSN)
    testdb.reset(DSN)
    migrate(DSN)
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

def remember(text: str) -> list[dict]:
    """假的本地模型摘要记住的事：「我妈叫某某」「我爸叫某某」「我对某某过敏」是关于你的事，「以后……」是习惯；
    「以后没说几点的提醒都定在 N 点」管着没说几点的提醒（rule time）。"""
    out = []
    for m in re.finditer(r"我(妈|爸)叫([\u4e00-\u9fff]{2,3})", text):
        out.append({"type": "fact", "line": f"{'妈妈' if m.group(1) == '妈' else '爸爸'}叫{m.group(2)}", "section": "家人和朋友",
                    "values": [{"value": m.group(2), "type": "人物", "who": "妈妈" if m.group(1) == "妈" else "爸爸"}], "same": None, "replaces": None})
    for m in re.finditer(r"我对([\u4e00-\u9fff]{1,6})过敏", text):
        out.append({"type": "fact", "line": f"对{m.group(1)}过敏", "section": "健康", "values": [], "same": None,
                    "replaces": None})
    for m in re.finditer(r"以后([^，。,.\n]+)", text):
        at = re.search(r"没说几点.*?([0-9]{1,2}) ?点", m.group(1))
        out.append({"type": "habit", "line": m.group(1).strip(), "section": None, "values": [], "same": None,
                    "replaces": None, "rule": {"kind": "time", "at": f"{int(at.group(1)):02d}:00", "start": None,
                                               "end": None, "n": None} if at else {"kind": "none"}})
    return out


def fill_rule(line: str) -> dict:
    """假的本地模型认习惯管着什么：「没说几点的提醒都定在（早上/上午）N 点」→ time；别的不管。"""
    m = re.search(r"没说几点的提醒都定在(?:早上|上午)?\s*([0-9]{1,2})\s*点", line)
    return {"kind": "time" if m else "none", "at": m and f"{int(m.group(1)):02d}:00", "start": None, "end": None, "n": None}


def corrections(text: str, targets: list[str]) -> list[dict]:
    """假的本地模型认改动：「不用了」「取消」→ 取消最新的那条提醒；「改成/改到 X」→ X 里有钟点、日子就改时间，
    没有就是改内容；「不是这个意思」→ 撤销最新记下的。「因为……」是原因；重复的提醒，话里有“这次”“明天”“今天”“这周”就是只这一次。"""
    return [{"what": None, "when": None, "reason": None, "once": bool(re.search("这次|明天|今天|这周", text)), **x}
            for x in changed(text, targets)]


def changed(text: str, targets: list[str]) -> list[dict]:
    reason = (m.group(1) if (m := re.search(r"因为([^，。,.\n]+)", text)) else None)
    reminders = [t for t in targets if t.startswith("r")]
    memory = [t for t in targets if not t.startswith("r")]
    if re.search(r"不用了|取消|别跟进", text) and reminders:
        return [{"target": reminders[0], "action": "cancel", "reason": reason}]
    if (m := re.search(r"(?:改成|改到)([^，。,.\n]+)", text)) and reminders:
        x = m.group(1).strip()
        if re.search(r"[点号天早晚]|周[一二三四五六日天]|上午|下午", x):
            return [{"target": reminders[0], "action": "retime", "when": x, "reason": reason}]
        return [{"target": reminders[0], "action": "reword", "what": x, "reason": reason}]
    if re.search(r"不是这个意思|别记", text) and memory:
        return [{"target": memory[-1], "action": "undo", "reason": reason}]
    return []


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


class Local(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/v1/status":
            self.reply(basalt.status("fake-local"))
        elif self.path == "/v1/models":
            self.reply({"data": [{"id": "fake-local"}]})
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/tokenize":
            return self.reply({"tokens": list(range(len(body["content"])))})
        prompt = body["messages"][0]["content"][-1]["text"]
        if "你在帮一个人记下他要你到点提醒的事" in prompt:          # 摘提醒（secretary/asked.py）
            text = prompt.split("他这条消息：\n<<<\n", 1)[1].split("\n>>>", 1)[0]
            r = re.search(r"(每天|每晚|每周[一二三四五六日天]+|每个月|每月|工作日|经常|时不时"
                          r"|每(?:隔)?[0-9一二两三四五六七八九十]+(?:个)?(?:天|小时|分钟))", text)
            clock = r"(?:早晚各?|上午|下午|晚上|早上|中午)?\s*[0-9一二三四五六七八九十]+\s*点(?:半)?"
            m = re.search(rf"((?:今天|明天|后天|今晚|明早|下周.)?{clock}(?:\s*[和、]\s*{clock})*"
                          r"|[0-9]+\s*分钟后|[0-9]+号|今天|明天|后天)", text[r.end():] if r else text)   # 只说了哪天：入口取 9 点
            u = re.search(r"(这周|本周|月底|[0-9]+月[0-9]+日)(?:为止|之前)?", text) if r else None
            what = re.split(r"提醒我|叫我", text, maxsplit=1)[-1].strip(" ，。,.") or "到点了"
            ans = {"reminders": [{"what": what, "when": m and m.group(1), "repeat": r and r.group(1), "until": u and u.group(1)}]
                   if re.search(r"提醒|叫我", text) else []}
        elif "你在帮一个人从他的口述备忘里记下要到点提醒他的事" in prompt:   # 筛口述备忘（secretary/memos.py）
            text = prompt.split("\n<<<\n", 1)[1].split("\n>>>", 1)[0]
            clock = r"(?:上午|下午|晚上|早上|中午)?\s*[0-9一二三四五六七八九十]+\s*点(?:半)?"
            items = []
            for part in re.split(r"[，。,.\n]", text):     # 一句一件：有“明天下午三点”这类时间的才算
                r = re.search(r"(每天|每晚|每周[一二三四五六日天]+|每个月|工作日)", part)
                m = re.search(rf"((?:今天|明天|后天|今晚|明早|下周.)?{clock}|[0-9]+\s*分钟后)", part)
                if m:
                    what = part.replace(m.group(1), "").replace(r.group(1) if r else "", "").strip(" 要去得记得") or "到点了"
                    items.append({"type": 1 if "提醒" in part else 2, "what": what, "when": m.group(1),
                                  "repeat": r and r.group(1), "until": None})
            ans = {"reminders": items}
        elif "你在帮一个人留意以后该回头跟进的事" in prompt:        # 找跟进（secretary/followups.py）
            text = prompt.split("他刚说的：\n<<<\n", 1)[1].split("\n>>>", 1)[0]
            ans = {"followups": [{"what": "面试怎么样了", "when": "明天上午", "said": "面试"}] if "面试" in text else []}
        elif "你在帮一个人看新找出的跟进是不是他取消过的事" in prompt:   # 新找出的跟进是不是取消过的（secretary/followups.py）
            gone, found = (x.split("\n>>>", 1)[0].splitlines() for x in prompt.split("<<<\n")[1:3])
            ans = {"same": [f.split("：", 1)[0] for f in found if f"- {f.split('：', 1)[1]}" in gone]}
        elif "你当时记下，到" in prompt:                             # 到点的跟进
            ans = {"done": False, "message": "上次你说的面试怎么样了？", "alert": "面试怎么样了"}
        elif "替他定时留意一件事" in prompt:                         # 看检查清单（secretary/heartbeat.py）
            item = prompt.split("「", 1)[1].split("」", 1)[0]
            said = prompt.split("这件事以前发给他的消息", 1)[1]
            tell = "快递" in item and "快递到驿站了" not in said
            ans = {"tell": tell, "message": "快递到驿站了，取件码 8-3-1022。" if tell else "",
                   "alert": "快递到了" if tell else ""}
        elif "你在帮一个人记住他亲口告诉你的" in prompt:              # 摘要记住的事（secretary/remember.py）
            ans = {"items": remember(prompt.split("他这次说的：\n<<<\n", 1)[1].split("\n>>>", 1)[0])}
        elif "他这次有没有叫助手把什么记下来" in prompt:             # 明说「记一下……」的，还有哪几件没记（secretary/remember.py）
            _, text, *done = (x.split("\n>>>", 1)[0] for x in prompt.split("<<<\n")[1:])
            m = re.search(r"^[0-9]+ [^\n]*记一下[^\n]*\n([0-9]+) ", text, re.M)          # 记它后面的那一段
            ans = {"items": [{"parts": [int(m[1])], "already": []}] if m and not done else []}
        elif "一个人叫他的助手记下了几句话" in prompt:                # 那几句是不是说了一件事（secretary/remember.py）：都算
            ans = {n: "说事" for n in re.findall(r"^([0-9]+) ", prompt.split("<<<\n")[1].split("\n>>>", 1)[0], re.M)}
        elif "助手问了一个人几件事，他回了一句" in prompt:              # 问了他内容的，他说出来了没有（secretary/remember.py）
            asked, own = prompt.split("每件前面是编号：\n")[1].split("\n>>>", 1)[0].split("\n他回的：\n")
            ans = {n: "还没说" if re.search("等一下|忘了|不知道|回头", own) else "说了" for n in re.findall(r"^([0-9]+) ", asked, re.M)}
        elif "助手从里面写出了一句，要替他长期记着" in prompt:        # 换不换掉记着的一条（secretary/remember.py）：换
            ans = {"same": "是", "one": "是", "old": "不对了"}
        elif "是只有这一次不一样，还是从此就变了" in prompt:          # 该换的，再问是不是从此就变了：是
            ans = {"how": "变了"}
        elif "从里面找出说「以后怎么办」的" in prompt:                # 叫助手以后照办的几处（secretary/standing.py）：都算他自己叫助手的
            cs = re.findall(r"^(\*?)([0-9]+) (.*)$", prompt.split("<<<\n", 1)[1].split("\n>>>", 1)[0], re.M)
            marked = [(int(n), c) for star, n, c in cs if star]
            on, but = [n for n, c in marked if re.search("要是|如果", c)], [n for n, c in marked if "除" in c]
            what = [n for n, _ in marked if n not in on + but] or on
            said = "".join(c for n, c in marked if n in what)
            ans = {"items": [{"what": what, "on": on, "but": but, "kind": "告诉他" if "告诉我" in said and "别" not in said else "别做" if re.search("别|不", said) else "可以做了" if "可以" in said else "要做",
                              "who": "他叫助手的", "now": "算数", "long": "以后都算"}] if marked else [], "rest": [int(n) for star, n, _ in cs if not star]}
            ans["bans"] = [{"no": int(n), **({"how": "不用守了", "by": what} if ans["items"] and ans["items"][0]["kind"] == "可以做了" else {"how": "还照旧", "by": []})} for n in re.findall(r"^第 (\d+) 条：", prompt, re.M)]
        elif "逐段看它和那句做法是什么关系" in prompt:                 # 定几点的一句旁边还有别的话（secretary/standing.py）：说到哪几天、什么时候的是条件，别的是在说为什么
            ans = {"parts": [{"no": int(n), "is": "只管这些" if re.search("那几|时候|的事", c) else "在说为什么"} for n, c in re.findall(r"^([0-9]+) (.*)$", prompt.split("<<<\n")[3].split("\n>>>", 1)[0], re.M)]}
        elif "从他的话里还摘出了几条" in prompt:                      # 说到了提醒、又摘出了习惯的，是不是就是那条提醒（secretary/remember.py）
            lines = prompt.split("<<<\n")[3].split("\n>>>", 1)[0].splitlines()
            ans = {x.split("：", 1)[0]: "就是提醒" if "提醒" in x else "另外的做法" for x in lines}
        elif "你在帮一个人改你之前替他定的" in prompt:                # 认改动（secretary/correct.py）
            text = prompt.split("他这次说的：\n<<<\n", 1)[1].split("\n>>>", 1)[0]
            listed = prompt.split("\n还能改的（", 1)[1].split("\n<<<\n", 1)[1].split("\n>>>", 1)[0]
            ans = {"changes": corrections(text, [x.split("：", 1)[0] for x in listed.splitlines()])}
        elif "看他问的是哪一件" in prompt:                            # 是不是在问秘书自己为什么（secretary/why.py）：在问的，是最前面的那一件
            text = prompt.split("他这次说的：\n<<<\n", 1)[1].split("\n>>>", 1)[0]
            ans = {"is": "认准了", "n": [1]} if re.search(r"你.*为什么|为什么.*你|怎么没提醒", text) else {"is": "没问这些", "n": []}
        elif "你在帮一个人的私人秘书学他的习惯" in prompt:            # 他为什么改、是哪一类事（secretary/learn.py）：原因里说到工作的是工作，那一句由程序写
            ans = {"kind": "pattern", "about": "工作" if "工作" in prompt.split("他说的原因：", 1)[1].split("\n", 1)[0] else None, "same": [], "until": None, "on": None, "but": None}
        elif "马上要发给云端的大模型" in prompt:                       # 发出前再看一遍（gateway.py）：没有剩下的
            ans = {"names": []}
        elif "每一处都标了编号" in prompt:                             # 一处一处认英文名（gateway.worded）
            ans = {n: "平常的词" for n in re.findall(r"【([0-9]+) [A-Za-z]+】", prompt.split("<<<\n", 1)[1])}
        elif "他这句话说的是哪一种" in prompt:                         # sensitive.hush 的第二问：说有的都是真的
            ans = {"says": "别往外说"}
        elif "不想让外面的公司、外面的模型或者别人知道" in prompt:        # 他这句话里有没有别往外说的意思（sensitive.hush）
            ans = {"says": "有" if "就咱俩晓得" in prompt else "没有"}
        elif "他说过不想让外人知道的几句话" in prompt:                 # 别往外说的一查（secretary/kept.py）：一样的四个字，就是说到了
            told, text = [x.split("\n>>>", 1)[0] for x in prompt.split("<<<\n")[1:]]
            ans = {"told": [n for n, x in (line.split("：", 1) for line in told.split("\n")) if any(x[i:i + 4] in text for i in range(len(x) - 3))]}
        elif "几类私事" in prompt:                                    # 认他本人的私事（sensitive.py）
            ans = private({"血压|降压药|体检": "健康", "工资|存款": "钱", "签证": "身份和居留"})(prompt)
        elif "这一轮只在他自己的电脑上答" in prompt:                    # 只在本机答（gateway.py）
            question = prompt.split("他这次的问题：\n<<<\n", 1)[1].split("\n>>>", 1)[0]
            ans = {"points": [], "open": [], "list": [], "other": "为什么不" in question, "answer": f"（这一轮只在这台电脑上答）你电脑上没查到「{question}」的记录。要更详细的回答，可以让我发给云端。"}
        elif "一个名字是不是他的隐私" in prompt:                       # 判断名字（secretary/names.py）
            name = re.search(r"「(.+?)」", prompt).group(1)
            kind, verdict = {"白鹭": ("项目", "隐私"), "Raycast": ("软件", "公开")}.get(name, ("机构", "拿不准"))
            ans = {"what": "编的理由", "kind": kind, "verdict": verdict}
        elif "你来挑错：它是外面公开的东西，还是他这边的东西" in prompt:             # 判成公开的再看一遍
            ans = {"what": "大家都用的", "open": "知道", "tied": False}
        elif "只凭你本来就知道的答" in prompt:                          # 光给名字，问认不认识
            ans = {"what": "大家都用的", "know": "知道"}
        elif "是哪一级的地方？" in prompt:                            # 要写成公开的再看是哪一级的地方
            ans = {"what": "软件", "level": "不是地方"}
        elif "他自己写了一句它是什么" in prompt:                        # 照他写的一句归类
            line = prompt.split("<<<\n", 1)[1].split("\n>>>", 1)[0]
            ans = {"kind": "项目", "verdict": "公开" if re.search(r"开源|谁都", line) else "隐私"}
        elif "亲手写进自己的" in prompt:                              # 填 values（memory.py）：都说没有要换的；习惯认 rule
            body = prompt.split("<<<\n", 1)[1].split("\n>>>", 1)[0]
            ans = {"lines": [{"id": x.split("：", 1)[0], "values": []} | ({"rule": fill_rule(x)} if "- rule：" in prompt else {})
                             for x in body.splitlines()]}
        elif "多半会印着的词写出来" in prompt:
            ans = {"words": []}
        elif "定下怎么查" in prompt:
            question = prompt.split("他这次的问题：\n<<<\n", 1)[1].split("\n>>>", 1)[0]
            ans = {"keywords": [], "from": None, "to": None, "remind": bool(re.search(r"提醒我|叫我", question)),
                   "remember": bool(re.search(r"记住|我妈叫|我爸叫|过敏|以后都|以后没说几点", question)),
                   "correct": bool(re.search(r"不用了|取消|改成|改到|不是这个意思|别跟进", question))}
        else:
            question = prompt.split("他这次的问题：\n<<<\n", 1)[1].split("\n>>>", 1)[0]
            materials = ["12 月 9 日 15 点，在邮件里，林晓雨问青石科技的预算表里的人力成本"] if "预算" in question else []
            text = question + "".join(materials)
            ans = {"materials": materials, "question": question,
                   "entities": [{"text": n, "type": t} for n, t in NAMES if n in text]}
            if "他让你记着的关于他的事" in prompt:                       # 记着的关于他的事：全挑上
                facts = prompt.split("他让你记着的关于他的事（编号：一句）：\n<<<\n", 1)[1].split("\n>>>", 1)[0]
                ans["facts"] = [x.split("：", 1)[0] for x in facts.splitlines()]
        for k in ("reminders", "changes"):                            # 摘提醒、认改动：他没再说什么
            if k in ans:
                ans[k] = [{**x, "after": "没有"} for x in ans[k]]
        text, usage = json.dumps(ans, ensure_ascii=False), {"prompt_tokens": len(prompt), "completion_tokens": 40}
        if '"answer": "' in text:                                    # 只在本机答：回答以前的几项一块给，回答和云端一样慢慢写
            head, tail = text.split('"answer": "', 1)
            stream(self, [head + '"answer": "', *cut(tail)], 0.8 if "慢" in question else 0.15, usage)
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
                print("没有这样的提醒（还没发、还没完成的）：先在 App 里说一句带“面试”的话，秘书会记下一条跟进")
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


def decisions_demo() -> None:
    """每种替你定的事至少写一条：编的提醒（在“秘书”对话里）和决定记录，用入口自己的写法（decisions.py），记在入口名下。
    看清单的两种（告诉了你、没什么要说）走真的心跳。"""
    import uuid
    from datetime import datetime, timedelta

    from local_helper.blobstore import BlobStore
    from local_helper.secretary import INBOX, REMINDER, SERVER, consent, decisions, ledger, when
    from local_helper.secretary.asked import PROMPT_VERSION
    from local_helper.secretary.followups import FOLLOWUP_VERSION, INFER_VERSION
    from local_helper.secretary.memos import PROMPT_VERSION as MEMO_VERSION

    s = Settings.from_env()
    tz = when.local_zone()
    t = ledger.now_ms()
    now = datetime.fromtimestamp(t / 1000, when.zone(tz))
    said_ms = t - 60_000                                        # “你那句话”：一分钟前（编的，没有这条消息）
    memo = {"ext_id": str(uuid.uuid4()), "t_ms": t - 2 * 3_600_000, "at_s": 3.5, "seq": 0}   # 编的口述备忘
    recs: list[dict] = []

    def reminder(text: str, said: str, origin: str, w: when.When | None = None, **over) -> dict:
        w = w or (when.bucket(said, now) if origin == "inferred" else when.parse(said, now))
        rid = str(uuid.uuid4())
        prompt = INFER_VERSION if origin == "inferred" else MEMO_VERSION if over.get("memo") else PROMPT_VERSION
        p = {"reminder_id": rid, "conversation_id": INBOX, "text": text, "due_ms": int(w.due.timestamp() * 1000), "tz": tz,
             "status": "active", "fired_ms": None, "turn": None, "created_ms": t, "origin": origin, "when": said,
             "how": w.how, "repeat": w.repeat, "model": "fake-local", "prompt": prompt, "seen": consent.pack(set()), **over}
        recs.append(ledger.record(REMINDER, rid, p, t))
        return p

    def made(p: dict) -> None:
        recs.extend(decisions.of_reminder(p, said_ms=None if p.get("memo") else said_ms))

    made(reminder("交房租", "下周三下午三点", "asked"))                       # 明说的，时间照说的
    made(reminder("给周明回电话", "明天", "asked"))                           # 没说几点：补上午 9:00
    made(reminder("去看牙，带上次拍的片子", "后天下午三点", "heard", memo=memo))  # 备忘里没说“提醒我”
    made(reminder("面试怎么样了", "明天上午", "inferred"))                    # 秘书自己记下的跟进
    recs.append(decisions.unclear({"what": "交物业费", "why": "只说了“过几天”", "gone": False, "doubt": False}, conversation_id=INBOX,
                                  tz=tz, model="fake-local", prompt=PROMPT_VERSION, said_ms=said_ms))
    first = datetime.fromtimestamp((memo["t_ms"] + 3500) / 1000, when.zone(tz)) + timedelta(hours=1)   # 备忘里说的第一次，看到的时候已经过了
    w = when.repeating("每天", f"{first:%H:%M}", None, first - timedelta(hours=1))
    first, w.due = w.due, when.next_time(w.repeat, tz, now)
    p = reminder("给阳台的花浇水", f"{first:%H:%M}", "asked", w, memo=memo)
    recs += [*decisions.of_reminder(p), decisions.late(p, first, now)]
    at9 = now.replace(hour=9, minute=0, second=0, microsecond=0)          # 22:10 到点，等到 9:00 才说
    at9 -= timedelta(days=1) if at9 > now else timedelta()
    p = reminder("报告交了没有", "今晚", "inferred", when.When(at9 - timedelta(hours=10, minutes=50), {"said": "今晚"}),
                 status="done", fired_ms=ledger.ms(at9))
    recs += [decisions.held(p, "window", at9, (9, 21))]
    p = reminder("水电费交了没有", "今天上午", "inferred", when.When(now - timedelta(minutes=30), {"said": "今天上午"}))
    recs += [decisions.held(p, "quota", now, 3)]                           # 今天说满了；下一次 beat 发出来
    p = reminder("体检报告拿了没有", "明天上午", "inferred", status="done")
    recs += [decisions.closed(p, [], "fake-local", FOLLOWUP_VERSION, t)]   # 后来认为办了：悄悄标完成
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


if __name__ == "__main__":
    args = sys.argv[1:]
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
