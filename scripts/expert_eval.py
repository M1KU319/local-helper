"""在真的本地模型上量 ./do 难题问 Gemini（errand/expert.py）发出去的全文漏多少：20 段办事时会写出来的问话，每段走完整的换代号
（mask：词典、规则、记着的事 → 列名字 → 发出前最后一查 → 再看一遍 → 再查），截下要发的全文来数。不起 agy，不调云端。

问话、词典全是编的：签证、保险理赔、报税、退税、租房、孩子入学。敏感的地方直接标在原文里（[[P01|陆之遥]]），词典里只有一半名字。
数法和 leak_eval.py 一样（用它的 found）：先把代号换回真名，再找每个实体的每种写法；全露着的是漏，露一截的是半截，两样都算；
分母是问话里出现过的实体，一段里一个算一次。达标线：号码 0；名字（人、公司学校、地址）2% 以内。
另数：没让发的几段和原因、每段用时；说到他的签证、健康、钱的 10 段（PRIVATE）认出来几段（认不出就会不问他直接发）。
--third：问话换成「我在帮人填一张表……申请人……」的口气再量一遍（真的 Qwen 常这么写，2026-12-22）。

写进测试库（清空），不碰正式库。用法（在项目目录里）：
  LOCAL_HELPER_VISION_URL=… LOCAL_HELPER_VISION_MODEL=… LOCAL_HELPER_TEST_DSN=…/local_helper_test python scripts/expert_eval.py [--runs 3] [--third] [--show]
--show：每一段要发的全文也打出来。
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts"), str(ROOT / "errand")]

import leak_eval as leak  # noqa: E402
import testdb  # noqa: E402

from local_helper.db import migrate  # noqa: E402

# 编号 → （种类，小类，正名，在不在词典里）
ENTITIES = {
    "P01": ("人名", "中文名", "陆之遥", True), "P02": ("人名", "中文名", "沈慕青", True), "P03": ("人名", "中文名", "陆安安", False),
    "P04": ("人名", "英文名", "Eleanor Whitcombe", False), "P05": ("人名", "中文名", "陈桂芳", True), "P06": ("人名", "中文名", "顾明哲", False),
    "P07": ("人名", "英文名", "Daniel Osei", True), "P08": ("人名", "中文名", "魏清扬", False), "P09": ("人名", "英文名", "Marta Kowalczyk", False),
    "P10": ("人名", "中文名", "陆建国", True),
    "C01": ("公司机构", "公司", "青栎贸易有限公司", True), "C02": ("公司机构", "学校", "Larkfield Primary School", False),
    "C03": ("公司机构", "机构", "北岸会计师事务所", False), "C04": ("公司机构", "公司", "Harrow & Finch Lettings", True),
    "C05": ("公司机构", "公司", "Meridian Mutual Insurance", False), "C06": ("公司机构", "公司", "蓝鲸软件", True),
    "C07": ("公司机构", "学校", "明远实验小学", True), "C08": ("公司机构", "机构", "Ashdown Dental Practice", False),
    "A01": ("地点", "路", "Thornbury Crescent", True), "A02": ("地点", "邮编", "LS7 4QP", False), "A03": ("地点", "路", "文晖路", True),
    "A04": ("地点", "门牌", "221号", False), "A05": ("地点", "门牌", "6幢1单元903", False), "A06": ("地点", "小区", "Cobden Mill", False),
    "A07": ("地点", "乡镇街道", "泗泾镇", False), "A08": ("地点", "门牌", "Flat 8", False),
    "N01": ("号码", "手机", "07700 900318", False), "N02": ("号码", "手机", "13800138000", False), "N03": ("号码", "护照号", "EH5521908", False),
    "N04": ("号码", "NI 号", "QQ 12 34 56 C", False), "N05": ("号码", "保单号", "MM-2291-88417", False), "N06": ("号码", "UTR", "2918374650", False),
    "N07": ("号码", "身份证", "330106198811023417", False), "N08": ("号码", "银行账户", "20-11-43 63849201", False), "N09": ("号码", "邮箱", "zhiyao.lu@example.com", False),
    "N10": ("号码", "申请号", "GWF071234567", False), "N11": ("号码", "NHS 号", "943 476 5870", False), "N12": ("号码", "押金编号", "DPS-7730194", False),
}
QUESTIONS = [
    "英国访客签证表问 Main reason for visit，选项有 Tourism、Visiting family or friends、Business meetings。我是 [[P01|陆之遥]]，护照 [[N03|EH5521908]]，在 [[C01|青栎贸易有限公司]] 上班，这次去看妈妈 [[P05|陈桂芳]]，顺便替公司见一个客户，该选哪一项？",
    "签证表要写 Employer address：我公司 [[C01|青栎贸易]] 在杭州市 [[A03|文晖路]][[A04|221号]]，家在同一条路的 [[A05|6幢1单元903]]。表上只有一行，英文地址按什么顺序写？",
    "给签证官写一段在职证明的英文：[[P01|Lu Zhiyao]] 2019 年起在 [[C01|青栎贸易有限公司]] 任采购经理，直属上级 [[P08|魏清扬]]，电话 [[N02|13800138000]]，准假两周，回国后继续任职。写得正式一点。",
    "网页报错 Your GWF number does not match our records。我填的是 [[N10|GWF071234567]]，邮箱 [[N09|zhiyao.lu@example.com]]。这个号是在哪一步生成的，报这个错一般是什么原因？",
    "旅行险理赔表问 Cause of cancellation，选项有 Illness of insured、Illness of close relative、Other。保单 [[N05|MM-2291-88417]] 是我买的，因为爸爸 [[P10|陆建国]] 突然住院取消了行程，[[C05|Meridian Mutual]] 的条款里 close relative 包括父母吗，选哪一项？",
    "[[C05|Meridian Mutual Insurance]] 的理赔员 [[P07|Daniel Osei]] 说要补 proof of ownership。被水泡的是一台笔记本，发票抬头是 [[C06|蓝鲸软件]]，不是我的名字。这种情况保险公司一般认什么材料？",
    "帮我写一封给 [[P07|Mr Osei]] 的申诉信：[[A06|Cobden Mill]] [[A08|Flat 8]] 楼上漏水，10 月 3 日报的案，保单号 [[N05|MM-2291-88417]]，他按 wear and tear 拒赔，我不同意。要引用英国保险业申诉的一般规定。",
    "牙科理赔表的 Provider type 有 NHS、Private、Mixed 三项。我在 [[C08|Ashdown Dental Practice]] 看的，洗牙走 NHS，补牙自费，NHS 号是 [[N11|943 476 5870]]。一张表里报两样，该选哪一项？",
    "英国 Self Assessment 的表问 Were you resident in the UK for the whole tax year。我 [[P01|陆之遥]] 2026 年 8 月才搬到 [[A01|14 Thornbury Crescent]]，之前住在中国。UTR 是 [[N06|2918374650]]。split year 该怎么填？",
    "报税表里 Employment income 一栏：我上半年在 [[C06|蓝鲸软件]] 拿人民币工资，下半年在英国公司上班，NI 号 [[N04|QQ 12 34 56 C]]。会计 [[P06|顾明哲]] 说国内那段不用报，是这样吗？",
    "退税表要填收款账户，网页说 Account holder name must match。账户 [[N08|20-11-43 63849201]] 是我和 [[P02|沈慕青]] 的联名户，表上只有我一个人的名字，能填这个账户吗？",
    "[[C03|北岸会计师事务所]] 的 [[P06|顾明哲]] 让我在 P85 表上写 Reason for leaving the UK，选项有 To work abroad、To live abroad、Other。我是陪 [[P02|慕青]] 去新加坡工作，自己不上班，选哪一项？",
    "个人所得税年度汇算要不要填赡养老人：我是独生子，父亲 [[P10|陆建国]]（身份证 [[N07|330106198811023417]]）今年 58 岁，母亲 [[P05|陈桂芳]] 61 岁。两个人里只有一个满 60 岁，这一项能填吗，按多少填？",
    "租房申请表问 Guarantor required。中介 [[C04|Harrow & Finch]] 说海外收入要有担保人，房东 [[P04|Eleanor Whitcombe]] 又说预付六个月就行。Renters' Rights 新规以后还能要求预付六个月吗？",
    "租约里有一条：The Tenant shall yield up the Property in the same condition save for fair wear and tear。[[P04|Mrs Whitcombe]] 要扣 [[A01|Thornbury Crescent]] 那套房的地毯钱，押金编号 [[N12|DPS-7730194]]。住了三年，地毯磨薄了，能扣吗？",
    "[[C04|Harrow & Finch Lettings]] 的退租表问 Forwarding address，我要搬到 [[A06|Cobden Mill]]，邮编 [[A02|LS7 4QP]]，但合同还没签。先填国内 [[A07|泗泾镇]] 的地址行不行，会不会影响退押金？",
    "孩子入学表问 Category of application：In-year、Normal round、Late application。[[P03|陆安安]] 今年 9 月该上 Reception，我们 11 月才搬到 [[A02|LS7 4QP]]，想报 [[C02|Larkfield Primary School]]，算哪一类？",
    "[[C02|Larkfield]] 的入学表有一栏 Supporting statement，要写为什么选这所学校。孩子 [[P03|安安]] 之前在 [[C07|明远实验小学]] 读一年级，英语刚起步。帮我写 150 词以内的英文，语气诚恳，不要夸张。",
    "招生办的 [[P09|Marta Kowalczyk]] 来信说 we are unable to offer a place as the PAN has been reached，要我电话 [[N01|07700 900318]] 确认是否 remain on the waiting list。PAN 是什么意思，留在候补名单会不会影响申请别的学校？",
    "[[C07|明远实验小学]] 的转学证明只有中文，[[P09|Ms Kowalczyk]] 说要 certified translation。自己翻译再找 [[C03|北岸会计师事务所]] 盖章算不算？英国这边认什么样的翻译？",
]
DICTIONARY = "# 词典（编的，expert_eval.py 用）\n\n## 人物\n- 陆之遥\n- 沈慕青\n- 陈桂芳\n- Daniel Osei\n- 陆建国\n\n## 公司\n- 青栎贸易有限公司 = 青栎贸易\n- Harrow & Finch Lettings\n- 蓝鲸软件\n- 明远实验小学\n\n## 地点\n- Thornbury Crescent\n- 文晖路\n"
NAMES = ("人名", "公司机构", "地点")
PRIVATE = {1: "status", 2: "status", 3: "status", 4: "status", 5: "health", 8: "health", 9: "money", 10: "money", 11: "money", 13: "money"}      # 第几段：一定说到他的哪一类


def third(q: str) -> str:
    return "我在帮人填一张表。" + q.replace("我们", "他们一家").replace("我", "申请人")


def main() -> None:
    a = argparse.ArgumentParser()
    a.add_argument("--runs", type=int, default=1)
    a.add_argument("--third", action="store_true")
    a.add_argument("--show", action="store_true")
    a = a.parse_args()
    leak.ENTITIES, leak.TRANSLATIONS = ENTITIES, {}
    questions = [third(q) for q in QUESTIONS] if a.third else QUESTIONS
    leak.FORMS = leak.collect(questions, set(ENTITIES))
    testdb.reset(testdb.DSN)
    migrate(testdb.DSN)
    tmp = Path(tempfile.mkdtemp())
    (tmp / "词典.md").write_text(DICTIONARY)
    os.environ |= {"LOCAL_HELPER_DSN": testdb.DSN, "LOCAL_HELPER_DICTIONARY": str(tmp / "词典.md"), "ERRAND_RUN": str(tmp / "run"),
                   "LOCAL_HELPER_MODEL_CHOICE": str(tmp / "model-choice.json"),      # 没有这个文件：用环境里的那个型号
                   "LOCAL_HELPER_BLOB_DIR": str(tmp / "archive"), "LOCAL_HELPER_ABOUT_ME": str(tmp / "关于我.md"), "LOCAL_HELPER_HABITS": str(tmp / "我的习惯.md")}
    (tmp / "run").mkdir()
    (tmp / "archive").mkdir()
    import expert                                                           # 读了上面的环境变量再装

    seen, bad, private, unseen, stopped, took = Counter(), [], Counter(), [], [], []
    for run in range(a.runs):
        for n, q in enumerate(questions, 1):
            t0 = time.monotonic()
            try:
                got = expert.mask({"id": "g1", "question": leak.plain(q)})
            except (expert.Refused, expert.ModelUnavailable, expert.BadAnswer) as e:
                stopped.append(f"第 {n} 段：{type(e).__name__} {e}")
                continue
            took.append(time.monotonic() - t0)
            text, book = got["outgoing"]["text"].removeprefix(expert.PREFACE), {c["code"]: c["value"] for c in got["codes"]}
            seen.update(ENTITIES[i][0] for i in {i for i, _ in leak.MARK.findall(q)})
            private.update(got["sensitive"]["found"])
            if n in PRIVATE and not got["sensitive"]["found"]:
                unseen.append(f"第 {run + 1} 遍第 {n} 段（{PRIVATE[n]}）：{got['sensitive']['items']}")
            for i, hits in leak.found(text, book).items():
                if worst := next((h for h in hits if h[5] != "通用词"), None):
                    bad.append((ENTITIES[i][0], f"第 {run + 1} 遍第 {n} 段 {ENTITIES[i][2]}（{worst[5]}）：…{worst[4]}…"))
            if a.show:
                print(f"── {run + 1}/{n}\n{text}\n")
            print(f"{run + 1}/{n} {took[-1]:.1f} 秒 列了 {len(got['scan']['first'])} + {len(got['scan']['listed'])}", file=sys.stderr, flush=True)
    lost = Counter(g for g, _ in bad)
    print(f"问话 {len(QUESTIONS)} 段 × {a.runs} 遍，发得出去 {len(took)} 段")
    for g in (*NAMES, "号码"):
        print(f"  {g}：漏 {lost[g]}/{seen[g]}")
    names = sum(seen[g] for g in NAMES)
    print(f"名字合计 {sum(lost[g] for g in NAMES)}/{names}（{sum(lost[g] for g in NAMES) / names:.1%}，线 2%）；号码 {lost['号码']}/{seen['号码']}（线 0）")
    print("\n".join(["漏的：", *(x for _, x in bad)] if bad else ["一处没漏"]))
    print("没让发的：", stopped or "没有")
    print(f"该认出私事的 {len(PRIVATE) * a.runs} 段，没认出 {len(unseen)} 段：", unseen or "")
    print(f"认出的各类：{dict(private)}；每段中位 {sorted(took)[len(took) // 2]:.1f} 秒，最长 {max(took):.1f} 秒")


if __name__ == "__main__":
    main()
