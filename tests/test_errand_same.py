"""./do：填的和网页上写的是不是一回事（errand/same.py）。三种答案：一样、不一样、看不出。例子全是编的；不碰数据库、浏览器、模型。"""

from __future__ import annotations

import pytest
from test_errand import ERRAND

SAME, DIFFER, UNSURE = True, False, None
TABLE = r"""
一样
A123｜a123
EA1234567｜EA 1234567
EA1234567｜ea-1234567
110101199107230059｜110101 19910723 0059
ZHANG MINGYUAN｜zhang mingyuan
张三｜张 三
张三｜张三（先生）
张三｜张三先生
张三｜张三 *
李四｜李四 女士
Zhang Mingyuan｜Mr Zhang Mingyuan
Zhang Mingyuan｜Mr. Zhang Mingyuan
Zhang Mingyuan｜ZHANG  MINGYUAN (Mr)
Mary-Ann Lee｜Mary Ann Lee
ＺＨＡＮＧ｜ZHANG
O’Neil｜O'Neil
张三先生｜Mr 张三
Prof. Li Na｜Professor Li Na
Dr Li Na｜Li Na
A-｜Ａ－
B+｜b+
$100｜USD 100
$100｜100 美元
1200 元｜RMB 1200
￥1200｜1200 元
1200 人民币｜1200 块
£120｜120.00 英镑
1200｜1,200.00
￥1200｜CNY 1,200.00
14 天｜14 days
2｜2 人
03｜3
2027-02-06｜2027年2月6日
2027-02-06｜6 Feb 2027
2027-02-06｜February 6th, 2027
2027-02-06｜2027/2/6
2027-02-06｜20270206
2027-02-06｜2027-02-06（周六）
2027-02-06｜Saturday, 6 February 2027
2027-02-28｜28/02/2027
28/02/2027｜2027-02-28
03/04/2026｜3/4/2026
2027-03｜2027年3月
March 2027｜2027-03
2027-03-01 至 2027-03-15｜2027年3月1日 - 2027年3月15日
14:30｜2:30 PM
14:30｜下午 2:30
14:30｜14:30:00
14:30｜14点30分
00:15｜12:15 AM
2027-03-01T14:30｜2027年3月1日 下午2:30
9:00-12:00｜9:00 – 12:00
+44 7700 900123｜07700900123
0044 7700 900123｜+44 7700 900123
+44 20 7946 0958｜020 7946 0958
+86 138 0013 8000｜13800138000
+86 138 0013 8000｜8613800138000
13800138000｜138-0013-8000
SW1A 1AA｜sw1a1aa
100080｜100080
中国｜China
中国｜中华人民共和国
UK｜United Kingdom
上海｜上海（中国）
London｜London, United Kingdom
海淀区中关村大街 1 号｜海淀区，中关村大街1号
Flat 2, 12 Baker Street｜flat 2 12 baker street
li@visa.example.com｜LI@visa.example.com
徒步、骑行｜徒步，骑行
三点以后到\n要靠窗｜三点以后到 要靠窗
姓名：张三｜姓名 张三
138****8000｜138****8000
2*3｜2*3

不一样
A-｜A
A+｜A
A-｜A+
B-｜B
O- 型｜O 型
90-｜90
A-（面试）｜A（面试）
$100｜HK$200
1200 元｜1300 港币
$100｜￥100
Dr Li Na｜Mr Li Ming
+44 13800138000｜13800138000
+86 7700900123｜+44 7700900123
+44 7700 900123｜13800138000
A123｜B123
EA1234567｜EB1234567
EA1234567｜EA1234568
E12345678｜12345678
120｜1200
120｜12
张三 3号｜张四 3号
8.30｜30.8
123456｜1234567
1234567｜123456
13800138000｜1380013800
2｜12
12｜2
2 和 12｜12 和 2
2｜2.5
1200｜1,200.50
£120｜$120
￥1200｜$1200
120 英镑｜120 美元
张三｜李四
张明远｜李明远
张三先生｜张三女士
Mr Li Na｜Ms Li Na
Zhang Mingyuan｜Zhang Mingyue
2027-02-06｜2027-02-07
2027-02-06｜2028-02-06
2027-02-06｜6 Feb 2028
2月6日｜2027-03-06
28/02/2027｜2027-02-27
03/04/2026｜2026-05-03
2027-03-01 至 2027-03-15｜2027-03-01 至 2027-03-16
2027-03-01 14:30｜2027-03-01 15:30
2027-03｜2027-04
2027-03-00｜2027-03-01
14:30｜2:30 AM
14:30｜14:31
9:00-12:00｜14:00-17:00
+44 7700 900123｜+86 7700900123
+44 7700 900123｜07700900124
13800138000｜13900138000
100080｜100190
SW1A 1AA｜SW1A 1AB
海淀区中关村大街 1 号｜朝阳区建国路 5 号
海淀区中关村大街 1 号｜海淀区中关村大街 11 号
3 号楼 502｜3 号楼 503
3 号楼 502｜5 号楼 302
221B Baker Street｜221 Baker Street
12 Baker Street｜21 Baker Street
Flat 3｜Flat 3B
li@visa.example.com｜li@visa.example.com.cn
li@visa.example.com｜wang@visa.example.com
中国｜英国
上海（中国）｜上海（英国）
上海｜北京
护照｜港澳通行证
上午｜下午
是｜否
Visitor｜Student
138****8000｜13900139000

看不出
07700900123｜+86 7700900123
07700900123｜+49 7700900123
7700900123｜+44 7700900123
+1 202 555 0143｜(202) 555-0143
13800138000｜+1 380 013 8000
021-62345678｜+86 21 62345678
010-62345678｜+86 10 62345678
010-62345678｜+44 10 62345678
020-83331234｜+44 20 83331234
0771-2345678｜+44 771 2345678
$100｜HK$100
$100｜100 澳元
1200 元｜1200 港币
￥1200｜1200 日元
Dr Li Na｜Mr Li Na
Dr Li Na｜Ms Li Na
Mrs Li Na｜Ms Li Na
李娜女士｜李娜小姐
Prof Li Na｜Dr Li Na
AB -｜AB
502｜3 号楼 502
3 号楼 502｜502
张三｜张三丰
张三｜紧急联系人张三
上海｜上海签证中心
上海｜上海（浦东）
中国｜中国香港
银行｜中国银行
文化协会｜英国文化协会
旅游｜旅游签证
ZHANG MINGYUAN｜MINGYUAN ZHANG
ZHANG｜ZHANG MINGYUAN
Zhang Mingyuan｜Zhang M Mingyuan
LI NA｜LINA
张明远｜Zhang Mingyuan
男｜Male
12 Baker Street｜12 Baker Street, London
12 Baker St｜12 Baker Street
北京市海淀区中关村大街 1 号｜海淀区中关村大街 1 号
3-502｜3502
12-1502｜1-21502
31-2-1502｜3-12-1502
1 12｜11 2
2027-02-06｜出发日期 2027-02-06
2027-02-06｜06/02/2027
03/04/2026｜2026-04-03
03/04/2026｜04/03/2026
03/04/2026｜03.04.2026
2027-02-06｜2月6日
2月6日（周六）｜2027-02-06
2027-02-06｜2027-02
2027-02-06｜06/02/27
2027-02-06｜2027-02-06（周日）
2027-02-06｜2027-02-06 或 2027-02-07
2027-03-01｜2027-03-01 14:30
14:30｜2:30
1200｜1.200
0123456789｜123456789
010-62345678｜62345678
3 天｜3 晚
120｜£120.00 GBP
50｜50 美元
1200｜1,200 元
25000｜2.5 万元
14｜14 天
12｜12 个月
11月｜11
1200 元｜1200 张
3 月｜3 个月
8.30｜8.3
8.30｜8:30
1,5｜1.5
两周｜14 天
13800138000｜138****8000
张*｜张三
EA1234567｜护照 EA1234567
徒步、骑行｜骑行、徒步
王小、明｜王、小明
Baker Street 12｜12 Baker Street
"""


def rows() -> list[tuple[str, str, bool | None]]:
    out, want = [], None
    for line in TABLE.strip().splitlines():
        if line in ("一样", "不一样", "看不出"):
            want = {"一样": SAME, "不一样": DIFFER, "看不出": UNSURE}[line]
        elif line:
            a, b = line.replace("\\n", "\n").split("｜")
            out.append((a, b, want))
    return out


@pytest.fixture
def same(monkeypatch):
    monkeypatch.syspath_prepend(str(ERRAND))
    import check
    return check.same


@pytest.mark.parametrize("a, b, want", rows(), ids=[f"{a}｜{b}" for a, b, _ in rows()])
def test_same(same, a: str, b: str, want: bool | None) -> None:
    assert same(a, b) is want
    assert same(b, a) is want                                         # 谁在前都一样


@pytest.mark.parametrize("a, name_a, b, name_b, want", [
    ("50", "预算（美元）", "50 美元", "预算", True), ("50", "预算（美元）", "51 美元", "预算", False), ("50", "预算（美元）", "$50", "预算", True), ("50", "预算（英镑）", "50 美元", "预算", False), ("50", "预算", "50 美元", "预算（美元）", None),
    ("1200", "月收入（元）", "1,200 港币", "月收入", None), ("50", "Budget (USD)", "US$50.00", "Budget", True), ("50", "Budget (GBP)", "50 euros", "Budget", False), ("50", "预算（美元或英镑）", "50 美元", "预算", None),
    ("12", "停留天数", "12 天", "停留", True), ("12", "停留天数", "12 个月", "停留", False), ("12", "Duration (months)", "12 个月", "期限", True), ("12", "Duration (months)", "12 weeks", "Duration", False), ("12", "期限", "12 个月", "期限（月）", None),
    ("11", "出生日期 月", "11月", "出生月份", True), ("2027", "毕业年份", "2027年", "毕业", True), ("2", "住几晚", "2 晚", "晚数", True), ("30", "年龄", "30 年", "", None), ("3", "到达日期", "3 天", "", None), ("3", "周末几位", "3 周", "", None),
    ("50", "预算", "51 美元", "预算", False), ("12", "期限", "13 个月", "期限", False),
    ("50 美元", "预算", "50", "预算（美元）", True), ("50 美元", "预算", "50", "预算（英镑）", False),
    ("50", "预算（美元）", "50", "预算（英镑）", True), ("2", "人数", "2 人", "", True), ("2", "停留天数", "2 人", "", True)])
def test_a_unit_only_one_side_writes(same, a, name_a, b, name_b, want) -> None:
    """钱和时长，只有一边写了单位：没写的那一边格子名里写着同一个单位才算，写着另一个的不一样，没写的看不出。两边都没写的照旧。"""
    assert same(a, b, name_a, name_b) is want
    assert same(b, a, name_b, name_a) is want


def test_an_id_is_never_the_same_as_another(same) -> None:
    """一个编号改一位、少一位、多一位、换两位的先后，都不能判成一样。"""
    for x in ("EA1234567", "110101199107230059", "GWF076543210", "13800138000", "6222021234567890", "GB29 NWBK 6016 1331", "2027-0301-88"):
        others = {x[:i] + c + x[i + 1:] for i in range(len(x)) for c in "0123456789ABX"} | {x[:i] + x[i + 1:] for i in range(len(x))} | {x[:i] + c + x[i:] for i in range(len(x) + 1) for c in "0189AZ"} | {
            x[:i] + x[i + 1] + x[i] + x[i + 2:] for i in range(len(x) - 1)}
        bare = lambda s: s.replace(" ", "").replace("-", "").casefold()      # noqa: E731
        for y in others:
            if bare(x) != bare(y):
                assert same(x, y) is not True, (x, y)


def test_a_small_number_is_never_the_same_as_another(same) -> None:
    for a in range(0, 130):
        for b in range(0, 130):
            for x, y in ((str(a), str(b)), (f"{a} 人", str(b)), (f"£{a}", f"£{b}.00"), (f"第 {a} 号", f"第 {b} 号"), (f"{a}号楼 502", f"{b}号楼 502")):
                assert (same(x, y) is True) == (a == b), (x, y)
            assert same(f"{a} 天", str(b), "", "停留天数") is (a == b)


def test_every_pair_of_days(same) -> None:
    """一月里的每两天、日和月调过来的，认成一样的必须真是同一天。"""
    from datetime import date
    days = [date(2027, m, d) for m in (1, 2, 3, 11, 12) for d in (1, 2, 3, 11, 12, 13, 28)]
    write = [lambda d: f"{d:%Y-%m-%d}", lambda d: f"{d.year}年{d.month}月{d.day}日", lambda d: f"{d:%d %B %Y}", lambda d: f"{d:%Y%m%d}"]
    for a in days:
        for b in days:
            for one in write:
                for two in write:
                    assert same(one(a), two(b)) is (a == b), (one(a), two(b))
                assert same(one(a), f"{b:%d/%m/%Y}") is not True or a == b, (one(a), b)
                assert same(one(a), f"{b:%m/%d/%Y}") is not True or a == b, (one(a), b)
