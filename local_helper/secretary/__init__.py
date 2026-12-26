"""秘书后台的入口：秘书 App（iPhone、Mac）连的就是它。协议见 docs/秘书接口.md，怎么起、有哪些命令见 docs/秘书后台.md。

  wire.py     字节格式：分块 OHTTP、设备签名、补长度、推送加密（入口、参考客户端、测试向量共用）
  keys.py     入口自己的钥匙：data/secretary/ 下的网关钥匙、推送发件钥匙；生成、每天查一次换、删
  ledger.py   App 这层在总账里的记录（chat.*、push.sent）：写、读、同步
  push.py     推送：直连 APNs（HTTP/2、ES256 的 JWT）、加密的固定长度载荷、错误和重试
  server.py   入口本身：POST /lh 一个路由，外层检查、21 个接口（含手机采集的上传、发不发云端）、流式回答、到点发提醒
  client.py   Python 写的参考客户端（测试用，也给写 App 的人当对照）
  pairing.py  配对的内容：命令和 pair.sock（同一台 Mac 上的 App 来要的口）共用
  cli.py      local-helper secretary …：配对、设备、吊销、换钥匙、测试推送、建提醒
  phrase.py   说时间的话怎么拆：每个字都要有着落，有剩的就说出是哪几个字
  plain.py    他这句话是不是干脆的吩咐：建提醒、改提醒、撤销记下的都先过这一处
  when.py     时间的说法 → 具体时刻、重复的规则，推断的跟进的几档时间
  asked.py    明说的提醒：一轮里筛、建、给云端的本机备注
  followups.py  推断的跟进：一轮答完后找，到点先看办没办再发
  heartbeat.py  心跳：每 30 分钟（允许的时段里）处理到点的跟进、检查系统、看检查清单；每天最多 3 条
  checklist.py  读检查清单，写下的一行说没说别往外说
  looked.py   检查清单的一条看到哪儿了：哪些还没给它看过（晚到的、晚写出来的、上次放不下的）
  outages.py  后台的毛病怎么说：断一次说一条，好了把那一条改成好了的
  memos.py    口述备忘转成文字以后筛提醒和跟进
  decisions.py  替你定的事：每定一处写一条决定记录（chat.decision）；一轮回答的过程写成给人看的几行
  why.py      他问“为什么”“怎么没”：当时的理由从总账里拿，给本机模型照着说，不事后编
  memory.py   记住的事：关于你（chat.fact）、你的习惯（chat.habit）；两个文件的读回和重写、撤销、提示词里的习惯
  remember.py 一轮里从你说的话里记：定查什么判断要记，另摘一次，写成记忆和决定记录，给云端的本机备注
  rules.py    程序认得的习惯：没说几点的提醒定在几点、主动消息的时段、每天几条
  corrections.py  你改了它定的东西：更正记录（chat.correction），挂到那条决定上；“改了”的撤销
  correct.py  一轮里认你是不是在改它定的（“刚才那个提醒不用了”）：定查什么判断，另问一次，照着改
  retime.py   重复的提醒怎么改：以后都改、只挪一次、跳过哪几次、推迟这一次
  again.py    一句话只办一次：没答完的那一轮已经办了什么、一样的提醒有没有建过
  errands.py  办事（./do）记进总账以后：填的每一格、停下来问你的写成决定，照你的话改的记成更正，你说的话里摘要记住的事
  learn.py    改过以后问一句“以后都这样吗”；每周一的那个数
  names.py    哪些名字是你的隐私：本地模型空着就判断、记进词典（../dictionary.py），拿不准的在对话里问一句
  consent.py  你本人的私事（健康、钱、签证……）发不发云端：一类一条授权，只认你点的；没定的先只在本机答，答完问一句

这里只放几个常量和一处认窗口的，别处（投影器 projections/chat.py）引用它不会带进别的模块。
"""

import re

SOURCE = "secretary"                 # App 这层在总账里的来源
CONVERSATION, MESSAGE, PROACTIVE, REMINDER, PUSH_SENT = (
    "chat.conversation", "chat.message", "chat.proactive", "chat.reminder", "push.sent")
# 替你定的事（decisions.py）：App 用 GET /v1/decisions 取，不进同步；字段名避开检索、时间序列收的那些（text、summary、value……）
DECISION = "chat.decision"
# 记住的事（memory.py）：同步给 App（只同步在对话里说过的那些）；字段名避开检索收的那些（text、summary、name……）
FACT, HABIT = "chat.fact", "chat.habit"
# 你改了它定的东西（corrections.py）、问你“以后都这样吗”（learn.py；point 是 name 的是问一个名字是不是隐私，names.py）：在对话里改的、问你的同步给 App；字段名同上避开
CORRECTION, LEARN = "chat.correction", "chat.learn"
# 发不发云端的授权（consent.py）：一类一条，编号就是类；写它的只有 consent.put（你点的）和 consent.pause（停下来）
CONSENT = "chat.consent"
# 主动这部分的留底（模型做出、会让你看到东西的决定）：不进同步；字段名避开检索投影器收的那些（text、summary、title……）
AUDIT_ASKED, AUDIT_INFERRED, AUDIT_FOLLOWUP, AUDIT_CHECK, AUDIT_BEAT, AUDIT_MEMO, AUDIT_REMEMBER = (
    "audit.asked", "audit.inferred", "audit.followup", "audit.check", "audit.beat", "audit.memo", "audit.remember")
AUDIT_CORRECT, AUDIT_LEARN, AUDIT_WEEKLY = "audit.correct", "audit.learn", "audit.weekly"
AUDIT_TYPED = "audit.typed"          # 他在 App、命令行里打的一句，检查清单上的一行，说没说别往外说（consent.Typed）：只有编号和答案，清单上的一行另抄着那几个字
AUDIT_TOLD = "audit.told"            # 一轮有了结果，告诉过他了（told.py）：只有编号和时刻，入口停过以后照它认还有哪几轮没说
CHECKLIST = "checklist"             # 检查清单上的一行在 consent.Typed、audit.typed 里的 kind，编号照那几个字算（checklist.Item）
VOICE_MEMO = "voice.memo"            # 口述备忘（手机传来的）：转成文字以后筛提醒（memos.py）
SERVER = "dev_secretary"             # 入口自己写的记录记在它名下（sql/009 建）
GATEWAY = "dev_gateway"              # 秘书网关写 gateway.turn 用的设备（gateway.DEVICE，sql/008 建）
INBOX = "00000000-0000-4000-8000-000000000000"   # 不属于哪个对话的主动消息发在这里，标题“秘书”
INBOX_TITLE = "秘书"
# 秘书自己的窗口：秘书 App（中文、英文系统里的名字），./do 的终端（do 里定的窗口标题；没定的是 Qwen Code 默认的「Qwen - 文件夹名」）
OWN_APPS, OWN_TITLES = ("秘书", "Secretary"), ("local-helper-do", "Qwen - errand")
# 他用 Obsidian、编辑器开着秘书自己的文件，也是：docs/ 下的这几个；日记（docs/总结/，文件名是日期），标题里另有一段是它所在的文件夹
OWN_FILES, OWN_FOLDERS = ("关于我", "我的习惯", "检查清单", "词典", "删除规则"), ("docs", "local-helper", "总结")


def title_parts(window: str | None) -> list[str]:
    """窗口标题拆成的几段（「● 关于我.md — docs — Visual Studio Code」）：没存的记号（●）、「.md」不要。"""
    return [re.sub(r"^●\s*|\.md$", "", x.strip()) for x in re.split(r" [-–—|·] ", window or "")]


def own_window(app: str | None, window: str | None) -> bool:
    """一帧屏幕是不是秘书自己的窗口：秘书 App、./do 的终端、开着它自己的文件的窗口。他对秘书说的话、办的事、写在那几个文件里的，总账里已经有原话；
    屏幕上那一份认不出他说过别往外说。屏幕记录不搬（collectors/screenpipe.py；./do 的终端照搬，原因在那里），搬进来的不发云端（consent.found_in）。
    文件名、文件夹名比整段：「欧路词典」不是。日期开头的，Obsidian 里的都算（开着哪个文件夹，标题里写的不一定是上面几个）。"""
    file, *rest = title_parts(window)
    return (app in OWN_APPS or any(t in (window or "") for t in OWN_TITLES) or file in OWN_FILES
            or re.fullmatch(r"\d{4}-\d\d-\d\d", file) is not None and (app == "Obsidian" or any(x in OWN_FOLDERS for x in rest)))


# 认哪些设备写的 App 记录：入口自己，和配对过的 App（吊销前写的照样算）。这个来源只有本机进程写得进去
# （8090 的收件接口和手机的上传都不收，ingest.LOCAL_SOURCES）：入口自己写的记在 dev_secretary 名下，替 App 写的
# （你发的消息、改的提醒）记在那台设备名下。读的时候再按设备认一遍。
TRUSTED_SQL = ("(r.device_id = 'dev_secretary' OR r.device_id IN"
               " (SELECT device_id FROM devices WHERE sign_pub IS NOT NULL))")
