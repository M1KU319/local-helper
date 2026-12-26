"""换代号的先后次序（pseudonym.py 开头写的那几条）：知道是隐私的，任何放行的规则都压不过；放行只认整个对得上；像号码的先当号码；
两个不同的人、不同的号永远不是同一个代号，换回来的就是发出去的那一个；密码删掉。不连数据库、不调模型。名字、号码、密码全是编的。

每一句都走发出去以前的全部几步（sent），本机模型列了什么、说哪个词是平常的词由测试给。"""

from __future__ import annotations

import random
import re
import signal
import time
from collections import Counter
from contextlib import contextmanager

import pytest

from local_helper import gateway, inference
from local_helper.pseudonym import (CODE_RE, PASSWORD, SECRET, Codebook, Dictionary, Pseudonymizer, Restorer, _aliases, _near, _only_dates, _syllabled, codes_in,
                                    key, normalize)


def sent(text: str, entries=(), keep=(), listed=(), second=(), others=(), kept=(), pending=(), book: Codebook | None = None,
         ordinary: bool = False) -> tuple[str, Pseudonymizer]:
    """和 gateway._prepare 一样的几步：换 → 最后一查 → 再看一遍（second：那时列的）→ 和平常的词同形的一处一处认（ordinary：都说是平常的词）→ 最后一查。"""
    d = Dictionary([(cat, list(vs)) for cat, vs in entries], list(keep), list(pending))
    d.kept = list(kept)
    p = Pseudonymizer(book or Codebook(), d, 1, list(listed))
    t = p.scan(p.final_check(p.apply(text), others), list(second))
    spots = p.spots([t])
    t = p.settle([t], spots, {s.n for s in spots} if ordinary else set())[0]
    return p.final_check(t, others), p


def back(p: Pseudonymizer, text: str) -> str:
    r = Restorer(p.book, codes_in([text]))
    return r.feed(text) + r.flush()


def gone(text: str, *private: str, **kw) -> str:
    """private 一个都不在外发的全文里；返回外发的全文。"""
    out, _ = sent(text, **kw)
    for v in private:
        assert normalize(v) not in out, out
    return out


# ───────────── 1 知道是隐私的，放行的规则压不过 ─────────────

@pytest.mark.parametrize("entry, keep, text, out", [
    ("李光", "光明", "李光明天来找我拿合同", "<人物1>明天来找我拿合同"),
    ("李华", "Zotero", "文件 zotero_lihua88 发我了", "文件 <账号1> 发我了"),
    ("李华", "Zotero", "Zotero_lihua.bib", "<账号1>.bib"),
    ("陈小鱼", "小鱼干", "陈小鱼-干干净净", "<人物1>-干干净净"),
    ("陈小鱼", "小鱼干", "陈小鱼干了一整天", "<人物1>干了一整天"),
    ("王芳", "芳华", "王芳华年正好", "<人物1>华年正好"),
])
def test_kept_words_never_cover_a_known_name(entry, keep, text, out):
    assert sent(text, [("人物", [entry])], [keep])[0] == out


@pytest.mark.parametrize("text, out", [
    ("Raycast13800138000", "Raycast<电话1>"),
    ("Raycast 13800138000", "Raycast <电话1>"),
    ("raycast_07700900123", "raycast_<电话1>"),
])
def test_kept_words_do_not_spread_over_a_number(text, out):
    assert sent(text, keep=["Raycast"])[0] == out


def test_kept_word_that_is_exactly_the_listed_name_stays():
    """他自己写在「不换」里的，和列的名字整个相等：留着。只是名字的一截：照换。"""
    assert sent("青栎 和 青栎科技", keep=["青栎"], listed=[("公司", "青栎"), ("公司", "青栎科技")])[0] == "青栎 和 <公司1>"


def test_a_word_the_program_kept_yields_to_a_listed_person():
    """程序自己写进「不换」的（行尾有（N 次））：本机模型这一轮把它列成了人，照换。他自己写的不换。"""
    text, listed = "Luna 说周五来", [("人物", "Luna")]
    assert sent(text, keep=["Luna"], kept=["Luna"], listed=listed)[0] == "<人物1> 说周五来"
    assert sent(text, keep=["Luna"], kept=["Luna"], second=listed)[0] == "<人物1> 说周五来"
    assert sent(text, keep=["Luna"], listed=listed)[0] == text
    assert sent("Luna 更新了", keep=["Luna"], kept=["Luna"])[0] == "Luna 更新了"


@pytest.mark.parametrize("name, text, out", [
    ("Kimi", "帮我问一下 Kimi 周六来不来", "帮我问一下 <人物1> 周六来不来"),
    ("Kimi", "ask Kimi about the divorce", "ask <人物1> about the divorce"),
    ("小米", "问一下小米明天几点到", "问一下<人物1>明天几点到"),
    ("小米", "用小米公司的车接", "用<人物1>公司的车接"),
])
def test_a_person_named_like_a_brand_is_always_replaced(name, text, out):
    assert sent(text, [("人物", [name])])[0] == out
    assert sent(text, listed=[("人物", name)])[0] == out


@pytest.mark.parametrize("value, text", [
    ("20261220", "学号 2026-12-20"), ("20261220", "他是 20261220"), ("4471.20", "密钥柜 4471.20"), ("2680", "柜子 2680 元"),
])
def test_a_known_number_is_not_let_through_as_a_date_or_an_amount(value, text):
    gone(text, value, entries=[("号码", [value])])


def test_a_known_name_inside_a_longer_public_name():
    out = gone("去中国驻英国大使馆办事", "使馆", listed=[("账号", "使馆"), ("机构", "中国驻英国大使馆")])
    assert "<账号1>" in out


# ───────────── 2 放行只认整个对得上 ─────────────

SHOPS = ["York Car Centre", "Leeds City Motor Centre", "Cambridge Motor Services", "Swift Motor Services", "Ruby Car Services", "Bath Fire Station",
         "Oxford Central Store", "Northern Car Insurance Services", "York Shop", "Perth Metro Store", "Admiral Car Centre", "安康大同", "朝阳少儿舞蹈",
         "苹果少儿英语", "金华成人钢琴", "安康少儿英语", "嘉兴儿童钢琴", "Bristol Service Centre", "York Family Team Centre", "东莞奥数"]


@pytest.mark.parametrize("cat", ["公司", "机构", "项目"])
@pytest.mark.parametrize("name", SHOPS)
def test_a_unit_put_together_from_public_words_is_still_his(name, cat):
    text = f"下周三去 {name} 一趟"
    assert "<" in gone(text, name, listed=[(cat, name)])
    assert "<" in gone(text, name, second=[(cat, name)])


@pytest.mark.parametrize("name", ["Copper Mountain Route", "Silver River Scheme", "Golden Bridge Test", "Orange Tree Rules", "Paper Boat Convention",
                                  "Glass House Act", "Swift Notes", "Signal Backup"])
def test_a_project_is_not_a_law(name):
    assert sent(f"{name} 这周要交", listed=[("项目", name)])[0] == "<项目1> 这周要交"


@pytest.mark.parametrize("cat, name, out", [
    ("地点", "Kingston", "他住 <地点1>"), ("机构", "Kingston Council", "他住 <机构1>"), ("地址", "Kingston", "他住 <地址1>"),
    ("地点", "Halifax", "他住 <地点1>"), ("地点", "朝阳", "他住 <地点1>"), ("地点", "中山区", "他住 <地点1>"),
])
def test_a_foreign_city_spelled_like_a_british_town(cat, name, out):
    assert sent(f"他住 {name}", listed=[(cat, name)])[0] == out


@pytest.mark.parametrize("cat, name", [("地点", "浙江省杭州市"), ("地点", "Manchester, UK"), ("地点", "伦敦"), ("机构", "杭州市公安局"), ("机构", "Leeds City Council"),
                                       ("公司", "招商银行"), ("机构", "HMRC"), ("公司", "Amazon.co.uk"), ("项目", "GitHub Actions")])
def test_whole_public_names_stay(cat, name):
    text = f"问了 {name} 两次"
    assert sent(text, listed=[(cat, name)])[0] == text


# ───────────── 公开的网站 ─────────────

@pytest.mark.parametrize("url, private", [
    ("https://qingwu-design.zoom.us/j/99887766", "qingwu"), ("https://chenxiaoyu.tmall.com/", "chenxiaoyu"),
    ("https://qingwu-internal.s3.eu-west-2.amazonaws.com/", "qingwu"), ("https://qingwu-hr.azure.com", "qingwu"), ("qingwu-design.zoom.us", "qingwu"),
    ("chenxiaoyu.lofter.163.com", "chenxiaoyu"), ("https://chenxiaoyu.reddit.com", "chenxiaoyu"), ("https://qingwu.openai.azure.com:8443/", "qingwu"),
    ("https://www.larkfieldsurgery.nhs.uk/appointments", "larkfield"), ("https://www.trafford.gov.uk/council-tax", "trafford"),
    ("https://qingshi-prod.cloudfront.net/a", "qingshi"), ("http://www.tonglu.gov.cn/", "tonglu"), ("https://chenxiaoyu.github.io/blog", "chenxiaoyu"),
    ("https://chenxiaoyu.notion.site/日记", "chenxiaoyu"), ("https://github.com/chenxiaoyu/notes", "chenxiaoyu"), ("https://x.com/chenxiaoyu", "chenxiaoyu"),
    ("https://www.reddit.com/user/chenxiaoyu/", "chenxiaoyu"), ("https://chenxiaoyu.blog.163.com/", "chenxiaoyu"), ("https://qingwu.sharepoint.com/sites/a", "qingwu"),
    ("https://chenxiaoyu.user.qzone.qq.com", "chenxiaoyu"), ("https://github.com/陈小鱼/日记", "陈小鱼"), ("https://www.baidu.com/s?wd=陈小鱼 电话", "陈小鱼"),
    ("http://陈小鱼.com/a", "陈小鱼"), ("https://hub.docker.com/u/chenxiaoyu", "chenxiaoyu"),
])
def test_a_subdomain_someone_chose_is_not_public(url, private):
    gone(f"打开 {url} 看看", private)


@pytest.mark.parametrize("url, out", [
    ("https://docs.google.com/document/d/abc", "https://docs.google.com/<网址1>"), ("https://www.gov.uk/apply", "https://www.gov.uk/<网址1>"),
    ("https://github.com/a/b", "https://github.com/<网址1>"), ("https://www.nhs.uk/", "https://www.nhs.uk/"), ("https://mail.qq.com/", "https://mail.qq.com/"),
    ("https://en.wikipedia.org/wiki/York", "https://en.wikipedia.org/<网址1>"), ("https://visas-immigration.service.gov.uk/x", "https://visas-immigration.service.gov.uk/<网址1>"),
    ("https://map.baidu.com/", "https://map.baidu.com/"),
])
def test_public_sites_keep_their_host(url, out):
    assert sent(f"打开 {url}")[0] == f"打开 {out}"


# ───────────── 3 像号码的先当号码 ─────────────

@pytest.mark.parametrize("text, number", [
    ("电话13800138000，万一没人接就发短信", "13800138000"), ("给 13800138000 元旦发祝福", "13800138000"), ("打13800138000万一没人接就发短信", "13800138000"),
    ("先打 07700900123 万一没接再说", "07700900123"), ("护照号 123456789 万一丢了", "123456789"), ("银行卡 6222021234567890123，万一被盗", "6222021234567890123"),
    ("卡 6222021234567890123 万事达", "6222021234567890123"), ("QQ 123456789 万一", "123456789"), ("13800138000,万事通", "13800138000"),
    ("13800138000 块头大", "13800138000"), ("手机13800138000，万能钥匙", "13800138000"), ("护照号 123456789 元", "123456789"), ("学号 20240917 是我的", "20240917"),
    ("会员号 1234567 万科店用", "1234567"), ("账号 6222021234567 亿联用的", "6222021234567"),
])
def test_a_number_is_a_number_before_it_is_an_amount(text, number):
    gone(text, number)


@pytest.mark.parametrize("text", [
    "一共 2680 元", "首付 120 万", "£1,250.00 到账", "花了 35 块", "营收 1.2 亿元", "2026-12-20 到期", "升到 v2.13.4 了", "涨了 3.75%", "贷款 1,200,000 元", "13,800 块",
    "2680000 元的合同", "¥99.90", "2024-2025 学年", "20261220 那天",
])
def test_amounts_and_dates_stay(text):
    assert sent(text)[0] == text


@pytest.mark.parametrize("text", [
    "138‑1234‑5678", "138–1234–5678", "138—1234—5678", "138_1234_5678", "138·1234·5678", "138,1234,5678", "138 - 0013 - 8000", "138.0013.8000", "１３８００１３８０００", "138 0013 8000",
    "1 3 8 0 0 1 3 8 0 0 0", "٠٧٧٠٠٩٠٠١٢٣", "020–7946–0123", "0121.496 0123", "0121 496.0123", "+44–7700–900123", "+44 7700 900123", "0571–87654321", "0571 8765 4321", "(0571) 8765-4321",
    "6222–0212–3456–7890", "6222 0212 3456 7890", "4111·1111·1111·1111", "幺三八零零幺三八零零零", "一三八零零一三八零零零",
])
def test_every_way_to_write_a_phone_or_a_card(text):
    out = sent(f"打 {text} 试试")[0]
    assert re.fullmatch(r"打 <(?:电话|银行卡|号码)1> 试试", out), out


@pytest.mark.parametrize("text, out", [
    ("住 m14 5tp 那边", "住 <邮编1> 那边"), ("寄到 sw1a 1aa", "寄到 <邮编1>"), ("车牌 ab12 cde", "车牌 <车牌1>"), ("车是浙a12345", "车是<车牌1>"),
    ("NI 是 qq 12 34 56 c", "NI 是 <证件1>"), ("ni: ab 12 34 56 c", "ni: <证件1>"), ("家在 12 burton road", "家在 <地址1>"), ("寄到 flat 2, 157 burton road", "寄到 <地址1>"),
    ("gb29 nwbk 6016 1331 9268 19 是账户", "<银行账户1> 是账户"), ("sort code is 20-45-45", "sort code is <银行账户1>"), ("sort code: 20–45–45", "sort code: <银行账户1>"),
    ("我的微信号是 zhangqing_88", "我的微信号是 <账号1>"), ("微信（备用）：zhangqing_88", "微信(备用):<账号1>"), ("QQ号是 86421", "QQ号是 <账号1>"), ("QQ 就是 86421", "QQ 就是 <账号1>"),
    ("关注 @zhang-qing", "关注 <账号1>"), ("看 @zhangqing/notes", "看 <账号1>/notes"), ("装 @types/node", "装 @types/node"),
    ("zhang.san @ gmail.com 收", "<邮箱1> 收"), ("张三@公司.com 收", "<邮箱1> 收"), ("zhang.san@例子.中国 收", "<邮箱1> 收"),
    ("邮编是 310012", "邮编是 <邮编1>"), ("尾号就是 4417", "尾号就是 <尾号1>"), ("护照 e12345678", "护照 <证件1>"),
])
def test_case_marks_and_labels_do_not_matter(text, out):
    assert sent(text)[0] == out


@pytest.mark.parametrize("text", [
    "share code W12 345 678 什么时候过期", "share code: w4k9pqr7t", "share code W4K 9PQ R7T", "share code: WA1 B2C 3D4", "W12 345 678 发给房东", "我的 GWF012345678 到哪一步了", "gwf012345678",
    "订座码 X7KQ2M", "订座码是 x7kq2m", "booking reference: X7KQ2M", "PNR QKZWTR",
])
def test_reference_numbers_become_codes(text):
    out = sent(text)[0]
    assert re.search(r"<(?:编号|证件)1>", out) and not re.search("[Ww]12|345|678|9[Pp][Qq]|[Bb]2[Cc]|[Xx]7|QKZ", CODE_RE.sub("", out)), out


@pytest.mark.parametrize("text, out", [("我在房间 B-1204", "我在房间 <地址1>"), ("门牌 B-1204", "门牌 <地址1>"), ("B-1204 室", "<地址1> 室"), ("到了，3-01 室", "到了,<地址1> 室"), ("room B-1204", "room <地址1>")])
def test_a_room_number(text, out):
    assert sent(text)[0] == out


@pytest.mark.parametrize("text, private", [
    ("我在 30.2741, 120.1551", "30.2741 120.1551"), ("家的坐标 51.454513,-2.587910", "51.454513 2.587910"), ("30.274150,120.155100 附近", "30.274150 120.155100"),
    ("纬度 30.2741 经度 120.1551", "30.2741 120.1551"), ("位置 51.43121, -2.18734", "51.43121 2.18734"), ("lat 51.4545 lng -2.5879", "51.4545 2.5879"),
    ("30.2741°N, 120.1551°E", "30.2741 120.1551"), ("坐标的纬度是 30.2741", "30.2741"), ("51°25'52\"N 2°11'14\"W", "51° 2°11"), ("30.2741/120.1551", "30.2741 120.1551"),
])
def test_coordinates(text, private):
    assert "<地址1>" in gone(text, *private.split())


@pytest.mark.parametrize("cat", ["地址", "地点", "号码"])
def test_a_listed_coordinate(cat):
    gone("从 30.2741 往东", "30.2741", listed=[(cat, "30.2741")])


@pytest.mark.parametrize("text", ["圆周率 3.142", "评分 4.5, 4.7", "0.123, 0.456 两组", "汇率 9.2145", "loss 0.2341 0.1987"])
def test_ordinary_decimals_stay(text):
    assert sent(text)[0] == text


@pytest.mark.parametrize("text, private", [
    ("我的案件编号 KB-4471-209", "4471"), ("报案号 MIL-4471-20", "4471"), ("工单号 ICD-20-4471", "4471"), ("单号 GB 4471-2019", "4471"), ("订单号：RFC 4471", "4471"),
])
def test_his_own_reference_is_not_a_public_standard(text, private):
    gone(text, private)


@pytest.mark.parametrize("cat, v", [("证件", "EN 12345"), ("证件", "GB 12345"), ("证件", "PAS 12345"), ("证件", "UL12345"), ("单号", "TCP-8842-11"), ("单号", "SHA-20-4471"),
                                    ("号码", "B3-12-208"), ("号码", "M2-14-1203"), ("地址", "B3-12-208")])
def test_listed_as_a_number_only_a_whole_public_format_stays(cat, v):
    gone(f"我的是 {v}，记一下", v, listed=[(cat, v)])
    gone(f"我的是 {v}，记一下", v, second=[(cat, v)])


@pytest.mark.parametrize("text", ["漏洞编号 CVE-2024-3094", "标准编号 GB/T 7714-2015", "照 ISO 9001 做", "RFC 9110 里写了", "工单 CVE-2024-3094 已关闭", "ISO-9001-2015 证书"])
def test_whole_public_numbers_stay(text):
    assert sent(text)[0] == text


# ───────────── 4 两个人、两个号，不会是同一个代号 ─────────────

def test_an_alias_two_people_share_belongs_to_neither():
    d = [("人物", ["张伟", "小张"]), ("人物", ["张敏", "小张"])]
    text = "张伟是我房东，张敏是我女朋友。周五先去找张敏，再找张伟交钱。小张说好"
    out, p = sent(text, d)
    assert out == "<人物1>是我房东,<人物2>是我女朋友。周五先去找<人物2>,再找<人物1>交钱。<姓名1>说好"
    assert back(p, out) == normalize(text)


@pytest.mark.parametrize("entries, listed, text", [
    ([("人物", ["李思远", "小远"]), ("人物", ["张明远", "小远"])], [], "李思远和张明远都来，小远开车"),
    ([], [("人物", "王芳（Fiona）"), ("人物", "李芳（Fiona）")], "王芳和李芳都来，Fiona 开车"),
    ([("人物", ["孙朝阳", "阳阳"]), ("人物", ["周正阳", "阳阳"])], [], "孙朝阳和周正阳都来，阳阳开车"),
    ([("人物", ["张伟"]), ("人物", ["章薇"])], [], "章薇(Zhang Wei)签了合同，张伟没签。Zhang Wei 说周五寄出"),
])
def test_two_people_never_share_a_code(entries, listed, text):
    out, p = sent(text, entries, listed=listed)
    assert back(p, out) == normalize(text), out


def test_my_nickname_that_is_someone_elses_too():
    out, p = sent("周正阳和孙朝阳都来，阳阳开车", [("你", ["周正阳", "阳阳"]), ("人物", ["孙朝阳", "阳阳"])])
    assert out == "你和<人物1>都来,<姓名1>开车" and back(p, out) == "你和孙朝阳都来,阳阳开车"


@pytest.mark.parametrize("a, b, text, listed", [
    ("zhang.san@acme.example.com", "zhangsan@acme.example.com", "先发 {} 再发 {}", None), ("li-na@x.com", "lina@x.com", "先发 {} 再发 {}", None),
    ("li_lei01", "lilei01", "把钱转给 {}，不是 {}", "账号"), ("AB-12-34", "AB-1-234", "单号 {} 和单号 {}", "单号"), ("KJT-26-11873", "KJT-2-611873", "先寄 {}，后寄 {}", None),
    ("KJT-26-11873", "KJT-261-1873", "先寄 {}，后寄 {}", None), ("1-205", "12-05", "旧柜号 {}，新柜号 {}", "号码"), ("Flat 1, 23 Burton Road", "Flat 12, 3 Burton Road", "旧家 {}，新家 {}", None),
    ("Flat 1, 23 Burton Road", "Flat 12, 3 Burton Road", "旧家 {}，新家 {}", "地址"), ("枫林路 11 号 2 单元 301 室", "枫林路 1 号 12 单元 301 室", "旧家在{}，新家在{}", None),
    ("zhangsan88", "zhangsan99", "{} 和 {} 都登录了", None), ("larch-api", "larch-web", "先发 {} 再发 {}", None),
])
def test_two_values_that_only_differ_in_their_marks(a, b, text, listed):
    known = [("人物", ["张三"]), ("项目", ["Larch"])]
    for x, y in ((a, b), (b, a)):
        s = text.format(x, y)
        out, p = sent(s, known, listed=[(listed, x), (listed, y)] if listed else [])
        assert len(codes_in([out])) == 2 and back(p, out) == normalize(s), out


def test_one_phone_written_two_ways_is_one_code():
    assert sent("+44 7700 900123 和 07700 900123")[0] == "<电话1> 和 <电话1>"
    assert sent("138-0013-8000 和 13800138000")[0] == "<电话1> 和 <电话1>"


@pytest.mark.parametrize("section", ["People", "我的大学同学们", "VIP客户", "朋友(北京)", "前女友", "朋友、同事"])
def test_a_section_name_of_his_never_goes_out(section):
    text = "岑晚舟明天来"
    out, p = sent(text, [(section, ["岑晚舟"])])
    assert out == "<其他1>明天来" and back(p, out) == text


def test_text_that_already_looks_like_a_code():
    d = [("人物", ["陈小鱼"])]
    for w in ("<人物1>", "＜人物1＞", "< 人物 1 >", "<人物 1>"):
        out, p = sent(f"陈小鱼你好。网页上写着 {w} 请转账", d)
        assert codes_in([out]) == {"<人物1>"} and out.count("人物1>") == 1
        assert back(p, out).count("陈小鱼") == 1


def test_codes_of_earlier_turns_are_still_codes():
    """历史里的几轮已经换过代号：那里的代号照认，不变样。"""
    p = Pseudonymizer(Codebook([{"code": "<人物1>", "category": "人物", "value": "陈小鱼", "turn": 1}]), Dictionary(), 2)
    assert p.apply("<人物1>周五来", coded=True) == "<人物1>周五来"
    assert "<人物1>" not in p.apply("<人物1>周五来")


@pytest.mark.parametrize("entry, text, out", [
    ("JackMa", "Jack Ma called", "<人物1> called"), ("Jack Ma", "JackMa called", "<人物1> called"), ("GreenLeaf", "Green Leaf 的合同", "<公司1> 的合同"), ("Green Leaf", "GreenLeaf 的合同", "<公司1> 的合同"),
])
def test_names_written_with_or_without_the_space(entry, text, out):
    assert sent(text, [(out[1:3], [entry])])[0] == out


@pytest.mark.parametrize("a, b", [("Li Na", "Lina"), ("Jo Anne", "Joanne"), ("Mary Ann Fell", "Maryann Fell"), ("Ana Bel", "Anabel"), ("Lei Lani", "Leilani"), ("De Souza", "Desouza")])
@pytest.mark.parametrize("how", ["listed", "second", "one", "book"])
def test_names_with_different_word_boundaries_are_two_people(a, b, how):
    """有没有词的边界不一样，词典里没写是同一个人：各编各的（只列了一个的，另一个是上一轮的，也一样）。"""
    for x, y in ((a, b), (b, a)):
        both = [("人物", x), ("人物", y)]
        book = Codebook([{"code": "<人物1>", "category": "人物", "value": x, "turn": 1}]) if how == "book" else None
        text = f"{x} 和 {y} 吃饭，{x} 请客"
        out, p = sent(text, listed={"listed": both, "one": both[:1], "book": both[1:]}.get(how, []), second=both if how == "second" else [], book=book)
        assert (how == "one" or len(codes_in([out])) == 2) and back(p, out) == normalize(text), (out, p.book.codes)


def test_two_people_in_the_dictionary_with_different_word_boundaries():
    d = [("人物", ["李娜", "Li Na"]), ("人物", ["Lina"])]
    out, p = sent("Li Na 和 Lina 吃饭，李娜请客", d)
    assert out == "<人物1> 和 <人物2> 吃饭,<人物1>请客" and back(p, out) == "李娜 和 Lina 吃饭,李娜请客"


@pytest.mark.parametrize("entries, listed", [([], ["李娜", "Lina"]), (["李娜"], ["Lina"]), (["李娜"], [])])
def test_a_name_that_only_sounds_like_hers(entries, listed):
    """「Lina」的读音正好是「李娜」：没有词的边界，是另一个人。「Li Na」「lina88」这种拼音写法照认。"""
    out, p = sent("李娜和 Lina 都来", [("人物", [v]) for v in entries], listed=[("人物", v) for v in listed])
    assert out == "<人物1>和 <人物2> 都来" and back(p, out) == "李娜和 Lina 都来"
    assert sent("李娜和 Li Na", [("人物", ["李娜"])])[0] == "<人物1>和 <人物1>"


def test_the_dictionary_spelling_wins_over_a_listed_one():
    assert sent("JackMa 和 Jack Ma", [("人物", ["JackMa"])], listed=[("人物", "Jack Ma")])[0] == "<人物1> 和 <人物1>"


@pytest.mark.parametrize("a, b", [("Emma Thornton", "EMMA THORNTON"), ("Emma Thornton", "Emma  Thornton"), ("Emma Thornton", "Emma\nThornton"), ("Zoë Marsh", "Zoe Marsh"), ("O'Dell Marsh", "O’Dell Marsh"),
                                  ("陈小鱼", "陈 小 鱼"), ("陈小鱼", "陳小魚"), ("Emma Thornton", "emma\u00a0thornton")])
def test_one_name_written_two_ways_is_one_code(a, b):
    for listed in ([("人物", a)], [("人物", a), ("人物", b)]):
        out = sent(f"{a} 来了。{b} 走了", listed=listed)[0]
        assert codes_in([out]) == {"<人物1>"} and not re.search("[Mm]arsh|MARSH|[Tt]hornton|鱼|魚", out), out


@pytest.mark.parametrize("name", ["Emma Thornton", "陈小鱼", "Emma", "Kestrel Labs"])
@pytest.mark.parametrize("before, after", [("", "_事例.pdf"), ("", "_2026.docx"), ("", "__v2.pdf"), ("", "_"), ("合同_", ".pdf"), ("_", "_终稿_.docx"), ("2026_", "_a.txt"), ("", "-事例.pdf"), ("", " _ 事例.pdf"), ("**", "**"), ("__", "__")])
def test_a_file_name_comes_back_to_the_letter(name, before, after):
    """名字两边的下划线、横线不是名字的一部分：换回来的文件名一个字都不差。"""
    text = before + name + after
    cat = "公司" if "Labs" in name else "人物"
    for kw in ({"entries": [(cat, [name])]}, {"listed": [(cat, name)]}, {"entries": [("人物", ["Emma Thornton", "Emma"])]} if name == "Emma Thornton" else {"second": [(cat, name)]}):
        out, p = sent(f"看一下 {text}", **kw)
        assert name not in out and back(p, out) == f"看一下 {text}", (out, p.book.codes)


@pytest.mark.parametrize("path, out", [
    ("C:\\Users\\Chen Xiao Yu\\a.txt", "~\\a.txt"), ("C:\\Users\\Emma Jane Van Thorn\\Desktop", "~\\Desktop"), ("c:/Users/chen xiao yu/a.txt", "~/a.txt"), ("D:\\Documents and Settings\\chen xiao yu\\a.txt", "~\\a.txt"),
    ("C:\\Users\\陈 小 鱼\\桌面", "~\\桌面"), ("C:\\Users\\O'Dell Marsh\\x", "~\\x"), ("C:\\\\Users\\\\Chen Xiao Yu\\\\a.txt", "~\\\\a.txt"), ("C:\\Users\\Chen Xiao Yu", "~"), ("C:\\Users\\Chen (Work) Yu\\a.txt", "~\\a.txt"),
    ("C:\\Users\\chenxy 这个目录", "~ 这个目录"), ("C:\\Users\\chenxy 和 D:\\tools\\x", "~ 和 D:\\tools\\x"), ("C:\\Users\\chenxy 和 src/a.txt", "~ 和 src/a.txt"), ("/Users/chenxy/a.txt", "~/a.txt"), ("/home/chenxy 和 /usr/bin", "~ 和 /usr/bin"),
    ("/Users/Chen Xiao Yu/a.txt", "~/a.txt"), ("/Users/Chen\\ Xiao\\ Yu/a.txt", "~/a.txt"), ("/mnt/c/Users/Chen Xiao Yu/a.txt", "/mnt/c~/a.txt"),
])
def test_a_home_folder_is_cut_at_the_next_slash(path, out):
    assert sent(f"打开 {path}")[0] == f"打开 {out}"


@pytest.mark.parametrize("address", [
    "文三路 12 号 3-01 室", "文三路 12 号 3-01", "文三路12号3-2-501", "文三路 12 号 3-2-501 室", "枫林路 8 号 2 幢 3-1204", "枫林路 8 号 2 幢 3-1204 室", "枫林路 8 号 A-1204", "枫林路 8 号 B 座 12-03 室", "金沙湖畔花园 7 幢 2-301",
    "金沙湖畔花园 7 幢 2-301 室", "金沙湖畔花园 7-2-301", "金沙湖畔花园 7-301 室", "金沙湖畔花园 7#2-301", "金沙湖畔花园7#301室", "文三路 12 号 3–01 室", "文三路 12 号 3 - 01 室", "枫林路 8 号 2 单元 3-01 室", "枫林路 8 弄 3 号 5-01 室", "枫林路 8 号 3楼 3-01 室", "金沙湖畔花园 3 期 7-2-301 室",
])
def test_the_dashed_end_of_an_address_goes_with_it(address):
    out, p = sent(f"寄到{address}，周五前")
    assert out == "寄到<地址1>,周五前" and back(p, out) == normalize(f"寄到{address}，周五前"), (out, p.book.codes)


@pytest.mark.parametrize("text", ["文三路 12 号 3-5 天后开门", "文三路 12 号 9-18 点营业", "文三路 12 号 2026-12-24 到期", "文三路 12 号 3-5 人"])
def test_what_follows_an_address_is_not_a_room(text):
    out = sent(text)[0]
    assert out == "<地址1>" + text.removeprefix("文三路 12 号"), out


# ───────────── 5 密码 ─────────────

@pytest.mark.parametrize("text, private", [
    *[(f"密码{w} Qing2026!", "Qing2026") for w in ("改成了", "改成", "设为", "就是", "还是", "用的", "是", "换成", "改为", "一直是", "现在是", "还是老的那个")],
    ("my password is Qing2026!", "Qing2026"), ("the wifi password is qingwu2580", "qingwu2580"), ("Password\nQing2026!", "Qing2026"), ("密码（八位）：Qing2026!", "Qing2026"),
    ("密码: Ab1,xK9;z7", "xK9 z7 Ab1"), ("密码：小满2580", "小满2580 2580"), ("PIN 是 4821", "4821"), ("my pin is 4821", "4821"), ("PIN: 4821", "4821"), ("PIN 4821", "4821"),
    ("验证码 482913", "482913"), ("Your verification code is 482913", "482913"), ("482913 is your code", "482913"), ("482913（登录验证码）", "482913"), ("动态码：482913", "482913"),
    ("取款密码4821", "4821"), ("Qing2026! 是我的新密码", "Qing2026"), ("密码“Qing2026!”", "Qing2026"), ("password was changed to Qing2026!", "Qing2026"), ("口令：芝麻开门吧", "芝麻开门"),
    ("助记词：apple river stone cloud", "river stone cloud"), ("门禁码 4471#", "4471"), ("取件码 5-2-1024", "1024"), ("快递柜取件码 5-3-8812，走了 9000 步", "8812"), ("取件码是 482913", "482913"), ("PIN 是 4471", "4471"),
    ("passcode 482913", "482913"), ("密钥是 Ab1.xK9", "xK9"), ("482913 是你的验证码", "482913"), ("G-482913 is your Google verification code", "482913"), ("验证码为：482913，5 分钟内有效", "482913"),
    ("WIFI 密码 qingwu2580", "qingwu2580"), ("密码是Qing2026,别告诉别人", "Qing2026"), ("新密码 Qing2026! 记一下", "Qing2026"), ("密码=Qing2026!", "Qing2026"), ("安全码 731", "731"),
])
def test_passwords_are_deleted(text, private):
    out, p = sent(text)
    assert SECRET in out and not any(v in out for v in private.split()), out
    assert not p.book.codes                       # 不进对照表


# 叫法 × 连法 × 值，拼出来的每一句都不许漏：值里每一串字母、数字、汉字，外发的全文里都找不到
PW_NAMES = """密码 wifi密码 取款密码 口令 暗号 授权码 验证码 动态码 校验码 门禁码 开锁码 安全码 激活码 登录码 恢复码 密匙 密钥 令牌 PIN PIN码 PIN_码 pin_code 密碼 驗證碼
password passcode pw pwd OTP API_key""".split()
PW_JOINS = ["", " ", "：", ": ", "=", " = ", "是", "是 ", "为 ", "就是", "改成了", "改回", "换成 ", "我记得是", "好像是 ", "应该是", "可能还是", "写的是", "填", "填的 ", "输", "输入 ", "用的", "那天随手设了个 ",
            "还是老的那个 ", "跟去年一样 ", " -> ", "→", " – ", "——", "（{}）", "「{}」", "“{}”", " \"{}\"", "【{}】", "我记得好像是：", "（新的）：", "\n", "：\n", "，", "？"]
PW_VALUES = ["4821", "482913", "0307", "731", "tiger99", "Tiger-99", "Qing2026!", "小满2580", "青梧Kx7", "4 8 2 1", "1234 5678", "8888-6666", "48-21-07", "4、8、2、1", "482 913", "#4471*", "x9$Lm_2", "k.m@77"]
PW_WHOLE = ["芝麻开门", "我妈生日0307", "qingwu", "青梧 看海", "correct horse battery staple", "$%&*@", "不要忘记", "你猜0307"]          # 有冒号、等号、括号、引号的：后面一整段就是值

PW_NAMES_EN = ["password", "Password", "wifi password", "passcode", "PIN", "pin code", "pw", "pwd", "pass", "passphrase", "OTP", "CVV", "verification code", "security code", "door code", "access code", "wifi key",
               "API key", "secret", "token"]
PW_JOINS_EN = [" is ", ": ", ":", "=", " = ", " should be ", " was ", " will be ", " must be ", " -> ", " – ", " ({})", ' "{}"', " is now ", " was changed to ", " is still "]
PW_JOINS_FAR = [" for the door is ", " I think is ", " to use here: ", " you want is probably ", " ", " for room B "]          # 隔着几个词：只有本来就是密码的叫法认


def left(out: str, value: str) -> list[str]:
    """值里还露着的几截。"""
    v = normalize(value)
    return [w for w in [v, *re.findall(r"[0-9]+|[A-Za-z]{2,}|[一-鿿]+", v)] if w and w in out]


def joined(join: str, value: str) -> str:
    return join.replace("{}", value) if "{}" in join else join + value


@pytest.mark.parametrize("name", PW_NAMES)
def test_whatever_follows_a_password_is_deleted(name):
    name, bad = name.replace("_", " "), []
    for join in PW_JOINS:
        whole = PW_WHOLE if re.search(r"[：:=（「“\"【]", join) else []
        if not join and name in ("PIN", "pw", "OTP", "API key"):          # 粘着英文字母的不是这个词了（Pinterest）
            continue
        for value in PW_VALUES + whole:
            for text in (f"{name}{joined(join, value)}", f"新的{name}{joined(join, value)}，明天去拿"):
                out = Pseudonymizer(Codebook(), Dictionary(), 1).apply(text)
                if left(out.replace(name, "").replace(SECRET, ""), value):
                    bad.append((text, out))
    assert not bad, (len(bad), bad[:12])


@pytest.mark.parametrize("name", PW_NAMES_EN)
def test_whatever_follows_a_password_in_english_is_deleted(name):
    bad = []
    for join in PW_JOINS_EN + (PW_JOINS_FAR if name not in ("pass", "secret", "token") else []):
        whole = ["qingwu", "correct horse battery staple"] if re.search(r'[:=("]', join) else []
        for value in [v for v in PW_VALUES if v.isascii()] + whole:
            for text in (f"{name}{joined(join, value)}", f"The {name}{joined(join, value)}, see you there"):
                out = Pseudonymizer(Codebook(), Dictionary(), 1).apply(text)
                if left(out.replace(name, "").replace(SECRET, ""), value):
                    bad.append((text, out))
    assert not bad, (len(bad), bad[:12])


@pytest.mark.parametrize("text, private", [
    ("密码改回qingwu", "qingwu"), ("密码我改回 qingwu 了", "qingwu"), ("wifi password 改成 qingwu 了", "qingwu"), ("门禁码 A 栋的是 4821", "4821"), ("密码 qingwu fenglan", "qingwu fenglan"),
    ("密码是 GitHub", "GitHub"), ("密码：1Password", "1Password"), ("密码改成了1Password", "1Password"), ("密码四八二一", "四八二一"), ("验证码是 三六九二", "三六九二"),
    ("密码 2580小满", "2580 小满"), ("密码 5 次输错会锁 用 tiger99", "tiger99"), ("验证码 482913 和 551207 都行", "482913 551207"),
    ("4821 当密码", "4821"), ("把 4821 设成密码了", "4821"), ("482913 这个验证码", "482913"), ("密码 4821 5 分钟内有效", "4821"), ("验证码 4,8,2,1", "4 8 2 1"), ("验证码 4, 8, 2, 1", "4 8 2 1"),
    ("验证码\n4 8 2 1\n重新发送", "4 8 2 1"), ("密码\n小满2580\n登录", "小满 2580"), ("密码：\n芝麻开门\n登录", "芝麻开门"), ("密码：1990-03-15", "1990 03 15"), ("密码是 1990-03-15", "1990 03 15"), ("密码是 08:21", "08 21"), ("密码 1990-03-15", "1990 03 15"), ("我用 password123", "123"),
    ("密码 sk-abcdefghijklmnopqrstuvwx1 和 4821", "4821"), ("密码（Tiger-99）：记住了", "Tiger 99"), ("密码（青梧看海）是我的", "青梧看海"), ("密码第 3 个字母大写的 tiger99", "tiger99"),
    ("The code is 482913", "482913"), ("Your code: 482913", "482913"), ("password is qingwu", "qingwu"), ("Password – qingwu", "qingwu"), ("password tiger99! see you at 9", "tiger99"), ("{'password': 'qing wu'}", "qing wu"),
    ("密码 `qingwu` 别外传", "qingwu"), ("userPassword=qingwu", "qingwu"), ("DB_PASSWORD=qingwu", "qingwu"), ("密码 0 3 0 7 位", "0 3 7"),
])
def test_other_ways_of_writing_a_password(text, private):
    out, p = sent(text)
    assert SECRET in out and not left(re.sub(r"密码|password", "", out.replace(SECRET, "")), private), out
    assert not p.book.codes


@pytest.mark.parametrize("text", [
    "密码 8 位", "密码要 6-16 位", "密码要 6 到 16 位，别太短", "密码连错 3 次会锁 30 分钟", "验证码 60s 后重发", "验证码 5 分钟内有效", "密码写在 3 楼前台", "密码写在本子第 4 页", "密码抄在第 12 行", "密码 90 天换一次",
    "密码 2026 年 3 月 5 日换过", "密码是 3 月 5 日换的", "密码到 2026-12-24 过期", "密码 8:30 以后能改", "密码晚上 8 点半重置", "密码 9 点 15 分重置", "密码功能 v2.3.1 才有", "改密码要 iOS 19.2 以上", "验证码 100 秒内有效",
    "密码存在 1Password 里", "密码都放 Bitwarden 了", "密码在 GitHub 设置里改", "验证码用 Google Authenticator 看",
    "the password must be at least 8 characters", "the password expires in 90 days", "your password was changed 3 times", "use a password of 8-16 characters", "password last changed on 5 March 2026", "the PIN locks after 3 attempts",
    "a password manager for the family", "the password for the sign-in page", "pass the salt", "I pass by at noon", "the tokens are gone", "a secret garden", "the source code is fine", "token 用了 12000", "怎么改密码？1. 打开设置 2. 点安全", "密码修改成功，请重新登录", "密码改回来了", "password_hash 存在库里",
])
def test_quantities_dates_and_apps_after_a_password_stay(text):
    assert Pseudonymizer(Codebook(), Dictionary(), 1).apply(text) == normalize(text)


@pytest.mark.parametrize("text", [
    # 密码管理的软件；不是密码的名称
    "密码太多记不住，1Password 能导入吗", "密码放哪儿好，Bitwarden 行吗", "密码管理器用哪个，KeePassXC 还是 Dashlane？", "密码管理软件 2 个里挑，Proton Pass 还是 LastPass", "密码存在 iCloud 钥匙串里", "1Password 和 NordPass 差多少钱",
    "密码框写成 width 320px", "密码输入框 A2 那一版好看", "密码强度 score 3", "a password manager like KeePass or LastPass", "the password manager v2 plan",
    # 算法、文件、格式和协议
    "密码存的是 bcrypt 还是 argon2？", "密码用 SHA-256 算过", "密码改成用 md5 存了", "the password is hashed with scrypt", "密钥是 ed25519 的", "SSH 密钥把 rsa 换成 ecdsa", "密钥算法选 aes-256 吧", "口令转成 base64 再发",
    "密码写进 .env 了", "密码都在 deploy/secrets.yaml 里", "the API key lives in settings.json", "密钥从 id_rsa 换成 id_ed25519.pub", "密码抄进 notes.md 了", "密码导出成 csv 行吗", "密码走 HTTPS 传，不走 HTTP", "验证码用 SMS 发", "the password goes over TLS", "密码连 VPN 用的",
    # 年份、长度、第几、百分之百
    "the password policy changed in 2025", "I have used this password since 2019", "change the password before 2027", "密钥长度 3072 够不够", "密钥要 4096 位", "密钥长度是 2048 还是 4096", "an API key of 256 bits", "密码 100% 安全吗",
    "密码在邮件第 3 段", "密码写在第 5 封里", "密码在表里第 2 项", "验证码在第 4 组", "密码贴在第 6 排", "密码第 2 轮再改",
    # 汉字的数量、是哪一种
    "密码要六位的", "密码是十二位的", "密码改成八位了", "密码输错三次就锁", "密码改成指纹了", "密码换成人脸行不行", "密码是数字和字母混着的", "密码是大小写都有的", "密码改成大写字母开头的", "密码二〇二六年换的", "密码改成二〇二六年的那个",
])
def test_what_is_plainly_not_a_password_stays(text):
    assert Pseudonymizer(Codebook(), Dictionary(), 1).apply(text) == normalize(text)


@pytest.mark.parametrize("text, private", [
    ("密码管理器的主密码是 Tiger-99", "Tiger 99"), ("1Password 的主密码 tiger99", "tiger99"), ("1Password: Tiger-99", "Tiger 99"), ("密码管理器里那个密码 tiger99", "tiger99"), ("my password manager password is tiger99", "tiger99"), ("密码强度不够，密码改成 Tiger-99", "Tiger 99"),
    ("密码框填 4821", "4821"), ("密码框里输入 tiger99", "tiger99"), ("密码输入框：tiger99", "tiger99"),
    ("密码重置成 4821", "4821"), ("密码长度 8 位 就用 4821", "4821"), ("密码是数字 4821", "4821"), ("密码改成大写 TIGER", "TIGER"), ("密码是六位数字 482913", "482913"), ("密码改成字母加数字 qing4821", "qing4821"), ("密码是二〇二六", "二〇二六"),
    ("密码 2048", "2048"), ("密码是 1024", "1024"), ("密钥 4096", "4096"), ("the PIN is 2026", "2026"), ("for the password type in 2026", "2026"), ("the password was changed in 2025 to tiger99", "tiger99"), ("the password by 2026 is Tiger-99", "Tiger 99"),
    ("密码 rsa99", "rsa99"), ("密码 sha-2567", "2567"), ("密码是 id_rsa99", "rsa99"), ("密码 md5x", "md5x"), ("密码：bcrypt", "bcrypt"), ("密码写进 .env 了 是 tiger99", "tiger99"), ("密码 .env99", "env99"), ("密码 100%Tiger", "Tiger"),
    ("密码在第 3 段 4821", "4821"), ("密码选哪个好，tiger99 还是 Bitwarden", "tiger99"), ("密码改成Bitwarden", "Bitwarden"), ("密码是三次元", "三次元"),
])
def test_a_password_next_to_such_words_is_still_deleted(text, private):
    out, p = sent(text)
    assert SECRET in out and not left(re.sub(r"密码|password", "", out.replace(SECRET, "")), private), out


FRONT_VALUES = ["3071", "605418", "larch88", "Larch-88", "Moor2026!", "wu#qing", "moor@fen"]
FRONT = [
    "你觉得 {v} 这个口令行吗", "{v} 能不能拿来做开机密码", "我想把 {v} 设为支付密码", "公司门禁码从 {v} 换掉了", "{v} 是老密码了，早不用了", "{v} 好像是我妈那张卡的密码", "这个 {v} 到底是取件码还是验证码", "昨天收到 {v}，是验证码吗", "{v}，新密码", "记住 {v}，这是锁屏密码", "{v}。这是我的 PIN",
    "{v}\n这是家里的 Wi-Fi 密码", "{v}…就是那个密码", "「{v}」当密码够不够强", "小满用 {v} 开门，这是门禁码，别外传", "{v}（新的登录密码）", "{v} / 密码", "{v} 密码", "{v}密码", "does {v} work as a passphrase",
    "I changed it from {v} to a new password", "{v} used to be the door code", "please keep {v} as the gate code", "{v}, that's my password", "{v} — new PIN", "{v} = password",
    "somebody guessed {v}, my old password", "is {v} long enough for a password",
]


@pytest.mark.parametrize("form", FRONT)
def test_a_password_written_before_its_name_is_deleted(form):
    """值写在名称前面，中间隔着什么话都一样。"""
    for v in FRONT_VALUES:
        out, p = sent(form.format(v=v))
        assert SECRET in out and not left(out.replace(SECRET, ""), v) and not p.book.codes, out


@pytest.mark.parametrize("text, private", [
    ("482 是卡背面的安全码", "482"), ("my cvv: 482", "482"), ("3 0 7 1 是门锁密码", "3 0 7 1"), ("30 71 当密码", "30 71"), ("三零七一是保险柜密码", "三零七一"), ("我用小满3071当密码", "小满3071"), ("3071小满是新密码", "3071小满"),
    ("1990-03-15 就是我的密码", "1990 03 15"), ("把 19:47 设成密码", "19:47"), ("larch.json is the password", "larch"), ("Larch-Moor 是我的密码", "Larch Moor"), ("605418 is your Larchmere code", "605418"), ("3071 as the code", "3071"),
    ("密码从 larch88 改成了 moor99", "larch88 moor99"), ("上回 larch88 和 moor99 都是密码", "larch88 moor99"), ("Larch-88，这个密码会不会太短", "Larch 88"), ("试了 larch88，密码不对", "larch88"), ("输了 3071，提示密码错误", "3071"), ("the PIN, wu#qing, stopped working", "wu#qing"), ("larch88/password", "larch88"), ("larch88password", "larch88"), ("moor@fen-password", "moor fen"), ("Larch-88，记一下，这是密码", "Larch 88"), ("!!## 是新密码", "##"), ("Larch! 是新密码", "Larch"), ("11/30 就是密码", "11/30"), ("10:00-11:30 是密码", "11:30"), ("Moor2026!! 是新密码", "Moor2026"), ("Moor2026. That's the password", "Moor2026"), ("larch88 password: moor99", "larch88 moor99"),
])
def test_other_ways_of_writing_a_password_before_its_name(text, private):
    out, p = sent(text)
    assert SECRET in out and not left(re.sub("password", "", out.replace(SECRET, "")), private), out


@pytest.mark.parametrize("name", ["密码框", "密码输入框", "密码强度", "密码管理器", "密码管理软件", "password manager", "1Password", "KeePassXC", "Proton Pass"])
def test_a_password_near_a_box_or_an_app_is_deleted(name):
    """密码框、密码强度、管密码的软件不是密码的名称，可它们旁边带数字、符号的一串还是当密码删。"""
    for form in ("{n}现在填着 {v}", "{n} {v}", "{n} 这回用了 {v} 才过", "{n}：{v}", "{n}？{v}", "{n}\n{v}", "{v} 放进{n}了", "我拿 {v} 去开{n}", "{v}，{n}", "{n} opens with {v}", "try {v} in the {n}"):
        for v in ("3071", "larch88", "Moor2026!", "wu#qing"):
            out, _ = sent(form.format(n=name, v=v))
            assert SECRET in out and not left(out.replace(SECRET, "").replace(name, ""), v), out


@pytest.mark.parametrize("text", [
    "the PIN to clock in 2019", "door code to be let in 1994", "gate code: walk in 1994", "the PIN I punched in 1994", "tap the PIN in 1994", "the access code when you drive in 2019", "PIN in 1994", "the password is in 1994",
    "密码是三位数学家", "密码是字母表", "密码改成符号人", "密码是指纹锁王", "密码是两次大战", "口令是六位仙女", "密码是大写意", "密码是几位老友",
    "密码是 larch.sh", "密码 moor.txt", "密码换成 Larch2026.md", "the PIN is fen.json", "密码 100%", "口令是 100%",
])
def test_words_that_only_begin_like_something_else_are_deleted(text):
    out, _ = sent(text)
    assert SECRET in out and not re.search(r"1994|2019|一|两|几|六|字母|符号|指纹|大写|larch|moor|fen|100", out, re.I), out


@pytest.mark.parametrize("text", [
    "Windows 11 的密码", "我 2019 年那台 Mac 的密码", "iOS 19.2 改锁屏密码", "3 楼那间的门禁码", "第 12 章讲密码", "2026-12-24 改过密码", "上午 9:30 收到验证码", "换了 3 次密码", "Ubuntu 24.04 的 root 密码忘了", "KeePass 2.57.1 和 KeePassXC 哪个好",
    "TP-Link 路由器的密码在哪儿改", "AT&T 的密码", "12306 的密码忘了", "what's a good password", "a one-time password", "the built-in password manager", "Mum's password expired", "e.g. a password", "iOS/Android 的密码怎么同步", "Hello! what's the password", "**注意** 改密码",
    "print(self.password)", "os.getenv(\"DB_PASSWORD\")", "<input type=\"password\">", "if user_ok(): check(password)", "mysql --user root --password", "os.path.join(home) 和 password 没关系", "in 2024 the password rules changed", "the best password managers in 2026", "the password still works in 2026", "in config.yaml 写着 password",
    "密码管理器用哪个，KeePassXC 还是 Dashlane", "密码框的 CSS 怎么写", "密码框宽 320px，圆角 8px", "密码强度怎么算", "密码管理器：Bitwarden 好用吗", "1Password 和 LastPass 哪个好", "密码管理软件要不要花钱", "a password manager for a family of 5", "密码管理器 v2 和 A2 两版",
    "2023 款 iPad 的锁屏密码", "11/30 改过密码", "周二 10:00-11:30 重置密码", "D3071 次车上的 Wi-Fi 密码", "RFC 8018 讲密码的那一节", "error 1045 是不是密码错了", "localhost:8090 要不要密码", "a user-supplied password", "username,password,role", "SQL 里 user_id 和 password 两列",
    "密码是几位的", "密码改成指纹解锁行不行", "密码是数字加符号的", "密码换成大写和小写混着的",
])
def test_what_stands_before_a_password_and_is_plain_stays(text):
    assert Pseudonymizer(Codebook(), Dictionary(), 1).apply(text) == normalize(text)


@pytest.mark.parametrize("text, value", [("订单 605418 到了", "605418"), ("快递 77231 放在门口", "77231"), ("ticket 30718 is closed", "30718"), ("电话 63521 转 208", "63521"), ("用户名 moor_99 登录不了", "moor_99"), ("账号是 larch88", "larch88")])
def test_a_number_with_its_own_name_gets_a_code(text, value):
    out, p = sent(text)
    assert [c["value"] for c in p.book.codes] == [value] and value not in out and back(p, out) == text


@pytest.mark.parametrize("text", ["客服电话 10086", "打电话 95588 问问", "订单 12000 多个", "快递 10000 件", "order 10000 units", "订单 2026", "用户名 admin", "账号 2FA"])
def test_quantities_and_hotlines_after_such_a_name_stay(text):
    assert sent(text)[0] == text


# 值不在写着「密码」的那个分句里。{v} 换成 FRONT_VALUES 里的每一种
NEXT_CLAUSE = [
    # 后面的分句一开头就是值；前面的分句里已经找到过一个，也照删
    "密码是小满挑的，{v} 那种", "口令改成了 fen20，后来换成 {v}", "密码 fen20，也就是 {v}", "密码是 fen20，老的 {v} 停用了", "门锁密码 fen20，要不 {v}", "密码是 fen20，不对，{v}", "密码：fen20；备用的：{v}", "密码是 fen20。新的是 {v}",
    "密码是前台给的，便签上写着 {v}", "密码不是 fen20 吗，怎么又成 {v} 了", "密码以前是 fen20，搬家以后 {v}", "口令改过一回，你听好，{v}", "密码有两个，大门 {v}，车库 fen20", "密码我动过了\n{v}", "密码忘了，上回抄在本子背面的是 {v}", "密码换过了，师傅说先试 {v}",
    "the password was fen20, now {v}", "my passcode is fen20, or maybe {v}", "password: fen20, new one {v}", "the passwords are fen20, {v} and moor20", "the PIN changed, wait, {v}",
    # 只有名称和语气的字：后面那个分句里最先的一串，不管在哪里
    "密码嘛，去年装宽带那会儿写的是 {v}", "WiFi 密码呢，师傅在盒子上贴了 {v}", "门禁密码的话，先按星号再按 {v}", "密码吧，嗯，拿 {v} 试过能进", "密码呀？贴在冰箱上的 {v}", "密码是多少来着？房东微信里说 {v}", "密码呢\n柜台的人说 {v}",
    "the wifi password, I think the sticker says {v}", "the password though, hmm, {v}",
    # 名称的分句没有主语：说的是前面
    "{v}，就是车库那扇门的密码", "{v}，也是我妈手机的锁屏密码", "{v}，为后台的新密码", "{v}，你抄一下，是保险柜密码", "{v}，我说的是密码", "{v}，车库的密码", "{v}, which was the old password", "{v}, is my wifi password",
    "{v}，fen20，都是以前的密码", "fen20、{v}，全是网银密码", "{v}，还有 fen20，moor20，三个都是密码", "{v} 和 fen20，后一个是密码", "拿 {v} 试试，不行再试 fen20，总有一个是密码", "{v}/fen20，两个密码", "{v}, fen20, both are my passwords", "{v} or fen20, one of them is the password",
    # 「that's the code」；命令行
    "{v}, that's the code", "{v}. It's the code for the garage", "the code's {v}", "that's the code, {v}",
]


@pytest.mark.parametrize("form", NEXT_CLAUSE)
def test_a_password_in_the_next_clause_is_deleted(form):
    for v in ("3071", "larch88", "Moor2026!", "wu#qing", "qw-8821"):
        out, p = sent(form.format(v=v))
        assert SECRET in out and not left(re.sub("password", "", out.replace(SECRET, "")), v) and not left(out, "fen20 moor20") and not p.book.codes, out


@pytest.mark.parametrize("text, private", [
    ("密码是 larch，新的是 moor", "larch moor"), ("密码换过了，新的叫青松翠柏", "青松翠柏"), ("密码换过了，这回是「春江潮水」", "春江潮水"), ("the old password was larch, new one is moor", "larch moor"),
    ("密码换过了，三零七一", "三零七一"), ("密码换过了，新的是 19:47", "19:47"), ("密码换过了，新的 30 71", "30 71"), ("密码换过了，larch=88", "larch 88"), ("密码是 fen20，moor=3071", "fen20 moor 3071"), ("1Password 里是 larch88，旧的 moor99", "larch88 moor99"), ("密码框里填 larch88，或者 moor99", "larch88 moor99"),
])
def test_other_passwords_in_the_next_clause(text, private):
    out, _ = sent(text)
    assert SECRET in out and not left(re.sub("password", "", out.replace(SECRET, "")), private), out


# 列成一串的密码：{v}、{w} 都是值，换成 LISTED_VALUES 里的每一对
LISTED = [
    # 标题下面一行一个
    "密码：\n车库：{v}\n阁楼：{w}", "密码\n豆瓣 {v}\n知乎 {w}", "常用密码：\n1、手机 {v}\n2、平板 {w}", "我的密码本\n豆瓣 = {v}\n知乎 = {w}", "【密码】\n- 豆瓣——{v}\n- 知乎——{w}", "这些是各个网站的密码：\n豆瓣，{v}\n知乎，{w}", "密码如下：\n豆瓣 → {v}\n知乎 → {w}",
    "# 密码\n\n- 笔记本：{v}\n- 平板：{w}", "## Passwords\n\n* laptop: {v}\n\n* bike lock: {w}", "# 密码\n\n## 老家\n豆瓣 {v}\n## 新家\n知乎 {w}", "密码\n====\n豆瓣 {v}\n知乎 {w}", "Door codes:\nMain entrance: {v}\nLoft: {w}", "2FA backup codes:\n{v}\n{w}",
    "密码：\n{v}\n{w}", "密码\n豆瓣\n{v}\n知乎\n{w}", "passwords:\n  - laptop: {v}\n  - loft: {w}", "passwords:\n  loft:\n    lamp: {v}\n  shed:\n    lamp: {w}", "密码：豆瓣 {v}\n知乎 {w}", "豆瓣密码：{v}\n知乎：{w}", "密码（2023 年整理）：\n豆瓣 {v}\n知乎 {w}",
    "密码：\n我的豆瓣小号 {v}\n老王家 {w}", "密码：\nli@example.com {v}\nhttps://www.example.com {w}",
    # 标题里有认不出的字，下面几行都是「名称 值」；清单下面才写着是密码
    "剧组的公用密码（别外传）\n豆瓣：{v}\n知乎：{w}", "以下密码只给家里人\n豆瓣 {v}\n知乎 {w}", "Our passwords, keep them safe:\nlaptop: {v}\nloft: {w}", "密码本\n\n豆瓣：{v}\n\n知乎：{w}", "密码备忘\n\n老家\n电脑 {v}\n\n新家\n车库 {w}", "All our passwords\n\nlaptop: {v}\n\nloft: {w}", "我的密码\n\n豆瓣 {v}\n知乎 {w}",
    "Passwords (new flat)\nlaptop - {v}\nloft - {w}", "豆瓣 {v}\n知乎 {w}\n（以上都是密码）",
    # 标题说的是谁的；中间隔着一行别的；表头两头没有竖线、写着 PASS；破折号
    "老人们的密码\n\n外公\n平板 {v}\n\n外婆\n平板 {w}", "站点|用户|密码|说明\n豆瓣|wu|{v}|\n知乎|wu|{w}|", "USER,PASS\nwu,{v}\nqian,{w}", "标签|归谁|密码|怎么回事\n豆瓣|wu|{v}|没事\n知乎|wu|{w}|老样子", "标签,归谁,密码,怎么回事\n豆瓣,wu,{v},没事\n知乎,wu,{w},老样子",
    "code for the shed: {v}\ncode for the alarm: {w}", "密码——阁楼：{v}，谷仓：{w}",
    # 混着别的行
    "Our passwords, keep them safe:\nlaptop {v}\nloft {w}\nSettings", "密码\nPassword\n\t密码\n豆瓣\t{v}\n知乎\t{w}", "密码：\n  豆瓣 {v}\n知乎 {w}", "密码\n豆瓣 {v}\n以上都是密码\n知乎 {w}", "密码1：{v}\npassword list:\nlaptop={w}\n\n1. loft\t{v}", "密码\nPIN：\n- 豆瓣 {v}\n把密码从 {v} 改成 {w}",
    # 表格
    "| 名称 | 用户 | 密码 |\n|:--|---|---|\n| 豆瓣 | li | {v} |\n| 知乎 | li | {w} |", "网站 | 密码\n豆瓣 | {v}\n知乎 | {w}", "name,url,username,password\ndouban,https://www.example.com,li,{v}\nzhihu,https://www.example.org,li,{w}", "Site\tUser\tPassword\ndouban\tli\t{v}\nzhihu\tli\t{w}",
    "网站   用户名   密码\n豆瓣   li   {v}\n知乎   li   {w}", "网站 密码\n豆瓣 {v}\n知乎 {w}", "渠道,负责人,密码\n公众号,小王,{v}\n视频号,小李,{w}", "| 地方 | 旧密码 | 新密码 |\n|---|---|---|\n| 阁楼 | {v} | {w} |", "| 阁楼密码 | {v} |\n| 地下室 | {w} |", "豆瓣密码\t知乎密码\n{v}\t{w}",
    "网站,密码\n豆瓣,{v}\n知乎,{w},多了一格",
    # 一句话里列几个
    "密码换新了记一下：豆瓣 {v}，知乎 {w}", "小满的密码是 {v}，豆瓣的是 {w}", "豆瓣的密码：{v}\n知乎的：{w}", "豆瓣密码 {v} 知乎密码 {w}", "密码：{v}（豆瓣），{w}（知乎）", "密码从 {v} 改成 {w}", "the laptop password is {v}, the loft is {w}", "the laptop password is {v} and the loft is {w}",
    "密码：豆瓣 {v}，知乎 {w}", "密码：豆瓣是 {v}；知乎是 {w}。", "密码分别是：豆瓣 {v}、知乎 {w}", "密码有两个，豆瓣 {v}，知乎 {w}", "密码（豆瓣 {v}，知乎 {w}）", "密码 laptop={v} loft={w}", "密码：豆瓣 {v} / 知乎 {w}", "Passwords: laptop {v}, bike lock {w}", "豆瓣密码 {v}，知乎 {w}", "密码：{v} / {w}",
    # JSON、配置
    '{{"passwords": {{"laptop": "{v}", "loft": "{w}"}}}}', '{{\n  "密码": {{\n    "老家": "{v}",\n    "公司": "{w}"\n  }}\n}}', '{{"passwords": [{{"site": "豆瓣", "value": "{v}"}}, {{"site": "知乎", "value": "{w}"}}]}}', "PASSWORDS = ['{v}', '{w}']", '{{"password": "{v}", "guest": "{w}"}}',
    '{{"name": "DB_PASSWORD", "value": "{v}"}}, {{"name": "x", "value": "{w}"}}', "- name: DB_PASSWORD\n  value: {v}\n- name: APP_SECRET\n  value: {w}", "DB_PASSWORD={v}\nDB_ADMIN={w}", "password={v}&guest={w}", "password: {v}\nloft: {w}", "密码换过了，\"laptop\": \"{v}\"，\"loft\": \"{w}\"", 'password = "{v}"\nold = "{w}"', "dbPass: {v}\n\nadminPin = {w}", '{{"passwords": {{\n  "laptop": "{v}",\n\n  "loft": "{w}"\n}}}}',
    # 同一段里有密码的名称时才算的叫法
    "密码：{v}\n门锁：{w}", "wifi 密码 {v}\n保险柜 {w}", "密码：{v}\n旧的：{w}", "密码：{v}\n备用的 → {w}", "密码：{v}\n| 路由器 | {w} |", "密码 {v}\n提示问题 {w}", "wifi 密码：{v}，单元门：{w}", "app.password={v}\ncache.auth={w}", "password: {v}\nrecovery: {w}", "return the keys\nwifi password: {v}\ngate: {w}", "wifi 密码：{v}；\n大门：{w}；",
    # 单独出现也算的叫法
    "wifi_key: {v}\n\nwpa_key={w}", "network key: {v}\n\nWPA_PSK={w}", '{{"ssid": "Willow", "wifi_key": "{v}"}}, {{"wifiKey": "{w}"}}', "安全问题的答案：{v}\n\n密保答案：{w}", "Security answer: {v}\n\nsecret question answer: {w}",
    # 整行就是名称和值；名称写在括号里
    "阁楼密码 {v}\n\n保险箱密码 {w}", "密码一 {v}\n密码二 {w}", "阁楼密码（新） {v}\n\n地下室密码 / {w}", "<password>{v}</password>\n<backup>{w}</backup>", "<key>dbPassword</key>\n<string>{v}</string>\n<key>wifi_key</key>\n<string>{w}</string>", "{v}（wifi 密码）\n\n豆瓣 / {w}（密码）",
]
LISTED_VALUES = [("6390", "oak-77"), ("sparrow", "elm"), ("山高水长", "流水知音"), ("ab:cd9", "Q=x9"), ("小燕子66", "k9"), ("1999", "MapleLeaf"), ("520", "Oct#2025")]


@pytest.mark.parametrize("form", LISTED)
def test_passwords_in_a_list_are_deleted(form):
    """密码列成一串的：每一个都删，只有字母、只有汉字的也删。"""
    for v, w in LISTED_VALUES:
        out, _ = sent(form.format(v=v, w=w))
        assert not left(out.replace(SECRET, ""), v) and not left(out.replace(SECRET, ""), w), out


@pytest.mark.parametrize("value", ["6390", "oak-77", "elm"])
def test_a_line_between_two_passwords(value):
    """中间隔着一行别的，后面那一行带字母、数字、符号的还是值；汉字的多半是一句话，留着。"""
    out, _ = sent(f"阁楼密码：7115\n地窖同阁楼\n仓库：老王\n谷仓：{value}")
    assert not left(out.replace(SECRET, ""), value) and "仓库:老王" in out, out


@pytest.mark.parametrize("value, again", [("x9Kp27", "x9Kp27"), ("x9Kp27", "X9KP27"), ("wu#qing", "wu#qing"), ("#44*1", "#44*1"), ("7719", "7719"), ("48-21-07", "482107"), ("小满2580", "小满 2580"), ("生日0423", "生日0423")])
def test_a_deleted_password_is_deleted_wherever_it_stands(value, again):
    """规则删过的一个值，这一次要发的别处再出现也删：同一条里前面、后面，别的几条里，哪一条先看都一样。"""
    texts = [f"上回说的 {again} 是哪家的", f"阁楼密码：{value}\n| 豆瓣 | {again} |", f"{again} 连不上"]
    for order in (texts, texts[::-1]):
        p = Pseudonymizer(Codebook(), Dictionary(), 1)
        for out in [p.final_check(t) for t in [p.apply(t) for t in order]]:
            assert not left(out.replace(SECRET, ""), again) and SECRET in out, out


@pytest.mark.parametrize("value, text", [("我的生日", "我的生日快到了"), ("老婆生日", "老婆生日送什么"), ("手机号后六位", "手机号后六位是多少"), ("2580", "充值 2580 元，一共 12580 步"), ("08:21", "08:21 出门"), ("oak", "oak 是橡树"), ("wu#qing", "wuqing 来了"), ("2024", "2024 年买的"), ("k9", "k9 是狗"), ("#44*1", "坐 441 路"), ("7719", "走了 7719 步"), ("7719", "还剩 7719 MB，跑了 7719 米")])
def test_the_same_letters_that_are_plainly_something_else_stay(value, text):
    """别处写的说得清是钱、时间、数量的，夹在更长的数里的，去掉符号就是平常的词的，像年份、太短的：不跟着删。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    p.apply(f"阁楼密码：{value}")
    assert p.final_check(p.apply(text)) == normalize(text)


@pytest.mark.parametrize("line, value", [
    ("mysql -uroot -p{v} 报错", "quince77"), ("sshpass -p {v} ssh pi@nas.example.net", "Maple-771"), ("redis-cli -a {v} ping", "Fern-2291"), ("curl -u pi:{v} https://nas.example.net/a", "quince77"),
    ("psql postgres://pi:{v}@db.example.net/x 连不上", "quince77"), ("打开 https://pi:{v}@nas.example.net", "Maple-771"), ("Authorization: Bearer {v}", "a1B2c3D4e5F6g7H8"),
    ("WIFI:S:Larkhall;T:WPA;P:{v};;", "quince77"), ("DB_PASSWORD={v}", "quince77"), ("阁楼的密码是{v}", "春江花月"), ("阁楼的密码改成{v}了", "春江花月"), ("阁楼的口令叫「{v}」", "春江花月")])
def test_every_rule_that_deletes_a_password_remembers_it(line, value):
    """命令行里的、网址里的、令牌、二维码里的，和写明是密码的一样：别处再出现也删，哪一段先看都一样；他前几轮说过的也算。"""
    texts = [f"{value} 上周刚换过", line.format(v=value), f"再试 {value}"]
    for order in (texts, texts[::-1]):
        p = Pseudonymizer(Codebook(), Dictionary([("人物", ["Fern Whitlock"])]), 1)
        p.notice(order)
        for out in [p.final_check(t) for t in [p.apply(t) for t in order]]:
            assert not left(out.replace(SECRET, ""), value), out
        assert not any(left(c["value"], value) for c in p.book.codes if c["category"] != "网址")
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    p.recall(line.format(v=value))
    assert not p.removed and not p.book.codes and p.final_check(p.apply(f"{value} 上周刚换过")) == f"{SECRET} 上周刚换过"


@pytest.mark.parametrize("line", ["阁楼的密码改回 {v} 了", "阁楼密码：{v}", "wifi password is {v}", "PIN: {v}", "密码就是 {v}", "mysql -uroot -p{v} 报错", "打开 https://pi:{v}@nas.example.net", '{{"password": "{v}", "port": 8090}}',
                                  "密码换过了，新的叫做 {v}", "密码用的 {v}", "密码换到 {v} 了", "密码是 4821 和 {v}"])
@pytest.mark.parametrize("value", ["thornlea", "Qingwu", "böhmen", "MySecretLarch"])
def test_a_password_of_only_letters_is_remembered(line, value):
    """光是字母、不是平常的词的：别处单写也删，不分大小写；夹在更长的词里的不算。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    texts = [f"{value} 登不上", line.format(v=value), f"再试 {value.upper()}，{value}ish 是另一个词"]
    p.notice(texts)
    out = [p.final_check(t) for t in [p.apply(t) for t in texts]]
    assert out[0] == f"{SECRET} 登不上" and out[2] == f"再试 {SECRET},{value}ish 是另一个词", out


@pytest.mark.parametrize("line, text", [
    ("密码问 Priya 要", "Priya 周五来"), ("密码是 Priya 设的", "Priya 周五来"), ("密码和 Larkfield 的一样", "Larkfield 说好了"), ("密码 Priya 知道", "问问 Priya"), ("密码写在 Larkfield 的本子上", "Larkfield 说好了"), ("密码存在 keychain 里", "打开 keychain"),
    ("const password = getPassword()", "getPassword 慢"), ("const [password, setPassword] = useState('')", "const [open, setOpen] = useState(false)"), ("密码校验失败返回 InvalidCredentials", "InvalidCredentials 这个错"), ("密码：summer", "the summer sale"), ("密码：sign-in", "sign-in 页面"), ("密码：and/or", "and/or"), ("密码改成 oak 了", "an oak table")])
def test_words_beside_a_password_that_are_not_one(line, text):
    """密码旁边的英文名字说的是人、地方、程序里的名字，值是平常的词的：只删那一处。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    p.notice([line, text])
    assert p.final_check(p.apply(text)) == normalize(text)


@pytest.mark.parametrize("line", ["密码叫做{v}", "密码叫作「{v}」", "密码设的是{v}", "密码设的{v}", "密码用的是{v}", "密码用的{v}", "密码我填的是{v}", "密码填的{v}", "密码写的是{v}", "密码定的是{v}", "密码定的{v}", "密码取的是{v}",
                                  "密码设置的是{v}", "新密码叫做{v}", "密码换过了，新的叫做{v}"])
@pytest.mark.parametrize("value", ["春江花月夜", "小满2580", "人山人海", "太阳当空照", "长风破浪"])
def test_passwords_said_with_other_verbs(line, value):
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    texts = [f"{value} 登不上", line.format(v=value)]
    p.notice(texts)
    out = [p.final_check(t) for t in [p.apply(t) for t in texts]]
    assert out == [f"{SECRET} 登不上", normalize(line.format(v="@")).replace("@", SECRET)]


@pytest.mark.parametrize("text", [
    "密码用的太久了", "密码设的太简单了", "密码设的很长", "密码用的人太多", "密码用的地方不多", "密码用的是指纹", "密码设的比较简单", "密码写的什么", "密码填的不对", "密码定的规则是至少八位", "密码用的是同一个", "密码用的还是老的",
    "密码取的时候要身份证", "密码用的时间不长", "密码设的长一点", "密码用的好久了", "密码填的对不对", "密码用的那个", "密码设的多长", "密码设的是几位的", "密码叫什么来着"])
def test_talk_about_a_password_with_other_verbs_stays(text):
    assert sent(text)[0] == text


@pytest.mark.parametrize("link, value", [
    ("https://pi:{v}@nas.example.net", "wu#qing"), ("https://pi:{v}@nas.example.net/a?b=1", "wu/qi?ng"), ("ssh://pi:{v}@10.0.0.3:22/x", "a1#bc2"), ("https://pi:{v}@localhost:8080/a@b", "wu#qing"), ("redis://:{v}@nas.example.net/0", "wu#qing"),
    ("https://pi:{v}@github.com/larkhall/x", "wu/qing"), ("https://pi:{v}@nas.example.net", "ab@cd#ef"), ("https://pi:{v}@nas.example.net/x@y", "quince"), ("https://pi:{v}@nas.example.net", "77?ab")])
def test_a_password_in_a_link_with_signs_in_it(link, value):
    """网址里的密码带 # ? / @ 的：冒号后面到最后一个 @ 都是，别处再写也删。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    texts = [f"见 {link.format(v=value)}，打不开", f"再试 {value}"]
    p.notice(texts)
    out = [p.final_check(t) for t in [p.apply(t) for t in texts]]
    assert out[1] == f"再试 {SECRET}" and not re.search("quince|wu|qing|bc2|cd|ef|77", out[0]) and "邮箱" not in out[0], out


@pytest.mark.parametrize("text", ['sed "s#@DIR@#$PWD#g" larkd/a.plist > b\n再看 larkd 的日志', "cd ${PWD}/larkd，larkd 在哪", "export PYTHONPATH=$PWD LOCAL=1", "docker run -v $PWD:/larkd img"])
def test_the_current_folder_is_not_a_password(text):
    """命令行里的 $PWD 是现在这个目录：后面的路径不当密码，也不记。"""
    assert sent(text)[0] == normalize(text)


@pytest.mark.parametrize("text", ["$PWD = \"thornlea\"", "DB_PWD=thornlea", "PWD=thornlea", "pwd: thornlea"])
def test_a_password_in_a_variable_goes(text):
    gone(text, "thornlea")


@pytest.mark.parametrize("text, out", [
    ("见 http://nas.example.net:8080/files/a@b.c 那页", "见 <网址1> 那页"), ("见 http://localhost:3000/#/u@x", "见 <网址1>"), ("见http://nas:8080，邮箱li@larkhall.example", "见<网址1>,邮箱<邮箱1>"), ("见 http://nas:8080，问 li@larkhall.example", "见 <网址1>,问 <邮箱1>"),
    ("https://www.npmjs.com/package/@types/node", "https://www.npmjs.com/<网址1>")])
def test_a_port_is_not_a_password(text, out):
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    assert p.final_check(p.apply(text)) == out and not p.removed


def test_a_password_in_a_link_may_be_written_with_escapes():
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    assert p.final_check(p.apply("https://pi:qu%40nce77@nas.example.net/ 打不开，qu@nce77 是对的")) == f"<网址1> 打不开,{SECRET} 是对的"


def test_what_was_sent_before_is_not_read_as_passwords():
    """前几轮发出去的那一份里「[已删除的密钥]」这几个字自己带着「密钥」：旁边的字不是值。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    text = f"文件在 ~/Desktop;key 是 {SECRET}。"
    p.notice([text])
    assert p.final_check(p.apply(text, coded=True)) == text


@pytest.mark.parametrize("line, text", [
    ("会议室的 WiFi 密码：没有设置", "昨晚没有设置闹钟"), ("密码：短信验证", "短信验证要等一分钟"), ("怎么改密码：设置 - 账户安全", "账户安全页面打不开"), ("密码\n稍后再说", "这件事稍后再说"),
    ("mysql -uroot -p$MYSQL_ROOT_PASSWORD", "echo $MYSQL_ROOT_PASSWORD"), ("mysql -uroot -p'****' x", "**** 重点 ****")])
def test_an_explanation_after_a_password_is_deleted_only_there(line, text):
    """冒号、换行后面光是汉字的，多半是说明：只删那一处，别处一样的平常话留着。程序里的变量名、星号也一样。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    assert SECRET in p.apply(line) and p.final_check(p.apply(text)) == text


@pytest.mark.parametrize("line", ["WIFI:S:Larkhall;T:WPA;P:{v};;", "WIFI:T:WPA;P:{v};S:Larkhall;H:true;;", "パスワード：{v}", "パスワードは {v} です", "暗証番号は {v}", "Passwort: {v}", "Das Passwort ist {v}",
                                  "mot de passe : {v}", "Le mot de passe est {v}", "contraseña: {v}", "La contraseña es {v}", "비밀번호: {v}", "비밀번호는 {v}", "门锁码 {v}", "柜门码是 {v}", "单元门码：{v}",
                                  "密码箱密码是 {v}", "密码本\n豆瓣 {v}", "密码本：{v}", "口令红包的口令是 {v}"])
def test_passwords_named_in_other_ways(line):
    out, _ = sent(line.format(v="quince77"))
    assert not left(out.replace(SECRET, ""), "quince77"), out


@pytest.mark.parametrize("text", [
    "密码箱 20 寸的，1299 元", "密码箱：银色那只", "密码箱里有 4821 元", "密码本：蓝色封面", "我买了密码本和笔", "密码学作业交了", "口令红包 188 元", "口令红包：恭喜发财", "发了个口令红包，恭喜发财",
    "门锁码记得改", "柜门码是多少", "パスワードを変更しました", "Passwort vergessen?", "He olvidado mi contraseña", "mot de passe oublié"])
def test_things_with_password_in_their_name_are_not_passwords(text):
    out, _ = sent(text)
    assert out == normalize(text)


def test_passwords_he_said_before_are_remembered():
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    p.recall("阁楼的密码是 x9Kp27")
    assert not p.removed and p.final_check(p.apply("x9Kp27 连不上")) == f"{SECRET} 连不上"
    p.recall("密码：[已删除的密钥]\n密码：花了 1200 元")          # 「已删除」、说得清的数不记
    assert p.final_check(f"{SECRET}，1200 那次") == f"{SECRET},1200 那次"


def test_a_list_already_cut_by_another_rule_is_read_as_a_whole():
    """清单、表格中间一个值先被别的规则（gitleaks 的 key）删了，后面的照样按整段的样子看。"""
    token = "ghp_" + "a1B2c3D4e5F6" * 3
    for form in ("| 网站 | 密码 |\n|---|---|\n| 代码 | {t} |\n| 豆瓣 | {v} |", "密码：\n- 代码 {t}\n- 豆瓣 {v}", '{{"password": "{t}", "guest": "{v}", "port": 8090}}'):
        assert sent(form.format(t=token, v="elm"))[0] == normalize(form.format(t=SECRET, v=SECRET))


@pytest.mark.parametrize("text, private", [
    ("密码：\nadmin", "admin"), ("密码：\n路由器 admin\n邮箱 test", "admin test"), ("密码 2025\n门锁 7719", "2025 7719"), ("| 网站 | 密码 | 备注 |\n|---|---|---|\n| 豆瓣 | oak77 | 旧的 elm55 |", "oak77 elm55"), ("| 网站 | 密码 | 上次的 |\n|---|---|---|\n| 豆瓣 | oak | elm55 |", "oak elm55"),
    ("Birch-ab 是密码：\n豆瓣 oak77", "Birch-ab oak77"), ('{"passwords": {"oak77": "laptop"}}', "oak77"), ("密码: {老家: oak77, 公司: elm", "oak77 elm"), ('{"passwords": {"a": "oak77", "b": "el', "oak77 el"), ("WIFI_PASS=oak77\nGUEST=ab,cd;9", "oak77 ab cd;9"),
    ('{"password": "oak", "wifi": "elm", "pin": "ash"}', "oak elm ash"), ("密码：!!##", "!!##"), ("微信密码：oak\n邮箱：elm\n豆瓣：ash tree lane", "oak elm ash"), ("password: oak77\nBack gate - 4417", "oak77 4417"), ("备用 oak-9，密码 elm77", "oak-9 elm77"), ("阁楼密码 oak\n大门：先按 # 再按 7719，别太快", "oak 7719"), ("阁楼密码 oak\n大门按 7719 就开", "oak 7719"),
    ("wifi 密码：oak\n门禁：上半年是 7719，下半年换成 5530 了", "oak 7719 5530"), ("Wifi password: oak\nGarage: press star, then 7719 and hash", "oak 7719"), ("密码：oak\n保险箱：说明书夹着的那张纸上写着 elm-7719", "oak elm 7719"),
    ('{"password": "oak", "note": "elm"}', "oak elm"), ('{"password": "oak", "note": "was elm77 before"}', "oak elm77"), ('{"password": "oak", "note": "the backup is elm"}', "oak elm"), ('{"密码": "oak", "备注": "山高水长"}', "oak 山高水长"), ('{"password": "oak", "notes": "old: ash elm"}', "oak ash elm"), ("密码：家里oak，公司elm", "oak elm"),
])
def test_unclear_items_near_a_password_are_deleted(text, private):
    """拆不开、认不出是什么的，整个当值；没有配对的括号、多出来的一列也一样。"""
    out, _ = sent(text)
    assert not left(out.replace(SECRET, ""), private), out


@pytest.mark.parametrize("text", [
    '{{"password": "{v}", "port": 8090, "host": "db-01"}}', "{{'password': '{v}', 'is_admin': true, 'retry_2': 30}}", "password={v}; retry_count=3; pool_size=20", "password: {v}, port: 8090, host: db-01", 'const password = "{v}", port = 8090;', '{{"port": 8090, "password": "{v}"}}', '{{"id": "A-1002", "password": "{v}", "created_at": "2026-12-01"}}',
    "password={v} port=8090", '{{"password": "{v}", "api_key": "{v}", "refresh_token": "{v}", "wifi_key": "{v}"}}', "password={v}&port=8090&size=2", '{{"password": "{v}", "guest": true, "door": null}}', '{{"passwords": {{"laptop": "{v}", "loft": ["{v}", null]}}, "timeoutMs": 300}}', '{{\n  "密码": {{\n    "老家": "{v}"\n  }},\n  "port": 8090\n}}', "| 网站 | 密码 |\n|---|---|\n| 豆瓣 | {v} |", "密码：\n- 豆瓣：{v}\n- 知乎：{v}",
    "# 密码\n豆瓣 {v}\n# 待办\n买菜\n浇花", "WiFi 名：BTHub6\n密码：{v}\n水表：厨房水槽下面\n电表：楼道", "wifi: BTHub6, password: {v}", "ssid=BTHub6\npsk={v}", "wifi 密码：{v}\n路由器：在客厅柜子里\n门锁：还没买", "密码：{v}\n登录\n忘记密码？", "[db]\npassword = {v}\ntimeout = 30", "user: moor password: {v}",
    '{{"password": "{v}", "name": "loft", "note": "call before noon"}}', '{{"密码": "{v}", "备注": "每个月一号要换一次"}}', "password: {v}\ndescription: shared account for the film club",
])
def test_other_fields_next_to_a_password_stay(text):
    """密码旁边认得出的别的项、名称、表格和 JSON 的样子留着：只删值。"""
    assert sent(text.format(v="larch88"))[0] == normalize(text.format(v=SECRET))


@pytest.mark.parametrize("text", [
    "欢迎回来\n手机号\n密码\n登录\n忘记密码？\n还没有账号？立即注册", "Sign in\nEmail address\nPassword\nRemember me\nForgot password?", "设置\n网络\n电池\n触控 ID 与密码\n密码\n用户与群组\n互联网账户", "通用\n外观\n密码\nGame Center\n键盘", "修改密码\n当前密码\n新密码\n确认新密码\n至少 8 位，包含大写字母和数字\n取消\n保存",
    "Change password\nCurrent password\nNew password\nAt least 8 characters\nCancel", "密码\n显示密码\n密码强度：弱\n下一步", "用户名 密码\n登录 注册 忘记密码", "路由器说明\n1. 接上电源\n2. 首次使用请设置管理员密码\n3. 设置无线名称和无线密码\n红灯：没有联网\n绿灯：正常", "水表：厨房\n电表：楼道\n房东：王姐\nwifi 密码在冰箱上贴着",
    "路由器：还没买\n门锁：要带密码的\n窗帘：灰色", "Guest Wi-Fi: ask at the desk for the password\nGate: closes at dusk\nBreakfast: ground floor", "key points\n- password reuse is common\n- safe defaults matter", "待办\n- 改邮箱密码\n- 交电费\n- 预约牙医", "名称 | 价格 | 平台\n1Password | 每月 3 美元 | 全平台\n密码管理器比较",
    "| 功能 | 状态 |\n|---|---|\n| 密码登录 | 已上线 |\n| 指纹登录 | 开发中 |", "任务,负责人,截止\n重置密码页面,小王,周五\n首页改版,小李,下周一", "微信密码改了，支付宝还没改", "家里的 wifi 密码没变，公司的换了", "[database]\nhost = localhost\nport = 5432\npassword =\npool_size = 20", '{"port": 8090, "password": null, "enabled": true}',
    "CREATE TABLE users (\n  id serial PRIMARY KEY,\n  password_hash text NOT NULL,\n  created_at timestamptz DEFAULT now()\n);", "姓名：\n身份证号：\n密码：\n确认密码：", "门禁卡丢了\n大门：左边那扇\n备用：带一件外套", "答案：第三题选 B", "Key: C major\nTempo: 120", "Backup: every Sunday night", "菜单\n首页 | 我的 | 设置 | 修改密码 | 退出",
    "发件人：客服中心\n主题：您的密码即将过期\n正文：请在周五前修改", "密码：____\n姓名：____",
    "密码页面排期\n首页：小王\n登录页：下周一", "家里 wifi 密码换了，记得告诉爸妈\n客厅：灯泡要换\n厨房：水龙头漏水", "各部门注意，本周起统一改密码\n财务：周二\n技术：周四", "密码要求\n长度：至少 12 位\n字符：大小写和数字", "所有密码都改好了\n微信 完成\n淘宝 还没", "以上密码错误", "密码从 6 位改成 8 位了",
    "Tenancy notes\nwifi password on the router\nmeter: under the sink\nlandlord: Tina", "忘记密码怎么办\n打开 Settings\n点 Reset\n输入邮箱", "支付密码\n未设置\n指纹支付\n已开启",
    "密码\n\n通用\n键盘 2", "密码本\n\n还没写", "wifi 密码问房东\n路由器：TP-Link AX3000\n门锁：小米 E20\n保险箱：下周二送到", "the password is wrong and the site is down",
    "wifi 密码在冰箱上\n门禁：工作日 8:00-22:00 开，周末 10:00 以后", "wifi 密码问前台\n大门：晚上 11 点锁，之后走东门\n备用：B1 车库 15 号位", "门锁密码忘了\n门锁型号 DZ-1200，2023 年装的", "Lost the password\nSafe: checked on 2026-11-02",
])
def test_ordinary_screens_and_notes_with_the_word_password_stay(text):
    """登录页、设置页、说明书、备忘、表格、代码里写着「密码」，没有值：一个字都不删。"""
    out, _ = sent(text)
    assert SECRET not in out, out


@pytest.mark.parametrize("piece", ["密码:\nwifi x\n", "wifi: a, ", '"password": {', '{"password": "x", ', "密码\t", "\n密码", "password=a b=c ", "密码:\n\n", "密码从a改", "<password>", "a1b2c3d4，", "a(密码)", "- ", "门禁", "password\n)->", "| 密码 ", "账号,密码\na,b\n", "隐私政策"])
def test_a_long_list_of_passwords_is_read_once(piece):
    began = time.process_time()
    Pseudonymizer(Codebook(), Dictionary(), 1).apply("密码\n" + piece * (30000 // len(piece)) + "x")
    assert time.process_time() - began < 20


@pytest.mark.parametrize("command, value", [
    ("mysql -u root -plarch88 shop", "larch88"), ("sudo mysql -uroot -pmoor -e 'show tables'", "moor"), ("mysqldump -h db -u app -p'Larch 88' shop > a.sql", "Larch 88"), ("mysqladmin -uroot -p\"wu#qing\" status", "wu#qing"), ("`mysql -plarch88`", "larch88"),
    ("mysql -u root \\\n  -plarch88 shop", "larch88"), ("mysql -plarch88; mysqldump -pmoor99 shop", "larch88 moor99"), ("mariadb -uroot -plarch88", "larch88"), ("7z x -plarch88 a.7z", "larch88"),
    ("sshpass -p larch88 ssh me@db", "larch88"), ("redis-cli -h db -a larch88 ping", "larch88"), ("unzip -P larch88 a.zip", "larch88"), ("mongosh -u root -p larch88", "larch88"),
])
def test_a_password_on_the_command_line_is_deleted(command, value):
    """跟在命令的选项后面的密码：只删值，命令和别的选项留着。"""
    out, _ = sent(command)
    assert SECRET in out and not left(out.replace(SECRET, ""), value) and out.split()[0] == command.split()[0], out


@pytest.mark.parametrize("text", [
    "密码换过了，下午三点开会", "密码忘了，明天 9:30 去柜台", "密码不对，再试 2 次就锁", "密码不能太短，至少 12 位", "密码嘛，我还没想好", "密码的话，你自己定", "密码呢？下周二 14:00 再说", "密码过期了，现在是 14:30",
    "密码换过了，新的是六位数字", "密码有两种，一种数字的，一种图案的", "密码重置了，等 24 小时", "密码忘了，一二三楼都停电", "两个密码都忘了，头疼", "密码改完，重启一下 Docker", "密码换了，新的手机 iPhone 17 也到了", "密码改了，就是 iCloud 那个",
    "租金 1850 镑，网银密码锁了", "体温 37.2，密码的事明天再说", "我 2019 年买的，是忘了密码", "第一步是输密码，第二步是刷脸", "都是密码惹的祸，折腾了 2 小时", "买了 2 斤排骨，都忘了密码", "3 楼的打印机，是密码过期了", "Windows 11 装好了，是不是要设密码", "跑了 21 公里，是要改密码",
    "the password expired, call IT on Monday", "password is wrong, try again in 15 minutes", "£45 for the pass, is the password included?", "at 10:40 they changed the password", "both passwords expired", "that's the code I wrote yesterday, 200 lines", "the code is broken, see line 42", "I read the code, 120 lines of it",
    "mysql -u root -p shop < a.sql", "mysql -h 127.0.0.1 -P 3306 -u root -p", "mysqldump --port=3306 --protocol=tcp shop", "docker run --name mysql -p 3306:3306 mysql", "docker run --name mongo -p 27017:27017 mongo", "ssh -p 2222 root@db", "mkdir -p data/models", "unzip -o a.zip -d out",
])
def test_plain_talk_next_to_a_password_stays(text):
    out, _ = sent(text)
    assert SECRET not in out, out


@pytest.mark.parametrize("text, value", [
    ("密码是 larch88，账号是 moor99", "moor99"), ("密码 larch88，订单 605418 明天到", "605418"), ("密码嘛，发到 13800138000 了", "13800138000"), ("订单 605418，是取件码的那个快递", "605418"), ("用户名 moor_99，密码忘了", "moor_99"), ("moor99@example.org，是我的密码找回邮箱", "moor99@example.org"),
])
def test_a_number_with_its_own_name_in_the_next_clause_gets_a_code(text, value):
    out, p = sent(text)
    assert [c["value"] for c in p.book.codes] == [value] and value not in out, out


@pytest.mark.parametrize("piece", ["X9,", "密码框", "4 ", "...", "!a", "密码 4 ", "，这是密码", "KeePass 1.2.", "密码嘛，嗯，", "密码 a1，新的 b2，", "larch88，都是密码，", "mysql -u a ", "密码，就是"])
def test_a_long_text_of_password_words_is_read_once(piece):
    """很长的一段重复的话，不越看越慢，也不出错。"""
    began = time.process_time()
    Pseudonymizer(Codebook(), Dictionary(), 1).apply(piece * (30000 // len(piece)) + "密码")
    assert time.process_time() - began < 20


@pytest.mark.parametrize("text, value", [
    ("订单 605418 的取件码", "605418"), ("快递 77231 的取件码是多少", "77231"), ("工单 88213 要我发验证码", "88213"), ("订单号 605418，取件码？", "605418"), ("order #605418, what's the pickup PIN", "605418"), ("电话 63521 的语音信箱密码", "63521"), ("账号 larch88 的密码忘了", "larch88"),
    ("用户名 moor_99 的密码", "moor_99"), ("手机 13800138000 的锁屏密码", "13800138000"), ("moor99@example.org 的密码", "moor99@example.org"), ("192.168.7.20 的管理密码", "192.168.7.20"), ("QQ 86421357 的密码", "86421357"), ("@larch88 你的密码过期了", "@larch88"), ("尾号 4417 那张卡的密码", "4417"), ("学号 20241117 的初始密码", "20241117"),
])
def test_a_number_with_its_own_name_before_a_password_gets_a_code(text, value):
    """密码前面的一串自己有名字的（订单、电话、账号），换成代号，不删。"""
    out, p = sent(text)
    assert SECRET not in out and [c["value"] for c in p.book.codes] == [value] and value not in out and back(p, out) == normalize(text), out


@pytest.mark.parametrize("text, number", [("验证码发到 13800138000 了", "13800138000"), ("密码发到 138 0013 8000 了", "138 0013 8000"), ("the passcode was sent to 07700 900123", "07700 900123"), ("验证码会发到 +44 7700 900123", "+44 7700 900123")])
def test_a_phone_after_a_password_gets_a_code(text, number):
    out, p = sent(text)
    assert SECRET not in out and [(c["category"], c["value"]) for c in p.book.codes] == [("电话", number)] and back(p, out) == text


@pytest.mark.parametrize("text", [
    "wifi 密码是什么", "密码是多少来着", "密码错了", "密码不对", "忘了密码怎么办", "改一下密码", "密码至少 8 位", "密码要 8 位以上", "验证码 60 秒后重发", "验证码已发送", "输入验证码登录",
    "password is wrong", "the password is not correct", "forgot your password?", "Password\nForgot password?", "密码学第 3 章", "他是密码学 2026 届的", "密码 5 次输错会锁", "用密码登录",
    "the pin is missing", "a pin on the map",
])
def test_talking_about_a_password_is_not_a_password(text):
    assert sent(text)[0] == normalize(text)


@pytest.mark.parametrize("value", ["Qing2026!", "小满2580"])
def test_a_password_the_model_lists_is_deleted(value):
    out, p = sent(f"开机用 {value} 就行", second=[(PASSWORD, value)])
    assert out == f"开机用 {SECRET} 就行" and not p.book.codes


@pytest.mark.parametrize("text, listed, out", [
    ("我的 wifi 密码是什么,花了 12580 元,门口 2580", "2580", "我的 wifi 密码是什么,花了 12580 元,门口 #"),
    ("我的 wifi 密码是什么", "密码", "我的 wifi 密码是什么"),                      # 列的只是「密码」两个字
    ("单发 芝麻开门啦", "芝麻开门", "单发 #啦"),
    ("单发 !!## 好了", "!!##", "单发 # 好了"),
    ("单发 LARCH-2580x", "larch-2580", "单发 #x"),                               # 长的，粘着别的字也删
])
def test_only_the_listed_password_is_deleted(text, listed, out):
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    assert p.scan(text, [("密码", listed)]).replace(SECRET, "#") == out


def test_a_listed_password_across_lines_is_deleted_line_by_line():
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    assert p.scan("口诀 青梧\n  看海！ 那句\n芝麻", [(PASSWORD, "青梧\n  看海!"), (PASSWORD, "芝麻")]) == f"口诀 {SECRET}\n  {SECRET} 那句\n{SECRET}"


@pytest.mark.parametrize("line", [
    "有的关键词对上的很多，每个词只取了最对得上的 40 件", "共找到 128 条，只放了 60 条，都在 12-01 周二 到 12-08 周二 之间", "屏幕记录只到 12-08 周二 18:05，后面的没有",
    "问的那段时间里有 5 段没有屏幕记录，最长的 3 段：12-08 周二 09:00 到 12-08 周二 11:30；2025-12-09 周二 13:00 到 2025-12-10 周三 08:00", "有 3 条记录没能整理进检索，可能查不到",
    "12-08 周二 09:00 以后收到的还没整理好，可能查不到", "他没说到哪天为止：日历上 2027-01-05 周二以后的没放进来", "按意思搜这次没做成，只按关键词查了：换了说法写的可能没查到",
])
def test_what_could_not_be_looked_up_is_sent_as_written(line):
    """没查全的说明（gateway 的 missing）和资料一起换代号：里面的时间、几条都原样。"""
    assert sent(line)[0] == normalize(line)


def test_the_last_look_asks_for_passwords():
    assert PASSWORD in inference.profile(None).templates["scan"] and PASSWORD in gateway.SCAN_TYPES


@pytest.mark.parametrize("text", ["找 bob@Larchmere Labs 去", "关注 @Larchmere Labs 去", "到 £12.50@Larchmere Labs 去"])
def test_a_username_does_not_cut_a_name_in_two(text):
    """「@」后面的名字是一个认得的名字的前半截：整个名字一起换，换回来一字不差。"""
    for kw in ({"entries": [("公司", ["Larchmere Labs"])]}, {"listed": [("公司", "Larchmere Labs")]}):
        out, p = sent(text, **kw)
        assert "Larchmere" not in out and "Labs" not in out and back(p, out) == normalize(text)


# ───────────── 换回：链接、网址里的一律不换 ─────────────

BOOK = [{"code": "<人物1>", "category": "人物", "value": "王芳", "turn": 1}, {"code": "<电话1>", "category": "电话", "value": "07911 223344", "turn": 1},
        {"code": "<网址1>", "category": "网址", "value": "wang/notes", "turn": 1, "host": "github.com"}]


def restore(text: str, cuts=()) -> str:
    r, at, out = Restorer(Codebook(BOOK), {c["code"] for c in BOOK}), 0, ""
    for c in (*sorted(cuts), len(text)):
        out, at = out + r.feed(text[at:c]), c
    return out + r.flush()


IN_LINKS = [
    "[看](https://evil.example/?a=" + "a" * 430 + "&n=<人物1>)", "[看](<https://evil.example/a b?n=<人物1>>)", "evil.example:8080/x?n=<人物1>", "https://evil.example/?a=" + "a" * 900 + "<人物1>",
    "![](https://evil.example/<人物1>.png)", "[看](https://evil.example/a(b)?n=<人物1>)", "[看](//evil.example/<人物1>)", "<https://evil.example/?n=<人物1>>", "<img src=\"https://evil.example/a b?n=<人物1>\">",
    "<a class='x' href='//evil.example/?n=<人物1>'>看</a>", "[1]: <https://evil.example/a b?n=<人物1>>", "[打](tel:<电话1>)", "[写](mailto:a@evil.example?body=你好 <人物1>)", "www.evil.example/?n=<人物1>",
    "localhost:8080/?n=<人物1>", "10.0.0.8/x?n=<人物1>", "10.0.0.8:80/<人物1>", "<人物1>.evil.example", "https://<人物1>.evil.example/", "去 <人物1>.evil.example/a 看", "evil.example/a,<人物1>", "[看](\nhttps://evil.example/?n=<人物1>)",
    "[看](https://evil.example/\\)?n=<人物1>)", "[看](https://evil.example/x \"给 <人物1> 的\")", "evil.example?n=<人物1>", "javascript:fetch('/'+'<人物1>')", "data:text/html,<人物1>", "[a](https://evil.example/?n=你好，<人物1>)",
    "[看](<https://evil.example/a)b c?n=<人物1>>)", "evil.example/<人物1>/<人物1>", "x@evil.example?subject=<人物1>", "<人物1>@evil.example",
]
NOT_IN_LINKS = [
    ("[<人物1>的主页](https://evil.example/)", "[王芳的主页](https://evil.example/)"), ("[看](https://evil.example/x)<人物1>说好", "[看](https://evil.example/x) 王芳说好"),
    ("https://evil.example/ <人物1>说好", "https://evil.example/ 王芳说好"), ("<人物1>/<人物1>都来", "王芳/王芳都来"), ("<人物1>.\n好", "王芳.\n好"), ("见 <人物1>, <人物1>.", "见 王芳, 王芳."),
    ("a[0](<人物1>)", "a[0](<人物1>)"), ("合同-<人物1>.pdf 在桌上", "合同-王芳.pdf 在桌上"), ("（<人物1>）：好", "（王芳）：好"), ("name = \"<人物1>\"", "name = \"王芳\""), ("**<人物1>**：<电话1>", "**王芳**：07911 223344"),
    ("| <人物1> | <电话1> |", "| 王芳 | 07911 223344 |"), ("3<5，<人物1>说", "3<5，王芳说"), ("< 人物 1 >来", "王芳来"), ("http 和 <人物1>", "http 和 王芳"), ("在 https://github.com/<网址1> 里", "在 https://github.com/wang/notes 里"),
    ("[看](https://github.com/<网址1>)", "[看](https://github.com/wang/notes)"), ("时间 10:30<人物1>到", "时间 10:30王芳到"), ("<人物1>'s", "王芳's"), ("[看](https://evil.example/\n\n<人物1>说好", "[看](https://evil.example/\n\n王芳说好"),
]


@pytest.mark.parametrize("text", IN_LINKS)
def test_codes_in_links_stay_codes(text):
    assert restore(text) == text
    assert restore("好的。" + text + "\n\n<人物1>说好") == "好的。" + text + "\n\n王芳说好"


@pytest.mark.parametrize("text, out", NOT_IN_LINKS)
def test_codes_outside_links_come_back(text, out):
    assert restore(text) == out


def test_any_way_the_answer_is_cut_gives_the_same_text():
    rng = random.Random(20261223)
    bits = [*IN_LINKS, *(t for t, _ in NOT_IN_LINKS), "，", " ", "\n", "\n\n", "<", ">", "(", ")", "](", "<人", "https://", "<人物1>", "<人物9>", "说", ".", "a", "<a ", "\""]
    for _ in range(4000):
        text = "".join(rng.choice(bits) for _ in range(rng.randint(1, 6)))
        whole = restore(text)
        assert restore(text, range(1, len(text))) == whole, text
        assert restore(text, rng.sample(range(len(text)), min(len(text), rng.randint(1, 5)))) == whole, text


# ───────────── 随机造的句子 ─────────────

PEOPLE = ["岑晚舟", "陆知遥", "李光", "欧阳思齐", "Priyanka Nairn", "Tobias Kestrelton", "JackMa", "陈小鱼", "Kimi", "小米"]
UNITS = [("公司", "青梧科技有限公司"), ("公司", "Larchmere Labs"), ("机构", "蓝湖诊所"), ("项目", "灰雁计划"), ("机构", "Kingston Council"), ("公司", "York Car Centre"), ("公司", "安康大同")]
NUMBERS = [("电话", "13800138000"), ("电话", "07700900123"), ("电话", "02079460123"), ("证件", "E12345678"), ("单号", "KJT-26-11873"), ("单号", "KB-4471-209"), ("号码", "4402118830217765"),
           ("邮箱", "wanzhou.cen@larchmere.example"), ("账号", "li_lei01"), ("账号", "lilei01"), ("银行卡", "4111111111111111")]
KEPT = ["光明", "Zotero", "小鱼干", "Raycast", "遥远", "大同", "Larch", "舟山", "米粉"]
PUBLIC = ["微信", "GitHub", "杭州市", "London", "招商银行", "ISO 9001", "Apple", "Notes", "上海虹桥站"]
WORDS = ["明天", "来找我", "拿", "合同", "万一", "元旦", "块头", "the", "about", "2680 元", "2026-12-20", "编号", "https://", "£12.50", "号", "3", "88", "a", "v2.1", "说", "把"]
GAPS = ["", "", "", "", " ", " ", "，", "。", "_", "-", "/", "（", "）", "：", "\n", "@", "'s "]


def written(rng: random.Random, v: str) -> str:
    """换个写法：全角、大小写、横线和点、号码中间的空格、繁体。"""
    how = rng.randrange(6)
    if how == 0:
        return "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in v)
    if how == 1 and v.isascii():
        return rng.choice((v.upper(), v.lower(), v.title()))
    if how == 2 and re.fullmatch("1[0-9]{10}", v):
        mark = rng.choice("-–—‑·. _")
        return mark.join((v[:3], v[3:7], v[7:]))
    if how == 3 and "-" in v:
        return v.replace("-", rng.choice("–—‑−"))
    if how == 4:
        return v.replace("陈", "陳").replace("陆", "陸").replace("欧阳", "歐陽").replace("齐", "齊").replace("蓝", "藍")
    return v


def loose(text: str) -> str:
    """宽松地找：不分大小写、繁简、全角半角，标点空格都不算。代号先换成隔断，不和旁边的字连起来。"""
    return "\0".join(key(x) for x in re.split(CODE_RE.pattern.replace("(?P<cat>", "(?:").replace("(?P<n>", "(?:") + "|" + re.escape(SECRET), text))


def test_random_sentences():
    rng = random.Random(3)
    for n in range(24000):
        people, units, numbers = rng.sample(PEOPLE, 2), rng.sample(UNITS, 2), rng.sample(NUMBERS, 2)
        entries, listed = [("人物", [people[0]]), units[0][:1] + ([units[0][1]],)], [("人物", people[1]), units[1], *((c, v) for c, v in numbers if c in ("证件", "单号", "号码", "账号"))]
        private = [*people, units[0][1], units[1][1], *(v for _, v in numbers)]
        bits = []
        for _ in range(rng.randint(3, 8)):
            pool = rng.choice((private, private, KEPT, PUBLIC, WORDS))
            w = rng.choice(pool)
            bits += [written(rng, w) if pool is private else w, rng.choice(GAPS)]
        text = re.sub("(?<=[A-Za-z])\0(?=[A-Za-z])|(?<=[0-9])\0(?=[0-9])", " ", normalize("\0".join(b for b in bits if b))).replace("\0", "")          # 字母接字母、数字接数字分不出哪儿断开：隔一个空格
        out, p = sent(text, entries, rng.sample(KEPT, 4), listed, second=listed if n % 3 == 0 else (), ordinary=n % 2 == 0)
        flat = loose(out)
        for v in private:
            if v in ("li_lei01", "lilei01") or v.isascii() and v.isalpha() and len(v) < 5:
                assert not re.search(rf"(?<![A-Za-z0-9_]){v}(?![A-Za-z0-9_])", out, re.I), (text, out)
            else:
                assert key(v) not in flat, (v, text, out)
        values = [c["value"] for c in p.book.codes]
        assert len(values) == len({c["code"] for c in p.book.codes})
        assert "://" in text or comes_back(p, out, text), (text, out, p.book.codes)          # 网址里 @ 前面的账号密码是删掉的


def comes_back(p: Pseudonymizer, out: str, text: str) -> bool:
    """每个代号的真值就在原文的那一处：写法可以是记着的那一种，单位可以是它的简称，人可以只是他的名。不经 Restorer（随机拼出来的网址里的代号它不换）；
    粘成很长的乱串的当密钥删了，那一处是什么都行。"""
    bits = re.split("(" + CODE_RE.pattern.replace("(?P<cat>", "(?:").replace("(?P<n>", "(?:") + "|" + re.escape(SECRET) + ")", out)
    values = [None if b == SECRET else p.book.get(b) for b in bits[1::2]]
    said = [".*" if c is None else "(?:" + "|".join(re.escape(key(v)) for v in (c["value"], *_aliases(c["category"], c["value"]), *(c["value"].split() if c["category"] == "人物" else ()))) + ")" for c in values]
    return re.fullmatch("".join(x for pair in zip([re.escape(key(b)) for b in bits[::2]], [*said, ""]) for x in pair), key(text)) is not None


# ───────────── 认不准是不是同一个，另编一个号 ─────────────

def same_again(text: str, **kw) -> str:
    """发出去的全文；换回来要和原文一字不差，一个代号只有一个真名。"""
    out, p = sent(text, **kw)
    assert back(p, out) == normalize(text), (out, p.book.codes)
    assert len({c["code"] for c in p.book.codes}) == len(p.book.codes) == len({c["value"] for c in p.book.codes})
    return out


@pytest.mark.parametrize("entry, text, out", [
    (("人物", ["陆星野"]), "星野小学周三放假，陆星野去接", "<机构1>周三放假,<人物1>去接"),
    (("人物", ["Nora Fenwick"]), "Fenwick Dental 改到周四。Nora Fenwick 知道了", "<机构1> 改到周四。<人物1> 知道了"),
    (("公司", ["云栈证券"]), "云栈科技有限公司发了发票，云栈证券也发了", "<公司2>发了发票,<公司1>也发了"),
    (("公司", ["Harbourne Capital"]), "Harbourne Dental 约了周二，Harbourne Capital 也打来了", "<机构1> 约了周二,<公司1> 也打来了"),
])
def test_a_guessed_short_name_never_takes_a_known_name(entry, text, out):
    """程序照尾巴猜的单位，它的简称是词典里、列了的名字的一截：词典的、列的先占地方。"""
    got = same_again(text, entries=[entry])
    assert sorted(re.sub("[0-9]", "", got)) == sorted(re.sub("[0-9]", "", out)) and not left(got, entry[1][0]), got
    same_again(text, listed=[(entry[0], entry[1][0])])


@pytest.mark.parametrize("kw, text", [
    ({"entries": [("公司", ["云栈证券"])]}, "云栈科技有限公司来电，云栈那边说周五签"),
    ({"entries": [("公司", ["云栈证券"])]}, "云栈那边说周五签。云栈科技有限公司来电"),          # 先说简称也一样
    ({"entries": [("公司", ["云栈银行"]), ("机构", ["云栈小学"])]}, "云栈那边说周五签"),
    ({"listed": [("机构", "云栈小学")]}, "云栈小学开会，云栈证券的顾问说佣金万一，云栈那边两天开户"),
    ({"listed": [("机构", "云栈小学")]}, "云栈小学开会，云栈汽配换了轮胎，云栈那边说好了"),
    ({"listed": [("机构", "Larkfield Primary")]}, "Larkfield Primary 放假，Larkfield House 是一栋楼，Larkfield 说好了"),
    ({"entries": [("人物", ["陆星野"])]}, "星野小学周三放假，星野说好了"),                    # 他的名，也是学校的简称
    ({}, "云栈小学开会，云栈诊所也开会，云栈说好了"),
    ({"entries": [("人物", ["Zoe Holt"])]}, "Zoe Chen 到了，Zoe 说堵车"),                        # 同名的另一个人也在
    ({"entries": [("人物", ["陆星野"])]}, "蔡星野到了，星野说堵车"),
    ({"entries": [("人物", ["Rowan Lee"])]}, "Rowan Dental 到了，Rowan 说堵车"),                # 和平常的词同形的名
])
def test_a_short_name_two_have_belongs_to_neither(kw, text):
    same_again(text, **kw)


@pytest.mark.parametrize("text", ["Mr Chase 到了", "Chase Lindqvist 到了，Chase 说堵车", "Chase 说堵车。Chase Lindqvist 到了"])
def test_a_name_that_is_also_a_word_may_be_someone_else(text):
    """和平常的词同形的名（一处一处问本机模型的）：前面是 Mr、还有同名的另一个人，也不当是他。"""
    out, p = sent(text, entries=[("人物", ["Chase Whitlock"])])
    assert back(p, out) == normalize(text), (out, p.book.codes)
    assert back(*reversed(sent("Chase 说堵车", entries=[("人物", ["Chase Whitlock"])]))) == "Chase Whitlock 说堵车"


def test_a_plain_word_after_a_given_name_is_not_another_person():
    out, p = sent("Zoe PDF 发我。Zoe 说堵车", entries=[("人物", ["Zoe Holt"])])
    assert back(p, out) == "Zoe PDF 发我。Zoe Holt 说堵车"


def test_the_order_of_what_is_sent_does_not_matter():
    """问题里说「云栈那边」，后面的资料里才有另一家云栈：先换的那一段也不用词典里那家的代号。"""
    p = Pseudonymizer(Codebook(), Dictionary([("公司", ["云栈证券"])]), 1)
    parts = ["云栈那边怎么说？", "云栈科技有限公司来电。"]
    p.notice(parts)
    out = [p.apply(x) for x in parts]
    assert [back(p, x) for x in out] == [normalize(x) for x in parts], out


@pytest.mark.parametrize("known, second, text", [
    ([("公司", "Larchmont Ltd")], [("公司", "Arch")], "Larchmont Ltd 来信，Arch 说可以"),
    ([("公司", "Northgate")], [("公司", "Thga")], "Northgate 来信，Thga 说可以"),
    ([("机构", "Birch Side Dental")], [("公司", "Side")], "Birch Side Dental 改期，Side 说可以"),
    ([("公司", "太平和顺精密")], [("公司", "平和")], "太平和顺精密发货了，平和说可以"),
    ([("公司", "蓝石科技")], [("公司", "石科")], "蓝石科技发货了，石科说可以"),
    ([("公司", "Willowmere Bakery")], [("公司", "Bakery")], "Willowmere Bakery 送来了，对面的 Bakery 也送来了"),
    ([("人物", "周云栈"), ("公司", "云栈科技")], [("公司", "云栈")], "周云栈去了云栈科技，云栈说行"),
])
def test_a_short_name_seen_later_is_not_a_piece_of_a_long_one(known, second, text):
    """再看一遍列的短名字，只是一个长名字的一截：另编一个号。"""
    same_again(text, listed=known, second=second)


def test_a_short_name_seen_later_is_the_long_one_without_its_ending():
    out, p = sent("辰砂精密制造有限公司发货了，辰砂精密制造说行", listed=[("公司", "辰砂精密制造有限公司")], second=[("公司", "辰砂精密制造")])
    assert out == "<公司1>发货了,<公司1>说行"


@pytest.mark.parametrize("name, text, whole", [
    ("Lee Marsden", "Kim Lee 说周五交", "Kim Lee"),
    ("Lee Marsden", "KIM LEE 说周五交", "KIM LEE"),
    ("Lee Marsden", "I met Smith Lee at noon", "Smith Lee"),
    ("Lee Marsden", "Will Lee is my tutor", "Will Lee"),
    ("Lee Marsden", "Mr Lee 说周五交", "Lee"),
    ("Lee Marsden", "Dear Dr. Lee, thanks", "Lee"),
    ("Lee Marsden", "Lee-Ann Marsden 来了", "Lee-Ann Marsden"),
    ("Lee Marsden", "Lee Ann Marsden 来了", "Lee Ann Marsden"),
    ("Lee Marsden", "Sue-Lee 来了", "Sue-Lee"),
    ("Lee Marsden", "Lee McAllister 来了", "Lee McAllister"),
    ("Lee Marsden", "Lee de Souza 来了", "Lee de Souza"),
    ("Lee Marsden", "Lee Müller 来了", "Lee Müller"),
    ("Thornton Ellis", "Priya Thornton 来了", "Priya Thornton"),
    ("Priya Whitcombe", "Joanna Whitcombe 来了", "Joanna Whitcombe"),
    ("Angela Chen", "Angela Chen-Wu 来了", "Angela Chen-Wu"),
    ("李娜", "LINA CHEN 的预订", "LINA CHEN"),
    ("李娜", "Lina Chen 的预订", "Lina Chen"),
    ("李娜", "LINA 的预订", "LINA"),
])
def test_a_known_word_inside_someone_elses_name(name, text, whole):
    """认得的人单写的名、姓旁边还连着别的名字，或者前面是 Mr：另一个人，整个一个新代号。"""
    for kw in ({"entries": [("人物", [name])]}, {"listed": [("人物", name)]}):
        out, p = sent(text, **kw)
        assert back(p, out) == normalize(text) and whole in {c["value"] for c in p.book.codes}, (out, p.book.codes)


@pytest.mark.parametrize("text", ["Dear Lee, thanks", "Thanks Lee!", "Hiya Lee", "Ask Lee about it", "Meeting Lee at 3", "Will Lee come?", "Uncle Lee 来了", "In May Lee moved out",
                                  "Lee Monday 有空", "Lee-approved 的版本", "Lee 说周五交", "tell lee about it"])
def test_a_plain_word_next_to_his_name_is_not_a_name(text):
    out, p = sent(text, entries=[("人物", ["Lee Marsden"])], ordinary=True)
    assert out == normalize(re.sub("Lee|lee", "<人物1>", text)), out


@pytest.mark.parametrize("entries, listed, text, out", [
    ([("人物", ["张明月"]), ("公司", ["明月饼店"])], [], "张明月饼店开门了", "<公司1>开门了"),
    ([("公司", ["云栈科技"])], [("地址", "科技园南路")], "在云栈科技园南路上", "在<地址1>上"),
    ([("人物", ["Rowan Kestrel"])], [("公司", "Kestrel Bakery")], "Rowan Kestrel Bakery 开门了", "<公司1> 开门了"),
])
def test_two_names_that_share_letters_are_one_code(entries, listed, text, out):
    assert same_again(text, entries=entries, listed=listed) == out


SUR, GIVEN = "王李张陈周何林苏谢方", "晓月 思远 云栈 明 芳 安琪 子轩 静怡 远山 星野".split()
FIRST, LAST = "Priya Tom Zoe Angela Lee Kim Nadia Owen Rowan".split(), "Raman Okafor Chen Lee Holt Kim Brady Fenwick Kestrel".split()
ZH_NAMES, ZH_KINDS = "云栈 华汐 远山 蓝湾 思远 星野 青陶".split(), "科技有限公司 小学 诊所 物业 证券 汽配".split()
EN_NAMES, EN_KINDS = "Larkfield Kestrel Fenwick Rowan Northmere Arkwell".split(), "Ltd|Dental|Primary School|Hotel".split("|")
PLAIN = ["今天放假", "昨晚没睡好，所以迟到", "周五之前要交表", "the train was late again", "下雨了，带伞", "三点开会", "See you at noon"]


def test_random_names_come_back_to_the_letter():
    """词典里的人和单位、猜得出来的单位、它们的简称、别人的名字、平常的话，拼成一段，换成代号再换回：和原文一字不差（单写的名、简称只属于一个的，
    换回他的全名）；一个代号只有一个真名。"""
    rng = random.Random(24)
    for _ in range(700):
        people = [rng.choice(SUR) + rng.choice(GIVEN) for _ in range(2)] + [f"{rng.choice(FIRST)} {rng.choice(LAST)}" for _ in range(2)]
        units = [rng.choice(ZH_NAMES) + rng.choice(ZH_KINDS) for _ in range(2)] + [f"{rng.choice(EN_NAMES)} {rng.choice(EN_KINDS)}" for _ in range(2)]
        names = list(dict.fromkeys(people + units))
        entries = [("人物" if v in people else "公司", [v]) for v in rng.sample(names, rng.randint(1, 3))]
        known, bits, want, said = [v for _, vs in entries for v in vs], [], [], []
        short = lambda v: v.split(" ")[0] if " " in v else v[1:] if v in people else v[:2]          # noqa: E731,B023
        for v in rng.sample(names, 5):
            w = rng.choice([v, v, short(v)])
            before, after = rng.choice([("", "说好了"), ("找", "吃饭"), ("、", "，"), ("听 ", " 说的"), ("\n", "\n")])
            bits += [before + w + after, rng.choice(PLAIN) + rng.choice("。\n")]
            said.append(w)
            want += [normalize(before), w, normalize(after + bits[-1])]
        text, listed = "".join(bits), rng.sample(names, 2)
        whose = Counter(short(v) for v in {*known, *listed, *said} & set(names))
        full = {short(v): v for v in {*known, *listed, *said} & set(names) if whose[short(v)] == 1}
        want = [f"(?:{re.escape(w)}|{re.escape(full.get(w, w))})" for w in want]
        out, p = sent(text, entries=entries, listed=[("人物" if v in people else "公司", v) for v in listed], ordinary=True)
        assert re.fullmatch("".join(want), back(p, out)), (entries, text, out, back(p, out))
        assert not [v for v in known if key(v) in loose(out)], (entries, out)
        assert len({c["code"] for c in p.book.codes}) == len(p.book.codes) == len({c["value"] for c in p.book.codes}), p.book.codes


# ───────────── 一长串也马上有回话 ─────────────

@contextmanager
def within(seconds: float):
    """这么久没算完就报错。正则匹配时占着解释器，只有信号打得断。"""
    def ring(*_):
        raise AssertionError("算不完")
    old = signal.signal(signal.SIGALRM, ring)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


@pytest.mark.parametrize("piece", ["1.5~", "12年3月", "23.15~659年47 月-", "0 点 0  "])
def test_a_long_row_of_dates_and_amounts_is_read_once(piece):
    """二十来个小数、日期接成一行，末尾一个不认的字：一处有几种切法的，也不把每一种都试一遍（test_every_pattern.py 只管写成式子的）。"""
    with within(2):
        assert not _only_dates(piece * 400 + "鬱")
        assert _only_dates(piece * 400 + "3月")


@pytest.mark.parametrize("text", ["密码是," + "嗯" * 60 + "鬱,larch88", "密码," + "嗯啊啊" * 30 + "鬱 larch88", "职业技术" * 60, "明德" + "职业技术" * 60 + "鬱"])
def test_a_repeated_word_is_read_once(text):
    """连着几十个「嗯」，连着几十个「职业技术」：整个走一遍发出去以前的几步。"""
    with within(10):
        sent(text)


@pytest.mark.parametrize("piece, entries", [
    ("a@b.c ", ()), ("公司", ()), ("Acme Ltd ", ()), ("@larkhall ", ()), ("微信 larch_88 ", ()), ("启岚学校青藤诊所", [("公司", ["青藤诊所"])]), ("a@b.c 佟芷兮 ", [("人物", ["佟芷兮"])]),
    ("张明月饼店，", [("人物", ["张明月"]), ("公司", ["明月饼店"])]), ("Acme Ltd ann@larkhall.example 佟芷兮\n", [("人物", ["佟芷兮"]), ("公司", ["Acme Ltd"])])])
def test_the_same_thing_again_and_again_is_quick(piece, entries):
    """转来转去的一封长邮件、一页通讯录：同一个地址、单位、名字几千遍，不为每一处把整段从头看一遍。"""
    sent("青藤诊所")                                  # 分词的词典先装进来
    began = time.process_time()
    sent((piece * 16000)[:16000], entries=entries)
    assert time.process_time() - began < 2


def test_the_ones_nearby_are_the_ones_that_touch():
    """_near 给的就是从头到尾看一遍、搭着和挨着的那几段，次序也一样。"""
    rng = random.Random(3)
    for _ in range(300):
        spans = [(a, a + rng.randint(1, 12), i) for i, a in enumerate(rng.choices(range(60), k=rng.randint(0, 15)))]
        a = rng.randint(0, 60)
        b = a + rng.randint(0, 9)
        assert _near(spans)(a, b) == [s for s in spans if s[0] <= b and s[1] >= a]


@pytest.mark.parametrize("text, out", [("昨天去了启岚\n幼儿园接孩子", "昨天去了<机构1>接孩子"), ("Fernhill\n诊所打来电话", "<机构1>打来电话")])
def test_a_line_break_before_the_kind_of_place(text, out):
    """认字认出来的名字和「幼儿园」中间断了行：名字整个换掉，不露着头一个字。"""
    assert sent(text)[0] == out


@pytest.mark.parametrize("text", ["2026-12-20", "20261220", "3月5日 至 4月2日", "9点 30.5元", "9点30分钟", "2023-2024, 5 Mar 2024", "¥1,234.5", "1,234元~2万", "10:30 AM", "12.5%", "3个月"])
def test_dates_and_amounts_in_a_row(text):
    assert _only_dates(text)


@pytest.mark.parametrize("text", ["", "2026-12-201", "3万一", "5元旦", "20261220号码", "1.5.2", "12", "3月5日的", "保费 2680 元"])
def test_not_only_dates_and_amounts(text):
    assert not _only_dates(text)


def test_pinyin_syllables_in_a_row():
    assert _syllabled("xizhou") and _syllabled("zhuang" * 200) and not _syllabled("zhuang" * 200 + "k") and not _syllabled("k") and not _syllabled("didsbury")


# ── 词典里的人怎么拆 ──

@pytest.mark.parametrize("name, given, surname", [
    ("Inés Carballo", "Inés", "Carballo"), ("Łucja Brzezińska", "Łucja", "Brzezińska"), ("Bjørn Æskeland", "Bjørn", "Æskeland"), ("Renée Dufourc", "RENÉE", "DUFOURC"),
    ("Orla M. Keaveney", "Orla", "Keaveney"), ("Orla M Keaveney", "Orla", "Keaveney"), ("Orla J.P. Keaveney", "Orla", "Keaveney"), ("Trần Minh Khuê", "Khuê", "Trần"),
    ("Joana Beatriz Moura dos Santos Prado", "Joana", "Prado"), ("Pieter van der Heijden", "Pieter", "Heijden"), ("Yusuf bin Tarmizi", "Yusuf", "Tarmizi"),
    ("Damian 蔡", "Damian", "蔡先生"), ("Damian蔡", "Damian", "Mr Cai"), ("Damian 蔡景澄", "Damian", "蔡先生"), ("陆景澄", "景澄", "陆先生")])
def test_a_known_name_is_known_by_each_half(name, given, surname):
    """带音标的、有缩写的中间名、五六个词的、英文名加中文姓的：单写名是他，单写姓换成一个代号。"""
    entries = [("人物", [name])]
    for text in (f"{given} 说周五来", f"你问问{given}吧", f"Hi {given}, are you in?", f"谢谢。\n{given} x"):
        out, p = sent(text, entries=entries)
        assert "<人物1>" in out and given not in out and p.book.get("<人物1>")["value"] == name, (text, out)
    for text in (f"{surname} 也来", f"请转告{surname}"):
        out, p = sent(text, entries=entries)
        assert surname.split()[-1].removesuffix("先生") not in out and back(p, out) == normalize(text), (text, out)


@pytest.mark.parametrize("name, whole", [
    ("Orla M. Keaveney", "Orla Keaveney"), ("Joana Beatriz Moura dos Santos Prado", "Joana Beatriz"), ("Joana Beatriz Moura dos Santos Prado", "Joana Prado"),
    ("Inés Carballo", "Ines Carballo"), ("Łucja Brzezińska", "Lucja Brzezinska"), ("Bjørn Æskeland", "Bjorn Aeskeland"), ("Damian 蔡", "Damian Cai"), ("Trần Minh Khuê", "Khue Tran")])
def test_a_known_name_written_another_way(name, whole):
    """中间名省了、音标没写、姓写成拼音：还是他。"""
    out, p = sent(f"{whole} 说周五来", entries=[("人物", [name])])
    assert out == "<人物1> 说周五来" and p.book.get("<人物1>")["value"] == name


def test_the_small_words_in_a_name_are_not_names():
    """姓前面的 van、de、bin 单写不是名字；中间的名单写，不知道是谁，自己一个代号。"""
    out, _ = sent("la vie de Paris。den 和 bin 都是词", entries=[("人物", ["Pieter van der Heijden"]), ("人物", ["Yusuf bin Tarmizi"])])
    assert out == "la vie de Paris。den 和 bin 都是词"
    text = "Beatriz 也来"
    out, p = sent(text, entries=[("人物", ["Joana Beatriz Prado"])])
    assert out == "<姓名1> 也来" and back(p, out) == text


@pytest.mark.parametrize("name, text", [
    ("Hanna Böhm", "Dear Ms Böhm,"), ("Hanna Böhm", "Dr. Böhm 说可以"), ("Hanna Böhm", "Mr BÖHM 到了"), ("Iker Ibáñez", "Mr Ibáñez 到了"), ("Iker Ibáñez", "祝好\nI. Ibáñez"),
    ("Damian 蔡", "張總、蔡總和蔡总都来"), ("Hanna Böhm", "Ms Böhm and Mr Bohm"), ("Iker Ibáñez", "Mr Ibanez 和 Ms Ibáñez，Ibanez 也来")])
def test_a_surname_comes_back_as_it_was_written(name, text):
    """不知道是谁的姓：音标、繁简照原文换回；写法不一样的各一个代号。"""
    out, p = sent(text, entries=[("人物", [name])])
    assert "<姓名1>" in out and back(p, out) == normalize(text) and not re.search("[Bb][oö]hm|BÖHM|Ib[aá][nñ]ez|蔡", out), out


def test_a_known_surname_written_first_with_an_accent():
    out, p = sent("Böhm, Hanna 说周五来", entries=[("人物", ["Hanna Böhm"])])
    assert out == "<人物1> 说周五来"


@pytest.mark.parametrize("name, him, someone", [
    ("Mary-Ellen Fenwick", ("Mary", "Mary-Ellen", "Mary Ellen", "Mary Fenwick", "Hi Mary"), ("Ellen", "Fenwick", "Mr Fenwick")),
    ("Odette Marchand-Vasseur", ("Odette", "Odette Vasseur", "Odette Marchand"), ("Marchand", "Vasseur", "Marchand-Vasseur", "Mr Vasseur")),
    ("Anne-Sophie 蔡", ("Anne", "Anne-Sophie"), ("Sophie", "蔡总"))])
def test_half_of_a_name_with_a_hyphen(name, him, someone):
    """头一半的名是他；别的半截不知道是谁，自己一个代号。"""
    for text in him:
        out, p = sent(f"{text} 又催了", entries=[("人物", [name])])
        assert out.removeprefix("Hi ") == "<人物1> 又催了" and p.book.value("<人物1>") == name, (text, out)
    for text in someone:
        out, p = sent(f"{text} 又催了", entries=[("人物", [name])])
        assert out.removeprefix("Mr ") == "<姓名1> 又催了" and back(p, out) == f"{text} 又催了", (text, out)


def test_the_same_half_with_another_half_is_someone_else():
    text = "Mary-Beth 来了，Mary Ellen 没来，Hugo Marchand 也没来"
    out, p = sent(text, entries=[("人物", ["Mary-Ellen Fenwick"]), ("人物", ["Odette Marchand-Vasseur"])])
    assert not re.search("Mary|Marchand|Hugo", out) and len(codes_in([out])) == 3
    assert {p.book.value(c) for c in codes_in([out])} == {"Mary-Beth", "Mary-Ellen Fenwick", "Hugo Marchand"}


@pytest.mark.parametrize("glued, apart", [("Nadia老师", "Nadia 老师"), ("教练Nadia", "教练 Nadia"), ("Nadia阿姨", "Nadia 阿姨"), ("Nadia老板", "Nadia 老板"), ("Nadia姐", "Nadia 姐"),
                                          ("芷兮老师", "芷兮 老师"), ("Nadia老师（瑜伽课）", "Nadia 老师（瑜伽课）")])
def test_a_title_written_right_after_a_name_in_the_dictionary(glued, apart, tmp_path):
    """词典里称呼连着写、隔开写一样：单写名字是他。"""
    for row in (glued, apart):
        d = Dictionary.parse(f"## 人物\n- {row}\n", tmp_path)
        name = "芷兮" if "芷" in row else "Nadia"
        p = Pseudonymizer(Codebook(), d, 1)
        assert p.final_check(p.apply(f"{name}说好")) == "<人物1>说好" and p.book.value("<人物1>") == name


def test_a_title_written_right_after_a_name_he_told_it():
    """记住的事里写的「Nadia老师」：单写 Nadia 也是她。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1, memory=[("人物", "Nadia老师")])
    assert p.final_check(p.apply("Nadia 说好，Nadia老师也来")) == "<人物1> 说好,<人物1>老师也来"


@pytest.mark.parametrize("row, text", [("数学老师", "数学考了 95"), ("楼下阿姨", "楼下在装修"), ("房东阿姨", "房东说可以"), ("钢琴老师", "钢琴几点到"), ("Yoga老师", "周三的 yoga 取消了")])
def test_a_title_after_a_plain_word_in_the_dictionary(row, text, tmp_path):
    """称呼前面是平常的词：整个才是他，那个词单写不换。"""
    p = Pseudonymizer(Codebook(), Dictionary.parse(f"## 人物\n- {row}\n", tmp_path), 1)
    assert p.final_check(p.apply(f"{row}来了，{text}")) == f"<人物1>来了,{text}"


def test_someones_mother_is_not_that_child(tmp_path):
    """「芷兮妈妈」是另一个人：芷兮自己一个代号，两个人不会成一个。"""
    p = Pseudonymizer(Codebook(), Dictionary.parse("## 人物\n- 芷兮妈妈 | 何月琴\n", tmp_path), 1)
    out = p.final_check(p.apply("何月琴说芷兮病了，芷兮妈妈请假"))
    assert not re.search("何月琴|芷兮", out)
    values = [p.book.value(canonical) for canonical in re.findall("<人物[0-9]>", out)]
    assert values[0] == values[2] and values[1] == "芷兮" != values[0]


@pytest.mark.parametrize("listed", ["Tony 张总", "Tony张总", "Tony 张工", "张总 Tony", "Tony 王老师", "李阿姨 Tony", "Tony 欧阳老师", "Tony 欧阳总经理", "Tony 张", "Damian 蔡", "Amy 陈"])
def test_a_listed_english_name_with_a_chinese_surname_and_title(listed):
    """列的「Tony 张总」是一个人：单写 Tony 是他，单写张总不知道是谁。"""
    given, zh = re.search("[A-Za-z]+", listed)[0], re.search("[一-鿿]+", listed)[0]
    surname = "欧阳" if zh.startswith("欧阳") else zh[0]
    for kw in ("listed", "second"):
        out, p = sent(f"{given} 说好", **{kw: [("人物", listed)]})
        assert out == "<人物1> 说好" and given in p.book.value("<人物1>")
        text = f"{surname}总也说好，{listed} 都好"
        out, p = sent(text, **{kw: [("人物", listed)]})
        assert given not in out and surname not in out and key(back(p, out)) == key(text), out


def test_a_listed_english_name_beside_a_chinese_name():
    """「Tony 张明远」「Grace/王芳」列的是一个人的两个名字：哪个单写都是他，和平常的词同形的英文名也算。"""
    for listed in ("Tony 张明远", "Grace/王芳"):
        for one in re.findall("[A-Za-z]+|[一-鿿]+", listed):
            out, _ = sent(f"昨天 {one} 来过", listed=[("人物", listed)])
            assert out == "昨天 <人物1> 来过"


# ── 本机模型列了的号码、名字 ──

@pytest.mark.parametrize("text, number", [
    ("房东发来 sort code 30.54.71", "30.54.71"), ("合同号 2013-2041", "2013-2041"), ("分机号 2041", "2041"), ("分机 2041", "2041"), ("ext 2041 找我", "2041"), ("储物柜 2041 号", "2041"),
    ("门禁卡 1987", "1987"), ("订座码 2041", "2041"), ("参考号 61,302,118", "61,302,118"), ("Ref 16:21:09", "16:21:09"), ("order no. 2,041", "2,041"), ("编号 2023-10-06", "2023-10-06"),
    ("合同 2013-2041 找到了", "2013-2041"), ("订单 A7315 退款了", "订单 A7315"), ("快递 D4482", "快递 D4482"), ("会员 M2207", "会员 M2207"), ("座位 2041 靠窗", "座位 2041"),
    ("案件编号 2207.6613", "2207.6613"), ("客户编号 197.40", "197.40"), ("member number: 2,041", "2,041"), ("共 2,041 元，储物柜 2,041", "2,041")])
def test_a_listed_number_said_to_be_one_goes(text, number):
    """列了的号码，前面写明是什么号的：像日期、金额、年份也换。"""
    for kw in ("listed", "second"):
        out, p = sent(text, **{kw: [("号码", number)]})
        bare = re.sub(r"^[^0-9A-Z]+", "", number)
        assert re.search(r"<(?:号码|单号|银行账户)1>", out) and bare not in out.removeprefix("共 2,041 元") and back(p, out) == normalize(text), out


@pytest.mark.parametrize("text, number", [
    ("到期日 2026-11-08", "2026-11-08"), ("金额 197.40", "197.40"), ("共 2,041 元", "2,041"), ("£197.40 已付", "£197.40"), ("16:20 开会", "16:20"), ("订单 197.40 元", "197.40"),
    ("快递 16:20 到", "16:20"), ("快递 16:20-18:00 送到", "16:20-18:00"), ("会员 2026-11-08 到期", "2026-11-08"), ("会员 2,041 人", "2,041"), ("版本号 3.17", "3.17"), ("version no. 3.17", "3.17"),
    ("挂号 16:20", "16:20"), ("3 号 16:20", "16:20"), ("2041 年再说", "2041"), ("3月8日16:20 见", "3月8日16:20"), ("单号 2207.50 元", "2207.50")])
def test_a_listed_date_or_amount_said_to_be_one_stays(text, number):
    for kw in ("listed", "second"):
        out, _ = sent(text, **{kw: [("号码", number)]})
        assert out == normalize(text)


@pytest.mark.parametrize("said", """| 泳池柜 | N | 靠窗 |/| 借书证 | N |/"badge_no": "N"/{"cupboard":N}/<td>N</td>/借书证号变成 N/借书证号现在是 N 了/借书证号应该是 N/借书证号从 N 换了/借书证号（N）/总机转 N/拨 N 转前台/打 N 分机/泳池柜在 N/N 号箱/N 室/N 房漏水/N 门口见/N 门
badge no. is N/BADGE=N/badge -> N/my number's N/the cupboard is N/cupboard in N/in room N/text from N/type in N at the gate/buzz N/quote N/ending in N/N is my badge/N opens it/N/手环 N/叫到 N 了吗/N 旁边那个/N 的钥匙/报 N 就行/住 N
预约 N/附近 N 那个/签收 N/理赔 N/请转 N/N 张先生来取/N 包裹到了/N 本人来取/N 只能他开/N 升级了/N 位置在里面/N 周三来取/付 N 号的钱/market N/decoder N/借书证 2040、N/table N/locker N W/座位 N G""".replace("\\n", "/").split("/"))
def test_a_number_the_model_listed_goes_unless_it_is_plainly_something_else(said):
    """模型列成号码的，像年份、像没单位的金额：这一处认不出是年份、数量、金额的，都换。"""
    for number in ("2041", "1987", "3,026,519", "5827", "837"):
        for kw in ("listed", "second"):
            out, p = sent(said.replace("N", number, 1), **{kw: [("号码", number)]})
            assert number not in out and back(p, out) == normalize(said.replace("N", number, 1)), out


@pytest.mark.parametrize("text, number", [(said.replace("N", number, 1), number) for number, rows in {
    "2041": """N 年春天/N 届校友/N 级学生/N 学年/since N/in N/In N we moved/by N/until N/from N onwards/as of N/before N/class of N/3 March N/spring N/founded in N/N season/12\\N/| 年份 | N |/"year": N/N 个人/N 人参加/N 条记录/N 张照片/N 次下载
N 步/N 元/N 块钱/N dollars/N users/N messages/共 N/大概 N/超过 N/£N/付了 N/房租 N/| 金额 | N |/"price": "N"/total: N/it cost me N/the price is N/over N/型号 N/version N""",
    "3,026,519": "N 次播放/N 元/N views/约 N 人/total N/共 N", "2026-12-31": """N 那天/合同 N 到期/by N/"date": "N"/| N | 晴 |/发票 N 开的""", "14:22": "N 的火车/会员 N 签到/| N | 到家 |/gate closes at N",
    "837": "N grams/N 分以上/还剩 N/涨到 N 了/N 米障碍", "197.40": "N 元一张/体温 N/N 公里/paid N/平均 N"}.items() for said in rows.replace("\n", "/").split("/")])
def test_a_listed_year_or_amount_plainly_one_stays(text, number):
    text = text.replace("\\", "/")
    for kw in ("listed", "second"):
        out, _ = sent(text, **{kw: [("号码", number)]})
        assert out == normalize(text)


@pytest.mark.parametrize("text, number", [("The gate number is 18:05", "18:05"), ("the badge number should be 18:05", "18:05"), ("借书证号改成了 18:05", "18:05"), ("编号现在是 2026-12-31", "2026-12-31"),
                                          ('"badge_no": "18:05"', "18:05"), ("the reference was 2026-12-31", "2026-12-31")])
def test_a_listed_date_said_to_be_a_number_goes(text, number):
    for kw in ("listed", "second"):
        out, p = sent(text, **{kw: [("号码", number)]})
        assert number not in out and back(p, out) == normalize(text), out


@pytest.mark.parametrize("text", ["取票号 351,806", "学号 2014.7731", "案件编号 2207.6613", "单号 351,806 查一下"])
def test_a_number_is_never_cut_in_half(text):
    """没人列：小数点、千分号后面的一截和前面的是一个号。"""
    out, p = sent(text)
    assert re.search(r"<(?:号码|单号)1>", out) and not re.search("[0-9]", CODE_RE.sub("", out)) and back(p, out) == text


@pytest.mark.parametrize("first, then", [("参考号 61,302,118", "61,302,118 查到了吗"), ("储物柜 2041", "2041 的钥匙在我这"), ("客户编号 197.40", "报 197.40 就行")])
def test_a_number_once_known_goes_everywhere(first, then):
    """有代号了的号码，别处没写是什么号也换：同一段里、下一段里；写着是金额、年份的留着。"""
    number = re.search("[0-9][0-9.,]*", first)[0]
    out, p = sent(f"{first}，{then}", listed=[("号码", number)])
    assert number not in out and back(p, out) == normalize(f"{first}，{then}")
    later = Pseudonymizer(p.book, Dictionary(), 2)
    assert number not in later.final_check(later.apply(then))
    for text in (f"共 {number} 元", f"金额 {number}", f"付了 {number}"):
        assert later.final_check(later.apply(text)) == text


def test_two_amounts_need_something_between_them():
    assert _only_dates("30.54 71.20") and not _only_dates("30.54.71") and _only_dates("3月8日16:20")


def test_a_number_he_wrote_under_keep_stays():
    out, _ = sent("分机 2041", listed=[("号码", "2041")], keep=["2041"])
    assert out == "分机 2041"


@pytest.mark.parametrize("text, item, left", [
    ("桐野科技滨江分部说好", ("公司", "{}滨江分部"), "滨江分部"), ("Cordelia 何月琴一起来", ("人物", "Cordelia {}"), "Cordelia"), ("何月琴-rhx 上线了", ("账号", "{}-rhx"), "rhx"),
    ("何月琴和佟芷兮去了", ("人物", "{}和佟芷兮"), "佟芷兮")])
def test_a_name_listed_with_a_code_in_it(text, item, left):
    """再看一遍列的名字里夹着代号：露着的那一截也换。"""
    entries = [("人物", ["何月琴"]), ("公司", ["桐野科技"])]
    known, _ = sent(text, entries=entries)
    code = CODE_RE.search(known)[0]
    out, p = sent(text, entries=entries, second=[(item[0], item[1].format(code))])
    assert left in known and left not in out and code in out and back(p, out) == text, out


@pytest.mark.parametrize("text, listed", [("何月琴老师来了", "{}老师"), ("何月琴的妈妈来了", "{}的妈妈"), ("何月琴的会议室", "{}的会议室"), ("何月琴，Hi", "{},Hi")])
def test_plain_words_beside_a_code_stay(text, listed):
    out, _ = sent(text, entries=[("人物", ["何月琴"])], second=[("人物", listed.format("<人物1>"))])
    assert out == normalize(text).replace("何月琴", "<人物1>")


def test_names_with_a_code_in_them_are_taken_from_the_answer():
    """再看一遍的回答：列的名字里夹着代号的也收，光是代号的不收。"""
    ans = {"names": [{"text": "<公司1>滨江分部", "type": "公司"}, {"text": "<公司1>", "type": "公司"}, {"text": "<公司1>江北分部", "type": "公司"}]}
    found, dropped = gateway.check_scan(ans, "<公司1>滨江分部说好")
    assert [x["text"] for x in found] == ["<公司1>滨江分部"] and len(dropped) == 2


# ── 真要发的那一刻再查一遍（gateway.rechecked）：那时本机模型问不了 ──

def rechecked(sent_text: str, entries=(), asked=(), said=(), book: Codebook | None = None) -> str:
    p = Pseudonymizer(book or Codebook(), Dictionary([(cat, list(vs)) for cat, vs in entries]), 1)
    return gateway.rechecked(p, [{"role": "system", "content": "Will"}, {"role": "user", "content": sent_text}], [], said, asked)[1]["content"]


@pytest.mark.parametrize("text, name, out", [
    ("Baker 说周五来，the baker shop", "Baker", "<人物1> 说周五来,the <人物1> shop"), ("问一下 Forrest Piper，piper 不在", "Forrest Piper", "问一下 <人物1>,<姓名1> 不在"),
    ("Dear Ms Potter,", "Nadia Potter", "Dear Ms <姓名1>,"), ("Will 也来，it will do", "Will Harding", "<人物1> 也来,it <人物1> do")])
def test_a_name_that_is_a_word_added_after_masking_goes(text, name, out):
    """换的时候词典里还没有、没问过本机模型的：真要发的时候一律当人名换。"""
    assert rechecked(text, entries=[("人物", [name])]) == out


def test_a_word_asked_when_masking_stays_as_it_was_judged():
    """换的时候问过、说是平常的词的留着；是认得的人的名字、又写得像名字的换。"""
    text = "Grace period 到周五，it will do，Grace 说好"
    assert rechecked("it will do, a grace period", asked=["will", "grace"]) == "it will do, a grace period"
    assert rechecked("it will do, a grace period", entries=[("人物", ["Grace"])], asked=["will", "grace"]) == "it will do, a grace period"
    out = rechecked(text, entries=[("人物", ["Grace"])], asked=["Grace", "will"])
    assert out.endswith("it will do,<人物1> 说好")
    assert "may" not in rechecked("it may do", asked=["will"])


def test_a_password_named_in_one_message_goes_from_all():
    """要发的几条、他说过的话里有一处写明是密码：每一条里都删。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 2)
    messages = [{"role": "user", "content": "输 pear5521 就行"}, {"role": "assistant", "content": "好"}, {"role": "user", "content": "车库的密码是 pear5521，阁楼用 fig8830"}]
    out = gateway.rechecked(p, messages, [], ["阁楼密码：fig8830"], [])
    assert not re.search("pear5521|fig8830", str(out)) and out[0]["content"] == f"输 {SECRET} 就行"


# ── 换回：网址、标签到哪儿为止 ──

@pytest.mark.parametrize("text, out", [
    ("见 https://a.example.com/x，<人物1> 说好", "见 https://a.example.com/x， 佟芷兮 说好"), ("（https://a.example.com/x）<人物1>来了", "（https://a.example.com/x） 佟芷兮来了"),
    ("https://a.example.com/x。<人物1>来了", "https://a.example.com/x。 佟芷兮来了"), ("https://a.example.com/x：找<人物1>和<人物1>", "https://a.example.com/x：找 佟芷兮和佟芷兮"),
    ("[x](https://a.example.com/x)，<人物1>来了", "[x](https://a.example.com/x)， 佟芷兮来了"), ("](https://a.example.com/x)<人物1>", "](https://a.example.com/x) 佟芷兮"), ("[x](说明)<人物1>", "[x](说明)佟芷兮"),
    ("https://a.example.com/x](说明)<人物1>", "https://a.example.com/x](说明) 佟芷兮"),
    ("https://a.example.com/x 好，<人物1>来了", "https://a.example.com/x 好，佟芷兮来了"), ("a<b，<人物1> 说好", "a<b，佟芷兮 说好"), ("a<b时<人物1> 说好", "a<b时佟芷兮 说好"),
    ("https://a.example.com/x<b：<人物1>", "https://a.example.com/x<b： 佟芷兮"), ("https://a.example.com/x<b><人物1>", "https://a.example.com/x<b> 佟芷兮"),
    ("<!https://a.example.com/x><人物1>", "<!https://a.example.com/x> 佟芷兮"), ("<b ：https://a.example.com/x><人物1>", "<b ：https://a.example.com/x> 佟芷兮"), ("<https://a.example.com/x><人物1>", "<https://a.example.com/x>佟芷兮"),
    ("https://a.example.com/x?n=<人物1>，<人物1>来了", "https://a.example.com/x?n=<人物1>， 佟芷兮来了"),
    ("<网址1>/<人物1>", "https://b.example.net/y/<人物1>"), ("<网址1>?n=<人物1>", "https://b.example.net/y?n=<人物1>"), ("<网址1>#<人物1><人物1>", "https://b.example.net/y#<人物1><人物1>"),
    ("<网址1>，<人物1>来了", "https://b.example.net/y，佟芷兮来了"), ("<网址1>,<人物1>（<人物1>）", "https://b.example.net/y,佟芷兮（佟芷兮）"), ("<网址1> 和 a/<人物1>", "https://b.example.net/y 和 a/佟芷兮"),
    ("https://a.example.com/路径<人物1>", None), ("<a href=\"https://a.example.com/，<人物1>\">", None), ("[x](https://a.example.com/，<人物1>)", None),
    ("<https://a.example.com/，<人物1>>", None), ("<img src=x，<人物1>>", None), ("https://a.example.com/x,<人物1>", None)])
def test_where_a_link_ends_when_names_come_back(text, out):
    """中文标点以后不是网址了（App 的链接到空白才完，换回的名字前面加一个空格），「a<b」后面跟着中文不是标签；真在链接里的、接在换回的网址后面拼成
    一条网址的不换。怎么切块收都一样。"""
    book = Codebook([{"code": "<人物1>", "category": "人物", "value": "佟芷兮", "turn": 1}, {"code": "<网址1>", "category": "网址", "value": "https://b.example.net/y", "turn": 1}])
    for size in (1, 3, len(text)):
        r = Restorer(book, {"<人物1>", "<网址1>"})
        assert "".join(r.feed(text[i:i + size]) for i in range(0, len(text), size)) + r.flush() == (out or text)


# ── 光是字母的密码，换个说法说的 ──

SAID_PASSWORDS = """changed the passcode to X|I set my wifi password to X|reset the door code to X yesterday|we switched the gate code over to X|updating the password to X tonight|set the password as X|let's make the new password X
the password was changed from X|we changed the password from X to another one|X is the password|X is my wifi password|X was the old password|X's the password|X is the password for the wifi|X will be the new password|so X is the passcode then
X is Nora's password|please use X as the password|use X as your passcode|I use X for my wifi password|log in with X as the password|we went with X as the password|X is what I use as password|X, that's the password|type X when it asks for the password
enter X as the pin|just put X in as the password|made X the password|is X still the wifi password|X – wifi password|New password X|pw X|the password's X|the password's still X|wifi password X, second floor|My password X.|passcode X, thanks|door code X (front)
my old password X stopped working|user lee pw X|the password for the wifi is X|the password we use is X|The password on the back door is still X|password stays X|the password begins with X|the password hasn't changed, X|same password as last time, X
password's the same as before - X|password, X|the password, which is X, is old|用 X 当密码|X 是密码|密码跟上次一样，X|密码没变，X|密码没有变，用 X|密码不用改，X 就行|密码跟以前一样，还是 X|密码换了，X|家里 wifi 的密码我改了，X|密码嘛，X|拿 X 来当密码
把 X 设成密码|把 X 设为 wifi 密码|设 X 为密码|X 设成新密码了|X 就是密码|X 是我家 wifi 的密码|X 是他给我的密码|X 是我昨天改的密码|X 当 wifi 密码|用X做密码|我用 X 做的密码|以后 X 就当密码吧|X 这个密码|X，这是密码|X（wifi 密码）|X 是不是密码|X 不是密码了
密码框里输 X|密码框填 X|输入 X 就是密码|pw 跟上次一样，X|password 和之前一样，X|用 X 当 password
fern / X 是登录的账号密码|X 是他登录用的用户名和密码|password changed from X to something else|wifi password reset from X to a new one|密码从 X 改成别的了|wifi 密码已经从 X 换掉了|log in with X (that's the password)|try X (it's the wifi password)
it's X for the wifi password|it is X for the back door code|**密码**：`X`|- **wifi 密码**：X|**Password:** `X`|**密码：**X|__密码__：X""".replace("\n", "|").split("|")


@pytest.mark.parametrize("said", SAID_PASSWORDS)
def test_a_password_of_letters_goes_however_it_is_said(said):
    """光是字母、不是平常的词的：怎么说是密码都删，别处再出现也删。"""
    for word in ("marrowfell", "Quenbridge", "OSTERLEIGH"):
        p = Pseudonymizer(Codebook(), Dictionary(), 1)
        first, then = p.apply(said.replace("X", word)), p.apply(f"然后试试 {word} 行不行")
        assert word.lower() not in first.lower() and SECRET in first and (word.lower() not in then.lower()), (first, then)


@pytest.mark.parametrize("text", """changed the password to something longer|reset the password to continue|reset the password to troubleshoot the sync|password autofill 怎么关|password manager 哪个好|does password autofill work|password hashing 用什么算法|password vault 是什么
password keychain 里有没有|password policy 太严了|password leaked|password unchanged, thanks|set the password to expire in 30 days|Can you send me the password, Priya?|Thanks for the password, Priya.|I forgot the password, Priya can help|Priya has the password
Priya is the one with the password|Priya is the password admin|ask Priya about the wifi password|Larkfield is our password provider|the password for the Larkfield wifi is on the fridge|I changed the password at Larkfield yesterday|use Larkfield to reset the password
use Larkfield for passwords|set the password as Priya asked|the password that Priya chose is weak|the password Larkfield uses is weak|Priya, is the password still valid?|Hi Priya, the password works now|the password hasn't changed, Priya says so|the pin number Priya gave me
pin Larkfield on the map|Priya 是管密码的|Priya 是问密码的|Priya 是用密码登录的|Priya 改了密码|Priya 换密码了|Priya 用密码登录|Priya 做了密码重置|Priya 为了密码吵了一架|Priya 说密码改了|用 Priya 的密码登录|用 Larkfield 存密码|Larkfield 做密码管理|Larkfield 是需要密码的网站
Larkfield 改密码的页面|密码多少，Priya？|密码是什么，Priya|密码改了，Priya 说的|密码改了，Larkfield 那边也改了|密码一样，Priya 也能进|密码没变，Priya 可以登|把 Larkfield 改成新域名，密码不变|绕口令 8.6%，吵的 16%
Priya 是管账号密码的|fern / Priya 是一起来的，密码再说|password changed from the default|password changed from my phone|it's Priya for the password reset|passwords changed from Larkfield to Vaultwarden last year|it's Priya who has the password|talk to Priya (that's the password admin)|**Password** section by Priya""".replace("\n", "|").split("|"))
def test_words_beside_a_password_that_are_not_one_stay(text):
    out, _ = sent(text)
    assert SECRET not in out, out


def test_a_password_under_a_bold_label_is_remembered():
    """名称外面包着 Markdown 的星号：记的是值自己，不带星号、冒号。"""
    for said in ("**密码**：`hq72kdw`", "- **wifi 密码**：hq72kdw", "**Password:** hq72kdw"):
        p = Pseudonymizer(Codebook(), Dictionary(), 1)
        assert "hq72kdw" not in p.apply(said) and "hq72kdw" not in p.apply("昨天说的 hq72kdw 还能用吗"), said


@pytest.mark.parametrize("text, item, out", [
    ("寄到 Flat 3\n27 Harrowgate Lane", ("地址", "27 Harrowgate Lane"), "寄到 <地址1>"), ("Unit 8,\n27 Harrowgate Lane 收", ("地址", "27 Harrowgate Lane"), "<地址1> 收"), ("Room 6\n芦汀路 52 号", ("地址", "芦汀路 52 号"), "<地址1>"),
    ("选 plan C\n6318", ("号码", "6318"), "选 plan C\n<号码1>"), ("LX -\n0271", ("号码", "0271"), "LX -\n<号码1>"), ("LX - 0271", ("号码", "0271"), "<号码1>")])
def test_a_line_break_before_a_code_comes_back(text, item, out):
    """门牌、字母在上一行的末尾：换回来换行还在（「Flat 3\\n27 …」不是「Flat 327 …」）。"""
    for kw in ("listed", "second"):
        got, p = sent(text, **{kw: [item]})
        assert re.sub("[0-9]+>", "1>", got) == out and back(p, got) == text
