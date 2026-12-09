"""转出的文字里“听着像词典里名字”的地方（local_helper/homophones.py）。名字、句子都是编的。"""

from __future__ import annotations

import sys
from pathlib import Path

from conftest import DSN, frame

from local_helper.homophones import Names, common_words
from local_helper.pseudonym import Dictionary

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import names_stats  # noqa: E402


def names(*rows: list[str], keep: list[str] = (), pending: list[str] = ()) -> Names:
    return Names(Dictionary(entries=[("人物", list(r)) for r in rows], keep=list(keep), pending=list(pending)))


def found(n: Names, text: str) -> list[tuple[str, str]]:
    return [(h["heard"], h["name"]) for h in n.find(text)]


def test_same_sound_wrong_characters():
    """读音一样、字写错了：三个字以上的不看声调；原文、词典都不改；位置对得上。"""
    n = names(["杭一舟"], ["敖思琪"], ["澜沧数科"])
    text = "明天给杭一周打电话，再跟奥斯奇说一声，报价发给澜沧树科"
    assert n.find(text) == [{"heard": w, "name": v, "start": text.index(w), "end": text.index(w) + len(w)}
                            for w, v in (("杭一周", "杭一舟"), ("奥斯奇", "敖思琪"), ("澜沧树科", "澜沧数科"))]
    assert found(n, "明天给杭一舟打电话") == []                      # 本来就写对的不算
    assert found(n, "航行一周") == []                                # 读音不一样（hang xing yi zhou）


def test_two_characters_need_the_same_tones():
    n = names(["周芸"], ["柯研"])
    assert found(n, "给周云打电话") == [("周云", "周芸")]               # zhou1 yun2
    assert found(n, "周允") == []                                      # yun3：声调不一样（芸读 yun2、yun4）
    assert found(n, "做科研") == []                                    # ke1 yan2，但「科研」是常用词
    assert "科研" in common_words() and "星期四" in common_words()
    assert found(names(["邢奇思"]), "星期四开会") == []                # 三个字的常用词也不算


def test_two_characters_across_words():
    """两个字的名字：头一个字和前面的字、末一个字和后面的字能拼成常用词的，是前后两个词各取一半凑出来的读音，不算。
    三个字以上的不管这一条。"""
    n = names(["李雅"], ["石子"], ["薛炬"], ["周芸"], ["闫书珩"])
    assert found(n, "后天记得这里压着的文件要交") == []                 # 这里|压着
    assert found(n, "到时自己去取快递") == []                           # 到时|自己
    assert found(n, "和老同学聚餐") == []                               # 同学|聚餐
    assert found(n, "明天给周云打电话") == [("周云", "周芸")]
    assert found(n, "地点让严叔恒定") == [("严叔恒", "闫书珩")]          # 「恒定」是词，三个字的照认


def test_aliases_sections_and_overlaps():
    """别名也认，带上那一行的真名；「待确认」里的也认（和秘书网关一样），也在「不换」里的不认；「不换」、不全是汉字的不认；
    几处重叠的留长的；同一对只记一次。"""
    n = names(["杭一舟", "老杭"], ["Kevin"], ["云栖Pro"], keep=["石子", "史洋"], pending=["史洋", "周芸", "CA938", "老杭"])
    assert n.names == ["周芸", "杭一舟", "老杭"]
    assert n.find("给周云打电话") == [{"heard": "周云", "name": "周芸", "start": 1, "end": 3}]
    assert n.find("找老航")[0]["real"] == "杭一舟"                    # 各节里有的，压过「待确认」
    assert n.find("找老航") == [{"heard": "老航", "name": "老杭", "real": "杭一舟", "start": 1, "end": 3}]
    assert found(n, "时自 匙详 Kevin 云栖Pro") == []
    m = names(["一舟"], ["杭一舟"])
    assert found(m, "给杭一周") == [("杭一周", "杭一舟")]
    assert n.pairs("杭一周说杭一周会来，老航也来") == [{"heard": "杭一周", "name": "杭一舟"},
                                                     {"heard": "老航", "name": "老杭", "real": "杭一舟"}]
    assert names().find("杭一周") == [] and names().pairs("") == []


def test_fingerprint_follows_the_names():
    a, b = names(["杭一舟"]), names(["杭一舟"])
    assert a.fingerprint == b.fingerprint
    assert names(["杭一舟"], ["牧云霁"]).fingerprint != a.fingerprint
    assert names(["杭一舟"], ["Kevin"]).fingerprint == a.fingerprint       # 认不了的写法不算
    assert names(["杭一舟", "老杭"]).fingerprint != a.fingerprint
    assert names(["杭一舟"], pending=["周芸"]).fingerprint != a.fingerprint                   # 「待确认」里加一条
    assert names(["杭一舟"], pending=["周芸"], keep=["周芸"]).fingerprint == a.fingerprint     # 挪到「不换」：不认了


def test_numbers_only_script(env, monkeypatch, capsys):
    """scripts/names_stats.py：读词典和检索里屏幕片段的正文，只打数字，不打文字、名字。"""
    env.ctx.dictionary.write_text("# 词典\n\n## 人物\n\n- 杭一舟\n- 周芸\n\n## 公司\n\n- 澜沧数科\n")
    env.w.upload([frame("2026-12-01T08:00:00", "Notes", "备忘", "明天给杭一周打电话\n报价发给澜沧树科\n杭一舟本人也在"),
                  frame("2026-12-01T08:20:00", "Mail", "收件箱", "周云说周五见")])
    env.project()
    with env.pool.connection() as conn, conn.transaction():
        out = names_stats.stats(conn, Names(Dictionary.load(env.ctx.dictionary)))
    assert out["names"] == {2: 1, 3: 1, 4: 1} and out["hits"] == {2: 1, 3: 1, 4: 1}
    assert out["chars"] >= 30
    monkeypatch.setenv("LOCAL_HELPER_DSN", DSN)
    monkeypatch.setenv("LOCAL_HELPER_DICTIONARY", str(env.ctx.dictionary))
    names_stats.main()
    printed = capsys.readouterr().out
    assert "每 1 万字" in printed and "共 3 个" in printed
    assert not any(w in printed for w in ("杭一", "周芸", "周云", "澜沧", "打电话", "Notes"))
