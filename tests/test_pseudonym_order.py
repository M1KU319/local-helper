"""换代号的先后次序（pseudonym.py 开头写的那几条）：知道是隐私的，任何放行的规则都压不过；放行只认整个对得上；像号码的先当号码；
两个不同的人、不同的号永远不是同一个代号，换回来的就是发出去的那一个；密码删掉。不连数据库、不调模型。名字、号码、密码全是编的。

每一句都走发出去以前的全部几步（sent），本机模型列了什么、说哪个词是平常的词由测试给。"""

from __future__ import annotations

import random
import re

import pytest

from local_helper import gateway
from local_helper.pseudonym import (CODE_RE, PASSWORD, SECRET, Codebook, Dictionary, Pseudonymizer, Restorer, _aliases, codes_in, key, normalize)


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


@pytest.mark.parametrize("text, out", [("我在房间 B-1204", "我在房间 <地址1>"), ("门牌 B-1204", "门牌 <地址1>"), ("B-1204 室", "<地址1> 室"), ("room B-1204", "room <地址1>")])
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


def test_the_last_look_asks_for_passwords():
    assert PASSWORD in gateway.SCAN and PASSWORD in gateway.SCAN_TYPES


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
    ("[<人物1>的主页](https://evil.example/)", "[王芳的主页](https://evil.example/)"), ("[看](https://evil.example/x)<人物1>说好", "[看](https://evil.example/x)王芳说好"),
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
