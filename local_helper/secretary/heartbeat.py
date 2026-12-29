"""心跳（docs/秘书后台.md「主动」）：入口里一个定时器，每 30 分钟（整点、半点）一次，只在允许的时段里干活
（默认 9–21 点，这台 Mac 的时区，.env 的 LOCAL_HELPER_PROACTIVE_HOURS；你有管这个的习惯就照习惯，rules.py）。每次做这几件事：
  a. 到点的推断跟进（followups.handle）。
  b. 检查系统是不是好的（health）：投影器停着、后台活一直出错、常驻任务没在干活、采集器有收不进来的、磁盘快满了、删除规则照着
     做不成、删除有没做完的、文件库少了文件、本地模型用不了超过 30 分钟，在“秘书”对话里
     发一条 job_failed，写清什么坏了、从什么时候起、去哪看；断一次说一条，好了把那一条改成好了的（outages.py）。
     有记录没处理成、推送没送到、采集器丢了：没有“好了”这一说，同一个问题一天说一次（server.failed），说过以后又出的第二天一起说。分清“坏了”和“本来就没有
     数据”：不看来源有多久没新数据（电脑没人用、屏幕关着时本来就没有），看采集器的书签；拿不准的信号（投影器没往前走、后台活报错、
     常驻任务不在干活……）连着 25 分钟以上都在才说。后台任务自己抛错不等心跳，当场就说（server.job_error）。
  c. 检查清单 docs/检查清单.md（用户用 Obsidian 改，不进 git）：到了该看的条目，用秘书网关本机的三步（定查什么 → 查资料
     → 挑资料；什么都不发）找还没给它看过的资料（晚到的、晚写出来的也在内，looked.py），再让本地模型判断“现在有没有值得告诉他的”，有就发（reason heartbeat），没有不出声。判断时带上
     清单最近说过的几条（不分是哪一行说的），说过的不重复。改了几个字的那一行接着看（line_ids）。每条单独调模型，不带无关的上下文。这一行自己写着别往外说的，
     照着它说出来的话不发云端（consent.py「出处」）：写下就认，不等到该看它（checklist.py）。清单写错：整份不看，发一条 job_failed，改对了那一条就写成好了的。
     看清单以前，先看他说过条件到了就告诉他的（「房东要是回邮件了就告诉我」，记在习惯里，watched）：每 2 小时一次，看法一样，名额一起算。
  d. 学（learn.py）：看你改过的，该问的问“以后都这样吗”；上周的数没说过就说。
判断新见到的名字是不是你的隐私不在心跳里：入口另有一个循环，本地模型空着就判（names.py）。
跟进、清单、“以后都这样吗”的消息合起来，每个本地日最多 3 条（你有管这个的习惯就照习惯）；超出的留在那里，
到下一个允许的时段（第二天）再处理。每周的数不占条数。
决定记录（decisions.py）：清单的一条说了，和消息一起写一条（told，用到的资料）；没什么要说的不写（每次心跳都有），
App 读的时候从 audit.check 按天、按项数出来。跟进压住没说的见 followups.py。
local-helper secretary beat 让正在跑的入口马上跑一次（不看时段，名额照算）；每次心跳的结果写一条 audit.beat。
明说的提醒到点就发（server.fire_due），不占名额、不受时段限制；job_failed 也不占名额。
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx

from .. import authorization, erase, query
from ..contracts import Conflict
from ..gateway import Erased, Gateway, error_text
from ..inference import BadAnswer, ModelUnavailable, NotPermitted, schema
from . import (AUDIT_BEAT, AUDIT_CHECK, INBOX, PROACTIVE, PUSH_SENT, SERVER, SOURCE, authority, checklist, consent, decisions, followups, learn, ledger,
               looked, memory, outages, rules, watches, when)
from .checklist import TEMPLATE, ChecklistError, Item, line_ids
from .push import RING_FOR
from .when import day_time

log = logging.getLogger("local_helper.secretary")

BEAT = 1800.0          # 每 30 分钟一次
DAILY = 3              # 跟进、清单、“以后都这样吗”的消息，每个本地日最多几条（默认；习惯能改，rules.py）
API, PROJECTOR, SCREENPIPE = "local-helper.api", "local-helper.projector", "com.screenpipe.agent"
SERVICES = (API, PROJECTOR, "local-helper.screenpipe", SCREENPIPE)
FROM_SCREENPIPE = f"collector:{erase.SCREEN}"          # 搬 Screenpipe 的采集器（collectors/screenpipe.py）停住了
API_URL = "http://127.0.0.1:8090/healthz"              # launchd/local-helper.api.plist
DISK_LOW = 20                                          # 磁盘剩下不到这么多 GB 就说（一年大约长 61 GB）
MODEL_DOWN = timedelta(minutes=30)     # 本地模型连不上多久才说
MODEL_GRACE = timedelta(minutes=10)    # 常驻任务重启后头 10 分钟连不上局域网是已知的（docs/模型接口.md），不算
PERSIST = timedelta(minutes=25)        # 拿不准的问题（投影器没往前走、常驻任务不在跑……）连着这么久都在才说
UNSAID = timedelta(days=7)             # 出过的事（有记录没处理成、推送没送到）多久以内的、没说过就说
OUT = tuple(c.__name__ for c in (ModelUnavailable, *ModelUnavailable.__subclasses__()))      # 后台活说是模型用不了：再问模型一句，它也不成算模型的毛病，它答得了才算后台活停着
HEALTH = ("model", "choice", "projector", "worker", "service", "collector", "disk", "rules", "unerased", "missing")     # 系统检查看的几种毛病（outages.KINDS）
SAID = 5               # 判断清单的一条时，带上清单最近说过的几条

# check-4：资料里带引号、代码时回答常不成 JSON，输出前另起一行写引原话用「」、不照抄 ``` 和换行。写进“只输出一个 JSON”那句里的两版
# （check-2、check-3）说不说变了：要回的邮件 4/8 没说、35 元的正常消费 8/8 说了（docs/模型接口.md「话里带引号」）
CHECK_VERSION = "check-4"

CHECK_SCHEMA = schema(tell={"type": "boolean"}, message={"type": "string"}, alert={"type": "string"})
# 有习惯时（memory.py）：带上习惯，多写一样 habit（照着哪条定的）；没有习惯时用上面的，一字不差
CHECK_SCHEMA_H = schema(tell={"type": "boolean"}, message={"type": "string"}, alert={"type": "string"},
                        habit=memory.HABIT_PROP)

def hours(s) -> tuple[int, int]:
    a, b = (int(x) for x in s.proactive_hours.split("-"))
    return a, b


@dataclass
class Limits:
    """一天的时段和条数，各是照哪条习惯的（rules.Way；照默认的，habit 是 None）。"""
    window: tuple[int, int]
    window_way: rules.Way
    daily: int
    daily_way: rules.Way


def limits(app, day: date) -> Limits:
    with app.pool.connection() as conn:
        return _limits(conn, hours(app.s), day)


def _limits(conn, default_hours, day: date) -> Limits:
    hs = memory.governing(conn)
    return Limits(*rules.window(hs, default_hours, day), *rules.daily(hs, DAILY, day))


def in_window(window: tuple[int, int], now: datetime) -> bool:
    return rules.within(window, now.hour)


def day_start(now: datetime) -> datetime:
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def left(app, now: datetime, daily: int) -> int:
    """今天（本地日）还能发几条跟进、清单、“以后都这样吗”的消息（daily：每天几条）。按今天发出过的算，彻底删掉的也算
    （erase.py）：删掉的行只剩种类和时间，看不出是哪一种主动消息，一律算进名额（宁可少发）。一条有几版的（outages.py）
    算一条，算在头一版那天。"""
    with app.pool.connection() as conn:
        return _left(conn, now, daily)


def _left(conn, now: datetime, daily: int) -> int:
    used = conn.execute(
        "SELECT count(*) AS n FROM (SELECT min(t_event) AS t FROM records WHERE source_id = %s AND kind = %s AND device_id = %s"
        " AND (erased_by IS NOT NULL OR payload->>'reason' IN ('followup', 'heartbeat', 'learn')) GROUP BY ext_id) m"
        " WHERE t >= %s AND t < %s", (SOURCE, PROACTIVE, SERVER, day_start(now), day_start(now) + timedelta(days=1))).fetchone()["n"]
    return max(0, daily - used)


def authorize(conn, now: datetime, reason: str, *, default_hours=None) -> None:
    """最终写入时重读用户禁令和用量。手动心跳可略过默认时段，不能略过用户的时段。"""
    if reason == "followup":
        authority.require(conn, "followup")
    lim = _limits(conn, default_hours or (0, 24), now.date())
    if (default_hours or lim.window_way.habit) and not in_window(lim.window, now):
        raise Conflict("forbidden", policy=lim.window_way.habit["id"] if lim.window_way.habit else "hours", retryable=False)
    if not _left(conn, now, lim.daily):
        raise Conflict("forbidden", policy=lim.daily_way.habit["id"] if lim.daily_way.habit else "daily", retryable=False)


# ───────────── 检查清单 ─────────────

def last_checked(conn, ids: list[str]) -> datetime | None:
    """清单里编号是 ids 的那一条（line_ids）上次看的时刻。"""
    return conn.execute("SELECT max(t_event) AS t FROM records WHERE source_id = %s AND kind = %s AND device_id = %s"
                        " AND erased_by IS NULL AND payload->>'item_id' = ANY(%s) AND payload->>'error' IS NULL",
                        (SOURCE, AUDIT_CHECK, SERVER, ids)).fetchone()["t"]


def watched(conn) -> list[tuple[Item, dict]]:
    """他说过条件到了就告诉他的（「房东要是回邮件了就告诉我」，记着的习惯里的，memory.watches）：和清单上的一样看，每 2 小时一次。编号就是那条习惯的。"""
    return [(Item(e["id"], e["line"], timedelta(hours=2), "每 2 小时"), e) for e in memory.habits(conn) if memory.watches(e)]


def check(app, item: Item, ids: list[str], now: datetime, last: datetime | None, habit: dict | None = None) -> bool:
    """看一条（ids：line_ids，last：last_checked；habit：不是清单上的，是记着的这条习惯，watched）：这一行说没说别往外发，还没认过的先认（consent.line；连不上本机模型就不看）；找资料，判断要不要说，要说就发。返回发没发。每看一条写一条 audit.check；要说的，消息和留底同一批写，
    写成了才推送。这期间有记录被彻底删了（写的时候拿着收件的锁查，Entrance.write 的 since）：这一次作废，消息、留底、推送都没有，
    返回 False，下一次心跳再看。"""
    assistant, t0 = app.assistant, time.monotonic()
    with app.pool.connection() as conn:
        top = erase.ledger_top(conn)
        authorization.as_model(conn, assistant.url)          # 没获准给本地模型的，不算“还没给它看过的”
        fresh = looked.fresh(conn, ids, now, last, item.every, app.ctx.embedder is not None)
    start = fresh.since
    rec = {"item_id": item.id, "was": ids[1:], "item": item.what, "every": item.every_said, "since": start.isoformat(), "plan": None,
           "found": None, "upto": None, "left": None, "picked": None, "tell": None, "message_id": None, "model": assistant.name,
           "prompt": CHECK_VERSION, "usage": {}, "took_ms": None, "error": None}
    try:
        stay = consent.line(app, item.id, item.what) if habit is None else habit.get("hush") is not False or not habit.get("privacy_version")
        gw = Gateway(app.pool, app.ctx, None, app.s, SERVER, assistant=assistant)            # 什么都不发
        look = {"usage": rec["usage"]}
        prep = gw.look(f"{item.what}（只看 {start.astimezone():%m-%d %H:%M} 以后的）", now.astimezone(when.zone(when.local_zone())), look, fresh=fresh)
        rec.update(plan=look["plan"], found=look["found"], picked=prep["materials"], **fresh.record(look["found"]))
        with app.pool.connection() as conn:
            said = conn.execute(
                "SELECT seq, kind, t_event, payload->>'text' AS text FROM records WHERE source_id = %s AND kind = %s AND device_id = %s"
                " AND erased_by IS NULL AND payload->>'check_id' IS NOT NULL ORDER BY seq DESC LIMIT %s", (SOURCE, PROACTIVE, SERVER, SAID)
            ).fetchall()
            # 只给模型看的那几条习惯（程序照办的不给，受限来源不自动加入）
            hs = consent.offer(conn, memory.for_model(memory.habits(conn)), top)
            seen = consent.drawn(conn, rec["found"], top) | consent.given(conn, hs, top)
            # 清单说过的几句，给它看只为不重复说：不能发的不给，不然有一句不能发，以后句句不能发。这一次说出来的本来就不能发（这一行自己写着
            # 别往外说、查到的是不发的那一类）：全给，不然同一件事每次都说一遍
            if not (stay or consent.held(conn, {"now": seen})):
                said = consent.offer(conn, said, top)
            seen |= ({consent.Typed(consent.CHECKLIST, item.id)} if habit is None else consent.recalled([habit], top)) | consent.given(conn, said, top)
        rec["prompt"] = followups.version(CHECK_VERSION, hs)
        ans, rec["usage"]["check"] = gw.assistant.read("check:habits" if hs else "check", dict(
            what=item.what, every=item.every_said, now=day_time(now), last=day_time(start.astimezone()),
            materials="\n".join(f"- {m}" for m in prep["materials"]) or "（没有）",
            said="\n".join(f"- [{r['t_event'].astimezone():%m-%d %H:%M}] {r['text']}" for r in reversed(said)) or "（没有）",
            habits=memory.block(hs)), CHECK_SCHEMA_H if hs else CHECK_SCHEMA)
        app.model_ok()
        rec["model"] = rec["usage"]["check"]["model"]
        tell, msg, alert = ans.get("tell"), ans.get("message"), ans.get("alert")
        if not (isinstance(tell, bool) and isinstance(msg, str) and isinstance(alert, str) and (not tell or msg.strip())):
            raise BadAnswer("看清单的回答不对", json.dumps(ans, ensure_ascii=False))
        rec["tell"] = tell
        if tell:
            rec["message_id"] = str(uuid.uuid4())
            audit = _audit(item, now, rec, t0)
            told = decisions.told(item.id, item.what, rec["found"], audit["ext_id"], rec["message_id"], rec["model"],
                                  rec["prompt"], audit["t_event_ms"])
            app.say(INBOX, "heartbeat", msg.strip(), alert.strip()[:60] or msg.strip(), since=top, seen=seen, extra={"check_id": item.id},
                    also=[audit, decisions.follow(told, memory.pick(ans.get("habit"), memory.offered(hs)))],
                    message_id=rec["message_id"])
        else:
            app.write([_audit(item, now, rec, t0)], since=top)
    except Erased:
        log.info("看清单「%s」：看的时候有记录被彻底删了，这一次作废", item.id)
        return False
    except Exception as e:
        rec.update(error=error_text(e), message_id=None)           # 出错时消息没写成（消息和留底同一批写）
        try:
            app.write([_audit(item, now, rec, t0)], since=top)
        except Erased:                               # 留底作废（出错原因里可能抄着读过的话）；出的错照样报
            log.info("看清单「%s」：看的时候有记录被彻底删了，这一次的留底不写", item.id)
        raise
    return bool(rec["tell"])


def _audit(item: Item, now: datetime, rec: dict, t0: float) -> dict:
    """这一次看清单的留底（audit.check）。"""
    rec["took_ms"] = round((time.monotonic() - t0) * 1000)
    return ledger.record(AUDIT_CHECK, f"{item.id}/{ledger.now_ms()}", rec, int(now.timestamp() * 1000))


def go_over(app, now: datetime, out: dict, daily: int) -> None:
    """看到了该看的条目，先看他说过条件到了告诉他的（watched）；out 里记：一共有几条（items）、看了几条（checked）、说了几条（told）。没有清单这个文件：建一个只有写法说明和两条关掉的例子的。"""
    with app.pool.connection() as conn:
        told_to = watched(conn)
    if not _go_over(app, now, out, daily, [(item, [item.id], e) for item, e in told_to]):
        return
    path = Path(app.s.checklist)
    if not path.exists():
        path.write_text(TEMPLATE)
        log.info("建了检查清单：%s", path)
    items = checklist.read(app.memory_files(), path)
    _go_over(app, now, out, daily, [(item, None, None) for item in items])


def _go_over(app, now: datetime, out: dict, daily: int, items: list[tuple[Item, list[str] | None, dict | None]]) -> bool:
    """一条一条看：（条目，它的编号，是哪条习惯）；编号没给的是清单上的（line_ids）。返回还能不能接着看（今天说满了、连不上模型：不能）。"""
    out["items"] += len(items)
    for item, ids, habit in items:
        if left(app, now, daily) <= 0:
            return False
        with app.pool.connection() as conn:
            ids = ids or line_ids(conn, item, [x for x, _, _ in items])
            last = last_checked(conn, ids)
        if last is not None and now - last < item.every - timedelta(seconds=BEAT / 2):
            continue
        out["checked"] += 1
        try:
            out["told"] += app.asking(lambda: check(app, item, ids, now, last, habit))
        except ModelUnavailable as e:
            app.model_failed(e)
            return False                             # 连不上：这次的都不看了，留到下次
        except Exception as e:  # noqa: BLE001 —— 这一条出错告诉用户，别的接着看
            app.job_error("check", "看检查清单", e)
    return True


# ───────────── 系统检查 ─────────────

def working(label: str) -> bool:
    """常驻任务在不在干活：launchctl list <名字> 里有 "PID" 这一行；收件接口还要答得出话，进程在、不回话的，采集器一样送不进来。"""
    r = subprocess.run(["launchctl", "list", label], capture_output=True, text=True)
    if r.returncode or '"PID" =' not in r.stdout:
        return False
    if label != API:
        return True
    try:
        return httpx.get(API_URL, timeout=10, trust_env=False).status_code == 200
    except httpx.TransportError:
        return False


class Health:
    """系统检查的记性（在入口的内存里）：上次看到的毛病各从什么时候起、各投影器停在哪儿和从什么时候起。
    出过的事说到哪儿了不在这里：说出去的那一次记在 audit.beat 的 told 里（until、pushes），重启了接着算。
    拿不准的问题连着 25 分钟以上都在才说（定时的心跳就是连着两次；中间手工跑的心跳不会让它提前说）。"""

    def __init__(self) -> None:
        self.first: dict[str, datetime] = {}
        self.cursors: dict[str, tuple[int, datetime]] = {}

    def run(self, app, now: datetime) -> tuple[dict[str, datetime], list[str], list[str], list[tuple[str, str, dict]]]:
        """返回（断着的 {编号: 从什么时候起}，看到了、还要再看看的编号，看一眼说不准的编号，
        出过的事、还没说过的 [(编号, 一句话, 说了的话在留底里记说到哪儿了)]）。"""
        seen: dict[str, datetime] = {}                   # 现在有的毛病 → 从什么时候起
        unsure: list[str] = []                           # 入口起来后第一眼就落后的投影器：正在处理还是停着，下一次才知道
        still: dict[str, datetime] = {}                  # 后面有记录、没往前走、也没说为什么的投影器 → 从什么时候起
        recent = day_start(now - UNSAID)                 # 出过的事往回看到哪儿：整天，丢了的只记着是哪天发现的
        events: list[tuple[str, str, dict]] = []
        out: list[str] = []                              # 后台活刚说过模型用不了的
        app.catch_up()                                   # 投影器 chat 入口自己也跑：先追上，不算它停着
        with app.pool.connection() as conn:
            head = conn.execute("SELECT coalesce(max(seq), 0) AS m FROM records").fetchone()["m"]
            for r in conn.execute("SELECT name, cursor_seq, last_error, state FROM projections ORDER BY name"):
                name, st, cur = r["name"], r["state"] or {}, r["cursor_seq"]
                before = self.cursors.get(name)
                if before is None or cur != before[0] or cur >= head:
                    self.cursors[name] = (cur, now)
                if r["last_error"]:
                    seen[f"projector:{name}"] = self.first.get(f"projector:{name}", now)
                elif cur < head and before is None:
                    unsure.append(f"projector:{name}")
                elif cur < head and cur == before[0]:                    # 后面有记录，从上次看到现在没往前走
                    still[f"projector:{name}"] = self.cursors[name][1]
                err_at = st.get("error_at") and datetime.fromisoformat(st["error_at"])
                if st.get("error") and err_at and now - err_at < timedelta(minutes=15):
                    if st["error"].startswith(OUT):
                        out.append(f"worker:{name}")
                    else:
                        seen[f"worker:{name}"] = self.first.get(f"worker:{name}", now)
                if name == erase.EraseRulesProjector.name:
                    for key, wrong in (("rules", st.get("rules_error")), ("unerased", st.get("files_errors")),
                                       ("missing", any((st.get("files_check") or {}).get(k) for k in ("files", "batches")))):
                        if wrong:
                            seen[key] = self.first.get(key, now)
            told = conn.execute("SELECT t->>'problem' AS key, t->>'until' AS until, t->'pushes' AS pushes, t->'lost' AS lost FROM records r,"
                                " jsonb_array_elements(r.payload->'health'->'told') t WHERE r.source_id = %s AND r.kind = %s AND r.t_event >= %s ORDER BY r.seq",
                                (SOURCE, AUDIT_BEAT, recent)).fetchall()
            until = {t["key"].removeprefix("records:"): t["until"] for t in told if t["until"]}
            upto = min(now, looked.settled(conn))        # 先看这个再数：正在记的那几条，下次还数得到
            for r in conn.execute(
                    "SELECT name, count(*) AS n FROM projection_errors LEFT JOIN unnest(%s::text[], %s::timestamptz[]) u(name, until) USING (name)"
                    " WHERE at >= COALESCE(until, %s) AND name <> 'screen_descriptions' GROUP BY name",
                    (list(until), list(until.values()), recent)):
                events.append((f"records:{r['name']}", f"投影器 {r['name']} 有 {r['n']} 条记录没处理成。用 local-helper status "
                               "看 errors，日志在 projector.log。", {"until": upto.isoformat()}))
            for r in conn.execute("SELECT source_id, cursor FROM sources ORDER BY source_id"):
                stuck, lost = query.bookmark(r["cursor"])
                key = f"lost:{r['source_id']}"
                if stuck:
                    seen[f"collector:{r['source_id']}"] = self.first.get(f"collector:{r['source_id']}", now)
                before = next((t["lost"] for t in reversed(told) if t["key"] == key), {})
                new = {where: x for where, x in lost.items() if x["n"] > before.get(where, 0) and x["day"] >= str(recent.date())}
                if new:
                    events.append((key, f"采集器 {r['source_id']} 有丢了、找不回来的。" + "；".join(query.gone(*x) for x in new.items()) + "。",
                                   {"lost": {where: x["n"] for where, x in lost.items()}}))
            busy, said, lost = set(app.pusher.tasks.values()), {x for t in told for x in t["pushes"] or []}, []
            rows = conn.execute(
                    "SELECT DISTINCT ON (coalesce(s.payload->>'message_id', s.ext_id), s.payload->>'device_id') s.ext_id, s.payload, s.t_event,"
                    " (m.payload->>'rang_ms')::bigint AS rang FROM records s LEFT JOIN records m ON m.source_id = s.source_id"
                    "  AND m.kind = %s AND m.ext_id = s.payload->>'message_id' AND m.erased_by IS NULL"
                    " WHERE s.source_id = %s AND s.kind = %s AND s.t_event >= %s AND s.erased_by IS NULL"      # 删掉的版本内容是空的
                    # 他删了的消息、解除了配对的手机，没送到不用说
                    "  AND NOT s.payload ? 'erased' AND NOT EXISTS (SELECT 1 FROM devices d WHERE d.device_id = s.payload->>'device_id' AND d.revoked_at IS NOT NULL)"
                    " ORDER BY coalesce(s.payload->>'message_id', s.ext_id), s.payload->>'device_id', s.seq DESC",
                    (PROACTIVE, SOURCE, PUSH_SENT, recent)).fetchall()
            busy |= set(app.pusher.tasks.values())       # 查的这一会儿刚开始送、刚送完的，也算在送
            for r in rows:
                # 到点的提醒没送成的半小时里一直在再送：满了半小时才算没送到。别的，没有任务在等着再送就是没送到（等着的时候入口重启了，也是）
                ended = datetime.fromtimestamp(r["rang"] / 1000 + RING_FOR, now.tzinfo) if r["rang"] else r["t_event"]
                p = r["payload"]
                if p["status"] != 200 and ended <= now and r["ext_id"] not in said and (r["rang"] or (p["message_id"], p["device_id"]) not in busy):
                    lost.append(r)
            if lost:
                p = max(lost, key=lambda r: r["t_event"])["payload"]
                why = f"Apple 回 {p['status']} {p['reason'] or ''}".strip() if p["status"] else "连不上 Apple 的推送服务"
                events.append(("push", f"有{'一' if len(lost) == 1 else f' {len(lost)} '}条推送没发到手机（{'' if len(lost) == 1 else '最近一条：'}{why}，设备 {p['device_id']}）。"
                               "用 local-helper secretary devices 看看这台设备，日志在 secretary.log。", {"pushes": [r["ext_id"] for r in lost]}))
        for label in SERVICES:
            if not app.working(label):
                seen[f"service:{label}"] = self.first.get(f"service:{label}", now)
        if f"service:{SCREENPIPE}" in seen and seen.pop(FROM_SCREENPIPE, None):      # 那头停了，搬运器才停住的：只说那头。它起来了搬运器还停着，从那时候起再算
            unsure.append(FROM_SCREENPIPE)
        whole = f"service:{PROJECTOR}"
        if whole in seen or len(still) > 1:              # 一起停着的：是那个进程的事，说它一条就够。各说过的那几条先不动，不当好了
            seen[whole] = min([*still.values(), *([seen[whole]] if whole in seen else [])])
            unsure += still
        else:
            seen |= still
        if len(unsure) > 1:                              # 第一眼看不出的，也看不出整个进程停没停
            unsure.append(whole)
        if app.assistant is not None:
            try:                                         # 状态页是好的、一问就出错也算断了：记着断了的、后台活说用不了的，真的问成一次才算好的
                if app.model_down is None and app.no_choice is None and not out:
                    app.assistant.idle()
                else:
                    app.assistant.ping()
                    app.model_ok()
                    seen |= {key: self.first.get(key, now) for key in out}      # 模型答得了，它却用不了（要用的状态页、数 token 坏了）：是后台活停着
            except ModelUnavailable as e:
                app.model_failed(e)
                unsure += out                            # 模型断着，后台活自己好没好看不见
        broken = {k: t for k, t in seen.items() if now - t >= PERSIST}
        if shutil.disk_usage(app.ctx.blobs.root).free < DISK_LOW * 1e9:       # 看得准：当场就说。真满了就什么都写不进去了
            broken["disk"] = seen["disk"] = self.first.get("disk", now)
        if app.no_choice is not None:                    # 没问到模型：它好没好不知道，说过的那一条先不动
            seen["choice"] = app.no_choice
            unsure.append("model")
        elif app.model_down is not None:
            seen["model"] = app.model_down[0]
        for key in ("choice", "model"):
            if key in seen and now - max(seen[key], app.started + MODEL_GRACE) >= MODEL_DOWN:
                broken[key] = seen[key]
        self.first = seen
        return broken, [k for k in seen if k not in broken], unsure, events


# ───────────── 一次心跳 ─────────────

def beat(app, now: datetime, *, force: bool = False, beat_id: str | None = None) -> dict | None:
    """心跳一次（在后台线程里）。时段外什么都不做；force（local-helper secretary beat）不看时段，名额照算。
    几件事各自出错：告诉用户（job_failed），接着做下一件；出错时连告诉用户都做不到（比如数据库断了）就往上抛，
    心跳循环带着整个入口退出，launchd 重新拉起来。做完写一条 audit.beat（这一次的结果），返回它。
    时段外也读回记忆的两个文件（memory.sync）：你夜里改的，下一轮就用上。"""
    app.sync_memory()
    if app.assistant is not None:
        app.fill_memory()                              # 时段、每天几条照习惯定：刚写的习惯要先认出来
    lim = limits(app, now.date())
    if not force and not in_window(lim.window, now):
        return None
    t0 = time.monotonic()
    out = {"trigger": "command" if force else "timer", "at": now.isoformat(),
           "limits": {"hours": list(lim.window), "hours_habit": lim.window_way.habit and lim.window_way.habit["id"],
                      "daily": lim.daily, "daily_habit": lim.daily_way.habit and lim.daily_way.habit["id"]},
           "followups": {"due": 0, "sent": 0, "done": 0, "skipped": 0, "errors": 0},
           "health": {"told": [], "known": [], "fixed": [], "watching": []},
           "checklist": {"items": 0, "checked": 0, "told": 0, "error": None},
           "learn": {"asked": 0, "sent": 0, "weekly": False}, "left": None, "took_ms": None}

    def followup() -> None:
        f = out["followups"]
        for rid in followups.due(app, now):
            f["due"] += 1
            if left(app, now, lim.daily) <= 0:     # 名额用完：留到下一个允许的时段（第一次压住时写一条决定记录）
                followups.hold(app, rid, now, lim.daily, lim.daily_way)
                continue
            try:
                f[app.asking(lambda: followups.handle(app, rid, now, lambda day: limits(app, day)))] += 1
            except NotPermitted as e:                # 只是这一条要看的来源没获准：它留着，别的接着处理
                app.model_failed(e)
                f["errors"] += 1
            except ModelUnavailable as e:
                app.model_failed(e)
                f["errors"] += 1
                return                               # 连不上：这次的都不处理了，留到下次
            except Exception as e:  # noqa: BLE001 —— 这一条出错告诉用户，别的接着处理
                f["errors"] += 1
                app.job_error("followup", "处理到点的跟进", e)

    def health() -> None:
        broken, watching, unsure, events = app.health.run(app, now)
        h = out["health"]
        why = {"disk": f"{DISK_LOW} GB", **({"model": app.model_down[1]} if app.model_down else {})}
        h.update(outages.settle(app, now, HEALTH, broken, watching=watching + unsure, detail=why), watching=watching)
        for key, text, upto in events:                    # 今天说过的（known）先不说，也不算说到了：明天连着后来的一起说
            if app.failed(key, text, since=None, seen=set()):
                h["told"].append({"problem": key, "text": text, **upto})
            else:
                h["known"].append({"problem": key, "text": text})

    def check_list() -> None:
        # Structured watches use only their approved sources and need no model.
        if in_window(lim.window, now):
            with app.pool.connection() as conn:
                tasks = [e for e in memory.habits(conn) if watches.registered(e)]
            for task in tasks:
                if left(app, now, lim.daily) <= 0:
                    break
                out["checklist"]["items"] += 1
                try:
                    sent = watches.poll(app, task, now)
                except (Conflict, Erased, OSError):
                    continue  # No advance on revoked authority, stale state or missing original.
                if sent is not None:
                    out["checklist"]["checked"] += 1
                    out["checklist"]["told"] += int(sent)
        if app.assistant is None:
            return
        wrong, why = {}, {}
        try:
            go_over(app, now, out["checklist"], lim.daily)
        except ChecklistError as e:
            log.warning("检查清单写错了，这次没看")
            wrong, why, out["checklist"]["error"] = {"checklist": now}, {"checklist": str(e)}, f"第 {e.line} 行写错了"      # 他写的字不进留底：audit.beat 删不到
        outages.settle(app, now, ("checklist",), wrong, detail=why)

    def learning() -> None:
        lr = out["learn"]
        lr["weekly"] = lim.daily > 0 and learn.weekly(app, now)
        lr["asked"] = learn.pushes(app, now) + learn.consider(app, now)
        lr["sent"] = learn.send(app, now, lambda: left(app, now, lim.daily))

    for name, label, part, needs_model in (("followup", "处理到点的跟进", followup, True),
                                           ("health", "检查系统", health, False),
                                           ("checklist", "看检查清单", check_list, False),
                                           ("learn", "学你改过的", learning, False)):
        if needs_model and app.assistant is None:
            continue
        try:
            part()
        except Exception as e:  # noqa: BLE001 —— 告诉用户，接着做下一件
            app.job_error(name, label, e)
    out.update(left=left(app, now, lim.daily), took_ms=round((time.monotonic() - t0) * 1000))
    app.write([ledger.record(AUDIT_BEAT, beat_id or f"timer-{ledger.now_ms()}", out, int(now.timestamp() * 1000))],
              since=None)                            # 只有几个数、习惯的编号和后台的毛病（投影器、常驻任务、清单哪一行写错）
    f = out["followups"]
    log.info("心跳（%s）：跟进到点 %d 条、发了 %d 条、悄悄完成 %d 条；系统问题新说了 %d 个、好了 %d 个；清单看了 %d 条、说了 %d 条；"
             "今天还能说 %d 条；用了 %.1f 秒", "手工" if force else "定时", f["due"], f["sent"], f["done"],
             len(out["health"]["told"]), len(out["health"]["fixed"]), out["checklist"]["checked"], out["checklist"]["told"], out["left"],
             time.monotonic() - t0)
    return out
