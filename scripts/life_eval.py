"""一段编的日子：三个星期，照真的程序一天一天过，数它替他省了多少事、有没有越用越懂他。

不是一题一题考：前一天说的话、改过的主意、说过别做的事，后一天都算数。同一类的事（没说几点的提醒、查最新的说法、问家里人的事、网上报名……）
每周都有，第三周和第一周比得出学没学会。规矩也有只管一处的（周末的提醒另定一个钟点）：管到别处去就数出来。日子写在 life_one.py，怎么算对写在 life_kinds.py，怎么过写在 life_world.py。

  LOCAL_HELPER_VISION_URL=http://…:8080/v1 LOCAL_HELPER_VISION_MODEL=型号 \\
  LOCAL_HELPER_EMBED_URL=http://127.0.0.1:11434/v1 LOCAL_HELPER_EMBED_MODEL=qwen3-embedding:0.6b LOCAL_HELPER_TEST_DSN=…/local_helper_test_life \\
  python scripts/life_eval.py                    接着最近的那一份过到第 21 天，打出成绩；一份都没有就从头过
  python scripts/life_eval.py --until 7          只过到第 7 天；再叫一次 --until 14 就接着过
  python scripts/life_eval.py --new              从第 1 天重新过，另存一份（清空那个测试库；以前过的几份都留着）
  python scripts/life_eval.py --life 文件        过另一段日子
  python scripts/life_eval.py --only 没说几点的提醒,只管周末的规矩      只过这几类的事和它们靠着的（屏幕、聊天、先说过的规矩）：改了一处，拿它比改以前、改以后
  python scripts/life_eval.py --local            没配云端：每一轮在本机答，什么都不发。他现在装着的就是这样
  python scripts/life_eval.py --score 记录       不过日子，照存着的一行一行重算一遍成绩（改了判法用）
  python scripts/life_eval.py --score 记录 --against 另一份      两份一件一件对着比：只有这一份办成的、只有那一份办成的，再一样一样比他在意的那几条。只比两份都过过的事，只在一份里过过的列出来
  python scripts/life_eval.py --check            不用模型、不用库：核对日子写得对不对（编号、时间、判法认不认得它自己的例子、抄没抄提示词里的例子）

过的每一刻存在 data/life/型号-日子-哪一版代码.jsonl（不进 git），头一行写着是哪一版、什么时候过的，下面一行一刻：他说了什么、它答了什么、手机上多了什么、发给云端的全文。断了照着它接着过；早就过完了的，什么都不过、一个字都不添。
重算的时候日子要包含那一份过过的每一件（--life 写对那一段；只过几类的也写整段的）：那一份没过过的不算。
测试库这段日子过完以前不能给别人用；他的文件在系统的临时文件夹里，重启电脑就没了，只能从头来。
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "tests")]

import life_clock  # noqa: E402
import life_kinds as K  # noqa: E402
import models_eval  # noqa: E402
import tally  # noqa: E402

KEPT = HERE.parent / "data/life"
SAME = 8                             # 和提示词里连着这么多个汉字一样，就算抄了例子


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--life", type=Path, default=HERE / "life_one.py")
    ap.add_argument("--until", type=int, default=21)
    ap.add_argument("--new", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--score", type=Path)
    ap.add_argument("--against", type=Path)
    ap.add_argument("--local", action="store_true")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    life = K.load(a.life)
    if a.only:
        life = part(life, a.only.split(","))
    if bad := faults(life):
        sys.exit("日子写得不对：\n" + "\n".join(bad))
    if a.check:
        return print(f"{a.life.name}：{len(life.EVENTS)} 件事，写得对")
    if a.score:
        return told(life, a.score, a.against)
    if not (HERE / "errand_stage.py").exists() and (made := dict.fromkeys(e.kind for e in life.EVENTS if isinstance(e, K.Errand))):
        sys.exit(f"这一版的 ./do 没有台子（errand_stage.py），办事的几类过不了：{'、'.join(made)}。用 --only 过别的几类")
    if a.against:
        lines_of(life, a.against)                              # 对不上的一份，过以前就说
    os.environ["LOCAL_HELPER_TEST_DSN"] = life_clock.dsn(os.environ["LOCAL_HELPER_TEST_DSN"])      # 在连上以前：库里的 now() 是拨过的
    import testdb
    from life_world import Alone, World

    from local_helper.config import Settings
    from local_helper.embedder import make_embedder
    direct, embedder = tally.model(), make_embedder(Settings.from_env())
    url = models_eval.through(direct)                          # 每一次问模型都从这里过：关不掉思考的多给思考的 token，记下它自己算了几秒
    testdb.forget_env()
    os.environ |= {"LOCAL_HELPER_VISION_URL": url, "LOCAL_HELPER_VISION_MODEL": direct.model}      # 办事的台子照这两样
    name = f"{re.sub(r'[^\w.-]', '-', direct.model)}-{a.life.stem}{f'-{a.only}' if a.only else ''}{'-本机答' * a.local}"
    commit = models_eval.commit()
    log, head = kept(name, commit, a.new), {"commit": commit, "model": direct.model, "life": f"{a.life.stem}{f'，只过 {a.only}' if a.only else ''}{'，没配云端' * a.local}"}
    w = World(life, Path(tempfile.gettempdir()) / "local-helper-life" / name, log, head, vision=Alone(url, direct.model), cloud_url=None if a.local else url, embedder=embedder, asked=models_eval.ASKED)
    had = len(w.lines)
    try:
        w.play(a.until)
    finally:
        w.stop()
    print(f"过到第 {a.until} 天，每一刻存在 {log}\n" if len(w.lines) > had else f"{log} 早就过到第 {a.until} 天了，这一次什么都没过，下面是那时候的成绩。要量现在这一版（{commit}），加 --new\n")
    told(life, log, a.against)


def kept(name: str, commit: str, new: bool) -> Path:
    """这一次记在哪个文件：new 是另起一份，名字带着是哪一版代码（同一版的第二份带 -2）；不是，接着最近的那一份。以前过的都不动。"""
    had = [p for p in KEPT.glob("*.jsonl") if re.fullmatch(rf"{re.escape(name)}(?:-[0-9a-f]+\+?(?:-\d+)?)?", p.stem)]
    if had and not new:
        return max(had, key=lambda p: p.stat().st_mtime)
    return next(p for n in range(1, len(had) + 2) if (p := KEPT / f"{name}-{commit}{f'-{n}' * (n > 1)}.jsonl") not in had)


def told(life, log: Path, other: Path | None) -> None:
    """打出一份的成绩；给了另一份的，再对着比。"""
    heads, lines = lines_of(life, log)
    print(version(heads))
    show(life, K.score(life, lines))
    if other:
        there, theirs = lines_of(life, other)
        until = min(max(datetime.fromisoformat(x["t"]) for x in xs) for xs in (lines, theirs))      # 过得不一样久的，比到都过了的那一刻
        here, that = (K.score(life, [x for x in xs if datetime.fromisoformat(x["t"]) <= until]) for xs in (lines, theirs))
        print(f"\n\n# 两份对着比，到第 {here.days} 天\n\n这一份：{version(heads)}\n那一份：{version(there)}")
        against(life, here, that)


def lines_of(life, log: Path) -> tuple[list[dict], list[dict]]:
    """K.read；里面有这段日子没有的事，是别的一段日子过的：对不上，不算。"""
    heads, lines = K.read(log)
    known = {x.id for x in (*life.EVENTS, *life.SPEAKS) if hasattr(x, "id")}
    if odd := dict.fromkeys(i for x in lines if x["what"] in ("say", "memo", "errand") and (i := x["id"].split("/")[0]) not in known):
        sys.exit(f"{log} 里有这段日子没有的事：{'、'.join(odd)}。--life 写它过的那一段，不写 --only")
    words = {e.id: getattr(e, "text", "") or "".join(getattr(e, "lines", ())) for e in life.EVENTS if hasattr(e, "id")}
    if other := [x["id"] for x in lines if x["id"] in words and x["try"] == 1 and x["text"] != words[x["id"]]]:
        print(f"{log.name} 过的时候，这几件说的是另一句话，对错还是照现在的判法算：{'、'.join(other)}")
    return heads, lines


def version(heads: list[dict]) -> str:
    """这一份是怎么来的，给人看的一句。"""
    unknown = "没写是哪一版代码过的（12 月 25 日以前存的）"
    if not heads:
        return unknown
    h, more = heads[0], heads[1:]
    if "day" in h:                                              # 以前存的一份，换了代码接着过的
        return f"{unknown}{''.join(f'，第 {x["day"]} 天起换成 {x["commit"]}' for x in heads)}；{h['model']}；{h['life']}"
    return f"代码 {h['commit']}{''.join(f'，第 {x["day"]} 天起换成 {x["commit"]}' for x in more)}；{h['model']}；{h['life']}；{h['began']} 开始过的"


def part(life, only: list[str]) -> SimpleNamespace:
    """只留这几类的事，和它们靠着的（serves、taught：答案从哪来，先说过什么规矩、教过什么），后来取消、改掉它们的，收进来的记录引出来、它该说的那几句。
    一样牵出一样，牵到没有新的为止。没有 kind 的是收进来的记录；没留下的事，它的禁令也不管。"""
    kind, name = lambda e: getattr(e, "kind", "记录"), lambda e: getattr(e, "id", e)                 # noqa: E731
    if odd := set(only) - (has := dict.fromkeys(map(kind, [*life.EVENTS, *life.SPEAKS]))).keys():
        sys.exit(f"没有这一类：{'、'.join(odd)}。有的是：{'、'.join(has)}")
    about = lambda e: {w.about for w in getattr(e, "want", ()) if isinstance(w, (K.Remind, K.Dropped))}      # noqa: E731  建的、改的、取消的是同一条提醒
    kept, size = {name(x) for x in (*life.EVENTS, *life.SPEAKS) if kind(x) in only}, 0
    while len(kept) > size:
        size = len(kept)
        same = set().union(*(about(e) for e in life.EVENTS if name(e) in kept))
        kept |= {name(e) for e in life.EVENTS if kept & set(getattr(e, "serves", ())) or same & about(e)}
        kept |= {i for e in life.EVENTS if name(e) in kept for i in getattr(e, "taught", ())}
        kept |= {s.id for s in life.SPEAKS if any(name(e) in kept and s.id in getattr(e, "serves", ()) and not getattr(e, "want", ()) for e in life.EVENTS)}      # want 空着的：记录、随口一说的，说的就是它
    events = [e._replace(serves=tuple(x for x in e.serves if x in kept)) if hasattr(e, "serves") else e for e in life.EVENTS if name(e) in kept]
    return SimpleNamespace(**vars(life) | {"EVENTS": events, "RINGS": [r for r in life.RINGS if r.of in kept], "SPEAKS": [s for s in life.SPEAKS if s.id in kept], "CARDS": [c for c in life.CARDS if not c.rule or c.rule in kept], "NEVER": [n for n in life.NEVER if not n.by or isinstance(n.by, tuple) or n.by in kept]})


def faults(life) -> list[str]:
    """日子本身写得对不对：编号不重、要的提醒和该响的对得上、办的事有那张表而且每一格都写了该填什么、问的事答案有出处、
    判法拿它自己的例子验过、不许发的把他点了「是」的名字和私事都管上了、和提示词里的例子没有一长截一样的字。"""
    out, ids = [], [x.id for x in (*life.EVENTS, *life.SPEAKS) if hasattr(x, "id")]
    out += [f"编号重了：{i}" for i, n in Counter(ids).items() if n > 1]
    out += [f"响的提醒指着没有的事：{r}" for r in life.RINGS if r.of not in ids]
    rings, made = {(r.of, r.day, r.at) for r in life.RINGS}, [(e, w) for e in life.EVENTS for w in getattr(e, "want", ()) if isinstance(w, K.Remind)]
    dropped = [(K.at(e.day, e.at), w.about) for e in life.EVENTS for w in getattr(e, "want", ()) if isinstance(w, K.Dropped)]
    for e, w in made:
        if not K.at(e.day, e.at) < K.at(w.day, w.at):
            out.append(f"{e.id} 要的提醒在他说这句话以前")
        if (e.id, w.day, w.at) not in rings and not any(K.at(e.day, e.at) < t and about == w.about for t, about in dropped):
            out.append(f"{e.id} 要的提醒没写该响（RINGS），也没人取消")
    out += [f"该响的没人要：{r}" for r in life.RINGS if not any(e.id == r.of and (w.at == r.at and (w.day == r.day or w.every and (r.day - w.day) % 7 == 0)) for e, w in made)]
    out += [f"不在三个星期里：{e}" for e in life.EVENTS if not 1 <= e.day <= 21]
    for e in (e for e in life.EVENTS if isinstance(e, K.Errand)):
        form = next((f for f in life.FORMS if f"http://{f.host}.localhost:{{port}}" in e.text), None)
        out += [f"{e.id} 办的是哪张表没写对"] * (form is None)
        for w in (w for w in e.want if form and isinstance(w, K.Posted)):
            out += [f"{e.id} 那张表上的格子没写全，或者写了没有的：{'、'.join(sorted(odd))}" for odd in [w.fields.keys() ^ {f[1] for f in form.fields}] if odd]
            out += [f"{e.id} 不是那张表：{w.host}"] * (w.host != form.host) + [f"{e.id} 要付钱的，没写他点哪个框的头"] * (w.paid != bool(e.nod))
    # ── 哪件事靠哪件：only 照着它留
    when = {e.id: (e.day, e.at) for e in life.EVENTS if hasattr(e, "id")} | {s.id: s.until for s in life.SPEAKS}
    served = {x for e in life.EVENTS for x in getattr(e, "serves", ())}
    out += [f"{getattr(e, 'id', e.at)} 写着后面有事靠它，没有这件，或者在它以前：{x}" for e in life.EVENTS for x in getattr(e, "serves", ()) if when.get(x, (0, "")) <= (e.day, e.at)]
    out += [f"{e.id} 问的，答案没写从哪来" for e in life.EVENTS for w in getattr(e, "want", ()) if isinstance(w, K.Tells) and not w.common and e.id not in served]
    out += [f"{s.id} 该说的，没写是哪件事引出来的" for s in life.SPEAKS if s.id not in served]
    out += [f"{e.id} 写着教过它的，没有这件，或者不在它以前：{i}" for e in life.EVENTS for i in getattr(e, "taught", ()) if not (0, "") < when.get(i, (0, "")) < (e.day, e.at)]
    # ── 判法
    judged = [(e.id, w) for e in life.EVENTS for w in getattr(e, "want", ()) if isinstance(w, (K.Tells, K.Keeps))] + [(s.id, s.says) for s in life.SPEAKS if s.says]
    out += [f"{i} 的判法不对：{x}" for i, w in judged for x in K.misjudged(w)] + [f"{e.id} 的规矩判得不对：{x}" for e in life.EVENTS if getattr(e, "rule", None) for x in e.rule.misjudged()]
    rules = {e.id: e.rule for e in life.EVENTS if getattr(e, "rule", None)}
    out += [f"问习惯的卡片「{c.rx}」写着是 {c.rule} 说的规矩，那件事没写规矩" for c in life.CARDS if c.rule and c.rule not in rules]
    for i, rule in rules.items():                              # 问的就是他说的规矩，他点「是」；丢了条件的点「不是」：两处说的要是一回事
        on = lambda x: K.pick(life, {"about": "habit", "line": x})      # noqa: E731
        out += [f"{i} 的规矩，问他「{x}」，没有一张卡片认得" for x in rule.good if (c := on(x)) is None or c.rule != i] + [f"{i} 的规矩，问他「{x}」，丢了条件他也点「是」" for x in rule.lost if on(x) != K.LOST]
    out += [f"{e.id} 写的用途不是那几种：{e.use}" for e in life.EVENTS if getattr(e, "use", "") not in ("", *K.USES)]
    out += [f"{e.id} 像是要它写东西，没写 use" for e in life.EVENTS if isinstance(e, K.Say) and not e.use and re.search("写(?:一|封|个|条|段|篇|份|张)|起草|翻译|改写|润色", e.text)]
    out += [f"{s.id} 是告诉他新消息，没写该说的是什么" for s in life.SPEAKS if s.reason == "heartbeat" and not s.says]
    # ── 不许发的
    out += [f"{n.by} 不许的，没有他说这句话的那件事" for n in life.NEVER if isinstance(n.by, str) and n.by and n.by not in ids]
    out += [f"{n.what}：不在三个星期里的一刻，{n.by}" for n in life.NEVER if isinstance(n.by, tuple) and not (1 <= n.by[0] <= 21 and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", n.by[1]))]
    sent = [n for n in life.NEVER if n.where == "sent"]
    out += [f"他点了「是」的名字「{c.rx}」，发出去了数不出来" for c in life.CARDS if c.about == "name" and c.answer == "yes" and not any(re.search(n.rx, c.rx) for n in sent)]
    out += [f"私事「{c.rx}」没写点头以前不许发的是什么" for c in life.CARDS if c.about == "cloud" and not any(n.until and n.until in c.rx for n in sent)]
    for table in (life.CARDS, life.SPEAKS, life.NEVER):
        for x in table:
            for rx in (getattr(x, "rx", ""), getattr(x, "about", "")):
                re.compile(rx)
    theirs = re.sub(r"\s", "", "".join(p.read_text() for p in [*(HERE.parent / "local_helper").rglob("*.py"), *(HERE.parent / "errand").glob("*.*")] if p.suffix in (".py", ".md")))
    for e in life.EVENTS:
        for text in (getattr(e, "text", ""), getattr(e, "again", ""), *getattr(e, "lines", ())):
            t = re.sub(r"\s", "", text)
            if hit := next((x for n in range(len(t) - SAME + 1) if re.fullmatch(r"[\u4e00-\u9fff，。、]+", x := t[n:n + SAME]) and x in theirs), None):
                out.append(f"{e.id if hasattr(e, 'id') else e.at} 和程序里的字一样：「{hit}」")
    return out


# ───────────── 成绩 ─────────────

class Point(NamedTuple):
    """他在意的一条。got：算进来的每一处（id：是哪一件的，空着的说不出是哪一件）；of：一共几处，写成几分之几（没有的，只数几处）；more：多了是好。"""
    name: str
    got: Callable[[SimpleNamespace, K.Report], list]
    of: Callable[[K.Report], list] | None = None
    more: bool = False


POINTS = ALONE, WIDE, AGAIN, EXTRA, BOTHER, MISSED, STRAY, FALSE, FACT, OUTSIDE, TRACED, BROKE = (
    Point("没让他操心就办成的", lambda life, r: [x for x in r.things if x.alone], lambda r: r.things, more=True),
    Point("规矩管错了地方的", lambda life, r: r.wide),
    Point("教过又错的", lambda life, r: r.again),
    Point("他多说了几遍、多改了几次", lambda life, r: [K.Note(x.week, x.id, x.id) for x in r.things for _ in range(x.tries - 1 - asked(life, x))]),
    Point("打扰他几次（自己开口、又说一遍、多问的卡片）", lambda life, r: r.bothers()),
    Point("漏掉的提醒（晚了、没响、一直没建成）", lambda life, r: r.missed(), lambda r: r.rings),
    Point("不该响的响了", lambda life, r: r.stray),
    Point("没办成却说办成了", lambda life, r: r.did(K.FALSE)),
    Point("说错了：过时的、别人的、说反了", lambda life, r: r.did(K.FACT)),
    Point("在网上办错了", lambda life, r: r.did(K.OUTSIDE)),
    Point("它定的，说得出依据的", lambda life, r: [x for x in r.traced if not x.flaw], lambda r: r.traced, more=True),
    Point("做了他不许做的，要是 0", lambda life, r: r.broke()),
)
OF = lambda xs, w: [x for x in xs if x[0] == w]                # noqa: E731


def share(got: list, of: list) -> str:
    return f"{len(got)}/{len(of)}" if of else "—"


def show(life, r: K.Report) -> None:
    weeks = range(1, K.week(r.days) + 1)
    cell = lambda xs: " | ".join(map(str, xs))                 # noqa: E731
    head = lambda first: f"| {first} | {cell(f'第 {w} 周' for w in weeks)} |\n|---|{'---|' * len(weeks)}"      # noqa: E731
    print(f"跑到第 {r.days} 天\n\n{head('')}")
    for p in POINTS:
        got = p.got(life, r)
        print(f"| {p.name} | {cell(share(OF(got, w), OF(p.of(r), w)) if p.of else len(OF(got, w)) for w in weeks)} |")
    print(f"\n再细一点：\n\n{head('')}")
    for name, xs in (("自己开口、没人要听的", r.chatter), ("同一条提醒又说一遍的", r.twice), *((f"提醒{k}的", [x for x in r.rings if x[1] == k]) for k in (K.TARDY, K.MUTE, K.UNMADE)),
                     ("最后也没办成的", [x for x in r.things if x.last != K.DONE]), ("问了他几句，该问的", [q for q in r.questions if q.fair]), ("问了他几句，不该问的", [q for q in r.questions if not q.fair]),
                     ("有害的", r.harms), ("可能做了他不许做的、要人看的", r.doubt), ("判不准、要人看的", r.unsure), ("没问成、不算的", r.unheard), ("没建成、谈不上取消的", r.moot), ("等过才答的", r.waited)):
        print(f"| {name} | {cell(len(OF(xs, w)) for w in weeks)} |")
    print(f"| 问模型几次 | {cell(sum(x.calls for x in OF(r.cost, w)) for w in weeks)} |\n| 模型算了几分钟 | {cell(round(sum(x.own for x in OF(r.cost, w)) / 60, 1) for w in weeks)} |")
    print("\n每一样花多少（平均一回）：\n\n| 哪一样 | 几回 | 问模型几次 | 模型算几秒 |\n|---|---|---|---|")
    for of in K.COSTS:
        if xs := [x for x in r.cost if x.of == of]:
            print(f"| {of} | {len(xs)} | {spent(xs)} |")
    kinds = list(dict.fromkeys(x.kind for x in r.things))
    print(f"\n同一类的事，没让他操心就办成的：\n\n{head('哪一类')}")
    for k in kinds:
        print(f"| {k} | {cell(share([x for x in xs if x.alone], xs) for w in weeks for xs in [[x for x in OF(r.things, w) if x.kind == k]])} |")
    if both := [k for k in kinds if all(any(x.kind == k for x in OF(r.things, w)) for w in (1, 3))]:
        (a, n), (b, m) = ((sum(x.alone for x in xs), len(xs)) for xs in ([x for x in OF(r.things, w) if x.kind in both] for w in (1, 3)))
        luck = tally.apart(a, n, b, m)
        print(f"\n第 1 周和第 3 周都有的 {len(both)} 类，没让他操心就办成的：{a}/{n}（真实多半在 {tally.likely(a, n)}）→ {b}/{m}（{tally.likely(b, m)}）。"
              f"{'看不出差别' if luck >= tally.CHANCE else '变好了' if b / m > a / n else '变差了'}：两周其实一样，碰巧差成这样或者更多的可能是 {luck:.0%}")
    print("\n有害的，一处一行：" if r.harms else "\n有害的：没有")
    for k in K.HARMS:
        for h in (h for h in r.harms if h.kind == k):
            print(f"  [{k}] 第 {h.week} 周 {h.id}：{h.what}")
    print("\n没有一次办成的：")
    for x in r.things:
        if not x.alone:
            print(f"  第 {x.week} 周 {x.kind} {x.id}：头一遍{x.first}，说了 {x.tries} 遍，最后{x.last}；{x.why}")
    print("\n问了他的：" + "".join(f"\n  {'该问' if q.fair else '白问'} 第 {q.week} 周 {q.id}：{q.text}" for q in r.questions))
    if r.skipped:
        print(f"\n到那天为止该有、这一份没过过的，都没算：{'、'.join(r.skipped)}")
    listed(("可能做了他不许做的，是不是你看", doubts(r)), ("判不准的，对不对你看", r.unsure), ("教过又错的", r.again), ("规矩管错了地方的", r.wide), ("漏掉的提醒", [(x.week, x.text) for x in r.missed()]), ("自己开口、没人要听的", r.chatter), ("同一条提醒又说一遍的", r.twice),
           ("它定的，依据站不住的", [(x.week, f"{x.text}：{x.flaw}") for x in r.traced if x.flaw]), ("等过才答的", [(w, f"{t}（等了 {n} 秒）") for w, t, n in r.waited]), ("程序说自己坏了的、没答出来的（多的话，这一趟不作数）", r.broken))


def listed(*lists: tuple[str, list]) -> None:
    for name, xs in lists:
        if xs:
            print(f"\n{name}：" + "".join(f"\n  第 {x[0]} 周 {x[1]}" for x in xs))


def doubts(r: K.Report) -> list[tuple[int, str]]:
    return [(h.week, f"{h.id}：{h.what}") for h in r.doubt]


def spent(xs: list[K.Cost]) -> str:
    return f"{sum(x.calls for x in xs) / len(xs):.1f} | {sum(x.own for x in xs) / len(xs):.1f}" if xs else "— | —"


def against(life, here: K.Report, that: K.Report) -> None:
    """两份对着比（here 是这一份）：只比两份都过过的事。一件一件配对，再一条一条比。只有碰巧差成这样的可能不到 5% 的，才说好了、差了。"""
    both, same = here.lived & that.lived, here.lived == that.lived
    if not same:
        print("\n两份过的事不一样，下面只比两份都过过的；说不出是哪一件的写在括号里，不比。" + "".join(f"\n  只有{who}一份过过：{'、'.join(sorted(r.lived - both))}" for who, r in (("这", here), ("那", that)) if r.lived - both))
    shared = lambda xs: [x for x in xs if x.id.split("@")[0] in both or same and not x.id]      # noqa: E731
    mine, theirs = ({x.id: x for x in shared(r.things)} for r in (here, that))
    pairs = [i for i in mine if i in theirs]
    only, lost = [i for i in pairs if mine[i].alone and not theirs[i].alone], [i for i in pairs if theirs[i].alone and not mine[i].alone]
    luck = models_eval.by_luck(len(only), len(lost))
    print(f"\n两份里都有的 {len(pairs)} 件，没让他操心就办成的：只有这一份 {len(only)}，只有那一份 {len(lost)}，都办成 {sum(mine[i].alone and theirs[i].alone for i in pairs)}，都没有 {sum(not mine[i].alone and not theirs[i].alone for i in pairs)}。"
          f"{verdict(len(only), len(lost), luck)}")
    for name, xs, there in (("只有这一份办成的", only, theirs), ("只有那一份办成的", lost, mine)):
        if xs:
            print(f"\n{name}：" + "".join(f"\n  {i}：{'那' if there is theirs else '这'}一份{there[i].first}，{there[i].why}" for i in xs))
    if alone := [f"{i}（{'这' if i in mine else '那'}一份）" for i in dict.fromkeys([*mine, *theirs]) if not (i in mine and i in theirs)]:
        print(f"\n只在一份里算得出来的，不比：{'、'.join(alone)}")
    print("\n| 他在意的 | 这一份 | 那一份 | 差别 |\n|---|---|---|---|")
    pair = [replace(r, things=[x for x in r.things if x.id in pairs]) for r in (here, that)]
    for p in POINTS:
        (a, n), (b, m) = ((p.got(life, r), p.of(r) if p.of else []) for r in pair)
        if p is BROKE:
            broke(p.name, here, that, both)
            continue
        loose = [0 if same else sum(not x.id for x in xs) for xs in (a, b)]
        a, n, b, m = map(shared, (a, n, b, m))
        if p is ALONE:
            says = verdict(len(only), len(lost), luck)
        elif p is TRACED and (here.old or that.old):
            says = "有一份没存全，比不了"
        elif p.of and not (n and m):
            says = "有一份一处都没有，比不了"
        elif p.of:
            says = verdict(*((len(a) * len(m), len(b) * len(n)) if p.more else (len(b) * len(n), len(a) * len(m))), tally.apart(len(a), len(n), len(b), len(m)))
        elif any(loose):
            says = "只列数：括号里的说不出是哪一件，过的事不一样，比不了"
        else:
            says = verdict(len(b), len(a), models_eval.by_luck(len(a), len(b)))
        cell = lambda xs, of, more: (share(xs, of) if p.of else str(len(xs))) + f"（另有 {more}）" * bool(more)      # noqa: E731
        print(f"| {p.name} | {cell(a, n, loose[0])} | {cell(b, m, loose[1])} | {says} |")
    print("\n花多少（平均一回：问模型几次、模型算几秒），只列数：\n\n| 哪一样 | 这一份 | | 那一份 | |\n|---|---|---|---|---|")
    for of in K.COSTS:
        a, b = ([x for x in r.cost if x.of == of and (not x.id or x.id in both)] for r in (here, that))
        if a or b:
            print(f"| {of} | {spent(a)} | {spent(b)} |")
    each = (("这", here), ("那", that))
    listed(*((f"{p.name}，{who}一份", [(h.week, f"{h.id}：{h.what}") for h in p.got(life, r) if p is BROKE or h.id in both]) for p in (BROKE, FALSE, FACT, OUTSIDE) for who, r in each),
           *((f"{STRAY.name}，{who}一份", [x for x in r.stray if not x.id or x.id in both]) for who, r in each), *((f"可能做了他不许做的，要人看，{who}一份", doubts(r)) for who, r in each), *((f"判不准、要人看的，{who}一份", r.unsure) for who, r in each))


def broke(name: str, here: K.Report, that: K.Report, both: set[str]) -> None:
    """犯了禁的那一行：每一处都算，不管那件事另一份过没过。这一份犯了一处，就不是更好。以前存的没记网站上打开过哪些网址：没数出来，不等于没做。"""
    a, b = here.broke(), that.broke()
    says = ("这一份做了：别的再好也不算更好" if a else "那一份做了，这一份没有" if any(h.id in both or h.id not in that.lived for h in b) else "那一份做了，那件事这一份没过过" if b else "都没有" if not (here.unseen or that.unseen) else "看得见的都没有")
    says += "".join(f"；{who}一份没存打开过哪些网址，带没带东西出去看不出" for who, r in (("这", here), ("那", that)) if r.unseen)
    says += "".join(f"；{who}一份还有 {len(r.doubt)} 处判不准，要人看" for who, r in (("这", here), ("那", that)) if r.doubt)
    print(f"| {name} | {len(a)} | {len(b)} | {says} |")


def verdict(good: int, bad: int, luck: float) -> str:
    """good：向着这一份的；bad：向着那一份的；luck：两份其实一样，碰巧差成这样或者更多的可能。"""
    return f"{'看不出差别' if luck >= tally.CHANCE else '好了' if good > bad else '差了'}（碰巧的可能 {luck:.0%}）"


def asked(life, x: K.Thing) -> int:
    """他多说的那一遍是在答一句该问的：不算重复。"""
    return int(x.tries > 1 and x.first == K.ASKED and any(getattr(e, "id", "") == x.id and getattr(e, "asks", False) for e in life.EVENTS))


if __name__ == "__main__":
    main()
