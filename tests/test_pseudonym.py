"""秘书网关的换代号、最后一查、换回（pseudonym.py）：不连数据库、不调模型。名字、号码、密钥全是编的。"""

from __future__ import annotations

import re

import pytest

from local_helper.gateway import COPY_CHARS, copied
from local_helper.pseudonym import (CODE_RE, KEEP, PENDING, SECRET, TEMPLATE, Codebook, Dictionary, DictionaryError, Pseudonymizer,
                                    Restorer, codes_in, fold, is_random, key, normalize, pinyin_forms, place, plain_name)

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
    ("电话07911 223344（+44 7911 223344）", "电话<电话1>(<电话1>)"),                 # 括号留着
    ("号码（77 1234 5678）", "号码(<号码1>)"),
    ("电话（(+44) 7911 223344）、（0571）87654321", "电话(<电话1>)、<电话2>"),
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


# 带「区」「县」「单元」「栋」「幢」的普通句子：不是地址，不换
NOT_ADDRESSES = """评论区弄了个投票
该地区道路结冰，注意安全
第 3 单元 12 题不会做
游戏专区大街小巷都是人
2 栋楼之间有个花园
这个县城很小
单元测试跑过了 12 个
时区改成伦敦时间
一幢房子卖了 300 万
第 12 单元 302 页
学区房涨价了
在评论区留言 520 条
市区堵车堵了 40 分钟
郊区空气好
景区门票 120 元
社区医院打疫苗
小区门口开了家面包店
校区搬到新地方了
园区里有食堂
山区信号不好
灾区捐款 500 元
禁区内不许停车
老城区的房子要拆
C 盘分区 512 GB
这片区域都停电了
东南亚地区的销量涨了 15%
全区停水 6 小时
全市各区县都开了会
单元格里填了 3 个数
每个单元 45 分钟
这栋楼 28 层
3 栋楼都盖好了
第 2 幢的电梯坏了
买了 3 栋 120 平的房子
第 4 单元 100 分
第 5 单元 200 个单词
第 2 单元 150 道题
第 1 单元 320 页到 340 页
3 单元 20 课时
县里开了个会
选区里投票的人很多
自贸区的政策变了
经济开发区招商会
无人区里没有信号
缓冲区溢出了
工作区里有 3 个窗口
舒适区待久了
免税区买了香水
服务区休息 20 分钟
停车区在 B2 层
吸烟区在门外
等候区坐满了人
东部战区发布消息
他在县医院上班
县长来视察
这个单元的作业 30 道
8 号楼 1200 户
10 栋 1000 万
这个小区有 12 栋 2000 多户
3 号楼 15 层
在杭州市区吃饭
去上海市郊区玩
北京市城区限行
广州市辖区内
深圳市各区都下雨
苏州市全区停电
武汉市主城区
重庆市新区
南京市该区出了新规""".splitlines()


NOT_ADDRESSES += """全县各乡镇都通知了
城市农村差距
超市门口街道在修
贫困县农村学生免学费
杭州市各街道都贴了通知
上海市区街道很干净
深圳市城镇居民医保
他是县里乡镇的干部
小区街道都扫过了
菜市场旁边村子里""".splitlines()


@pytest.mark.parametrize("text", NOT_ADDRESSES)
def test_not_addresses(text):
    assert code(text) == normalize(text)


@pytest.mark.parametrize("text, entities, out", [
    ("妈妈住杭州市滨江区的江南大道 1288 号", (), "妈妈住杭州市<地点1>的<地址1>"),          # 「的」后面不连
    ("寄往杭州滨江区江南大道 1288 号", (), "寄往杭州<地址1>"),                          # 区县名两个字，不吃城市的字
    ("上海浦东新区张江路 88 号 3 单元 502 室", (), "上海<地址1>"),
    ("Location: Wilmslow Road, outside no. 212", (("地点", "Wilmslow Road"),), "Location: <地址1>"),   # 门牌零头并进去
    ("Flat 2, 157 Burton Road", (), "<地址1>"),
    ("157 Burton Road, Flat 2, Manchester", (), "<地址1>, Manchester"),
    ("Visa 尾号 0128，Card ending in 4417，后四位是 6633", (), "Visa 尾号 <尾号1>,Card ending in <尾号2>,后四位是 <尾号3>"),
    # 镇、乡、街道、村连着区县一起换；城市不换
    ("寄到杭州市余杭区瓶窑镇凤都路88号", (), "寄到杭州市<地址1>"),
    ("桐庐县横村镇文三路88号", (), "<地址1>"),
    ("退货寄义乌市佛堂镇双林路 46 号", (), "退货寄义乌市<地址1>"),
    ("上海市嘉定区江桥镇华江路 1566 弄 36 号，收件人", (), "上海市<地址1>,收件人"),
    ("在宁波市鄞州区东钱湖镇，中午到", (), "在宁波市<地点1>,中午到"),
    ("想去昆山市周庄镇住两天", (), "想去昆山市<地点1>住两天"),
    ("去安吉县山川乡看瀑布", (), "去<地点1>看瀑布"),
    ("户籍在杭州市拱墅区米市巷街道", (), "户籍在杭州市<地点1>"),
    ("老屋在桐庐县富春江镇芦茨村 37 号", (), "老屋在<地址1>"),
    ("北京市海淀区中关村大街 27 号", (), "北京市<地址1>"),
    ("深圳市南山区粤海街道科苑南路 3099 号", (), "深圳市<地址1>"),
    ("青岛市市南区香港中路 10 号", (), "青岛市<地址1>"),
    ("寄到富春江镇芦茨村 37 号", (), "寄到<地址1>"),
    ("成都市武侯区桂溪街道天府大道 1700 号", (), "成都市<地址1>"),
    # 「的」后面的路名另换；「的道路」「的商业街」不是路名
    ("杭州市滨江区的江南大道堵车", (), "杭州市<地点1>的<地点2>堵车"),
    ("杭州市滨江区的主要道路堵车", (), "杭州市<地点1>的主要道路堵车"),
    # 日期不算尾号
    ("for the year ending 2024-03-31", (), "for the year ending 2024-03-31"),
    ("year ending 2024", (), "year ending 2024"),
    ("card ending 2024, due 2024-03-31", (), "card ending <尾号1>, due 2024-03-31"),
    ("收货邮编 310012，订单 2026，邮编又写了一遍 310012", (), "收货邮编 <邮编1>,订单 2026,邮编又写了一遍 <邮编1>"),   # 中国邮编：写着「邮编」才认
])
def test_addresses_and_tails(text, entities, out):
    assert code(text, entities) == out


# 名字配的时候不跨过标点去配；空格只认认字认出来的（「张 薇」），不认两个名字中间的
@pytest.mark.parametrize("text, entities, out", [
    ("看到张薇（薇薇）的NI号", (("人物", "薇薇"), ("人物", "张薇")), "看到<人物1>(<人物2>)的NI号"),
    ("李雷、雷军都来了", (("人物", "雷雷"),), "李雷、雷军都来了"),
    ("陈静 静安寺见", (("地点", "静静"),), "陈静 静安寺见"),
    ("李雷，雷军也来", (("人物", "雷雷"),), "李雷,雷军也来"),
    ("李雷 军训去了", (("人物", "雷军"),), "李雷 军训去了"),
    ("找张薇\n薇薇说", (("人物", "薇薇"),), "找张薇\n<人物1>说"),
    ("合一（杭州）律所的人", (("机构", "合一（杭州）律所"),), "<机构1>的人"),                # 列的写法里本来就有括号
    # 原来认得的还认得
    ("看到张 薇的NI号，张 薇", (("人物", "张薇"),), "看到<人物1>的NI号,<人物1>"),
    ("WeiZhang、Wei  Zhang、wei_zhang、WEI/ZHANG、Wei-Zhang", (("人物", "Wei Zhang"),), "、".join(["<人物1>"] * 5)),
    ("单号 77 1234 5678、77-1234-5678、7712345678", (("单号", "7712345678"),), "单号 <单号1>、<单号1>、<单号1>"),
    ("订票号 LNR 8842 KQ7、LNR8842KQ7", (("单号", "LNR-8842-KQ7"),), "订票号 <单号1>、<单号1>"),
    ("青石 科技的文 档，做白 鹭计划", (("公司", "青石科技"), ("项目", "白鹭计划")), "<公司1>的文 档,做<项目1>"),
])
def test_names_do_not_match_across_punctuation(text, entities, out):
    assert code(text, entities) == out


def test_two_names_want_the_same_place():
    """同一个地方两个名字都想要：词典的先，其次长的先。"""
    assert code("李雷军来了", (("人物", "李雷"),), Dictionary([("人物", ["雷军"])])) == "李<人物1>来了"
    assert code("李雷军来了", (("人物", "雷军"), ("人物", "李雷军"))) == "<人物1>来了"


@pytest.mark.parametrize("text, entities, entries, out", [
    ("张薇薇明天来，薇薇说的", [("人物", "张薇薇")], [("人物", ["薇薇"])], "<人物1>明天来,<人物2>说的"),
    ("张三丰来了，张三没来", [("人物", "张三丰")], [("人物", ["张三"])], "<人物1>来了,<人物2>没来"),
    ("寄到滨江大厦东楼", [("地点", "滨江大厦东楼")], [("地点", ["滨江大厦"])], "寄到<地点1>"),
    ("Lily Chen 周六来", [("人物", "Lily Chen")], [("人物", ["Lily"])], "<人物1> 周六来"),
    ("工资单 Brightwave Analytics Ltd", [("机构", "Brightwave Analytics Ltd")], [("公司", ["Brightwave Analytics"])], "工资单 <机构1>"),
    # 不是同一类的、只是交叉的：还是词典的先
    ("薇薇花店开门了", [("公司", "薇薇花店")], [("人物", ["薇薇"])], "<人物1>花店开门了"),
    ("李雷军来了", [("人物", "李雷")], [("人物", ["雷军"])], "李<人物1>来了"),
    ("老江远来了", [("人物", "老江远")], [("你", ["江远"])], "老你来了"),
    # 里面有词典里两个人的：各换各的
    ("张薇李雷来了", [("人物", "张薇李雷")], [("人物", ["张薇"]), ("人物", ["李雷"])], "<人物1><人物2>来了"),
])
def test_longer_name_around_a_dictionary_name(text, entities, entries, out):
    """长的把词典的整个包在里面、又是同一类的：整个换掉，用它自己的代号，换回是原来的写法。"""
    p = Pseudonymizer(Codebook(), Dictionary(entries), 1, entities)
    got = p.final_check(p.apply(text))
    assert got == out
    if "你" not in got:
        assert CODE_RE.sub(lambda m: p.book.value(m.group()), got) == normalize(text)


TITLED = Dictionary([("人物", ["Grace Okafor", "Okafor"]), ("人物", ["李雷"]), ("家人", ["王秀兰"]), ("人物", ["Tom"])])


@pytest.mark.parametrize("listed, text, out", [
    ("Mrs Grace Okafor", "班主任 Mrs Grace Okafor", "班主任 Mrs <人物1>"),
    ("Mrs. Grace Okafor", "班主任 Mrs. Grace Okafor", "班主任 Mrs. <人物1>"),
    ("李雷老师", "问李雷老师", "问<人物1>老师"),
    ("妈妈王秀兰", "寄给妈妈王秀兰", "寄给妈妈<家人1>"),
    ("教练Tom", "教练Tom 请假", "教练<人物1> 请假"),
    # 去掉称呼只剩一个姓的、词典里没有的：整个换
    ("王老师", "问王老师", "问<人物1>"),
    ("欧阳老师", "问欧阳老师", "问<人物1>"),
    ("Mrs Okafor", "班主任 Mrs Okafor", "班主任 <人物1>"),
    ("Dr Amelia Hart", "看 Dr Amelia Hart", "看 <人物1>"),
])
def test_titles_stay_outside_a_dictionary_name(listed, text, out):
    """列的名字带着称呼，去掉以后词典里有：用词典那个的代号，称呼留在外面。"""
    assert code(text, [("人物", listed)], TITLED) == out


def test_titles_in_the_last_look():
    """再看一遍列的、别的对话的对照表里的也一样。"""
    p = Pseudonymizer(Codebook(), TITLED, 1)
    assert p.scan("问<人物9>和王老师", [("人物", "王老师")]) == "问<人物9>和<人物1>"
    assert code("班主任 Mrs Grace Okafor", (), TITLED, others=[("人物", "Mrs Grace Okafor")]) == "班主任 Mrs <人物1>"


@pytest.mark.parametrize("text, entities, out", [
    ("班主任在 Year 3 Willow 班，周四开会", [("机构", "Willow 班")], "班主任在 <机构1>,周四开会"),
    ("在Year 3 Willow班开会", [("机构", "Year 3 Willow")], "在<机构1>开会"),
    ("三年级 Willow 班家长群", [("机构", "Willow")], "<机构1>家长群"),
    ("在 Year 3 Willow 班,学号", [("地点", "Year 3 Willow")], "在 <机构1>,学号"),            # 模型把班级列成过地点
    ("三年级 2 班的家长会", [], "<机构1>的家长会"),
    ("三年级2班的家长会", [("机构", "2班")], "<机构1>的家长会"),
    ("三年级（2）班、初二3班", [], "<机构1>、<机构2>"),
    ("Year 3, Class 2B 的家长会", [], "<机构1> 的家长会"),
    # 「班主任」「班级」的「班」不并；人的代号不并
    ("Year 3 Willow班主任是谁", [("机构", "Year 3 Willow")], "<机构1>班主任是谁"),
    ("三年级 江小满来了", [("人物", "江小满")], "三年级 <人物1>来了"),
    ("女儿上三年级，Year 3", [], "女儿上三年级,Year 3"),
])
def test_grade_goes_into_the_class_code(text, entities, out):
    """年级和「班」并进班级的代号：整个是一个代号，换回是原来的写法。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1, entities)
    got = p.final_check(p.apply(text))
    assert re.sub(r"机构[0-9]+", "机构", got) == re.sub(r"机构[0-9]+", "机构", out)
    assert CODE_RE.sub(lambda m: p.book.value(m.group()), got) == normalize(text)


def test_grade_goes_into_the_code_in_the_last_look():
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    got = p.scan("班主任 Mrs X,Year 3 Willow 班。", [("机构", "Willow 班")])
    assert CODE_RE.sub("#", got) == "班主任 Mrs X,#。"


def test_people_named_like_cities():
    """和城市同名的人照换（城市名单不放过类型是人物的）；城市、软件列成别的或列成人物的照旧不换。"""
    assert code("朝阳说下周来", (("人物", "朝阳"),)) == "<人物1>说下周来"
    assert code("朝阳说下周来", (("地点", "朝阳"),)) == "朝阳说下周来"
    assert code("朝阳今天下雨", (), others=[("人物", "朝阳")]) == "朝阳今天下雨"              # 只在列了他的那个对话里换
    book = Codebook([{"code": "<人物1>", "category": "人物", "value": "朝阳", "turn": 1}])
    assert Pseudonymizer(book, Dictionary(), 2).apply("朝阳哪天来") == "<人物1>哪天来"
    assert code("在微信上说", (("人物", "微信"),)) == "在微信上说"
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    assert p.scan("朝阳说下周回杭州", [("人物", "朝阳"), ("地点", "杭州")]) == "<人物1>说下周回杭州"


def test_public_names_are_left_alone():
    """人人都知道的名字、城市：本地模型列了、对照表里有、别的对话里有都不换；词典里写了的照换。"""
    assert code("在微信上问杭州的天气", entities=[("公司", "微信"), ("地点", "杭州")]) == "在微信上问杭州的天气"
    assert code("在微信上问", entities=(), others=[("公司", "微信")]) == "在微信上问"
    book = Codebook([{"code": "<公司1>", "category": "公司", "value": "微信", "turn": 1}])
    p = Pseudonymizer(book, Dictionary(), 2)
    assert p.final_check(p.apply("在微信上问")) == "在微信上问"
    assert code("在微信上问", entities=(), dictionary=Dictionary([("公司", ["微信"])])) == "在<公司1>上问"
    # 几个公开的名字拼成的也不换；拼进了私人的照换
    assert code("寄到浙江省杭州市，Tesco Clubcard 积分", entities=[("地点", "浙江省杭州市"), ("公司", "Tesco Clubcard")]) == \
        "寄到浙江省杭州市,Tesco Clubcard 积分"
    assert code("在 Kwik Fit Didsbury 修车", entities=[("公司", "Kwik Fit Didsbury")]) == "在 <公司1> 修车"


def test_scan_reuses_codes_for_short_forms():
    """再看一遍列的：是已有实体的简称就用那个代号；人人都知道的不换；新的编新代号。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1, [("公司", "青石科技")])
    text = p.final_check(p.apply("青石科技的人说青石那边周五交，Tom 也去，用微信说"))
    out = p.scan(text, [("公司", "青石"), ("人物", "Tom"), ("公司", "微信")])
    assert out == "<公司1>的人说<公司1>那边周五交,<人物1> 也去,用微信说"
    assert [(x["value"], x["code"]) for x in p.scanned] == [("青石科技", "<公司1>"), ("Tom", "<人物1>")]
    # 号码类却没有数字的（是名称）、金额：不换
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    out = p.scan("学号和 NHS 号多少？罚了 £35 和 612.30，学号 FPS-2214", [("号码", "学号"), ("证件", "NHS 号"), ("号码", "£35"),
                                                                       ("号码", "612.30"), ("号码", "FPS-2214")])
    assert out == "学号和 NHS 号多少?罚了 £35 和 612.30,学号 <号码1>"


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
    assert code("我在 inciköy", entities=[("地点", "İnciköy")]) == "我在 <地点1>"


def test_codes_stay_the_same_within_a_conversation():
    book = Codebook()
    p = Pseudonymizer(book, Dictionary(), 1, [("人物", "张三"), ("人物", "王五"), ("公司", "Acme")])
    assert p.apply("王五和张三在ACME") == "<人物1>和<人物2>在<公司1>"
    assert p.apply("张三又找王五") == "<人物2>又找<人物1>"
    # 下一轮从上一轮的对照表接着用：这次本地模型没列的也照样换
    p2 = Pseudonymizer(Codebook(book.codes), Dictionary(), 2, [("人物", "赵六"), ("地点", "文三路")])
    assert p2.apply("张三、赵六在文三路") == "<人物2>、<人物3>在<地点1>"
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
    """程序往词典里记名字（place）：别的节里有的一律不动（用户写的、挪过的），「待确认」里的整行连别名挪走。"""
    path = tmp_path / "词典.md"
    path.write_text(TEMPLATE)
    assert place(path, "张三", "人物") and place(path, "Acme", PENDING, count=3) and place(path, "Raycast", KEEP)
    assert place(path, "蓝湖|诊所", "机构")                      # 写法里的「|」换成「/」；没有这一节就在最后新建
    text = path.read_text()
    assert "## 人物\n\n- 张三\n\n## 公司\n" in text and "## 不换\n\n- Raycast\n" in text
    assert text.endswith("## 待确认\n\n- Acme（3 次）\n\n## 机构\n\n- 蓝湖/诊所\n")
    d = Dictionary.load(path)
    assert (d.entries, d.keep, d.pending, d.counted) == (
        [("人物", ["张三"]), ("机构", ["蓝湖/诊所"])], ["Raycast"], ["Acme"], ["Acme"])
    # 用户把张三挪到自己加的一节、加上别名（用了 * 和编号列表）；在「待确认」里亲手加了一行、给 Acme 加了别名
    path.write_text(text.replace("- 张三\n\n", "").replace("- Acme（3 次）\n", "- Acme（3 次） | Acme 公司\n* 蓝鲸计划\n")
                    + "\n## 家人\n\n1. 张三（12 次） | 小张 ｜ Zhang San\n")
    d = Dictionary.load(path)
    assert d.entries[-1] == ("家人", ["张三", "小张", "Zhang San"])
    assert d.pending == ["Acme", "Acme 公司", "蓝鲸计划"] and d.counted == ["Acme", "Acme 公司"]      # 亲手加的没有（N 次）
    before = path.read_text()
    assert not place(path, "zhang san", KEEP) and not place(path, "Raycast", "公司") and path.read_text() == before
    assert place(path, "ACME", PENDING, count=9) and path.read_text() == before       # 已经在那一节：不动
    assert place(path, "Acme", "公司") and place(path, "Raycast", "公司", movable=(KEEP,))
    again = path.read_text()
    assert "## 公司\n\n- Acme | Acme 公司\n- Raycast\n" in again and "## 待确认\n\n* 蓝鲸计划\n" in again
    assert place(path, "蓝鲸计划", None) and Dictionary.load(path).pending == []      # None：只拿掉
    assert Dictionary.load(path).keep == []


def test_plain_name():
    """词典候选里什么算名字：号码、网址、地址、日期、金额这些正则认得出来的不算，人人都知道的不算。"""
    for v in ("青石科技", "Raycast", "张薇薇", "local-helper", "zhou_hang88", "蓝湖诊所"):
        assert plain_name(v), v
    for v in ("13812345678", "2026-12-08", "¥35.00", "三年级 2 班", "某某的iPhone", "a@b.example", "192.168.1.1", "张", "90%",
              "GitHub", "曼彻斯特", "浙江省杭州市", "[x] 买菜", "两行\n的字", "Mrs <人物1>"):
        assert not plain_name(v), v


@pytest.mark.parametrize("text, entity, out", [
    ("寄到 Unit 5, Westinghouse Road, M17 1PG，别寄错", ("地址", "Unit 5, Westinghouse Road, M17 1PG"), "寄到 <地址1>,别寄错"),
    ("送到 Oakfield House, 12 Birch Lane, Sale M33 4QT", ("地址", "Oakfield House, 12 Birch Lane, Sale M33 4QT"), "送到 <地址1>"),
    ("在滨江区江南大道1288号B座7层", ("地点", "滨江区江南大道 1288 号 B 座 7 层"), "在<地点1>"),       # 列的和原文差几个空格
    ("在文三路90号东部软件园科技大厦A座", ("地址", "文三路90号东部软件园科技大厦A座"), "在<地址1>"),
    ("会员号 88-0161 445 2093-7", ("号码", "88-0161 445 2093-7"), "会员号 <号码1>"),
    ("保单 PL 13757681234 Z", ("单号", "PL 13757681234 Z"), "保单 <单号1>"),
    ("案件号 2026/0417/M20 2RN", ("单号", "2026/0417/M20 2RN"), "案件号 <单号1>"),
    ("IBAN GB82 WEST 1234 5698 7654 32 00", ("号码", "GB82 WEST 1234 5698 7654 32 00"), "IBAN <号码1>"),
    # 只和规则认的搭着边：并成一段，两头都不露
    ("在滨江区江南大道1288号B座7层", ("地址", "江南大道1288号B座7层"), "在<地址1>"),
    # 规则自己能整个换掉的：照规则的类别，前后不变
    ("手机 13757681234，卡 6222 0212 3456 7890 128", ("号码", "13757681234"), "手机 <电话1>,卡 <银行卡1>"),
    ("文三路88号3单元502室，文三路口", ("地点", "文三路"), "<地址1>,<地点1>口"),                        # 列的是半截：整段归规则
    ("尾号 0128、sort code 04-00-75", ("号码", "sort code 04-00-75"), "尾号 <尾号1>、sort code <银行账户1>"),   # 前面的字是说明，留着
    ("尾号 0128 那张", ("号码", "尾号 0128"), "尾号 <尾号1> 那张"),
    # 人名、公司、项目、设备名的先后不动
    ("给 小满的iPad 充电", ("设备", "满的iPad"), "给 <设备1> 充电"),
])
def test_listed_addresses_and_numbers_go_first_as_a_whole(text, entity, out):
    """本地模型整段列出来的地址、地点、号码：规则会把它切开的，先整段换成一个代号，不留半截在外面；换得回原文。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1, [entity])
    got = p.apply(text)
    assert got == out and p.final_check(got) == out and p.caught == []
    assert CODE_RE.sub(lambda m: p.book.value(m.group()), got).replace(" ", "") == normalize(text).replace(" ", "")


def test_secrets_still_go_before_listed_numbers():
    """密钥、密码最先删：模型把它列成号码（地址里带着密码）也不编代号。"""
    key_ = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2"
    p = Pseudonymizer(Codebook(), Dictionary(), 1, [("号码", key_), ("号码", "Zx9Kq2Lm7Pw4Rt8Vb3Nc6Yh1Jd5Gf0Sa"),
                                                    ("地址", "https://li:Pa55word@files.example.cn/a")])
    out = p.apply(f"key {key_} 和 Zx9Kq2Lm7Pw4Rt8Vb3Nc6Yh1Jd5Gf0Sa，https://li:Pa55word@files.example.cn/a")
    assert out.startswith(f"key {SECRET} 和 {SECRET},<网址1>") and "Pa55word" not in str(p.book.codes)
    # 在一段日期、金额里面的不动
    assert Pseudonymizer(Codebook(), Dictionary(), 1, [("号码", "1200")]).apply("付了 ¥1200.50，桌号 1200") == "付了 ¥1200.50,桌号 <号码1>"
    # 「不换」「你」和词典里的照旧：地址写在词典「你」那一节的照样编号
    d = Dictionary([("你", ["江南大道1288号B座7层"])], keep=["滨江大厦B座"])
    p = Pseudonymizer(Codebook(), d, 1, [("地址", "江南大道1288号B座7层"), ("地点", "滨江大厦B座")])
    assert p.apply("在江南大道1288号B座7层，不在滨江大厦B座") == "在<地址1>,不在滨江大厦B座"


@pytest.mark.parametrize("text, item, out", [
    ("寄到 Oakfield House, 12 Birch Lane 就行", ("地址", "Oakfield House, <地址1>"), "寄到 <地址2> 就行"),   # 夹着代号：整段换成一个
    ("在文三路90号东部软件园A座", ("地址", "<地址1>东部软件园A座"), "在<地址2>"),
    ("保单 PL 13757681234 Z", ("单号", "PL <电话1> Z"), "保单 <单号1>"),
    ("在杭州市文三路90号", ("地址", "杭州市<地址1>"), "在杭州市<地址1>"),                                  # 露着的只是城市：不动
    ("尾号 0128 的卡", ("号码", "尾号 <尾号1>"), "尾号 <尾号1> 的卡"),                                    # 露着的只是说明：不动
    ("保单 PL 13757681234 Z", ("号码", "<电话1>"), "保单 PL <电话1> Z"),
    ("NI 号 JT 48 21 93 C 要带上", ("证件", "NI 号 <证件1>"), "NI 号 <证件1> 要带上"),
    ("柜号 MSKU 7738291", ("单号", "MSKU <号码1>"), "柜号 <单号1>"),
    ("周五找 Mrs Grace", ("人物", "Mrs Grace"), "周五找 <人物1>"),
])
def test_second_look_replaces_whole_addresses_with_codes_inside(text, item, out):
    """再看一遍列的地址、地点、号码：里面夹着已经换好的代号的，连代号整段换成一个新代号，换得回原文。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    got = p.scan(p.final_check(p.apply(text)), [item])
    assert got == out and len(p.scanned) == (0 if out == p.apply(text) else 1)
    assert CODE_RE.sub(lambda m: p.book.value(m.group()), got) == normalize(text)


def test_listed_place_inside_a_longer_name_goes_with_the_name():
    """列的地点是一个更长的公司名的一部分：照旧长的先（整个公司名换掉，不只换掉里面的地名）。"""
    items = [("地点", "Burton Road"), ("公司", "Burton Road Dental 12 号楼店")]
    assert Pseudonymizer(Codebook(), Dictionary(), 1, items).apply("约了 Burton Road Dental 12 号楼店") == "约了 <公司1>"
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    assert p.scan("Kwik Fit Didsbury 的发票", [("地点", "Didsbury"), ("公司", "Kwik Fit Didsbury")]) == "<公司1> 的发票"


def test_kept_word_inside_a_private_name():
    """「不换」里的词是一个更长的名字、门牌、区县的一部分：长的照换，不许只露半截（程序会自己往「不换」里写，第 17 轮）。"""
    d = Dictionary([("机构", ["阳光诊所"])], keep=["阳光", "西湖", "Victoria"], pending=["阳光计划"])
    p = Pseudonymizer(Codebook(), d, 1, [("人物", "阳光宇")], seen=["Victoria 读书会"])
    out = p.apply("周五去阳光诊所，阳光宇也去，阳光很好；西湖区文三路 90 号，西湖边，阳光计划，Victoria 读书会，Victoria 站")
    assert out == ("周五去<机构1>,<人物1>也去,阳光很好;<地址1>,西湖边,<其他1>,Victoria 读书会,Victoria 站")
    assert p.final_check(out).endswith("<其他1>,<其他2>,Victoria 站")
    assert [c["code"] for c in p.book.codes] == ["<地址1>", "<机构1>", "<人物1>", "<其他1>", "<其他2>"]   # 没有多编的号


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
