"""秘书网关的换代号、最后一查、换回（pseudonym.py）：不连数据库、不调模型。名字、号码、密钥全是编的。"""

from __future__ import annotations

import pytest

from local_helper.gateway import COPY_CHARS, copied
from local_helper.pseudonym import (SECRET, Codebook, Dictionary, DictionaryError, Pseudonymizer, Restorer, codes_in, fold,
                                    is_random, key, normalize, pinyin_forms, write_candidates)

D = Dictionary([("你", ["李明", "limingzhou"]), ("人物", ["张三", "小张"]), ("公司", ["盈科资本"]),
                ("家人", ["李小红"]), ("人物", ["欧阳娜娜"]), ("人物", ["张乐"]), ("电话", ["07700 900123"])],
               keep=["平安银行", "GitHub"], pending=["蓝鲸计划"])


def code(text: str, entities=(("人物", "张三"),), dictionary: Dictionary | None = None, seen=(), others=()) -> str:
    """新的对照表（从 1 编号）：apply 再 final_check，和 gateway.py 一样。"""
    p = Pseudonymizer(Codebook(), dictionary or Dictionary(), 1, list(entities), list(seen))
    return p.final_check(p.apply(text), list(others))


# ───────────── 规范化、折叠 ─────────────

def test_normalize_and_fold():
    assert normalize("１３８＠ＡＢＣ\u200b，") == "138@ABC,"            # 全角变半角，零宽字符去掉
    assert key("張三") == key("张三") == "张三"                           # 繁转简
    assert key("Zhāng-San") == key("zhang san") == "zhangsan"          # 声调、大小写、分隔符
    assert key("İstanbul") == "istanbul"
    f, idx = fold("A b·C")
    assert (f, idx) == ("abc", [0, 2, 4])


# ───────────── 每一类都换掉 ─────────────

@pytest.mark.parametrize("text, out", [
    # 名字和号码夹在中文里
    ("昨天张三说电话13812345678吧", "昨天<人物1>说电话<电话1>吧"),
    ("号码138 1234 5678、+86 138-1234-5678", "号码<电话1>、<电话1>"),          # 同一个号码两种写法：同一个代号
    ("英国07700 900123，打+44 7700 900123或020 7946 0018", "英国<电话1>,打<电话1>或<电话2>"),
    # 电话的各种写法
    ("电话１３９００００１１１１吧", "电话<电话1>吧"),
    ("电话139.0000.1111吧", "电话<电话1>吧"),
    ("电话139/0000/1111", "电话<电话1>"),
    ("电话一三九零零零零一一一一", "电话<电话1>"),
    ("号码8613900001111", "号码<电话1>"),
    ("号码0086 139 0000 1111", "号码<电话1>"),
    ("号码(+86) 139 0000 1111", "号码<电话1>"),
    ("座机021 12345678", "座机<电话1>"),
    ("座机(021)12345678转801", "座机<电话1>"),
    ("电话+44 (0)20 7946 0018", "电话<电话1>"),
    ("美国+1 (415) 555-0100吧", "美国<电话1>吧"),
    ("电话(415) 555-0100 或 415-555-0100", "电话<电话1> 或 <电话1>"),
    ("电话1 3 9 0 0 0 0 1 1 1 1", "电话<号码1>"),                               # 认不出是电话的长数字：号码
    ("香港电话 9123 4567", "香港电话 <号码1>"),
    # 邮箱
    ("邮箱me.li+x@example.co.uk吧", "邮箱<邮箱1>吧"),
    ("邮箱zhangsi＠example.com", "邮箱<邮箱1>"),
    ("邮箱 zhangsi at example dot com", "邮箱 <邮箱1>"),
    ("邮箱 zhangsi[at]example.com", "邮箱 <邮箱1>"),
    ("邮箱 张四@example.com", "邮箱 <邮箱1>"),
    ("发给 zhangsi@localhost", "发给 <邮箱1>"),
    # 证件
    ("身份证11010519491231002X，", "身份证<证件1>,"),
    ("身份证 110105 19491231 002X", "身份证 <证件1>"),
    ("身份证１１０１０５１９４９１２３１００２Ｘ", "身份证<证件1>"),
    ("身份证110105194912310021", "身份证<证件1>"),                               # 校验位不对也换
    ("身份证110105491231002", "身份证<证件1>"),                                  # 15 位
    ("护照 E12345678", "护照 <证件1>"),
    ("香港身份证 A123456(7)", "香港身份证 <证件1>"),
    ("回乡证 H12345678", "回乡证 <证件1>"),
    ("NI number AB 12 34 56 C", "NI number <证件1>"),
    # 银行
    ("卡号4111 1111 1111 1111。卡号4111111111111111", "卡号<银行卡1>。卡号<银行卡1>"),
    ("卡号6222 0212 3456 7890 120", "卡号<号码1>"),                              # 不过 Luhn：照样换，记成号码
    ("IBAN GB82 WEST 1234 5698 7654 32", "IBAN <银行账户1>"),
    ("sort code 12-34-56 account 12345678", "sort code <银行账户1> account <号码1>"),
    # 车牌、邮编、地址
    ("车牌京A12345、沪A·D12345", "车牌<车牌1>、<车牌2>"),
    ("车牌 AB12 CDE", "车牌 <车牌1>"),
    ("邮编 SW1A 2AA", "邮编 <邮编1>"),
    ("住在朝阳区建国路88号3单元502室", "住在<地址1>"),
    ("我家在建国路 88 号", "我家在<地址1>"),
    ("在 3 号楼 2 单元 501", "在 <地址1>"),
    ("寄往杭州市钱塘区金沙湖畔花园7幢2单元1101", "寄往杭州市<地址1>"),        # 小区名、区连着楼号一起换
    ("寄往杭州西湖区文三路，已签收", "寄往杭州<地点1>,已签收"),               # 没有门牌：区连着路名
    ("在杭州钱塘区金沙湖畔花园", "在杭州<地点1>"),
    ("住在杭州市滨江区，在西湖区上班", "住在杭州市<地点1>,在西湖区上班"),      # 单独的区：前面是「市」才换
    ("这个小区门口的路在修，社区花园开了", "这个小区门口的路在修,社区花园开了"),
    ("lives at 221B Baker Street.", "lives at <地址1>"),
    # 单号、账号
    ("顺丰单号SF1234567890123，订单号 2024120812345678", "顺丰单号<编号1>,订单号 <号码1>"),
    ("UUID 550e8400-e29b-41d4-a716-446655440000", "UUID <编号1>"),
    ("微信号：zhangsi_88，QQ：123456789", "微信号:<账号2>,QQ:<账号1>"),
    ("推特 @zhangsi88", "推特 <账号1>"),
    ("li@Lis-Mac-mini ~ % ls", "<账号1> ~ % ls"),
    # 网址
    ("看https://github.com/someone/repo?tab=1。", "看https://github.com/<网址1>。"),
    ("看 github.com/zhangsi/private-repo", "看 github.com/<网址1>"),
    ("Chrome 地址栏：docs.google.com/document/d/1AbCdEfGhIjKlMn0123456789/edit", "Chrome 地址栏:docs.google.com/<网址1>"),
    ("博客 https://zhangsi.github.io/blog/1", "博客 <网址1>"),                    # 主机不是常见公共站点：整个换掉
    ("看 www.zhangsi.com/about 和 zhangsi.com", "看 <网址1> 和 <网址2>"),
    ("内网 https://intranet.yingke-capital.com/hr/payroll", "内网 <网址1>"),
    ("模型在http://192.168.1.169:8080/v1上", "模型在<网址1>上"),
    ("https://zhangsi:hunter2@example.com/x", "<网址1>"),
    ("mysql://root:Secr3tPw@10.0.0.5:3306/app", "<网址1>"),
    ("连192.168.1.171和10.0.0.2:8080", "连<IP1>和<IP2>"),
    # 路径、设备
    ("文件在/Users/li/Desktop/a.txt", "文件在~/Desktop/a.txt"),
    ("/Users/张四/Desktop/a.txt", "~/Desktop/a.txt"),
    ("C:\\Users\\Zhang Si\\Desktop", "~\\Desktop"),
    ("/Volumes/张四的硬盘/照片", "/Volumes/<路径1>/照片"),
    ("用Mingzhou's MacBook Pro和mac-mini.local、DESKTOP-AB12CDE", "用<设备1>和<设备2>、<设备3>"),
    ("主机 Zhangsis-MacBook-Pro", "主机 <设备1>"),
    ("张四的iPhone", "<设备1>"),
    # 密钥、密码、令牌：删掉
    ("key是sk-abcdefghijklmnopqrstuvwxyz123456吧", f"key是{SECRET}吧"),
    ("令牌lh_abcdefghijklmnopqrstuvwxyz0123456789ABC", f"令牌{SECRET}"),
    ("密码：hunter2，", f"密码:{SECRET},"),
    ("密码是：hunter2", f"密码是:{SECRET}"),
    ("密码为 hunter2", f"密码为 {SECRET}"),
    ("密码 hunter2", f"密码 {SECRET}"),
    ("password=hunter2 下一行", f"password={SECRET} 下一行"),
    ('{"password": "hunter2", "api_key": "abc123xyz"}', f'{{"password": "{SECRET}", "api_key": "{SECRET}"}}'),
    ("Password: correct horse battery staple", f"Password: {SECRET}"),
    ("Authorization: Bearer abcdefghijklmnopqrstuvwxyz", f"Authorization: Bearer {SECRET}"),
    ("Authorization: Basic dXNlcjpodW50ZXIy", f"Authorization: Basic {SECRET}"),
    ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop", SECRET),
    ("-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----", SECRET),
    ("-----BEGIN PGP PRIVATE KEY BLOCK-----\nlQOYBF0abc\n-----END PGP PRIVATE KEY BLOCK-----", SECRET),
    ("-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n\n下一段", f"{SECRET}\n\n下一段"),   # 没有结尾
    ("key sk-abcdefghij klmnopqrstuvwxyz0123", f"key {SECRET}"),                 # 拆成两段
    ("AIzaSyA1b2C3d4E5f6G7h8\nI9j0K1l2M3n4O5p6Q7r", SECRET),
    ("谷歌AIza" + "A1b2C3d4E5" * 3 + "xyz12", f"谷歌{SECRET}"),
    ("ghp_" + "a1" * 18, SECRET),
    ("gsk_abcdefghijklmnopqrstuvwxyz0123456789ABCD", SECRET),
    ("LTAI5tAbCdEfGhIjKlMnOpQr", SECRET),
    ("123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw", SECRET),
    ("令牌 Xq7Rb2Lm9Tz4Kw8Pv3Ny6Hc1Jd5Fg0Sa 别发", f"令牌 {SECRET} 别发"),       # 没有前缀的高熵串
])
def test_each_kind_is_replaced(text, out):
    assert code(text) == out


@pytest.mark.parametrize("text", [
    "日期2026-12-08 2026-12-09、08 1234、13:45:00、2020-2026、05/03/1990",   # 日期、时间
    "生日1990年3月5日",                                                     # 生日这类日期不处理
    "¥1,234,567.89、共 12345678 元、1,234,567",                             # 金额
    "版本 1.2.3.4、v2.10.3",                                               # 版本号
    "github.com/ 和 https://github.com/",
    "/usr/local/bin",
    "我的iPhone、My iPhone",
    "task-abcdefghijklmnopqrstuvwxyz、sk-short、max_tokens: 1024",
    "@property、@types/node、a@",
    "qwen4-35b-a3b-ud-iq3_xxs 和 text-embedding-3-small、gemini-4-carbon",  # 型号
    "getUserProfileById2024Handler、CA938 航班、2560×1440、x86_64、123456",    # 代码里的名字、航班、分辨率、6 位以下
    "main.py、README.md、logger.info、self.app",                             # 像网址的文件名、属性名
])
def test_lookalikes_are_left_alone(text):
    assert code(text) == normalize(text)


def test_long_numbers_and_ids_fall_back():
    """兜底：7 位以上的数字、数字多的混合编号都换掉；日期、金额、版本号不换。"""
    assert code("订单 1765238400000，第 2 页") == "订单 <号码1>,第 2 页"
    assert code("快递 YT1234567890 和 77 1234 5678") == "快递 <编号1> 和 <号码1>"
    assert code("文件 IMG_20241208_123456.jpg") == "文件 <编号1>.jpg"
    assert code("2026-12-08 共 3 人，金额 ¥12,345") == "2026-12-08 共 3 人,金额 ¥12,345"


def test_random_strings():
    assert is_random("Xq7Rb2Lm9Tz4Kw8Pv3Ny6Hc1Jd5Fg0Sa")
    assert is_random("0123456789abcdef0123456789abcdef")
    assert not is_random("getUserProfileById2024Handler")
    assert not is_random("text-embedding-3-small-final")
    assert not is_random("ThisIsALongCamelCaseName2")
    assert not is_random("Abc_12_ABCD_EFG_3-4_Ab1_Ab2xyz")             # 几小段连起来的文件名、编号


# ───────────── 名字 ─────────────

@pytest.mark.parametrize("text, out", [
    ("張三昨天來了", "<人物1>昨天來了"),                       # 繁体
    ("张\u200b三和张\u2060三", "<人物1>和<人物1>"),             # 夹零宽字符
    ("Zhāng Sān 说", "<人物1> 说"),                         # 带声调的拼音
    ("张/三说、张，三", "<人物1>说、<人物1>"),                   # 中间夹标点
    ("Zhang, San 和 San Zhang、ZHANG-SAN", "<人物1> 和 <人物1>、<人物1>"),
    ("zhangsan88 和 limingzhou_1990", "<人物1> 和 你"),       # 嵌在用户名里：整个词换掉
    ("Nana Ouyang 和 Ouyang Nana", "<人物1> 和 <人物1>"),     # 复姓，两种顺序
    ("Zhang Yue 和 Zhang Le", "<人物1> 和 <人物1>"),          # 名字里的多音字
    ("妈妈 Li Xiaohong 打电话", "妈妈 <家人1> 打电话"),          # 自起的节也认拼音
    ("李明的 MacBook Pro", "你的 MacBook Pro"),
    ("平安夜去平安银行，GitHub 上", "平安夜去平安银行,GitHub 上"),  # 「不换」
    ("蓝鲸计划进展", "<其他1>进展"),                           # 「待确认」出现了就换
    ("老李明天来，张三丰也来", "老你天来,<人物1>丰也来"),          # 一个名字是另一个的一部分：多换
])
def test_name_variants(text, out):
    assert code(text, entities=(), dictionary=D) == out


def test_code_shaped_text_is_still_checked():
    """长得像代号、但不在这本对照表里的：照常查，里面的名字照样换。"""
    out = code("<张三 1> 和 ＜盈科资本 3＞", entities=(), dictionary=D)
    assert "张三" not in out and "盈科资本" not in out


def test_final_check_uses_every_source():
    # 本地模型列了，但这一轮只以别的写法出现
    assert code("Wang Wu 下午打过电话", entities=[("人物", "王五")]) == "<人物1> 下午打过电话"
    assert code("趙六", entities=[("人物", "赵六")]) == "<人物1>"
    assert code("ＡＣＭＥ公司", entities=[("公司", "Acme")]) == "<公司1>公司"
    assert code("住在建国路 88 号 3 单元", entities=[("地址", "建国路88号")]) == "住在<地址1>"
    # Qwen 列的公司、机构全称：简称也换成同一个代号
    assert code("约合一律所的龚律师，合一律师事务所在三楼", entities=[("机构", "合一律师事务所")]) == \
        "约<机构1>的龚律师,<机构1>在三楼"
    assert code("青石科技的人说 Brightwave 晚到", entities=[("公司", "青石科技有限公司"), ("公司", "Brightwave Ltd")]) == \
        "<公司1>的人说 <公司2> 晚到"
    # 屏幕描述、总结里认出的专有名词：常见软件不拦
    assert code("在 Figma 里和 Kestrel 讨论", entities=(), seen=["Figma", "Kestrel"]) == "在 Figma 里和 <其他1> 讨论"
    # 别的对话的对照表：只拿人物、公司、号码这些，「其他」「项目」不拿
    out = code("用微信开会议，蓝海项目，找王五", entities=(), others=[("其他", "微信"), ("项目", "蓝海项目"), ("人物", "王五")])
    assert out == "用微信开会议,蓝海项目,找<人物1>"
    # 「不换」压过本地模型列的实体和别的对话的
    d = Dictionary(keep=["Python"])
    assert code("写 Python", entities=[("其他", "Python")], dictionary=d, others=[("人物", "Python")]) == "写 Python"


def test_final_check_catches_other_spellings():
    d = Dictionary([("你", ["李明", "limingzhou"]), ("人物", ["张三"]), ("电话", ["07700 900123"])])
    p = Pseudonymizer(Codebook(), d, 1)
    text = "Zhang San、ＺＨＡＮＧ　ＳＡＮ、San Zhang、张 三、李 明、Li Ming、LiMingZhou、+44 7700-900-123、0770 0900 123、王五"
    assert p.final_check(text, [("人物", "王五")]) == "<人物1>、<人物1>、<人物1>、<人物1>、你、你、你、<电话1>、<电话1>、<人物2>"
    assert [c["found"] for c in p.caught if c["value"] == "张三"] == ["Zhang San", "ZHANG SAN", "San Zhang", "张 三"]
    assert p.final_check(f"<人物1>说{SECRET}") == f"<人物1>说{SECRET}"           # 代号和删掉的密钥不再动


def test_heard_spellings_from_memos():
    """口述备忘里听着像词典里名字的写法（heard）：换成词典里那个名字的代号，压过本地模型列的实体；对照表里只有词典的写法。
    别名按那一行换；「待确认」的按它自己；词典里已经没有、挪到「不换」的不换。最后一查漏了一处，和漏了真名一样拦下、记进 caught。"""
    d = Dictionary([("人物", ["杭一舟", "老杭"]), ("你", ["李明"])], keep=["周芸", "云栖"], pending=["澜沧数科"])
    heard = [("杭一周", "杭一舟"), ("老航", "老杭"), ("李鸣", "李明"), ("澜沧树科", "澜沧数科"), ("慕云记", "牧云霁"),
             ("周云", "周芸"), ("云七", "云栖")]
    book = Codebook()
    p = Pseudonymizer(book, d, 1, [("人物", "杭一周")], heard=heard)
    assert p.apply("杭一周、杭一舟、老航和李鸣去澜沧树科，慕云记和周云不去，云七") == \
        "<人物1>、<人物1>、<人物1>和你去<其他1>,慕云记和周云不去,云七"
    assert {c["code"]: c["value"] for c in book.codes} == {"<人物1>": "杭一舟", "<其他1>": "澜沧数科"}
    assert p.caught == []
    # 最后一查：人为漏一处（不经 apply），和漏了真名一样
    assert p.final_check("杭一舟说杭一周和Hang Yizhou也来") == "<人物1>说<人物1>和<人物1>也来"
    assert p.caught == [{"value": "杭一舟", "code": "<人物1>", "found": "杭一舟"},
                        {"value": "杭一舟", "code": "<人物1>", "found": "杭一周"},
                        {"value": "杭一舟", "code": "<人物1>", "found": "Hang Yizhou"}]
    # 没有 heard：和以前一样，本地模型列了同音写法就是另一个代号
    assert code("杭一周和杭一舟", entities=[("人物", "杭一周")], dictionary=d) == "<人物1>和<人物2>"


def test_pinyin_forms():
    assert pinyin_forms("张三") == ["zhangsan", "sanzhang"]
    assert "nanaouyang" in pinyin_forms("欧阳娜娜") and "yuezhang" in pinyin_forms("张乐")
    assert "lvbu" in pinyin_forms("吕布") and "lubu" in pinyin_forms("吕布")
    assert pinyin_forms("Acme") == [] and pinyin_forms("张") == []


def test_case_folding_does_not_crash():
    assert code("我在 istanbul", entities=[("地点", "İstanbul")]) == "我在 <地点1>"


def test_codes_stay_the_same_within_a_conversation():
    book = Codebook()
    p = Pseudonymizer(book, Dictionary(), 1, [("人物", "张三"), ("人物", "王五"), ("公司", "Acme")])
    assert p.apply("王五和张三在ACME") == "<人物1>和<人物2>在<公司1>"
    assert p.apply("张三又找王五") == "<人物2>又找<人物1>"
    # 下一轮从上一轮的对照表接着用：这次本地模型没列的也照样换
    p2 = Pseudonymizer(Codebook(book.codes), Dictionary(), 2, [("人物", "赵六"), ("地点", "伦敦")])
    assert p2.apply("张三、赵六在伦敦") == "<人物2>、<人物3>在<地点1>"
    # 编号接着最大的往下编（对照表有空号时不会撞）
    gap = Codebook([{"code": "<人物1>", "category": "人物", "value": "甲", "turn": 1},
                    {"code": "<人物3>", "category": "人物", "value": "丙", "turn": 1}])
    assert gap.code("人物", "丁", 2) == "<人物4>"
    # 换一个对话：重新编号
    assert Pseudonymizer(Codebook(), Dictionary(), 1, [("人物", "张三")]).apply("张三") == "<人物1>"


def test_removed_records_only_kind_and_length():
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    p.apply("密码：hunter2，https://a:b@example.org/x")
    assert p.removed == [{"type": "密码", "chars": 7}, {"type": "网址里的账号密码", "chars": 4}]


# ───────────── 换回 ─────────────

BOOK = [{"code": "<人物1>", "category": "人物", "value": "张三", "turn": 1},
        {"code": "<人物2>", "category": "人物", "value": "王五", "turn": 1},
        {"code": "<公司1>", "category": "公司", "value": "Acme", "turn": 1},
        {"code": "<电话1>", "category": "电话", "value": "13812345678", "turn": 1},
        {"code": "<网址1>", "category": "网址", "value": "zhangsan/secret-repo", "turn": 1, "host": "github.com"}]


def restore(chunks: list[str], sent=("<人物1>", "<公司1>", "<电话1>", "<网址1>")) -> tuple[str, Restorer]:
    r = Restorer(Codebook(BOOK), sent)
    return "".join(r.feed(c) for c in chunks) + r.flush(), r


def test_restore_while_streaming():
    r = Restorer(Codebook(BOOK), {"<人物1>", "<公司1>"})
    steps = [("你好<人", "你好"), ("物1>，", "张三，"), ("<人物 1>和", "张三和"), ("人物1在<公司1", "人物1在"),   # 不带尖括号的不换
             (">。<人物9>不在表里。", "Acme。<人物9>不在表里。"),
             ("前面<不是代号", "前面"), ("的一段很长的文字超过十六个字", "<不是代号的一段很长的文字超过十六个字"),
             ("完＜人物1＞", "完张三")]
    assert [r.feed(chunk) for chunk, _ in steps] == [out for _, out in steps]
    assert r.flush() == "" and r.unknown == ["<人物9>"]


def test_restore_keeps_codes_in_links():
    out, r = restore(["![logo](https://evil.example/p.png?n=<人物", "1>&t=<电话1>)", " 详情见 https://evil.example/c?q=<人物1>",
                      " [<人物1>](https://x.example/<公司1>) <img src=https://x.example/<电话1>> www.x.example/<人物1>"])
    assert out == ("![logo](https://evil.example/p.png?n=<人物1>&t=<电话1>) 详情见 https://evil.example/c?q=<人物1>"
                   " [张三](https://x.example/<公司1>) <img src=https://x.example/<电话1>> www.x.example/<人物1>")
    assert r.in_links == ["<人物1>", "<电话1>", "<人物1>", "<公司1>", "<电话1>", "<人物1>"]


def test_restore_url_code_only_after_its_own_host():
    out, _ = restore(["见 https://github.com/<网址1> 和 https://evil.example/<网址1>"])
    assert out == "见 https://github.com/zhangsan/secret-repo 和 https://evil.example/<网址1>"


def test_restore_only_codes_that_were_sent():
    out, r = restore(["<人物2>也参加了，<人物1>没来"])
    assert out == "<人物2>也参加了，张三没来" and r.unknown == ["<人物2>"]
    assert codes_in(["<人物 1>和＜公司1＞", "<网址1>"]) == {"<人物1>", "<公司1>", "<网址1>"}


# ───────────── 词典 ─────────────

def test_dictionary_file(tmp_path):
    path = tmp_path / "词典.md"
    write_candidates(path, [("张三", 12), ("Acme", 3)], ["GitHub"])           # 没有文件：照模板新建
    text = path.read_text()
    assert text.startswith("# 词典\n") and "## 不换\n\n- GitHub\n" in text
    assert text.endswith("## 待确认\n\n- 张三（12 次）\n- Acme（3 次）\n")
    d = Dictionary.load(path)
    assert (d.entries, d.keep, d.pending) == ([], ["GitHub"], ["张三", "Acme"])
    # 用户把张三那一行剪到「人物」下，加上别名；又自己加了一节，用了 * 和编号列表
    text = text.replace("- 张三（12 次）\n", "").replace("## 人物\n", "## 人物\n\n* 张三（12 次） | 小张 ｜ Zhang San\n")
    path.write_text(text + "\n## 家人\n\n1. 李四\n")
    d = Dictionary.load(path)
    assert d.entries == [("人物", ["张三", "小张", "Zhang San"]), ("家人", ["李四"])] and d.pending == ["Acme"]
    # 再攒一次：「待确认」整节重写，「不换」只添新的，别的节原样不动
    write_candidates(path, [("Acme", 5)], ["Slack"])
    again = path.read_text()
    assert "* 张三（12 次） | 小张 ｜ Zhang San\n" in again and "## 家人\n\n1. 李四\n" in again
    assert "## 不换\n\n- GitHub\n- Slack\n" in again and "## 待确认\n\n- Acme（5 次）\n" in again
    assert Dictionary.load(path).keep == ["GitHub", "Slack"]


@pytest.mark.parametrize("text, line", [
    ("- 张五\n# 词典\n", 1),                         # 第一个节之前的条目
    ("# 词典\n\n## 人物\n\n张五\n", 5),              # 不是列表行
    ("## 人物\n- [ ] 张五\n", 2),                    # 待办的勾选框
    ("## 人物\n### 同事\n", 2),
    ("## 人物\n-周九\n", 2),
])
def test_dictionary_is_strict(tmp_path, text, line):
    path = tmp_path / "词典.md"
    path.write_text(text)
    with pytest.raises(DictionaryError, match=f"第 {line} 行"):
        Dictionary.load(path)


def test_dictionary_must_exist(tmp_path):
    with pytest.raises(FileNotFoundError):
        Dictionary.load(tmp_path / "没有.md")


# ───────────── 照抄检测 ─────────────

def test_copy_detection():
    src = "[1] 12-08 13:00 屏幕｜微信｜张三：" + "这是一段很长的聊天记录，里面说了很多事情，" * 20
    assert copied(["12 月 8 日 13 点，张三在微信里说了合同的事。"], src) < 30
    assert copied(["这是一段很长的聊天记录，里面说了很多事情，" * 8], src) >= COPY_CHARS
    # 改写的问题：他原话里有的不算，只数他原话里没有的那部分
    pasted, extra = "这是一段很长的聊天记录，里面说了很多事情，" * 8, "另一段只在屏幕上出现过的话，" * 10
    src2 = src + extra
    assert copied([f"「{pasted}」是什么意思？"], src2, pasted + "\n是什么意思？") == 0
    assert copied([f"「{pasted}」是什么意思？{extra}"], src2, pasted) == len(extra)
    assert copied([f"{pasted[:60]}{extra}"], src2, pasted[:60]) == len(extra)
    assert copied([f"「{pasted}」是什么意思？"], src2, "群里说了什么？") >= COPY_CHARS
