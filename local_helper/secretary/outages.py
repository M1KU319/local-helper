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

from datetime import datetime

from .. import erase
from ..gateway import Stale
from . import INBOX, PROACTIVE, SERVER, SOURCE, consent, ledger

# 种类 → 谁、怎么了、断着的时候还要说的。编号写成 种类 或 种类:名字，{0} 是名字，{1} 是这一次怎么不对（settle 的 detail；后台活的是 STOPPED）
KINDS = {
    "model": ("Windows 那台的本地模型", "用不了",
              "筛提醒、跟进、检查清单都停着。问它时：{1}。看看那台电脑开着没有、模型加载了没有（地址见 docs/模型接口.md）。"),
    "choice": ("在用哪个本地模型", "读不出来",
               "什么都没问它，筛提醒、跟进、检查清单都停着。在终端里用 local-helper model use 型号 重新定一次（有哪几个：local-helper model）。"),
    "projector": ("投影器 {0} ", "停着", "后面的记录没处理。原因用 local-helper status 看（last_error），日志在 projector.log。"),
    "worker": ("投影器 {0} 的后台活", "一直出错", "{1}。原因用 local-helper status 看，日志在 projector.log。"),
    "service": ("常驻任务 {0} ", "没在干活", "用 launchctl print gui/$(id -u)/{0} 看它的状态，日志在 data/logs/ 下。"),
    "collector": ("采集器 {0} ", "有收不进来的", "一直收不进来、那头又删了，就找不回来（Screenpipe 只留 7 天）。"
                  "哪几个、为什么用 local-helper status 看（stuck），日志在 data/logs/ 下。"),
    "disk": ("这台 Mac 的磁盘", "快满了", "只剩不到 {1}。满了以后什么都记不进来，提醒也不响。腾出一些地方。"),
    "rules": ("删除规则", "照着做不成", "到了时间该删的图都没删。哪一行写错、为什么用 local-helper status 看（erase_rules 的 rules_error）。"),
    "unerased": ("删除", "有没做完的", "每分钟再试。还剩什么、为什么用 local-helper status 看（erase_rules 的 files_errors）。"),
    "missing": ("文件库", "少了文件", "记过的原件（截图、录音、附件）有的在磁盘上找不到了。少了几个用 local-helper status 看（erase_rules 的 files_check）。"),
    "dictionary": ("词典", "读不懂", "它读不出来就分不清哪些名字要换成代号，所以每一问都先不发、也不答。{1}。改好就行，我不动这个文件。"),
    "checklist": ("检查清单", "有一行写错", "整份没看：{1}。改好这一行就行。"),
}
# 后台活停了，跟着停的是什么
STOPPED = {"screen_descriptions": "看图描述停着，总结和日记也等着它", "screen_summaries": "总结和日记停着",
           "voice_transcripts": "口述备忘没转成文字，里面说的提醒也没建", "name_scan": "总账里的名字没接着认",
           "erase_rules": "删了没做完的、照规则删图都停着"}


def words(key: str, since: datetime, end: datetime | None, detail: str = "") -> dict:
    """这一条现在该写的：断着的说从什么时候起，好了的说从什么时候到什么时候。"""
    kind, _, name = key.partition(":")
    who, what, more = (x.format(name, detail or STOPPED.get(name, "")) for x in KINDS[kind])
    if end is None:
        said = f"{who}从 {_at(since)} 起{what}"
        text = f"{said}，{more}"
    else:
        till = f"{end:%H:%M}" if end.date() == since.date() else _at(end)
        said = f"{who.strip()} {_at(since)} 到 {till} {what}，现在好了"
        text = f"{said}。"
    return {"text": text, "summary": said, "since_ms": ledger.ms(since), "fixed_ms": end and ledger.ms(end)}


def settle(app, now: datetime, kinds: tuple[str, ...], broken: dict[str, datetime], *, watching: list[str] = (),
           detail: dict[str, str] = {}) -> dict[str, list[dict]]:
    """把这几种毛病的消息写成现在的样子。broken：断着的（编号 → 从什么时候起）；watching：还说不准断没断的（说过的那条先不动）；
    detail：编号 → 这一次怎么不对。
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
            top = erase.ledger_top(conn)
            for m in _messages(conn, kinds):
                p, key = m["payload"], m["payload"]["problem"]
                said = _time(p["created_ms"]) if "created_ms" in p else m["t_event"].astimezone()
                if p.get("fixed_ms") is None:
                    end = None if key in broken or key in watching else now
                    new = words(key, _time(p["since_ms"]), end, detail.get(key, ""))
                    if new["text"] != p["text"] and (end or key in broken):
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
            new = words(key, since, None, detail.get(key, ""))
            if key in today:
                rewrite(today[key], new)
            else:                                    # 清单写错的那一条抄着他写的一行，那一行说没说别往外说没认过
                app.say(INBOX, "job_failed", new["text"], new["summary"], since=None, seen={consent.UNCLEAR} if key == "checklist" else set(),
                        extra={"problem": key, "since_ms": new["since_ms"], "fixed_ms": None})
            out["told"].append({"problem": key, "text": new["text"]})
        if recs:
            try:
                app.write(recs, since=top)
            except Stale:                            # 这一刻有记录被彻底删了，要改的那几条可能在里面：下次心跳照新的改
                pass
    return out


def _messages(conn, kinds: tuple[str, ...]) -> list[dict]:
    """这几种毛病的每一条现在的样子，先说的在前。"""
    return conn.execute(
        "SELECT * FROM (SELECT DISTINCT ON (ext_id) ext_id, seq, t_event, payload FROM records WHERE source_id = %s AND kind = %s"
        " AND device_id = %s AND erased_by IS NULL AND payload->>'reason' = 'job_failed'"
        " AND split_part(payload->>'problem', ':', 1) = ANY(%s) ORDER BY ext_id, seq DESC) m ORDER BY seq",
        (SOURCE, PROACTIVE, SERVER, list(kinds))).fetchall()


def _time(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000).astimezone()


def _at(t: datetime) -> str:
    return f"{t.month} 月 {t.day} 日 {t:%H:%M}"
