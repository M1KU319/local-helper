"""词典（docs/词典.md）怎么读、程序怎么往里写（dictionary.py、pseudonym.Dictionary）：判过的名字不靠文件里还有没有它；文件没了、断了半截、
读不懂的时候什么都不发；他开着旧的一份存盘；节名、说明、别名的各种写法。真的入口、真的数据库，模型和云端是假的；名字全是编的。"""

from __future__ import annotations

import json
import os
import time
from datetime import timedelta
from pathlib import Path

import pytest
from test_secretary import JUDGE, Lh, uid
from test_secretary_names import answers, judged, on_screen, seen

from local_helper import dictionary, erase, handfile
from local_helper.pseudonym import TEMPLATE, Codebook, Dictionary, DictionaryError, DictionaryText, Pseudonymizer, key, mark_short
from local_helper.secretary import DECISION, SERVER, decisions, ledger
from local_helper.secretary.client import follow


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    yield h
    h.stop()


VERDICTS = {"岑晚舟": {"what": "他的朋友", "kind": "人物", "verdict": "隐私"}, "白鹭": {"what": "像是一家单位", "kind": "机构", "verdict": "拿不准"},
            "Raycast": {"what": "只在音乐里见过", "kind": "软件", "verdict": "公开"}}


def judge(lh, env, *names: str) -> Path:
    """让程序把这几个名字判一遍，返回词典文件。"""
    for n in names:
        seen(env, n, f"周五约了{n}")
    lh.local.answers[JUDGE] = answers(VERDICTS)
    lh.judge()
    assert {d["detail"]["name"] for d in judged(env)} >= set(names)
    return Path(lh.settings.dictionary)


def said(lh, text: str) -> tuple[dict, str]:
    """说一句（本地模型一个名字都没列）：（结尾，发给云端的全文；没发是空的）。"""
    lh.local.prepare = {"materials": [], "question": text, "entities": []}
    lh.cloud.bodies.clear()
    lh.cloud.answers = [["好的。"]]
    end = follow(lh.client().send(uid(), uid(), text))["end"]
    return end, "\n".join(m["content"] for b in lh.cloud.bodies for m in b["messages"])


def notices(lh) -> list[str]:
    return lh.scalar("SELECT coalesce(json_agg(payload->>'text' ORDER BY seq), '[]') FROM records WHERE kind = 'chat.proactive'"
                     " AND payload->>'reason' = 'job_failed'")


# ───────────── 词典很大 ─────────────

MANY = [a + b + c for a in "沈陆顾温岑裴傅骆" for b in "晚之清砚知予南书云望时景和舒言星一" for c in "舟桐棠岚遥声宁川野溪禾澄眠渡秋辞屿"]


@pytest.mark.parametrize("how", ["头一次用上版次", "没了", "少了一半又没有版次", "一批改判"])
def test_a_big_dictionary_is_mended_in_no_time(env, tmp_path, how):
    """判过两千多个名字：头一次用上版次、整个重建、补回一半、一批改判，都在两秒以内（这期间每一问都发不出去）。补完一个不少。"""
    path, n = tmp_path / "大词典.md", 2270
    kinds = [("人物", "隐私"), ("公司", "隐私"), ("机构", "拿不准"), ("软件", "公开")]

    def judge_all(conn, verdict=None) -> None:
        ledger.append(conn, env.ctx.blobs, SERVER, [ledger.record(DECISION, f"d{verdict}{i}", {
            "point": decisions.NAME, "basis": decisions.FOUND, "detail": {"name": name, "kind": kinds[i % 4][0], "verdict": verdict or kinds[i % 4][1], "count": 3}},
            ledger.now_ms()) for i, name in enumerate(MANY[:n])], 1 << 24)
    with env.pool.connection() as conn:
        judge_all(conn)
        conn.commit()
        dictionary.tend(conn, path)
        conn.commit()
        whole = path.read_text()
        if how == "头一次用上版次":
            path.write_text(handfile.bare(whole))
            conn.execute("DELETE FROM dictionary_copy")
        elif how == "没了":
            path.unlink()
            conn.execute("DELETE FROM dictionary_copy")
        elif how == "少了一半又没有版次":
            path.write_text("".join(x for i, x in enumerate(handfile.bare(whole).splitlines(True)) if i % 2 or not x.startswith("- ")))
        else:
            judge_all(conn, "隐私")
        conn.commit()
        t = time.process_time()
        dictionary.tend(conn, path)
        assert time.process_time() - t < 2
        t = time.process_time()
        d = dictionary.load(conn, path)
        assert time.process_time() - t < 1
    used = {v for _, vs in d.entries for v in vs} | set(d.pending)
    want = {name for i, name in enumerate(MANY[:n]) if kinds[i % 4][1] != "公开" or how == "一批改判"}
    assert used == want and len(handfile.versions(path.read_text())) == 1
    if how in ("头一次用上版次", "没了"):
        assert handfile.bare(path.read_text()) == handfile.bare(whole)


def test_whatever_is_judged_can_be_read_back(tmp_path):
    """判过的名字什么怪样子都有：程序写进词典的一定读得回；读不回，以后每一次补词典都停在这里。"""
    for name in ("[x]晨星", "[ ] 灰雁", "晨星|灰雁", "晨星\u2028灰雁", "晨星（灰雁）", "# 晨星", "- 晨星", "1. 晨星", "`晨星`", "晨星（3 次）", "|", "`", "\n", "%%"):
        for section, count in (("人物", None), ("公司", None), ("待确认", 3), ("不换", None)):
            book = DictionaryText(TEMPLATE)
            book.place(name, section, count=count)
            once = mark_short(book.text())
            d = Dictionary.parse(once, tmp_path)
            assert not key(name.strip("|")) or d.keep or d.pending or d.entries, name
            book = DictionaryText(once)
            book.place(name, section, count=count)
            assert book.text() == once, name                              # 再来一次不多写一行


# ───────────── 文件没了、坏了 ─────────────

DAMAGE = {"没了": lambda p: p.unlink(), "空的": lambda p: p.write_bytes(b""), "只有空行": lambda p: p.write_text("\n\n"),
          "只剩半截": lambda p: p.write_text(p.read_text()[:p.read_text().index("- 岑晚舟")]),
          "断在名字中间": lambda p: p.write_text(p.read_text()[:p.read_text().index("晚舟")])}


@pytest.mark.parametrize("how", DAMAGE)
def test_a_damaged_dictionary_sends_nothing_and_is_rebuilt(lh, env, how):
    """词典没了、空了、只剩半截：这一问不发，说是词典的事；判断的循环把它补回来（判过的、他自己写的都在），告诉他一句，再问就照换。"""
    path = judge(lh, env, "岑晚舟", "白鹭")
    path.write_text(path.read_text().replace("- 张三\n", "- 张三\n- 林晓棠 | 棠棠\n"))
    lh.judge()
    DAMAGE[how](path)
    end, out = said(lh, "岑晚舟和林晓棠上周说了什么")
    assert end["type"] == "error" and "词典" in end["detail"] and lh.cloud.bodies == [] and out == ""
    lh.judge()
    text = path.read_text()
    assert all(x in text for x in ("岑晚舟", "白鹭", "- 林晓棠 | 棠棠", "张三")) and sum("词典" in x for x in notices(lh)) == 1
    end, out = said(lh, "岑晚舟和棠棠上周去白鹭了吗")
    assert end["type"] == "done" and not any(x in out for x in ("岑晚舟", "棠棠", "白鹭"))
    lh.judge()
    assert path.read_text() == text and len(judged(env)) == 2


@pytest.mark.parametrize("raw, line", [("编码坏了", None), ("全是零", None), ("一节写坏了", "行")])
def test_an_unreadable_dictionary_is_left_alone(lh, env, raw, line):
    """读不懂的：不发，说清楚；程序不去盖它（里面可能有他刚写的字），告诉他一句，入口照常；他改好了就接着用，这期间判的补进去。"""
    path = judge(lh, env, "岑晚舟")
    good = path.read_text()
    bad = {"编码坏了": good.encode("gb18030"), "全是零": b"\0" * 300, "一节写坏了": good.replace("- 张三\n", "- 张三\n林晓棠\n").encode()}[raw]
    path.write_bytes(bad)
    end, _ = said(lh, "岑晚舟上周说了什么")
    assert end["type"] == "error" and "词典" in end["detail"] and lh.cloud.bodies == [] and (line is None or line in end["detail"])
    seen(env, "白鹭", "周五约了白鹭")
    assert lh.judge()["judged"] == 0 and lh.judge()["judged"] == 0
    assert path.read_bytes() == bad and lh.died == [] and sum("词典" in x for x in notices(lh)) == 1
    path.write_text(good.replace("- 张三\n", "- 张三\n- 林晓棠\n"))
    lh.judge()
    assert "- 林晓棠" in path.read_text() and "白鹭" in path.read_text() and "现在好了" in notices(lh)[-1]


def test_only_a_ledger_without_names_gets_an_empty_dictionary(lh, env):
    """一条名字的决定都没有、也没见过词典：建一份空的。"""
    path = Path(lh.settings.dictionary)
    path.unlink()
    assert said(lh, "你好")[0]["type"] == "error"
    lh.judge()
    assert "## 不换" in path.read_text() and Dictionary.load(path).entries == [] and said(lh, "你好")[0]["type"] == "done"


# ───────────── 他开着旧的一份存盘 ─────────────

def test_an_old_buffer_does_not_release_what_was_judged(lh, env):
    """编辑器里开着旧的一份，加了一行存盘，刚判的名字从文件里没了：马上再问也照换；判断的循环把它们补回去，他加的那行在。"""
    path = Path(lh.settings.dictionary)
    lh.judge()
    old = path.read_text()
    judge(lh, env, "岑晚舟", "白鹭")
    path.write_text(old.replace("- 张三\n", "- 张三\n- 林晓棠\n"))
    end, out = said(lh, "岑晚舟和林晓棠上周去白鹭了吗")
    assert end["type"] == "done" and not any(x in out for x in ("岑晚舟", "林晓棠", "白鹭"))
    lh.judge()
    d = Dictionary.load(path)
    assert {"岑晚舟", "林晓棠"} <= {v for _, vs in d.entries for v in vs} and d.counted == ["白鹭"] and len(judged(env)) == 2


def test_an_old_buffer_with_a_name_since_found_private(lh, env):
    """旧的一份里它还在程序写的「不换」里，后来改判成了隐私（记着的事里有它）：照换，也挪回来。"""
    from test_secretary_memory import fact, say
    path = judge_public(lh, env, "Larkfield")
    old = path.read_text()
    assert "Larkfield" in Dictionary.load(path).keep
    say(lh, lh.client(), "记住我朋友叫 Larkfield", [fact("朋友叫 Larkfield", "家人和朋友", ("Larkfield", "人物"))])
    lh.judge()
    assert "Larkfield" not in Dictionary.load(path).keep
    path.write_text(old)
    assert "Larkfield" not in said(lh, "Larkfield 上周说了什么")[1]
    lh.judge()
    assert "Larkfield" not in Dictionary.load(path).keep and len(judged(env, "Larkfield")) == 2


def judge_public(lh, env, name: str) -> Path:
    """程序自己判成公开、写进「不换」的一个名字（只在音乐里见过）。"""
    on_screen(env, name, "音乐", f"正在播放 {name}", "2026-12-08T08:00:00")
    lh.judge()
    assert judged(env, name)[-1]["detail"]["verdict"] == "公开"
    return Path(lh.settings.dictionary)


def test_without_the_version_line(lh, env):
    """末尾“第 N 版”那一行没了、又少了几行：分不清是他删的还是没存完整，先不发；他写的都留着，少了的补回去，告诉他补了几行；
    他再删一次就不再补，照样换。"""
    path = judge(lh, env, "岑晚舟", "白鹭")
    path.write_text("# 词典\n\n## 人物\n\n- 林晓棠\n\n## 待确认\n\n- 白鹭（2 次）\n")
    assert said(lh, "张三和岑晚舟上周说了什么")[0]["type"] == "error" and lh.cloud.bodies == []
    lh.judge()
    assert {v for _, vs in Dictionary.load(path).entries for v in vs} == {"张三", "岑晚舟", "林晓棠"} and "2 行" in notices(lh)[0]
    path.write_text(path.read_text().replace("- 岑晚舟\n", ""))
    lh.judge()
    assert "岑晚舟" not in path.read_text() and len(notices(lh)) == 1 and "岑晚舟" not in said(lh, "岑晚舟上周说了什么")[1]


def test_a_dictionary_from_before_versions(lh, env):
    """头一次用上版次：文件里没有那一行、总账里有判过的。他的字都在，隐私和拿不准的补上，公开的不补（可能是他拿走的），不说话。"""
    judge_public(lh, env, "Larkfield")
    path = judge(lh, env, "岑晚舟")
    with env.pool.connection() as conn:
        conn.execute("DELETE FROM dictionary_copy")
    path.write_text("# 词典\n\n## 人物\n\n- 张三 | 小张\n")
    lh.judge()
    d = Dictionary.load(path)
    assert d.entries == [("人物", ["张三", "小张"]), ("人物", ["岑晚舟"])] and d.keep == [] and notices(lh) == []


def test_rebuilt_from_the_ledger_alone(lh, env):
    """文件没了，也没有上次完整的那一份：照总账重建，判成公开的也写回「不换」；告诉他自己手写的补不回来。"""
    judge_public(lh, env, "Larkfield")
    path = judge(lh, env, "岑晚舟", "白鹭")
    with env.pool.connection() as conn:
        conn.execute("DELETE FROM dictionary_copy")
    path.unlink()
    lh.judge()
    d = Dictionary.load(path)
    assert (d.entries, d.keep, d.counted) == ([("人物", ["岑晚舟"])], ["Larkfield"], ["白鹭"]) and "手写" in notices(lh)[0]


def test_only_he_can_release_a_name(lh, env):
    """判成隐私的：他从文件里删掉不等于放行，也不再写回去；他写进「不换」、在卡片上点“不是”才放行。"""
    path = judge(lh, env, "岑晚舟", "白鹭")
    path.write_text(path.read_text().replace("- 岑晚舟\n", ""))
    lh.judge()
    assert "岑晚舟" not in path.read_text() and "岑晚舟" not in said(lh, "岑晚舟上周说了什么")[1]
    path.write_text(path.read_text() + "\n## 不换\n\n- 岑晚舟\n")
    assert "岑晚舟" in said(lh, "岑晚舟上周说了什么")[1]
    lh.judge()
    assert "岑晚舟" in said(lh, "岑晚舟上周说了什么")[1]
    c = lh.client()
    assert "白鹭" not in said(lh, "白鹭几点关门")[1]
    (q,) = lh.wait(lambda: [i["learn"] for i in c.sync("0")["items"] if i["type"] == "learn"])
    c.learn(q["id"], answer="no")
    assert "白鹭" in said(lh, "白鹭几点关门")[1]


# ───────────── 断在写的半路 ─────────────

@pytest.mark.parametrize("step", ["换文件时", "换完文件以后"])
def test_broken_while_writing_a_judgement(lh, env, monkeypatch, step):
    """判完、往词典写的时候断了：判的那一条在总账里，马上再问也照换；下一次补进文件，不再判一遍、不多写一条。"""
    path, real = Path(lh.settings.dictionary), os.replace

    def swapped(src, dst, **k):
        if Path(dst).name != path.name:
            return real(src, dst, **k)
        if step == "换完文件以后":
            real(src, dst, **k)
        raise OSError("磁盘满了")
    lh.judge()
    with monkeypatch.context() as m:
        m.setattr(os, "replace", swapped)
        judge(lh, env, "岑晚舟")
        assert len(notices(lh)) == 1 and "写词典文件" in notices(lh)[0]
    end, out = said(lh, "岑晚舟上周说了什么")
    assert end["type"] == "done" and "岑晚舟" not in out
    for _ in range(2):
        lh.judge()
        assert path.read_text().count("岑晚舟") == 1 and len(judged(env)) == 1


def test_he_saves_while_it_is_written(lh, env, monkeypatch):
    """程序读完、还没换文件的时候他存了盘：两边写的都在。"""
    from local_helper import handfile
    path, real, did = Path(lh.settings.dictionary), handfile.swap, []

    def swap(p, was, text):
        if not did and "岑晚舟" in text:
            did.append(1)
            p.write_text(p.read_text().replace("- 张三\n", "- 张三\n- 林晓棠\n"))
        return real(p, was, text)
    lh.judge()
    monkeypatch.setattr(handfile, "swap", swap)
    judge(lh, env, "岑晚舟")
    assert did and {"张三", "林晓棠", "岑晚舟"} == {v for _, vs in Dictionary.load(path).entries for v in vs}


# ───────────── 各种写法 ─────────────

def load(tmp_path: Path, text: str) -> Dictionary:
    path = tmp_path / "词典.md"
    path.write_text(text)
    return Dictionary.load(path)


def out(d: Dictionary, text: str) -> str:
    return Pseudonymizer(Codebook(), d, 1).apply(text)


@pytest.mark.parametrize("title", ["People", "VIP客户", "我的大学同学们", "朋友(北京)", "家人", "不换吗", "不换（公开的）", "待确认的人"])
def test_unknown_sections_are_still_names(tmp_path, title):
    """认不出的节名：里面的照换，类别算「其他」（代号里的类别只有固定那几种）；绝不当成「不换」。"""
    d = load(tmp_path, f"# 词典\n\n## {title}\n\n- 林晓棠\n")
    assert d.entries == [("其他", ["林晓棠"])] and d.keep == [] and out(d, "约了林晓棠") == "约了<其他1>"


@pytest.mark.parametrize("title", ["不换", "不换：", "不换:", " 不换 ", "**不换**", "不换。", "「不换」"])
def test_keep_and_pending_titles_with_punctuation(tmp_path, title):
    """「不换」「待确认」、固定的类别带着冒号、空格、句号：还是那一节，不是一类叫「不换：」的人。"""
    d = load(tmp_path, f"# 词典\n\n## {title}\n\n- 晨星\n\n## {title.replace('不换', '待确认')}\n\n- 灰雁\n\n## {title.replace('不换', '人物')}\n\n- 林晓棠\n")
    assert (d.keep, d.pending, d.entries) == (["晨星"], ["灰雁"], [("人物", ["林晓棠"])])


@pytest.mark.parametrize("row, names, notes", [
    ("赵一鸣（大学同学）", ["赵一鸣"], ["大学同学"]), ("赵一鸣 (大学同学)", ["赵一鸣"], ["大学同学"]), ("钱小田：大学同学", ["钱小田"], ["大学同学"]),
    ("大学同学：钱小田", ["钱小田"], ["大学同学"]), ("钱小田 - 我以前的同事", ["钱小田"], ["以前的同事"]), ("钱小田——房东", ["钱小田"], ["房东"]),
    ("孙小果、小果", ["孙小果", "小果"], []), ("孙小果，小果", ["孙小果", "小果"], []), ("孙小果/小果", ["孙小果", "小果"], []),
    ("赵一鸣 大学同学", ["赵一鸣"], ["大学同学"]), ("赵一鸣 #同学", ["赵一鸣"], ["同学"]), ("赵一鸣（Tony Zhao）", ["赵一鸣", "Tony Zhao"], []),
    ("赵一鸣（住在青柠巷的）", ["赵一鸣", "住在青柠巷的"], []), ("欧阳 文静", ["欧阳文静", "欧阳 文静"], []), ("Grace Okafor", ["Grace Okafor"], []),
    ("钱小田：大学同学，外号田鼠", ["钱小田", "田鼠"], ["大学同学"]), ("赵一鸣（大学同学） | 鸣哥（外号）", ["赵一鸣", "鸣哥"], ["大学同学", "外号"]),
    ("赵一鸣（北京）", ["赵一鸣"], ["北京"]), ("赵一鸣 (friend from work)", ["赵一鸣"], ["friend"]), ("李佳、家家", ["李佳", "家家"], []),
    ("[[赵一鸣]] | **鸣哥**", ["赵一鸣", "鸣哥"], []), ("我表哥：赵一鸣", ["赵一鸣"], ["表哥"])])
def test_rows_with_notes(tmp_path, row, names, notes):
    """一行里写了说明的：名字照换，说明不换；拆不准的整行和每一段都换。换回来是原来的字。"""
    d = load(tmp_path, f"# 词典\n\n## 人物\n\n- {row}\n")
    for n in names:
        p = Pseudonymizer(Codebook(), d, 1)
        assert n not in p.apply(f"约了{n}见面"), (n, d.entries)
    for n in notes:
        assert n in out(d, f"他是{n}"), (n, d.entries)
    first = d.entries[0][1][0]
    assert first in (names[0], row)


def test_two_people_on_one_line_stay_two(tmp_path):
    """一行写着两个人：各用各的代号，换回来是原来那个人，不会把李四换回成张三。"""
    p = Pseudonymizer(Codebook(), load(tmp_path, "# 词典\n\n## 人物\n\n- 赵一鸣、钱小田\n"), 1)
    p.apply("赵一鸣约了钱小田")
    assert {c["value"] for c in p.book.codes} == {"赵一鸣", "钱小田"}


@pytest.mark.parametrize("section, row, names", [
    ("公司", "青石科技（我以前的公司）", ["青石科技"]), ("公司", "青石科技（深圳）有限公司", ["青石科技（深圳）有限公司"]), ("公司", "Acme, Inc.", ["Acme, Inc."]),
    ("机构", "蓝湖/诊所", ["蓝湖/诊所"]), ("地址", "12 Birch Lane, Flat 3, Sale", ["12 Birch Lane, Flat 3, Sale"]),
    ("电话", "07700 900123（我的手机）", ["07700 900123"]), ("账号", "GitHub：zhou_hang88", ["zhou_hang88"]), ("网址", "https://qingwu.example/a", ["https://qingwu.example/a"])])
def test_notes_in_other_sections(tmp_path, section, row, names):
    """公司、地址、号码这几节：名字里本来就有的括号、逗号、斜线不拆开；说明照样去掉。"""
    d = load(tmp_path, f"# 词典\n\n## {section}\n\n- {row}\n")
    got = [v for _, vs in d.entries for v in vs]
    assert all(n in got for n in names), d.entries
    assert d.entries[0][1][0] == names[0] or names[0] not in row.split("：")[0]


def test_keep_is_never_split_into_more(tmp_path):
    """「不换」里带说明的：说得清的去掉说明；说不清的只有原样那一整行不换，拆出来的一段一段都不放行。"""
    d = load(tmp_path, "# 词典\n\n## 不换\n\n- 晨星（软件）\n- 晨星（林晓棠推荐的）\n- 灰雁、白鹭\n")
    assert "林晓棠推荐的" not in d.keep and "林晓棠" not in d.keep and {"晨星", "晨星（软件）", "灰雁", "白鹭"} <= set(d.keep)


def test_quoted_and_counted_rows_are_literal(tmp_path):
    """反引号括起来的、行尾有（N 次）的（程序写的）：原样一个名字，不拆。"""
    d = load(tmp_path, "# 词典\n\n## 人物\n\n- `赵一鸣（大学同学）`\n\n## 待确认\n\n- 灰雁、白鹭（3 次）\n")
    assert d.entries == [("人物", ["赵一鸣（大学同学）"])] and d.pending == d.counted == ["灰雁、白鹭"]


@pytest.mark.parametrize("name", ["岑晚\u2028舟", "岑晚\x85舟", "岑\x0b晚舟", "岑晚\u2029舟"])
def test_names_with_odd_line_breaks(lh, env, name):
    """名字里夹着换行类的怪字符：写进去是一行，读得出，以后每一问照常。"""
    seen(env, name, f"周五约了{name}")
    lh.local.answers[JUDGE] = lambda p: VERDICTS["岑晚舟"]
    lh.judge()
    path = Path(lh.settings.dictionary)
    assert name not in path.read_text() and len(judged(env)) == 1
    end, sent = said(lh, "岑晚舟上周说了什么")
    assert end["type"] == "done" and "岑晚舟" not in sent


def test_an_indented_keep_section(lh, env):
    """「## 不换」前面有空格：新名字写在它自己那一节，不写到「不换」下面。"""
    path = Path(lh.settings.dictionary)
    path.write_text("# 词典\n\n## 人物\n\n- 张三\n\n  ## 不换\n\n- 晨星\n")
    judge(lh, env, "岑晚舟")
    d = Dictionary.load(path)
    assert d.keep == ["晨星"] and ("人物", ["岑晚舟"]) in d.entries


def test_a_one_letter_alias_says_it_is_not_used(lh, env):
    """一个字、一个字母的别名不换（到处都是这个字）：程序在那一处后面写明没用上；改长了就去掉。别的字不动。"""
    path = Path(lh.settings.dictionary)
    path.write_text("# 词典\n\n## 人物\n\n- 林晨曦 | 曦 | K | 小曦\n\n## 不换\n")
    lh.judge()
    assert "- 林晨曦 | 曦（只有一个字，没用上） | K（只有一个字，没用上） | 小曦\n" in path.read_text()
    assert Dictionary.load(path).entries == [("人物", ["林晨曦", "曦", "K", "小曦"])]
    text = path.read_text()
    lh.judge()
    assert path.read_text() == text
    path.write_text(text.replace("曦（只有一个字，没用上）", "曦曦（只有一个字，没用上）"))
    lh.judge()
    assert "| 曦曦 | K（只有一个字，没用上） |" in path.read_text()


def test_the_loop_says_nothing_about_a_healthy_file(lh, env):
    """好好的文件：不改他的字，只在末尾记第几版；不说话。"""
    path = Path(lh.settings.dictionary)
    mine = "# 词典\n\n## 人物\n\n* 张三 ｜ 小张\n1. 赵一鸣（大学同学）\n\n## 不换\n"
    path.write_text(mine)
    lh.judge()
    assert path.read_text().startswith(mine) and path.read_text().count("%%") == 2 and notices(lh) == []
    text = path.read_text()
    lh.judge()
    assert path.read_text() == text


def test_strict_load_reports_bad_bytes(tmp_path):
    path = tmp_path / "词典.md"
    for raw in ("# 词典\n\n## 人物\n\n- 张三\n".encode("utf-16"), b"\0" * 20, b"", b" \n"):
        path.write_bytes(raw)
        with pytest.raises(DictionaryError):
            Dictionary.load(path)


# ───────────── 彻底删除 ─────────────

def test_an_erase_leaves_the_dictionary_to_him(lh, env):
    """判断时看过的原文彻底删了：那条决定跟着删，词典里那一行和库里留着的那一份不动（文件是他的），这个名字照样换代号。他自己从文件里删了那一行：
    库里那一份也跟着没有，不会再补回来。"""
    path = judge(lh, env, "岑晚舟")
    t = env.scalar("SELECT t_event FROM records WHERE source_id = 'iphone:notes'")
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(t - timedelta(minutes=1), t + timedelta(minutes=1), source="iphone:notes"), by="测试", screenpipe=None)
    with env.pool.connection() as conn:                      # 屏幕描述是直接写进表里的，跟着那条笔记一起当成删了
        conn.execute("DELETE FROM screen_descriptions")
    assert judged(env) == []
    lh.judge()
    copy = lambda: env.scalar("SELECT text FROM dictionary_copy")      # noqa: E731
    assert "- 岑晚舟\n" in path.read_text() and copy() == path.read_text()
    assert "岑晚舟" not in said(lh, "岑晚舟在吗")[1]
    path.write_text(path.read_text().replace("- 岑晚舟\n", ""))
    for _ in range(2):
        lh.judge()
        assert "岑晚舟" not in path.read_text() and "岑晚舟" not in copy()
