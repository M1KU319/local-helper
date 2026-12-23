"""后台的毛病在“秘书”对话里怎么说（docs/秘书后台.md「心跳」）：断一次说一条，好了就把那一条改成好了的。

只管看得出好没好的这几种（KINDS）。看事件的（有几条记录没处理成、推送被拒、后台任务自己出错）没有“好了”这一说，
一天说一次，见 server.failed。
一条是一个 chat.proactive（reason job_failed），带 problem（哪个毛病）、since_ms（从什么时候起）、fixed_ms（什么时候好的，
还断着是 null）。改一条就是同一个 message_id 再写一版，created_ms 记着头一次说的时刻；不推送，App 在原来的位置换成新的。
  · 没好：隔天也不再说。入口重启了，也照这一条的 since_ms 接着算。
  · 好了：写成好了的。
  · 同一天又断：接着用今天那一条，从新的时刻算起。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from . import AUDIT_BEAT, INBOX, PROACTIVE, SERVER, SOURCE, ledger

# 种类 → 谁、怎么了、断着的时候还要说的。编号写成 种类 或 种类:名字，{0} 是名字（检查清单的是哪一行怎么不对）
KINDS = {
    "model": ("Windows 那台的本地模型", "连不上",
              "筛提醒、跟进、检查清单都停着。看看那台电脑开着没有（地址见 docs/模型接口.md）。"),
    "projector": ("投影器 {0} ", "停着", "后面的记录没处理。原因用 local-helper status 看（last_error），日志在 projector.log。"),
    "worker": ("投影器 {0} 的后台活", "一直出错",
               "看图描述、总结跟着停了。原因用 local-helper status 看，日志在 projector.log。"),
    "service": ("常驻任务 {0} ", "没在跑", "用 launchctl print gui/$(id -u)/{0} 看它的状态，日志在 data/logs/ 下。"),
    "checklist": ("检查清单", "有一行写错", "整份没看：{0}。改好这一行就行。"),
}


def words(key: str, since: datetime, end: datetime | None, detail: str = "") -> dict:
    """这一条现在该写的：断着的说从什么时候起，好了的说从什么时候到什么时候。"""
    kind, _, name = key.partition(":")
    who, what, more = (x.format(name or detail) for x in KINDS[kind])
    if end is None:
        said = f"{who}从 {_at(since)} 起{what}"
        text = f"{said}，{more}"
    else:
        till = f"{end:%H:%M}" if end.date() == since.date() else _at(end)
        said = f"{who.strip()} {_at(since)} 到 {till} {what}，现在好了"
        text = f"{said}。"
    return {"text": text, "summary": said, "since_ms": ledger.ms(since), "fixed_ms": end and ledger.ms(end)}


def settle(app, now: datetime, kinds: tuple[str, ...], broken: dict[str, datetime], *, watching: list[str] = (),
           detail: str = "") -> dict[str, list[dict]]:
    """把这几种毛病的消息写成现在的样子。broken：断着的（编号 → 从什么时候起）；watching：还说不准断没断的（说过的那条先不动）。
    返回这次说了的（told）、说过还没好的（known）、好了的（fixed）。"""
    out: dict[str, list[dict]] = {"told": [], "known": [], "fixed": []}
    recs: list[dict] = []
    known: set[str] = set()
    today: dict[str, dict] = {}                      # 今天说过、已经好了的：又断了接着用

    def rewrite(p: dict, new: dict) -> dict:
        p = {**p, **new}
        recs.append(ledger.record(PROACTIVE, p["message_id"], p, ledger.ms(now)))
        return p

    with app.fail_lock:
        with app.pool.connection() as conn:
            for m in _messages(conn, kinds):
                p, key = m["payload"], m["payload"]["problem"]
                said = _time(p["created_ms"]) if "created_ms" in p else m["t_event"].astimezone()
                if p.get("fixed_ms") is None:
                    end = None if key in broken or key in watching else now
                    since, end = (_time(p["since_ms"]), end) if "since_ms" in p else _old(conn, key, p["text"], said, end)
                    new = words(key, since, end, detail)
                    if new["text"] != p["text"]:
                        p = rewrite(p, {**new, "created_ms": ledger.ms(said)})
                    if end is None:
                        known.add(key)
                        out["known"].append({"problem": key, "text": p["text"]})
                        continue
                    out["fixed"].append({"problem": key, "text": p["text"]})
                if said.date() == now.date():
                    today[key] = {**p, "created_ms": ledger.ms(said)}
        for key, since in broken.items():
            if key in known:
                continue
            new = words(key, since, None, detail)
            if key in today:
                rewrite(today[key], new)
            else:
                app.say(INBOX, "job_failed", new["text"], new["summary"],
                        extra={"problem": key, "since_ms": new["since_ms"], "fixed_ms": None})
            out["told"].append({"problem": key, "text": new["text"]})
        if recs:
            app.write(recs)
    return out


def _messages(conn, kinds: tuple[str, ...]) -> list[dict]:
    """这几种毛病的每一条现在的样子，先说的在前。"""
    return conn.execute(
        "SELECT * FROM (SELECT DISTINCT ON (ext_id) ext_id, seq, t_event, payload FROM records WHERE source_id = %s AND kind = %s"
        " AND device_id = %s AND erased_by IS NULL AND payload->>'reason' = 'job_failed'"
        " AND split_part(payload->>'problem', ':', 1) = ANY(%s) ORDER BY ext_id, seq DESC) m ORDER BY seq",
        (SOURCE, PROACTIVE, SERVER, list(kinds))).fetchall()


def _old(conn, key: str, text: str, said: datetime, end: datetime | None) -> tuple[datetime, datetime | None]:
    """2026-12-23 以前说的没记从什么时候起，好了也没人改。话里有“已经 N 分钟”的往回算，什么时候好的看它以后哪一次心跳里没有
    这个毛病了；别的从说的那一刻算。"""
    n = re.search(r"已经 (\d+) 分钟", text)
    if n is None:
        return said, end
    t = conn.execute("SELECT min(t_event) AS t FROM records WHERE source_id = %s AND kind = %s AND device_id = %s"
                     " AND erased_by IS NULL AND t_event > %s AND NOT jsonb_path_exists(payload,"
                     " '$.health.*[*] ? (@ == $k || @.problem == $k)', jsonb_build_object('k', %s::text))",
                     (SOURCE, AUDIT_BEAT, SERVER, said, key)).fetchone()["t"]
    return said - timedelta(minutes=int(n[1])), t.astimezone() if t else end


def _time(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000).astimezone()


def _at(t: datetime) -> str:
    return f"{t.month} 月 {t.day} 日 {t:%H:%M}"
