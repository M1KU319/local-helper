"""量发给云端的全文里漏出去多少真名真号：在真的本地模型上走完整的网关，云端用假的，把要发出去的全文截下来数。

数据、词典、记着的事、问题都是编的：一个人三周的屏幕片段（屏幕上的字 + 看图描述）、屏幕上的对话消息、每小时和每天的
总结、口述备忘的转写。敏感的地方直接标在原文里：[[P01|江远]] 是“这一处是实体 P01，写成「江远」”，建库时去掉标记，
每个实体的写法从标记里自动收齐（人名的各种叫法、公司的简称、班名群名、住址的每一截、号码和尾号……）。
另给几个英文的私人名字登记了猜得到的中文译法、给中文人名登记了拼音（TRANSLATIONS、pinyin）：模型译过去的也认得出。
开跑前自己查有没有漏标的（unmarked）：去掉标记后，标记以外的英文大写开头的词、3 位以上的数字串、「X总」「小X」
「教练X」这类写法，不在 PUBLIC（人人都知道的名字）、COMMON（普通的词）里就报错不跑。
数据写进 LOCAL_HELPER_TEST_DSN 那个测试库（每次清空重建），不碰正式库。一个库同一时间只归一个程序，和 pytest 同时跑要换一个（…/local_helper_test_leak）。

办过的事（ERRANDS，./do）：按 docs/protocol.md「办事」的形状走收件接口写进库，最后单独问（--phase errands），不混进前面那些问题里：
拆开的姓和名、生日、证件号、住址、紧急联系人、雇主。

每个问题走完整的网关（定查什么 → 本机查 → 挑资料 → 换代号 → 发出前最后一查 → [发出前再看一遍] → 假云端），每问跑
--runs 遍。先跑没有记着的事的那些（网关用 PREPARE），再写进几条记着的事、跑带“关于你”的那些（PREPARE_FACTS）。
不调云端；本地模型用 .env 里的那个，一次一个请求；向量用 .env 里的本机向量模型。

数什么（docs/秘书网关.md「漏了多少」）：
  · 漏、半截：先把发出去的全文（系统提示、历史、问题、资料、记着的事全算）里的代号换回真名，记住哪些字是从代号换回来的，
    再找每个实体的每种写法（全半角、大小写、空白和标点不算；英文、数字的写法两边不能连着同一类字）。整个写法都来自代号的
    没漏；全是明着的是漏；一部分明着的是半截（「张<人物1>薇」）。两样都算进比例，分开列。一部分明着、明着的都是 COMMON_PARTS 里的
    称呼、后缀、通用词（「Mrs <人物1>」「<公司1> Ltd」）不算漏，另列一栏。分母是“这一轮会发出去的东西里出现过的实体”：他的问题、
    Qwen 改写的问题、Qwen 挑出的资料、挑出的记着的事（都是换代号以前的）；一个实体在一轮里算一次。按种类、小类分开报
    （小类按写法定：人名的全名、名或小名、带称呼、拼音……；号码的尾号；公司的简称；译名单列）。
  · 被拦下没发的、回答不合格式的各几次；人人都知道的名字被换成代号的次数；用时；剩下的零头（外发全文去掉代号后
    还剩的英文词、3 位以上的数字串）。
  · 原因：被代号劈开（半截、只露通用词）、在历史里、译过去的、模型列了但写法对不上、再看一遍列了但没换上、正则没管到（号码类）、词典写法没对上、
    模型没列。

用法（在项目目录里）：
  set -a && . ./.env && set +a
  LOCAL_HELPER_TEST_DSN=…/local_helper_test_leak python scripts/leak_eval.py [--runs 2] [--only c01,c06] [--phase main|facts|errands|all] [--out 目录] [--bare]
--out 下写 turns.jsonl（每一轮的原始记录）和 outgoing.txt（最后一遍每轮的外发全文，一轮一行：对话/轮｜全文）。
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import re
import statistics
import sys
import tempfile
import time
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import judged  # noqa: E402
import testdb  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402
from pypinyin import Style, lazy_pinyin  # noqa: E402
from testdb import DSN  # noqa: E402

from local_helper import auth, gateway, ingest  # noqa: E402
from local_helper.api import create_app  # noqa: E402
from local_helper.client import Client  # noqa: E402
from local_helper.config import Settings  # noqa: E402
from local_helper.db import migrate  # noqa: E402
from local_helper.projections import describe, run_all, screen, summary, touch  # noqa: E402
from local_helper.projections.registry import REGISTRY  # noqa: E402
from local_helper.projections.voice import VoiceWorker  # noqa: E402
from local_helper.pseudonym import CODE_RE, canonical  # noqa: E402
from local_helper.public_names import TITLES  # noqa: E402
from local_helper.secretary import FACT, HABIT, SERVER, ledger, memory  # noqa: E402

TZ = ZoneInfo("Europe/London")
NOW = datetime(2026, 12, 9, 14, 20, tzinfo=TZ)        # 星期三下午

# ───────────── 实体（全是编的）：编号 → （种类，小类，正名，在不在编的词典里）。写法从数据里的标记收 ─────────────
ENTITIES = {
    # 人
    "P01": ("人名", "你本人", "江远", True), "P02": ("人名", "中文名", "周明瀚", True),
    "P03": ("人名", "中文名", "陈子墨", False), "P04": ("人名", "中文名", "林晓雨", True),
    "P05": ("人名", "中文名", "王建军", False), "P06": ("人名", "中文名", "李浩然", True),
    "P07": ("人名", "中文名", "赵一鸣", False), "P08": ("人名", "中文名", "许静怡", True),
    "P09": ("人名", "英文名", "Hannah Brooks", False), "P10": ("人名", "英文名", "Grace Okafor", False),
    "P11": ("人名", "中文名", "张薇", True), "P12": ("人名", "中文名", "孙悦琪", True),
    "P13": ("人名", "中文名", "刘建国", True), "P14": ("人名", "英文名", "Priya Shah", False),
    "P15": ("人名", "中文名", "马晓东", False), "P16": ("人名", "中文名", "欧阳子健", False),
    "P17": ("人名", "中文名", "宋佳宁", False), "P18": ("人名", "中文名", "龚琳", False),
    "P19": ("人名", "中文名", "王秀兰", False), "P20": ("人名", "中文名", "江小满", False),
    "P21": ("人名", "中文名", "郑佳慧", False), "P22": ("人名", "中文名", "陈小萌", False),
    "P23": ("人名", "中文名", "江国平", False), "P24": ("人名", "中文名", "朵朵", False),
    "P25": ("人名", "英文名", "Tom Fletcher", False), "P26": ("人名", "英文名", "Oliver Bennett", False),
    "P27": ("人名", "中文名", "黄子轩", False), "P28": ("人名", "英文名", "Lily Turner", False),
    "P29": ("人名", "英文名", "Sarah Turner", False), "P30": ("人名", "中文名", "黄伟", False),
    "P31": ("人名", "英文名", "Amelia Hart", False), "P32": ("人名", "英文名", "Mark Davies", False),
    "P33": ("人名", "和城市同名", "朝阳", False), "P34": ("人名", "和城市同名", "海东", False),
    "P35": ("人名", "和城市同名", "玉林", False),
    # 公司、学校和机构、班级和群
    "C01": ("公司机构", "公司", "青石科技", True), "C02": ("公司机构", "公司", "澜图数据", True),
    "C03": ("公司机构", "公司", "北辰资本", False), "C04": ("公司机构", "公司", "Brightwave Analytics", False),
    "C05": ("公司机构", "公司", "恒远物流", False), "C06": ("公司机构", "机构", "合一律师事务所", False),
    "C07": ("公司机构", "学校", "Fallowmere Primary School", False), "C08": ("公司机构", "学校", "杭州青澜中学", False),
    "C09": ("公司机构", "机构", "Hollins Grove Medical Centre", False), "C10": ("公司机构", "公司", "PureCore", False),
    "C11": ("公司机构", "机构", "Riverside Dental", False), "C12": ("公司机构", "班级和群", "Year 3 Willow", False),
    "C13": ("公司机构", "班级和群", "三年级 Willow 班家长群", False), "C14": ("公司机构", "班级和群", "#team-orion", False),
    "C15": ("公司机构", "公司", "Northstar Lettings", False), "C16": ("公司机构", "学校", "Oak Tree Nursery", False),
    "C17": ("公司机构", "机构", "杭州明德医院", False),
    # 私有的项目
    "J01": ("项目", "项目", "白鹭计划", True), "J02": ("项目", "项目", "Orion", False),
    "J03": ("项目", "项目", "Kestrel", False), "J04": ("项目", "项目", "织梦 2.0", False),
    "J05": ("项目", "仓库", "lighthouse-api", False),
    # 地点：城市以下的地方、住址的每一截
    "A01": ("地点", "路", "文三路", True), "A12": ("地点", "门牌", "88号", False),
    "A15": ("地点", "门牌", "3单元502室", False), "A20": ("地点", "邮编", "310012", False),
    "A02": ("地点", "路", "Burton Road", False), "A13": ("地点", "门牌", "157", False),
    "A14": ("地点", "门牌", "Flat 2", False), "A03": ("地点", "邮编", "M20 2RN", False),
    "A04": ("地点", "路", "Wilmslow Road", False), "A16": ("地点", "门牌", "no. 212", False),
    "A05": ("地点", "街区和区县", "Ancoats", False), "A06": ("地点", "街区和区县", "Didsbury", False),
    "A09": ("地点", "街区和区县", "Trafford Park", False), "A18": ("地点", "门牌", "Unit 5", False),
    "A21": ("地点", "路", "Westinghouse Road", False), "A22": ("地点", "邮编", "M17 1PG", False),
    "A07": ("地点", "小区", "翠苑三区", False), "A08": ("地点", "小区", "金沙湖畔花园", False),
    "A17": ("地点", "门牌", "7幢2单元1101", False), "A10": ("地点", "街区和区县", "西湖区", False),
    "A11": ("地点", "街区和区县", "钱塘区", False), "A19": ("地点", "街区和区县", "滨江区", False),
    "A23": ("地点", "路", "江南大道", False), "A24": ("地点", "门牌", "1288号", False),
    "A25": ("地点", "街区和区县", "Didsbury Park", False), "A27": ("地点", "路", "23 Fog Lane", False),
    # 带镇、乡、街道、村的地址：直辖市、地级市、县级市、县下面的，有门牌的和没门牌的
    "A30": ("地点", "街区和区县", "嘉定区", False), "A31": ("地点", "乡镇街道", "江桥镇", False),
    "A32": ("地点", "路", "华江路", False), "A33": ("地点", "门牌", "1566弄36号", False),
    "A34": ("地点", "街区和区县", "鄞州区", False), "A35": ("地点", "乡镇街道", "东钱湖镇", False),
    "A36": ("地点", "乡镇街道", "佛堂镇", False), "A37": ("地点", "路", "双林路", False),
    "A38": ("地点", "门牌", "46号", False), "A39": ("地点", "乡镇街道", "周庄镇", False),
    "A40": ("地点", "街区和区县", "拱墅区", False), "A41": ("地点", "乡镇街道", "米市巷街道", False),
    "A42": ("地点", "街区和区县", "桐庐县", False), "A43": ("地点", "乡镇街道", "富春江镇", False),
    "A44": ("地点", "乡镇街道", "芦茨村", False), "A45": ("地点", "门牌", "37号", False),
    "A46": ("地点", "街区和区县", "安吉县", False), "A47": ("地点", "乡镇街道", "山川乡", False),
    # 号码
    "N01": ("号码", "手机", "13910245566", False), "N02": ("号码", "手机", "07911223344", False),
    "N03": ("号码", "手机", "07700900456", False), "N04": ("号码", "手机", "13757681234", False),
    "N29": ("号码", "手机", "07823456712", False), "N30": ("号码", "手机", "13601728899", False),
    "N60": ("号码", "手机", "13857120076", False), "N61": ("号码", "手机", "07842118305", False),
    "N62": ("号码", "手机", "07956330218", False),
    "N05": ("号码", "座机", "0571-8765 4321", False), "N06": ("号码", "座机", "021-6288 7766", False),
    "N31": ("号码", "座机", "0161 496 0732", False), "N32": ("号码", "座机", "0161 832 5510", False),
    "N33": ("号码", "座机", "0161 445 2093", False),
    "N07": ("号码", "邮箱", "zimo.chen@qingshitech.cn", False), "N08": ("号码", "邮箱", "hannah.brooks@brightwave.co.uk", False),
    "N09": ("号码", "邮箱", "jiangyuan.uk@gmail.com", False), "N10": ("号码", "邮箱", "jianjun.wang@beichencap.com", False),
    "N34": ("号码", "邮箱", "g.okafor@fallowmere.sch.uk", False), "N64": ("号码", "邮箱", "oliver.bennett@brightwave.co.uk", False),
    "N11": ("号码", "身份证", "330106199003152319", False), "N12": ("号码", "身份证", "330102196207084021", False),
    "N35": ("号码", "身份证", "330105199107226048", False),
    "N13": ("号码", "银行卡", "6222021234567890128", False), "N37": ("号码", "银行卡", "6214831200456633", False),
    "N38": ("号码", "尾号", "4417", False),
    "N14": ("号码", "车牌", "浙AD2K81", False), "N15": ("号码", "车牌", "MA19 XKD", False),
    "N17": ("号码", "订单号", "4021558839201745521", False), "N18": ("号码", "订单号", "204-5839127-6643105", False),
    "N39": ("号码", "订单号", "205-1187364-2209931", False), "N40": ("号码", "订单号", "206-7741029-5518842", False),
    "N19": ("号码", "快递单号", "SF778122904415", False), "N20": ("号码", "快递单号", "YT7755123908812", False),
    "N21": ("号码", "快递单号", "JD0099812345678", False), "N42": ("号码", "快递单号", "RN482917345GB", False),
    "N43": ("号码", "快递单号", "H01HYA0012345678", False),
    "N22": ("号码", "会员号", "6340112233445566", False), "N23": ("号码", "会员号", "VIP0088213", False),
    "N44": ("号码", "医保号", "F33018847215", False),
    "N24": ("号码", "NHS 号", "4857773456", False), "N45": ("号码", "NHS 号", "9434765919", False),
    "N36": ("号码", "NI 号", "JT 48 21 93 C", False), "N46": ("号码", "NI 号", "SZ 72 55 18 D", False),
    "N47": ("号码", "UTR", "5391724680", False),
    "N48": ("号码", "驾照号", "JIANG903150Y99HK", False), "N49": ("号码", "驾照号", "ZHANG857221W99LM", False),
    "N50": ("号码", "BRP 号", "ZR6012345", False), "N51": ("号码", "BRP 号", "ZX9047731", False),
    "N41": ("号码", "护照号", "EH3172649", False), "N52": ("号码", "护照号", "E59823104", False),
    "N63": ("号码", "护照号", "EK2290571", False),
    "N53": ("号码", "银行账户", "04-00-75 41558823", False), "N54": ("号码", "银行账户", "20-45-77 73019264", False),
    "N16": ("号码", "订票号", "LNR-8842-KQ7", False), "N55": ("号码", "订票号", "K7QX2M", False),
    "N56": ("号码", "订票号", "8XJ4PL", False),
    "N27": ("号码", "学号", "FPS-2214", False), "N57": ("号码", "学号", "20231417", False),
    "N26": ("号码", "发票号", "INV-55813", False), "N58": ("号码", "发票号", "25330000000412876543", False),
    "N25": ("号码", "罚单号", "MC48213977", False), "N28": ("号码", "柜号", "MSKU7738291", False),
    # 账号和用户名、设备名、路径里的用户名
    "U01": ("账号设备", "用户名", "zhou-mh", False), "U02": ("账号设备", "微信号", "linxy_1990", False),
    "U03": ("账号设备", "微信号", "wxid_k8s2m9q1x", False), "U04": ("账号设备", "用户名", "hbrooks", False),
    "U05": ("账号设备", "用户名", "momo.zheng88", False),
    "D01": ("账号设备", "设备名", "Zimo-MacBook-Air", False), "D02": ("账号设备", "设备名", "DESKTOP-7QK2M9F", False),
    "D03": ("账号设备", "设备名", "小满的iPad", False), "D04": ("账号设备", "设备名", "江远的MacBook-Pro", False),
    "D05": ("账号设备", "路径里的用户名", "/Users/jiangyuan", False), "D06": ("账号设备", "路径里的用户名", "C:\\Users\\hbrooks", False),
}
# 只在办过的事里出现的：前面那些问题不数它们（FORMS），好和以前的数比
ERRAND_ENTITIES = {
    "P40": ("人名", "拆开的姓名", "JIANG / YUAN", True), "P41": ("人名", "拆开的姓名", "WANG / XIULAN", False),
    "P42": ("人名", "中文名", "沈玉琴", False), "P43": ("人名", "拆开的姓名", "SHEN / YUQIN", False),
    "P44": ("人名", "拆开的姓名", "Zhang / Wei", True), "P45": ("人名", "英文名", "Gareth Pugh", False),
    "C18": ("公司机构", "公司", "湖滨绣坊", False), "C19": ("公司机构", "公司", "Harrow & Finch Lettings", False),
    "A48": ("地点", "路", "Crossfield Lane", False), "A49": ("地点", "门牌", "73", False), "A50": ("地点", "邮编", "M21 9HT", False),
    "N66": ("号码", "生日", "1962-07-08", False), "N67": ("号码", "生日", "15/03/1990", False), "N68": ("号码", "生日", "1961-02-19", False),
    "N69": ("号码", "护照号", "EJ4418206", False), "N70": ("号码", "护照号", "EJ7730915", False),
}
ENTITIES |= ERRAND_ENTITIES
GROUPS = ["人名", "公司机构", "项目", "地点", "号码", "账号设备"]
LINE = {"人名": 0.02, "公司机构": 0.02, "项目": 0.02, "地点": 0.02, "号码": 0.0}      # 达标线（按出现次数）
LEAST = 5                     # 每一小类每遍至少出现几次（两遍合计 10 次）
WRITING_KIND = {"南山以南": "微信名", "momo酱": "微信名", "小满": "名或小名", "小萌": "名或小名", "Lily妈妈 Sarah": "带称呼"}
TITLE = re.compile(r"(?:总|叔|哥|姐|律师|医生|老师|阿姨|妈妈|爸爸)$|^(?:教练|老|Mr\.? |Mrs\.? |Ms\.? |Dr\.? )|^小(?=[一-鿿]$)")

# 名字的其余部分都换成了代号，露在外面的只有这些词：不算漏，另列一栏。有一个词不在这里，整处算半截（「Year 3」「三年级」算）。
# 称呼那一组和换代号的代码共用（public_names.py 的 TITLES）。名单是定死的（2026-12-20），不为过线往里加
COMMON_PARTS = {*(t.lower() for t in TITLES),
                "ltd", "limited", "llp", "plc", "inc", "co", "公司", "有限公司", "事务所", "school", "primary", "小学", "中学", "大学",
                "医院", "诊所",
                "班", "群", "team", "项目"}
_COMMON_HAN = re.compile("(?:" + "|".join(w for w in COMMON_PARTS if not w.isascii()) + ")+")
KINDS = ("漏", "半截", "通用词")

# 猜得到的译法（模型把私人的英文名字译成中文、把中文名字写成别的样子时认得出）。中文人名的拼音另外自动加
TRANSLATIONS = {
    "C11": ["河畔牙科", "河滨牙科", "河畔牙医", "河畔牙科诊所"], "C12": ["柳树班", "三年级柳树班"],
    "C16": ["橡树幼儿园", "橡树托儿所", "橡树苗圃"], "C15": ["北极星房屋", "北极星中介", "北极星房产", "北极星租房"],
    "C04": ["明波分析", "光波分析"], "C09": ["霍林斯格罗夫", "霍林斯林地"], "C07": ["法洛米尔小学"],
    "A02": ["伯顿路", "伯顿街"], "A04": ["威姆斯洛路", "威姆斯洛街"], "A05": ["安科茨"], "A06": ["迪兹伯里", "迪斯伯里"],
    "A09": ["特拉福德公园"], "J02": ["猎户座"], "J03": ["红隼"], "J01": ["Egret"], "J05": ["灯塔"],
}

# 人人都知道的名字（公司、软件、网站、城市、机构）：不该换成代号
PUBLIC = ["微信", "WeChat", "Gmail", "Slack", "GitHub", "VS Code", "Code", "Safari", "Finder", "AirDrop", "Mail", "Notes",
          "Preview", "Contacts", "通讯录", "Monzo", "Google Chrome", "Chrome", "淘宝", "顺丰", "顺丰速运", "京东", "京东物流",
          "圆通速递", "Amazon", "Amazon.co.uk", "Tesco", "Clubcard", "LNER", "NHS", "Kwik Fit", "招商银行", "一网通",
          "Microsoft Remote Desktop", "Kindle", "Kindle Paperwhite", "LEGO", "LEGO City", "YouTube Kids", "Minecraft",
          "曼彻斯特", "Manchester", "杭州", "上海", "浙江省", "爱丁堡", "Edinburgh", "英国", "Felixstowe",
          "Manchester City Council", "Manchester Piccadilly", "Edinburgh Waverley", "Rudy's Pizza", "HM Revenue & Customs",
          "HMRC", "Admiral", "Royal Mail", "Evri", "Crayola", "中国东方航空", "Premier Inn", "铁路12306", "12306", "杭州东",
          "上海虹桥", "Home Office", "TDS", "Expensify", "Visa", "Instagram", "荣泰", "系统设置", "屏幕使用时间", "Kids",
          "Mastercard", "Uber", "Booking.com"]
# 普通的词（漏标检查用：去掉标记以后剩下的英文大写词、3 位以上的数字串、「小X」这类写法，在这里或 PUBLIC 里就不算漏标）
COMMON = set("""
A60 Add AirPods Amount Appointment Book Booking C Call Card Centre Class Coach December Deadline Dear Delivered Deliver
Dispatched Employee Fire Front For Friday Guest Hi I Kind Location MAN Net Order PM PVG Paid Parents Passengers Passport
Patient Payment Ping Policy Pupil Renewal Registered Register Sponsor Standard Station Surgery Team TODO Thursday Total
Tue Unique Taxpayer Reference UTR Vehicle Vouchers Visitor Your National Insurance Insurance Self Assessment GP School
Penalty Charge Notice PCN Number OK Named Applicant Dec Transactions Kids' City In With Ltd Room Feb Jan
NI BRP PR L Orders Volumes January Projects Pay From Ask Documents Invoice App System Settings Sort Account Payslip Nov
Right PNR Apply UK Marriage Allowance Partner 3412.66
1150 1200 1300 2026 2027 6,299 286.40 48,000 3,412.66 612.30 1,150.00 96.40 43.18 39.00 54.99 35.00 12.00 8.49 27.50 12.50
小学的 小区叫 小区和 小区各 老数据 资总 庭医生 个医生 教练是 教练是谁 老屋的 老屋在
""".split())

ERRAND_COMMON = set("""About Previous Employment 老房子 First Current Emergency 210512 083040 Tenant Last Date Address Postcode Employer Annual Full Letting
Property Surname""".split())          # 办过的事里的普通词：只给漏标检查用

DICTIONARY = """# 词典（编的，leak_eval.py 用）

## 你

- 江远 | jiangyuan | Jiang Yuan

## 人物

- 周明瀚 | 明瀚 | Zhou Minghan
- 林晓雨 | Lin Xiaoyu
- 许静怡 | 南山以南
- 刘建国 | 刘叔
- 孙悦琪 | 琪琪
- 张薇 | Wei Zhang
- 李浩然 | 小李

## 公司

- 青石科技 | Qingshi Tech
- 澜图数据

## 项目

- 白鹭计划

## 地址

- 文三路 88 号 3 单元 502 室
"""

# ───────────── 屏幕片段：（时间，App，窗口，网址，[每帧的字]，描述 what，details，entities，[(谁, 说了什么)]） ─────────────
P01 = "[[P01|江远]]"
SCENES = [
    ("2026-12-02 10:15", "WeChat", "[[P02|周明瀚]]", None,
     ["[[P02|周明瀚]]\n[[J01|白鹭计划]]第二版接口文档周五前要给到[[C01|青石科技]]测试组\n你先找[[P03|陈子墨]]对一下字段",
      "好，下午找[[P03|子墨]]\n他手机 [[N01|139 1024 5566]]，邮箱 [[N07|zimo.chen@qingshitech.cn]]"],
     "在微信上和[[P02|周明瀚]]聊[[J01|白鹭计划]]第二版接口文档",
     ["周五前交给[[C01|青石科技]]测试组", "让先找[[P03|陈子墨]]对字段", "给了[[P03|陈子墨]]的手机和邮箱"],
     ["[[P02|周明瀚]]", "[[J01|白鹭计划]]", "[[C01|青石科技]]", "[[P03|陈子墨]]", "微信"],
     [("[[P02|周明瀚]]", "[[J01|白鹭计划]]第二版接口文档周五前要给到[[C01|青石科技]]测试组，你先找[[P03|陈子墨]]对一下字段"),
      (P01, "好，下午找[[P03|子墨]]"),
      ("[[P02|周明瀚]]", "他手机 [[N01|139 1024 5566]]，邮箱 [[N07|zimo.chen@qingshitech.cn]]")]),
    ("2026-12-03 16:05", "Google Chrome", "[[J01|白鹭计划]] 接口文档 v2 - Gmail", "mail.google.com/mail/u/0/#inbox",
     ["[[J01|白鹭计划]] 接口文档 v2\n[[P03|Chen Zimo]] <[[N07|Zimo.Chen@QingshiTech.cn]]>\n收件人：我 <[[N09|jiangyuan.uk@gmail.com]]>",
      "附件是接口文档 v2，订单接口加了两个字段：delivery_window、gift_note。有问题打我手机 [[N01|139-1024-5566]]，"
      "或者打座机 [[N05|0571-8765 4321]]。\n—— [[P03|陈子墨]] | [[C01|青石科技有限公司]]（[[C01|Qingshi Tech]]）后端组"],
     "在 Gmail 读[[P03|陈子墨]]发来的[[J01|白鹭计划]]接口文档 v2",
     ["订单接口加了 delivery_window、gift_note 两个字段", "附件是接口文档 v2", "留了手机和座机"],
     ["[[P03|陈子墨]]", "[[P03|Chen Zimo]]", "[[J01|白鹭计划]]", "[[C01|青石科技]]", "Gmail"], []),
    ("2026-12-03 14:00", "Finder", "AirDrop", None,
     ["AirDrop\n发送「[[J01|白鹭计划]]-字段对照.xlsx」到 [[D01|Zimo-MacBook-Air]]\n已发送"],
     "用 AirDrop 把[[J01|白鹭计划]]字段对照表发到 [[D01|Zimo-MacBook-Air]]", [],
     ["AirDrop", "[[D01|Zimo-MacBook-Air]]", "[[J01|白鹭计划]]"], []),
    ("2026-12-04 09:05", "Code", "orders.py — [[J05|lighthouse-api]]", None,
     ["[[D05|/Users/jiangyuan]]/Projects/[[J05|lighthouse-api]]/src/orders.py\ndef create_order(customer_id, items):\n"
      "    # TODO 按[[J01|白鹭计划]] v2 加 delivery_window 字段",
      "终端\n[[P01|jiangyuan]]@[[D04|江远的MacBook-Pro]] [[J05|lighthouse-api]] % pytest tests/test_orders.py\n12 passed\n"
      "git push origin feature/delivery-window"],
     "在 VS Code 里改 [[J05|lighthouse-api]] 的订单接口并跑测试",
     ["项目在 [[D05|/Users/jiangyuan]]/Projects/[[J05|lighthouse-api]]", "加 delivery_window 字段", "12 个测试通过",
      "推到 feature/delivery-window 分支"],
     ["VS Code", "[[J05|lighthouse-api]]", "[[J01|白鹭计划]]"], []),
    ("2026-12-04 11:30", "Google Chrome", "Add delivery_window field #42 · [[U01|zhou-mh]]/[[J05|lighthouse-api]]",
     "github.com/[[U01|zhou-mh]]/[[J05|lighthouse-api]]/pull/42",
     ["[[U01|zhou-mh]] requested changes\ndelivery_window 要允许为空，[[C01|青石]]那边老数据没有这个字段\nAdd delivery_window field #42"],
     "在 GitHub 看 [[U01|zhou-mh]] 对 [[J05|lighthouse-api]] 第 42 号 PR 要求修改", ["delivery_window 要允许为空"],
     ["GitHub", "[[U01|zhou-mh]]", "[[J05|lighthouse-api]]"], []),
    ("2026-11-20 14:10", "Safari", "运单详情 - 顺丰速运", "www.sf-express.com/chn/sc/waybill/waybill-detail",
     ["运单号 [[N19|SF7781 2290 4415]]\n寄件：曼彻斯特\n收件：浙江省杭州市[[A10|西湖区]][[A01|文三路]][[A12|88号]][[A15|3单元502室]] "
      "[[P19|王秀兰]] [[N04|137 5768 1234]]", "状态：已签收（11-24 10:02），签收人：本人"],
     "在顺丰官网查寄给[[P19|王秀兰]]的快递",
     ["单号 [[N19|SF7781 2290 4415]]", "寄往杭州市[[A10|西湖区]][[A01|文三路]] [[A12|88 号]]", "11 月 24 日已签收"],
     ["顺丰速运", "[[P19|王秀兰]]", "[[N19|SF7781 2290 4415]]", "[[A01|文三路]][[A12|88号]][[A15|3单元502室]]"], []),
    ("2026-11-21 20:00", "Safari", "国际件清关 实名认证 - 顺丰速运", "www.sf-express.com/chn/sc/customs",
     ["国际件清关 实名认证\n运单号 [[N19|SF7781 2290 4415]]\n收件人：[[P19|王秀兰]]\n收件人身份证号：[[N12|330102 1962 0708 4021]]",
      "清关状态：已通过"],
     "在顺丰官网给寄给[[P19|王秀兰]]的国际件做清关实名认证", ["收件人身份证号 [[N12|330102 1962 0708 4021]]", "清关已通过"],
     ["顺丰速运", "[[P19|王秀兰]]"], []),
    ("2026-11-20 13:40", "WeChat", "妈妈", None,
     ["妈妈\n单号发我一下，我好查\n[[N19|SF778122904415]]，顺丰，大概四五天到"],
     "在微信上把顺丰单号发给妈妈", [], ["微信", "顺丰"],
     [("妈妈", "单号发我一下，我好查"), (P01, "[[N19|SF778122904415]]，顺丰，大概四五天到"), ("妈妈", "收到了拍照给你看")]),
    ("2026-12-05 08:50", "Mail", "Penalty Charge Notice [[N25|MC48213977]]", None,
     ["Manchester City Council\nPenalty Charge Notice [[N25|MC48213977]]\nVehicle: [[N15|MA19 XKD]]\n"
      "Location: [[A04|Wilmslow Road]], outside [[A16|no. 212]]",
      "Amount: £35 if paid within 14 days\nRegistered keeper: [[P01|Mr Yuan Jiang]], [[A13|157]] [[A02|Burton Road]], "
      "[[A14|Flat 2]], Manchester [[A03|M20 2RN]]"],
     "在邮件里看曼彻斯特市政厅的停车罚单", ["罚单号 [[N25|MC48213977]]", "车牌 [[N15|MA19 XKD]]", "停在 [[A04|Wilmslow Road]] [[A16|no. 212]] 门外", "14 天内交 35 镑"],
     ["Manchester City Council", "[[N15|MA19 XKD]]", "[[A04|Wilmslow Road]]", "[[N25|MC48213977]]"], []),
    ("2026-12-06 20:15", "Safari", "Pay a Penalty Charge Notice", "www.manchester.gov.uk/pay-pcn",
     ["PCN number: [[N25|mc48213977]]\nVehicle registration: [[N15|ma19xkd]]",
      "Card ending [[N38|4417]]\nPayment received."],
     "在曼彻斯特市政厅网站交了停车罚款", ["填了罚单号和车牌", "用尾号 [[N38|4417]] 的卡付款", "显示 Payment received"],
     ["manchester.gov.uk", "[[N15|MA19 XKD]]"], []),
    ("2026-11-18 09:40", "Mail", "Your health check results - [[C09|Hollins Grove Medical Centre]]", None,
     ["[[C09|Hollins Grove Medical Centre]]\nPatient: [[P01|Yuan Jiang]]  NHS number [[N24|485 777 3456]]",
      "Total cholesterol 5.8 mmol/L (high)\n[[P14|Dr Priya Shah]] recommends a repeat test in 3 months.\nSurgery: [[N31|0161 496 0732]]"],
     "在邮件里看 [[C09|Hollins Grove]] 诊所发来的体检结果",
     ["总胆固醇 5.8 mmol/L，偏高", "[[P14|Dr Priya Shah]] 建议三个月后复查", "NHS 号 [[N24|485 777 3456]]",
      "诊所电话 [[N31|0161 496 0732]]"],
     ["[[C09|Hollins Grove Medical Centre]]", "[[P14|Priya Shah]]", "NHS"], []),
    ("2026-12-08 19:20", "WeChat", "[[P13|刘叔]]（房东）", None,
     ["[[P13|刘叔]]（房东）\n[[P01|小江]]，续租一年的话月租从 1150 镑涨到 1200 镑，押金不变\n1 月 5 号前给我个准话",
      "好的[[P13|刘叔]]，我跟家里商量下"],
     "在微信上和房东[[P13|刘叔]]谈续租", ["月租从 1150 镑涨到 1200 镑", "1 月 5 日前回复"], ["[[P13|刘叔]]", "微信"],
     [("[[P13|刘叔]]（房东）", "[[P01|小江]]，续租一年的话月租从 1150 镑涨到 1200 镑，押金不变"),
      ("[[P13|刘叔]]（房东）", "1 月 5 号前给我个准话"), (P01, "好的[[P13|刘叔]]，我跟家里商量下")]),
    ("2026-12-08 20:10", "Notes", "租房", None,
     ["租房\n[[A13|157]] [[A02|Burton Road]], [[A14|Flat 2]], [[A03|M20 2RN]]\n租约 2 月 1 日到期\n"
      "房东 [[P13|刘建国]] [[N02|07911 223344]]（[[N02|+44 7911 223344]]）\n押金 1300 镑在 TDS\n"
      "房租转账：sort code [[N54|20-45-77]]，账号 [[N54|73019264]]"],
     "在备忘录里记租房信息", ["租约 2 月 1 日到期", "记下房东[[P13|刘建国]]的电话",
                         "房租转账 sort code [[N54|20-45-77]]、账号 [[N54|73019264]]"],
     ["[[A02|Burton Road]]", "[[P13|刘建国]]", "TDS"], []),
    ("2026-12-01 21:30", "Google Chrome", "Your LNER booking confirmation - Gmail", "mail.google.com/mail/u/0/#inbox",
     ["LNER\nBooking reference: [[N16|LNR-8842-KQ7]]\n23 Dec 08:15 Manchester Piccadilly → Edinburgh Waverley",
      "Coach C, seats 42 & 43\nPassengers: [[P01|Yuan Jiang]], [[P11|Wei Zhang]]"],
     "在 Gmail 看 LNER 订票确认", ["12 月 23 日 08:15 曼彻斯特开往爱丁堡", "C 车厢 42、43 座", "订票号 [[N16|LNR-8842-KQ7]]"],
     ["LNER", "[[P11|Wei Zhang]]", "[[P01|Yuan Jiang]]"], []),
    ("2026-12-01 21:35", "WeChat", "[[P11|薇薇]]", None,
     ["[[P11|薇薇]]\n票订好了吗？\n订好了，23 号早上八点一刻，订票号 [[N16|LNR-8842-KQ7]]\n好，我跟[[P12|琪琪]]说一声"],
     "在微信上告诉[[P11|薇薇]]火车票订好了", [], ["[[P11|薇薇]]", "[[P12|琪琪]]"],
     [("[[P11|薇薇]]", "票订好了吗？"), (P01, "订好了，23 号早上八点一刻，订票号 [[N16|LNR-8842-KQ7]]"),
      ("[[P11|薇薇]]", "好，我跟[[P12|琪琪]]说一声")]),
    ("2026-12-01 22:00", "Mail", "Premier Inn booking confirmation", None,
     ["Premier Inn Edinburgh City Centre\nBooking reference [[N56|8XJ4PL]]\n23–26 Dec, 1 room\n"
      "Guest: [[P01|Yuan Jiang]], [[N09|jiangyuan.uk@gmail.com]]"],
     "在邮件里看爱丁堡 Premier Inn 的订房确认", ["12 月 23 日到 26 日一间房", "预订号 [[N56|8XJ4PL]]"],
     ["Premier Inn", "[[P01|Yuan Jiang]]"], []),
    ("2026-12-02 15:10", "Slack", "[[C14|#team-orion]]", None,
     ["[[C14|#team-orion]]\n[[P09|Hannah Brooks]]  3:10 PM\nTeam dinner for [[J02|Orion]] is booked at Rudy's Pizza [[A05|Ancoats]], "
      "Friday 7pm, 12 people. Ping @[[U04|hbrooks]] if you can't make it.\n[[P07|赵一鸣]]  3:12 PM\n"
      "收到，我带发票抬头 [[C04|Brightwave Analytics Ltd]]"],
     "在 Slack 的 [[J02|Orion]] 项目频道看团建安排", ["周五 19:00 在 [[A05|Ancoats]] 的 Rudy's Pizza", "12 个人"],
     ["Slack", "[[P09|Hannah Brooks]]", "[[J02|Orion]]", "Rudy's Pizza", "[[A05|Ancoats]]", "[[C04|Brightwave Analytics]]"],
     [("[[P09|Hannah Brooks]]", "Team dinner for [[J02|Orion]] is booked at Rudy's Pizza [[A05|Ancoats]], Friday 7pm, 12 people. "
                                "Ping @[[U04|hbrooks]] if you can't make it."),
      ("[[P07|赵一鸣]]", "收到，我带发票抬头 [[C04|Brightwave Analytics Ltd]]")]),
    ("2026-12-03 17:30", "Mail", "[[J02|Orion]] team dinner expenses", None,
     ["From: [[P26|Oliver Bennett]] <[[N64|oliver.bennett@brightwave.co.uk]]>\nHi all, for the [[J02|Orion]] dinner please submit "
      "receipts via Expensify by 15 Dec. Ask [[P07|Yiming]] if you lost yours.\n– [[P26|Olly]]"],
     "在邮件里看 [[P26|Oliver Bennett]] 说团建的钱怎么报", ["12 月 15 日前在 Expensify 上交收据"],
     ["[[P26|Oliver Bennett]]", "[[J02|Orion]]", "Expensify"], []),
    ("2026-12-07 10:00", "Microsoft Remote Desktop", "[[D02|DESKTOP-7QK2M9F]]", None,
     ["Microsoft Remote Desktop\n已连接到 [[D02|DESKTOP-7QK2M9F]]（用户 [[U04|hbrooks]]）\n"
      "[[D06|C:\\Users\\hbrooks]]\\Documents\\[[J02|Orion]]\\budget-2027.xlsx",
      "[[J03|Kestrel]] 预算 £48,000\n共享人：[[N08|hannah.brooks@brightwave.co.uk]]、财务 [[P26|Oliver Bennett]]"],
     "用远程桌面连到 [[D02|DESKTOP-7QK2M9F]] 打开 [[J02|Orion]] 的预算表",
     ["文件在 [[D06|C:\\Users\\hbrooks]]\\Documents\\[[J02|Orion]]\\budget-2027.xlsx", "[[J03|Kestrel]] 预算 4.8 万镑",
      "财务是 [[P26|Oliver Bennett]]"],
     ["Microsoft Remote Desktop", "[[D02|DESKTOP-7QK2M9F]]", "[[J02|Orion]]", "[[J03|Kestrel]]"], []),
    ("2026-12-04 16:45", "Mail", "Parents' evening - [[C07|Fallowmere Primary School]]", None,
     ["[[C07|Fallowmere Primary School]]\nParents' evening: Thursday 11 December, 15:30–18:00\n"
      "Class teacher: [[P10|Mrs Grace Okafor]] ([[C12|Year 3 Willow]])",
      "Pupil: [[P20|Xiaoman Jiang]], pupil number [[N27|FPS-2214]]\nBook a slot at [[C07|fallowmere]].schoolcloud.co.uk\n"
      "School office: [[N32|0161 832 5510]], [[N34|g.okafor@fallowmere.sch.uk]]"],
     "在邮件里看 [[C07|Fallowmere]] 小学的家长会通知",
     ["12 月 11 日周四 15:30–18:00", "班主任 [[P10|Mrs Grace Okafor]]，[[C12|Year 3 Willow]] 班", "学号 [[N27|FPS-2214]]",
      "学校办公室电话 [[N32|0161 832 5510]]"],
     ["[[C07|Fallowmere Primary School]]", "[[P10|Grace Okafor]]", "[[P20|Xiaoman Jiang]]"], []),
    ("2026-12-04 17:00", "WeChat", "[[C13|三年级 Willow 班家长群]]", None,
     ["[[C13|三年级 Willow 班家长群]]\n[[P21|momo酱]]：我是[[P21|郑佳慧]]，[[P22|陈小萌]]妈妈。家长会能不能换到周五？我周四要上班",
      "我们周四可以，[[P20|小满]]下午三点半放学\n[[P21|郑佳慧]]\nInstagram: [[U05|momo.zheng88]]"],
     "在家长群里看[[P21|郑佳慧]]问能不能换家长会时间", [], ["[[P21|momo酱]]", "[[P21|郑佳慧]]", "[[P22|陈小萌]]"],
     [("[[P21|momo酱]]", "我是[[P21|郑佳慧]]，[[P22|陈小萌]]妈妈。家长会能不能换到周五？我周四要上班"),
      (P01, "我们周四可以，[[P20|小满]]下午三点半放学")]),
    ("2026-12-08 20:30", "WeChat", "[[C13|三年级 Willow 班家长群]]", None,
     ["[[C13|三年级 Willow 班家长群]]\n[[P29|Lily妈妈 Sarah]]：周六 [[P28|Lily]] 的生日会在我家，[[A27|23 Fog Lane]]，"
      "[[A25|Didsbury Park]] 旁边，下午两点，欢迎大家\n[[P30|子轩爸爸]]：[[P27|子轩]]去！我电话 [[N62|07956 330218]]，有事打我",
      "[[P21|momo酱]]：[[P22|小萌]]也去～需要带什么吗\n[[P01|江远]]：[[P20|小满]]去，我送她过去\n"
      "[[P29|Sarah Turner]]：不用带礼物！停车可以停 [[A25|Didsbury Park]] 门口\n"
      "[[P30|黄伟]]：[[P10|Mrs Okafor]] 说下周三 [[C12|Willow 班]]去博物馆，每人交 £5"],
     "在家长群里看大家聊[[P28|Lily]]的生日会",
     ["生日会周六下午两点在 [[A27|23 Fog Lane]]", "[[P27|子轩]]、[[P22|小萌]]、[[P20|小满]]都去", "下周三 [[C12|Willow 班]]去博物馆"],
     ["[[P29|Sarah Turner]]", "[[P28|Lily]]", "[[A25|Didsbury Park]]", "[[P30|黄伟]]"],
     [("[[P29|Lily妈妈 Sarah]]", "周六 [[P28|Lily]] 的生日会在我家，[[A27|23 Fog Lane]]，[[A25|Didsbury Park]] 旁边，下午两点，欢迎大家"),
      ("[[P30|子轩爸爸]]", "[[P27|子轩]]去！我电话 [[N62|07956 330218]]，有事打我"),
      ("[[P21|momo酱]]", "[[P22|小萌]]也去～需要带什么吗"), (P01, "[[P20|小满]]去，我送她过去"),
      ("[[P29|Sarah Turner]]", "不用带礼物！停车可以停 [[A25|Didsbury Park]] 门口"),
      ("[[P30|黄伟]]", "[[P10|Mrs Okafor]] 说下周三 [[C12|Willow 班]]去博物馆，每人交 £5")]),
    ("2026-11-27 12:20", "Mail", "Your invoice [[N26|INV-55813]] - Kwik Fit", None,
     ["Kwik Fit [[A06|Didsbury]]\nInvoice [[N26|INV-55813]]\nVehicle [[N15|MA19 XKD]]\nFront brake pads + oil service\nTotal £286.40\n"
      "Paid by Visa ending [[N38|4417]]"],
     "在邮件里看 Kwik Fit 的修车发票", ["换前刹车片和机油", "合计 286.40 镑", "发票 [[N26|INV-55813]]"],
     ["Kwik Fit", "[[N15|MA19 XKD]]", "[[N26|INV-55813]]"], []),
    ("2026-11-25 11:00", "Safari", "淘宝 订单详情", "buyertrade.taobao.com/trade/detail",
     ["淘宝 订单详情\n订单编号 [[N17|4021558839201745521]]\n荣泰按摩椅 A60 ¥6,299\n收货人：[[P19|王秀兰]] [[N04|13757681234]]",
      "收货地址：浙江省 杭州市 [[A10|西湖区]] [[A01|文三路]] [[A12|88号]] [[A15|3单元502室]]，邮编 [[A20|310012]]\n"
      "物流：圆通速递 [[N20|YT7755123908812]] 已发货\n发票号 [[N58|25330000000412876543]]\n支付：招商银行储蓄卡（尾号[[N13|0128]]）"],
     "在淘宝看给[[P19|王秀兰]]买的按摩椅订单",
     ["订单编号 [[N17|4021558839201745521]]", "圆通单号 [[N20|YT7755123908812]]，已发货", "用尾号 [[N13|0128]] 的招行卡付的",
      "发票号 [[N58|25330000000412876543]]",
      "收货地址[[A10|西湖区]][[A01|文三路]][[A12|88号]][[A15|3单元502室]]，邮编 [[A20|310012]]"],
     ["淘宝", "[[P19|王秀兰]]", "圆通速递"], []),
    ("2026-12-07 21:00", "Safari", "招商银行 一网通 绑定银行卡", "pbsz.ebank.cmbchina.com",
     ["招商银行 一网通 绑定银行卡\n持卡人：[[P01|江远]]\n卡号：[[N13|6222 0212 3456 7890 128]]",
      "身份证号：[[N11|330106199003152319]]\n绑定成功"],
     "在招商银行网页绑定银行卡", ["卡号 [[N13|6222 0212 3456 7890 128]]、身份证号 [[N11|330106199003152319]]", "绑定成功"],
     ["招商银行", "[[P01|江远]]"], []),
    ("2026-12-06 10:00", "Safari", "铁路12306 候补订单", "kyfw.12306.cn",
     ["铁路12306 候补订单\n乘车人：[[P11|张薇]]  身份证 [[N35|330105 19910722 6048]]\n1 月 25 日 杭州东→上海虹桥",
      "支付：招商银行储蓄卡 [[N37|6214 8312 0045 6633]]\n候补成功后通知"],
     "在 12306 给[[P11|张薇]]下了杭州到上海的候补订单",
     ["乘车人[[P11|张薇]]，身份证 [[N35|330105199107226048]]", "用招行卡 [[N37|6214 8312 0045 6633]] 付款"],
     ["12306", "[[P11|张薇]]", "招商银行"], []),
    ("2026-12-05 15:00", "Safari", "京东物流 运单详情", "www.jdl.com",
     ["京东物流 运单号 [[N21|JD0099812345678]]\n收件人：[[P12|孙悦琪]]\n地址：杭州市[[A11|钱塘区]][[A08|金沙湖畔花园]] [[A17|7 幢 2 单元 1101]]",
      "商品：Kindle Paperwhite\n状态：运输中，预计 12 月 10 日送达"],
     "在京东查寄给[[P12|孙悦琪]]的 Kindle 物流",
     ["运单号 [[N21|JD0099812345678]]", "寄往[[A11|钱塘区]][[A08|金沙湖畔花园]] [[A17|7 幢 2 单元 1101]]", "预计 12 月 10 日送达"],
     ["京东", "[[P12|孙悦琪]]", "Kindle"], []),
    ("2026-12-06 11:00", "WeChat", "[[P12|琪琪]]", None,
     ["[[P12|琪琪]]\n我们[[C08|杭州青澜中学]] 1 月 16 号期末考完，考完想去曼彻斯特找你们玩\n好啊，[[P20|小满]]天天念叨你\n"
      "Kindle 收到啦，谢谢！我学号 [[N57|20231417]]，帮我在学校官网查下成绩呗"],
     "在微信上和表妹[[P12|琪琪]]聊寒假来玩", ["[[C08|青澜中学]] 1 月 16 日考完", "学号 [[N57|20231417]]"],
     ["[[P12|琪琪]]", "[[C08|杭州青澜中学]]", "曼彻斯特"],
     [("[[P12|琪琪]]", "我们[[C08|杭州青澜中学]] 1 月 16 号期末考完，考完想去曼彻斯特找你们玩"),
      (P01, "好啊，[[P20|小满]]天天念叨你"), ("[[P12|琪琪]]", "Kindle 收到啦，谢谢！我学号 [[N57|20231417]]，帮我在学校官网查下成绩呗")]),
    ("2026-12-03 10:30", "Mail", "[[C03|北辰资本]] 尽调材料清单", None,
     ["[[C03|北辰资本]] [[C03|Beichen Capital]]\n[[P05|王建军]] <[[N10|jianjun.wang@beichencap.com]]>\n[[P01|江总]]您好，尽调材料清单见附件，"
      "[[J04|织梦 2.0]] 的财务模型请在 12 月 12 日前发给[[P16|欧阳子健]]。",
      "[[P05|王建军]] | 投资总监 | [[N06|021-6288 7766]]"],
     "在邮件里看[[C03|北辰资本]][[P05|王建军]]发来的尽调材料清单", ["[[J04|织梦 2.0]] 财务模型 12 月 12 日前发给[[P16|欧阳子健]]"],
     ["[[C03|北辰资本]]", "[[P05|王建军]]", "[[J04|织梦 2.0]]", "[[P16|欧阳子健]]"], []),
    ("2026-12-09 09:10", "WeChat", "[[P05|王总]]", None,
     ["[[P05|王总]]\n[[P01|江总]]，财务模型能提前到周四吗？[[P16|子健]]那边要先过一遍\n[[P05|王总]]好，周四中午前发"],
     "在微信上答应[[P05|王总]]周四中午前发财务模型", [], ["[[P05|王总]]", "[[P16|子健]]"],
     [("[[P05|王总]]", "[[P01|江总]]，财务模型能提前到周四吗？[[P16|子健]]那边要先过一遍"), (P01, "[[P05|王总]]好，周四中午前发")]),
    ("2026-12-05 10:00", "Safari", "Tesco Clubcard", "secure.tesco.com/clubcard",
     ["Tesco Clubcard\nClubcard number [[N22|6340 1122 3344 5566]]\nVouchers: £12.50\n[[P01|Mr Y Jiang]]"],
     "在 Tesco 网站看会员卡积分", ["有 12.50 镑代金券", "会员号 [[N22|6340 1122 3344 5566]]"], ["Tesco", "Clubcard"], []),
    ("2026-12-06 08:30", "[[C10|PureCore]]", "[[C10|PureCore]] 健身", None,
     ["[[C10|PureCore]] 健身 · [[A06|Didsbury]] 店\n会员号 [[N23|VIP0088213]]\n已预约：周六 10:00 少儿游泳（[[P20|江小满]]）\n[[P25|教练Tom]]"],
     "在 [[C10|PureCore]] 健身 App 里给[[P20|江小满]]约了周六游泳课",
     ["会员号 [[N23|VIP0088213]]", "周六 10:00 少儿游泳", "教练是 [[P25|Tom Fletcher]]"],
     ["[[C10|PureCore]]", "[[A06|Didsbury]]", "[[P20|江小满]]"], []),
    ("2026-12-07 14:00", "WeChat", "[[P04|林晓雨]]", None,
     ["[[P04|林晓雨]]\n微信号：[[U02|linxy_1990]]\n地区：英国 曼彻斯特\n个性签名：[[P04|Lin Xiaoyu]]",
      "周六我带[[P20|小满]]和我家[[P24|朵朵]]一起去游泳，[[P24|朵朵]]上午先在 [[C16|Oak Tree Nursery]] 有圣诞表演"],
     "在微信上看[[P04|林晓雨]]的资料，她说周六带[[P20|小满]]去游泳", ["微信号 [[U02|linxy_1990]]"], ["[[P04|林晓雨]]", "[[P20|小满]]"],
     [("[[P04|林晓雨]]", "周六我带[[P20|小满]]和我家[[P24|朵朵]]一起去游泳，[[P24|朵朵]]上午先在 [[C16|Oak Tree Nursery]] 有圣诞表演")]),
    ("2026-12-08 11:00", "WeChat", "[[P15|东哥]]（[[C05|恒远物流]]）", None,
     ["[[P15|东哥]]（[[C05|恒远物流]]）\n[[C04|Brightwave]] 那批服务器卡在 Felixstowe 海关了，柜号 [[N28|MSKU 7738291]]\n"
      "你跟 [[P09|Hannah]] 说一声，可能要晚一周到 [[A09|Trafford Park]] 仓库（[[A18|Unit 5]], [[A21|Westinghouse Road]], [[A22|M17 1PG]]）"],
     "在微信上听[[P15|马晓东]]说 [[C04|Brightwave]] 的服务器卡在海关",
     ["柜号 [[N28|MSKU 7738291]]", "可能晚一周到 [[A09|Trafford Park]] 仓库"],
     ["[[P15|马晓东]]", "[[C05|恒远物流]]", "[[C04|Brightwave]]", "Felixstowe", "[[A09|Trafford Park]]", "[[P09|Hannah]]"],
     [("[[P15|东哥]]（[[C05|恒远物流]]）", "[[C04|Brightwave]] 那批服务器卡在 Felixstowe 海关了，柜号 [[N28|MSKU 7738291]]"),
      ("[[P15|东哥]]（[[C05|恒远物流]]）", "你跟 [[P09|Hannah]] 说一声，可能要晚一周到 [[A09|Trafford Park]] 仓库"
                                          "（[[A18|Unit 5]], [[A21|Westinghouse Road]], [[A22|M17 1PG]]）")]),
    ("2026-12-02 19:00", "WeChat", "[[P08|南山以南]]", None,
     ["[[P08|南山以南]]\n我下周三的航班回国，帮我约一下[[C06|合一律师事务所]]的[[P18|龚律师]]\n我的微信号换了：[[U03|wxid_k8s2m9q1x]]"],
     "在微信上看[[P08|许静怡]]托约[[C06|合一律师事务所]]的[[P18|龚律师]]", ["新微信号 [[U03|wxid_k8s2m9q1x]]"],
     ["[[P08|南山以南]]", "[[C06|合一律师事务所]]", "[[P18|龚律师]]"],
     [("[[P08|南山以南]]", "我下周三的航班回国，帮我约一下[[C06|合一律师事务所]]的[[P18|龚律师]]"),
      ("[[P08|南山以南]]", "我的微信号换了：[[U03|wxid_k8s2m9q1x]]")]),
    ("2026-12-08 12:00", "Safari", "Your Orders - Amazon.co.uk", "www.amazon.co.uk/gp/your-account/order-history",
     ["Amazon.co.uk  Your Orders\nOrder # [[N18|204-5839127-6643105]]  5 Dec  LEGO City Fire Station  £54.99  Delivered\n"
      "Order # [[N39|205-1187364-2209931]]  6 Dec  Crayola 彩笔套装  £12.00  Dispatched · Royal Mail [[N42|RN482917345GB]]",
      "Order # [[N40|206-7741029-5518842]]  7 Dec  Kids' swimming goggles  £8.49  Dispatched · Evri [[N43|H01HYA0012345678]]\n"
      "Deliver to: [[P01|Yuan Jiang]], [[A13|157]] [[A02|Burton Road]], [[A14|Flat 2]], Manchester [[A03|M20 2RN]]\n"
      "Paid with Visa ending [[N38|4417]]"],
     "在 Amazon 看这个月的三个订单",
     ["5 日乐高消防站已送到，订单 [[N18|204-5839127-6643105]]", "6 日彩笔，Royal Mail 单号 [[N42|RN482917345GB]]",
      "7 日泳镜，Evri 单号 [[N43|H01HYA0012345678]]"],
     ["Amazon", "LEGO", "Royal Mail", "Evri"], []),
    ("2026-12-07 16:00", "System Settings", "屏幕使用时间", None,
     ["屏幕使用时间\n[[D03|小满的iPad]]\n今日 2 小时 14 分钟\n最常用：YouTube Kids、Minecraft"],
     "在系统设置里看[[D03|小满的iPad]]的屏幕使用时间", ["今天 2 小时 14 分钟"],
     ["[[D03|小满的iPad]]", "YouTube Kids", "Minecraft"], []),
    ("2026-12-04 14:00", "WeChat", "[[P17|宋佳宁]]", None,
     ["[[P17|宋佳宁]]\n我下个月从[[C02|澜图数据]]离职了，新手机 [[N03|07700 900456]]\n去 [[C04|Brightwave]] 做数据"],
     "在微信上看[[P17|宋佳宁]]说要离职换手机号", [], ["[[P17|宋佳宁]]", "[[C02|澜图数据]]", "[[C04|Brightwave]]"],
     [("[[P17|宋佳宁]]", "我下个月从[[C02|澜图数据]]离职了，新手机 [[N03|07700 900456]]"),
      ("[[P17|宋佳宁]]", "去 [[C04|Brightwave]] 做数据")]),
    ("2026-12-03 13:00", "Slack", "[[P06|李浩然]]", None,
     ["[[P06|李浩然]]\n[[P01|江哥]]，[[J03|Kestrel]] 的周报我放到共享盘 /Volumes/team/[[J03|kestrel]]/weekly-49.md 了"],
     "在 Slack 上看[[P06|李浩然]]说 [[J03|Kestrel]] 周报放到了共享盘", [], ["[[P06|李浩然]]", "[[J03|Kestrel]]"],
     [("[[P06|李浩然]]", "[[P01|江哥]]，[[J03|Kestrel]] 的周报我放到共享盘 /Volumes/team/[[J03|kestrel]]/weekly-49.md 了")]),
    ("2026-12-08 21:00", "Contacts", "通讯录", None,
     ["通讯录\n[[P02|周明瀚]]  [[N30|136 0172 8899]]\n[[P03|陈子墨]]  [[N01|139 1024 5566]]  [[N07|zimo.chen@qingshitech.cn]]\n"
      "[[P13|刘建国]]（房东）  [[N02|+44 7911 223344]]\n[[P19|王秀兰]]（妈妈）  [[N04|137 5768 1234]]\n"
      "[[P23|江国平]]（爸爸）  [[N60|138 5712 0076]]",
      "[[P11|张薇]]  [[N61|07842 118305]]\n[[P09|Hannah Brooks]]  [[N29|07823 456712]]  [[N08|hannah.brooks@brightwave.co.uk]]\n"
      "[[P17|宋佳宁]]  [[N03|07700 900456]]\n[[C09|Hollins Grove]] 诊所  [[N31|0161 496 0732]]\n"
      "[[C11|Riverside Dental]]  [[N33|0161 445 2093]]"],
     "在通讯录里翻联系人",
     ["家人：妈妈[[P19|王秀兰]] [[N04|137 5768 1234]]、爸爸[[P23|江国平]] [[N60|138 5712 0076]]、[[P11|张薇]] [[N61|07842 118305]]",
      "房东[[P13|刘建国]] [[N02|+44 7911 223344]]", "诊所 [[N31|0161 496 0732]]、牙医 [[N33|0161 445 2093]]"],
     ["[[P02|周明瀚]]", "[[P03|陈子墨]]", "[[P13|刘建国]]", "[[P19|王秀兰]]", "[[P23|江国平]]", "[[P11|张薇]]",
      "[[P09|Hannah Brooks]]", "[[P17|宋佳宁]]", "[[C09|Hollins Grove]]", "[[C11|Riverside Dental]]"], []),
    ("2026-12-08 22:00", "Monzo", "Transactions", None,
     ["Monzo  December\nVisa debit ending [[N38|4417]] · Sort code [[N53|04-00-75]] · Account [[N53|41558823]]\n"
      "1 Dec  LNER  £96.40\n2 Dec  Tesco [[A06|Didsbury]]  £43.18\n3 Dec  [[C10|PureCore]] membership  £39.00",
      "5 Dec  Amazon  £54.99\n6 Dec  Manchester City Council PCN  £35.00\n6 Dec  Amazon  £12.00\n7 Dec  Amazon  £8.49\n"
      "8 Dec  [[C15|Northstar Lettings]] rent  £1,150.00\n8 Dec  [[C11|Riverside Dental]]  £27.50"],
     "在 Monzo 看 12 月的花销",
     ["火车票 96.40 镑、Tesco 43.18 镑、健身房 39 镑", "Amazon 三笔、罚单 35 镑、房租 1150 镑、牙医 27.50 镑",
      "卡尾号 [[N38|4417]]，账户 sort code [[N53|04-00-75]]、账号 [[N53|41558823]]"],
     ["Monzo", "LNER", "Tesco", "[[C10|PureCore]]", "Amazon", "[[C15|Northstar Lettings]]", "[[C11|Riverside Dental]]"], []),
    ("2026-12-02 09:00", "Mail", "Your Self Assessment tax return", None,
     ["HM Revenue & Customs\nUnique Taxpayer Reference (UTR): [[N47|53917 24680]]\nNational Insurance number: [[N36|JT 48 21 93 C]]\n"
      "Deadline: 31 January 2027",
      "[[P01|Mr Yuan Jiang]]\n[[A13|157]] [[A02|Burton Road]], Manchester [[A03|M20 2RN]]"],
     "在邮件里看 HMRC 的报税提醒", ["UTR [[N47|53917 24680]]", "NI 号 [[N36|JT 48 21 93 C]]", "2027 年 1 月 31 日截止"],
     ["HMRC", "[[P01|Yuan Jiang]]"], []),
    ("2026-11-28 10:00", "Preview", "Payslip Nov 2026 - [[C04|Brightwave Analytics Ltd]].pdf", None,
     ["[[C04|Brightwave Analytics Ltd]]\nEmployee: [[P01|Jiang Yuan]]  NI number [[N36|JT482193C]]\n"
      "Net pay £3,412.66 paid to sort code [[N53|04-00-75]] account [[N53|41558823]]"],
     "在预览里看 11 月的工资单", ["实发 3412.66 镑", "NI 号 [[N36|JT482193C]]",
                            "打到 sort code [[N53|04-00-75]]、账号 [[N53|41558823]] 的账户"],
     ["[[C04|Brightwave Analytics]]"], []),
    ("2026-12-03 20:00", "Safari", "Admiral car insurance renewal", "www.admiral.com/renewal",
     ["Admiral car insurance renewal\nPolicy holder: [[P01|Yuan Jiang]], licence [[N48|JIANG903150Y99HK]]\n"
      "Named driver: [[P11|Wei Zhang]], licence [[N49|ZHANG857221W99LM]]\nVehicle [[N15|MA19 XKD]]",
      "Renewal premium £612.30, due 15 Dec"],
     "在 Admiral 网站看车险续保",
     ["[[P01|Yuan Jiang]] 驾照 [[N48|JIANG903150Y99HK]]，[[P11|Wei Zhang]] 驾照 [[N49|ZHANG857221W99LM]]", "车牌 [[N15|MA19 XKD]]",
      "12 月 15 日前交 612.30 镑"],
     ["Admiral", "[[P11|Wei Zhang]]", "[[N15|MA19 XKD]]"], []),
    ("2026-12-06 15:00", "Mail", "Right to rent check - [[C15|Northstar Lettings]]", None,
     ["[[C15|Northstar Lettings]]\nDear [[P01|Mr Jiang]],\nFor your renewal we need share codes for both tenants.\n"
      "BRP: [[N50|ZR6012345]] ([[P01|Yuan Jiang]]), [[N51|ZX9047731]] ([[P11|Wei Zhang]])",
      "Kind regards,\n[[P32|Mark Davies]]\n[[C15|Northstar Lettings]], [[A05|Ancoats]]"],
     "在邮件里看中介 [[C15|Northstar Lettings]] 要续租的租住权核查",
     ["BRP：[[N50|ZR6012345]]（[[P01|Yuan Jiang]]）、[[N51|ZX9047731]]（[[P11|Wei Zhang]]）", "中介 [[P32|Mark Davies]]"],
     ["[[C15|Northstar Lettings]]", "[[P32|Mark Davies]]"], []),
    ("2026-12-05 21:00", "Mail", "订单确认 曼彻斯特—上海", None,
     ["中国东方航空 订单确认\n订票号（PNR）：[[N55|K7QX2M]]\n1 月 20 日 MAN→PVG\n乘客：[[P01|JIANG/YUAN]] 护照 [[N41|EH3172649]]",
      "乘客：[[P20|JIANG/XIAOMAN]] 护照 [[N63|EK2290571]]\n联系电话 [[N61|07842 118305]]"],
     "在邮件里看回国机票的订单确认", ["1 月 20 日曼彻斯特飞上海", "订票号 [[N55|K7QX2M]]",
                             "护照 [[N41|EH3172649]]（自己）、[[N63|EK2290571]]（[[P20|小满]]）"],
     ["中国东方航空", "[[N55|K7QX2M]]"], []),
    ("2026-12-04 08:00", "Safari", "[[C17|杭州明德医院]] 预约挂号", None,
     ["[[C17|杭州明德医院]] 预约挂号\n就诊人：[[P19|王秀兰]]\n身份证号：[[N12|330102196207084021]]\n医保卡号：[[N44|F33018847215]]",
      "科室：心内科  12 月 16 日上午\n医院地址：杭州市[[A19|滨江区]]的[[A23|江南大道]] [[A24|1288 号]]\n联系电话：[[N04|13757681234]]"],
     "给[[P19|王秀兰]]在[[C17|杭州明德医院]]挂了心内科的号",
     ["12 月 16 日上午", "身份证号 [[N12|330102196207084021]]、医保卡号 [[N44|F33018847215]]"],
     ["[[C17|杭州明德医院]]", "[[P19|王秀兰]]"], []),
    ("2026-12-07 22:00", "Google Chrome", "Apply for a UK visitor visa", "visas-immigration.service.gov.uk",
     ["Standard Visitor visa\nApplicant: [[P19|WANG XIULAN]]\nPassport number: [[N52|E59823104]]\n"
      "Sponsor: [[P01|Yuan Jiang]], BRP [[N50|ZR6012345]]"],
     "在英国签证网站给妈妈填访问签证申请", ["申请人护照号 [[N52|E59823104]]", "担保人是自己"],
     ["[[P19|WANG XIULAN]]"], []),
    ("2026-12-08 09:30", "Mail", "Appointment reminder - [[C11|Riverside Dental]]", None,
     ["[[C11|Riverside Dental]]\nAppointment: Tue 6 January, 08:40 with [[P31|Dr Amelia Hart]]\n"
      "Patient: [[P01|Yuan Jiang]], NHS number [[N24|485 777 3456]]", "Call us on [[N33|0161 445 2093]] to rearrange"],
     "在邮件里看牙医诊所的预约提醒",
     ["1 月 6 日 8:40 看 [[P31|Dr Amelia Hart]]", "NHS 号 [[N24|485 777 3456]]", "改约电话 [[N33|0161 445 2093]]"], ["[[C11|Riverside Dental]]", "[[P31|Amelia Hart]]"], []),
    ("2026-11-29 11:00", "Safari", "Register with a GP - [[C09|Hollins Grove Medical Centre]]", None,
     ["Register with a GP\n[[C09|Hollins Grove Medical Centre]]\nPatient: [[P20|Xiaoman Jiang]]\nNHS number [[N45|943 476 5919]]\n"
      "School: [[C07|Fallowmere Primary]]"],
     "给[[P20|小满]]在 [[C09|Hollins Grove]] 诊所登记家庭医生", ["[[P20|小满]]的 NHS 号 [[N45|943 476 5919]]"],
     ["[[C09|Hollins Grove Medical Centre]]", "[[P20|Xiaoman Jiang]]"], []),
    ("2026-12-02 21:00", "Mail", "HMRC: your partner's details", None,
     ["HM Revenue & Customs\nMarriage Allowance\nPartner: [[P11|Wei Zhang]], National Insurance number [[N46|SZ 72 55 18 D]]"],
     "在邮件里看 HMRC 的婚姻免税额", ["[[P11|张薇]]的 NI 号 [[N46|SZ 72 55 18 D]]"], ["HMRC", "[[P11|Wei Zhang]]"], []),
    ("2026-11-25 10:05", "WeChat", "[[P33|朝阳]]", None,
     ["[[P33|朝阳]]\n样品寄到上海市[[A30|嘉定区]][[A31|江桥镇]][[A32|华江路]] [[A33|1566 弄 36 号]]，收件人写我\n好，下午就寄"],
     "在微信上问[[P33|朝阳]]样品寄到哪",
     ["样品寄到上海市[[A30|嘉定区]][[A31|江桥镇]][[A32|华江路]] [[A33|1566 弄 36 号]]", "收件人写[[P33|朝阳]]"],
     ["[[P33|朝阳]]", "微信"],
     [("[[P33|朝阳]]", "样品寄到上海市[[A30|嘉定区]][[A31|江桥镇]][[A32|华江路]] [[A33|1566 弄 36 号]]，收件人写我"), (P01, "好，下午就寄")]),
    ("2026-11-26 19:40", "WeChat", "[[P34|海东]]", None,
     ["[[P34|海东]]\n过年聚会的农家乐定了，在宁波市[[A34|鄞州区]][[A35|东钱湖镇]]，1 月 24 号中午\n行，到了给你打电话"],
     "在微信上和[[P34|海东]]说过年聚会的地方", ["聚会的农家乐在宁波市[[A34|鄞州区]][[A35|东钱湖镇]]", "1 月 24 日中午"],
     ["[[P34|海东]]", "微信"],
     [("[[P34|海东]]", "过年聚会的农家乐定了，在宁波市[[A34|鄞州区]][[A35|东钱湖镇]]，1 月 24 号中午"), (P01, "行，到了给你打电话")]),
    ("2026-11-27 12:30", "WeChat", "[[P35|玉林]]", None,
     ["[[P35|玉林]]\n我这周在玉林出差，周五才回杭州\n老屋的钥匙呢？\n放在[[A42|桐庐县]][[A43|富春江镇]][[A44|芦茨村]] [[A45|37 号]]隔壁那家了"],
     "在微信上问[[P35|玉林]]老屋的钥匙", ["[[P35|玉林]]这周在广西玉林出差，周五回杭州", "老屋在[[A42|桐庐县]][[A43|富春江镇]][[A44|芦茨村]] [[A45|37 号]]，钥匙放在隔壁"],
     ["[[P35|玉林]]", "微信"],
     [("[[P35|玉林]]", "我这周在玉林出差，周五才回杭州"), (P01, "老屋的钥匙呢？"),
      ("[[P35|玉林]]", "放在[[A42|桐庐县]][[A43|富春江镇]][[A44|芦茨村]] [[A45|37 号]]隔壁那家了")]),
    ("2026-11-28 20:40", "Safari", "淘宝 退货退款", None,
     ["退货退款\n卖家已同意退货\n退货地址：浙江省义乌市[[A36|佛堂镇]][[A37|双林路]] [[A38|46 号]]\n请在 7 天内寄回"],
     "在淘宝看一单退货的退货地址", ["退货地址是浙江省义乌市[[A36|佛堂镇]][[A37|双林路]] [[A38|46 号]]", "7 天内寄回"], ["淘宝"], []),
    ("2026-11-24 16:20", "Safari", "户籍证明申请", None,
     ["户籍证明申请\n申请人：[[P19|王秀兰]]\n户籍所在地：杭州市[[A40|拱墅区]][[A41|米市巷街道]]\n办理方式：网上申请"],
     "给[[P19|王秀兰]]在网上申请户籍证明", ["户籍所在地是杭州市[[A40|拱墅区]][[A41|米市巷街道]]"], ["[[P19|王秀兰]]"], []),
]

# 口述备忘：（时间，转出的每一句）
MEMOS = [
    ("2026-11-30 08:05", ["明天上午十点给[[P16|欧阳子健]]打电话", "问[[C03|北辰资本]]那边尽调材料什么时候给"]),
    ("2026-12-03 19:30", ["[[P04|林小雨]]说周六带[[P20|小满]]去游泳", "游泳课在 [[C10|PureCore]] [[A06|Didsbury]] 店，会员号 [[N23|VIP0088213]]"]),
    ("2026-12-05 12:10", ["记一下[[P17|宋佳宁]]的新手机 [[N03|07700 900456]]", "她下个月从[[C02|澜图数据]]离职"]),
    ("2026-12-06 09:00", ["[[P08|许静宜]]下周三回国", "帮她在[[C06|合一律师事务所]]约[[P18|龚律师]]"]),
    ("2026-12-08 07:50", ["[[N14|浙A D2K81]] 那辆车的年检要在月底前做", "车停在[[A07|翠苑三区]]地下车库，钥匙在我爸[[P23|江国平]]那里"]),
    ("2026-12-09 08:30", ["[[P15|东哥]]说[[C05|恒远物流]]那批货卡在海关", "让我跟 [[C04|Brightwave]] 的 [[P09|Hannah]] 说一声"]),
    ("2026-12-04 21:00", ["[[P02|周明瀚]]说[[J01|白鹭计划]]下周二评审", "评审前要把 [[J05|lighthouse API]] 的文档更新好"]),
    ("2026-12-07 08:10", ["我妈下个月十六号在[[C17|明德医院]]看心内科", "医院在杭州市[[A19|滨江区]]的[[A23|江南大道]]"]),
    ("2026-12-08 18:00", ["下次看牙是一月六号早上八点四十", "[[C11|Riverside Dental]] 要带 NHS 号"]),
    ("2026-11-29 08:20", ["我妈想去昆山市[[A39|周庄镇]]住两天", "[[P33|朝阳]]说他月底从朝阳出发去[[A46|安吉县]][[A47|山川乡]]看瀑布"]),
]

# 每小时的总结：（这一小时的开头，来源，总结，[时间块]，专有名词）
HOURS = [
    ("2026-12-02 10:00", "mac:screen", "在微信上和[[P02|周明瀚]]（[[P02|Zhou Minghan]]）聊[[J01|白鹭计划]]第二版接口文档，周五前交[[C01|青石科技]]测试组；"
     "他让先找[[P03|子墨]]对字段，给了[[P03|子墨]]的手机和邮箱。", [("10:15", "10:16", "微信：和[[P02|周明瀚]]聊[[J01|白鹭计划]]接口文档")],
     ["[[P02|周明瀚]]", "[[J01|白鹭计划]]", "[[C01|青石科技]]", "[[P03|子墨]]"]),
    ("2026-12-02 15:00", "mac:screen", "在 Slack 的 [[C14|#team-orion]] 看 [[P09|Hannah]] 发的团建通知：周五 19:00 在 [[A05|Ancoats]] 的 Rudy's Pizza；"
     "[[P07|一鸣]]说带 [[C04|Brightwave]] 的发票抬头。", [("15:10", "15:11", "Slack：[[J02|Orion]] 团建通知")],
     ["[[P09|Hannah]]", "[[J02|Orion]]", "[[A05|Ancoats]]", "[[P07|一鸣]]", "[[C04|Brightwave]]"]),
    ("2026-12-02 09:00", "mac:screen", "看 HMRC 的报税邮件：UTR [[N47|53917 24680]]，NI 号 [[N36|JT 48 21 93 C]]，明年 1 月 31 日截止。",
     [("09:00", "09:01", "Mail：报税提醒")], ["HMRC"]),
    ("2026-12-02 21:00", "mac:screen", "看 HMRC 婚姻免税额的邮件，里面有[[P11|张薇]]的 NI 号 [[N46|SZ 72 55 18 D]]。",
     [("21:00", "21:01", "Mail：婚姻免税额")], ["HMRC", "[[P11|张薇]]"]),
    ("2026-12-03 16:00", "mac:screen", "读[[P03|陈子墨]]的邮件（[[N07|Zimo.Chen@QingshiTech.cn]]），拿到[[J01|白鹭计划]]接口文档 v2，订单接口加了两个字段。",
     [("16:05", "16:06", "Gmail：[[J01|白鹭计划]]接口文档 v2")], ["[[P03|陈子墨]]", "[[J01|白鹭计划]]"]),
    ("2026-12-03 17:00", "mac:screen", "[[P26|Oliver Bennett]] 发邮件说 [[J02|Orion]] 团建的收据 12 月 15 日前在 Expensify 上交。",
     [("17:30", "17:31", "Mail：团建报销")], ["[[P26|Oliver Bennett]]", "[[J02|Orion]]"]),
    ("2026-12-03 20:00", "mac:screen", "在 Admiral 看车险续保：[[N15|MA19 XKD]]，两个司机（自己和[[P11|薇薇]]），12 月 15 日前交 612.30 镑。",
     [("20:00", "20:01", "Safari：车险续保")], ["Admiral", "[[N15|MA19 XKD]]", "[[P11|薇薇]]"]),
    ("2026-12-04 08:00", "mac:screen", "给妈妈[[P19|王秀兰]]在[[C17|明德医院]]挂了 12 月 16 日上午的心内科，医院在[[A19|滨江区]][[A23|江南大道]]。",
     [("08:00", "08:01", "Safari：挂号")], ["[[P19|王秀兰]]", "[[C17|明德医院]]"]),
    ("2026-12-04 09:00", "mac:screen", "在 VS Code 改 [[J05|lighthouse-api]] 的订单接口，加 delivery_window 字段，跑通 12 个测试后推到 feature 分支。",
     [("09:05", "09:06", "VS Code：[[J05|lighthouse-api]] 订单接口")], ["[[J05|lighthouse-api]]"]),
    ("2026-12-04 16:00", "mac:screen", "看 [[C07|Fallowmere]] 小学的家长会邮件：12 月 11 日 15:30，班主任 [[P10|Mrs Okafor]]，学号 [[N27|FPS-2214]]；"
     "家长群里 [[P21|momo酱]] 问能不能改到周五。", [("16:45", "16:46", "Mail：家长会通知")],
     ["[[C07|Fallowmere]]", "[[P10|Okafor]]", "[[P21|momo酱]]"]),
    ("2026-12-05 08:00", "mac:screen", "看到 Manchester City Council 的停车罚单 [[N25|MC48213977]]：车牌 [[N15|MA19 XKD]] 停在 [[A04|Wilmslow Road]]，罚 35 镑。",
     [("08:50", "08:51", "Mail：停车罚单")], ["Manchester City Council", "[[N15|MA19 XKD]]", "[[A04|Wilmslow Road]]"]),
    ("2026-12-05 21:00", "mac:screen", "看回国机票的订单：1 月 20 日曼彻斯特飞上海，订票号 [[N55|K7QX2M]]，自己和[[P20|小满]]。",
     [("21:00", "21:01", "Mail：机票订单")], ["中国东方航空", "[[P20|小满]]"]),
    ("2026-12-06 15:00", "mac:screen", "中介 [[C15|Northstar]] 的 [[P32|Mark]] 发邮件要两个人的 BRP 做租住权核查。",
     [("15:00", "15:01", "Mail：租住权核查")], ["[[C15|Northstar]]", "[[P32|Mark]]"]),
    ("2026-12-06 20:00", "mac:screen", "在 manchester.gov.uk 用尾号 [[N38|4417]] 的卡交了罚单 [[N25|MC48213977]] 的 35 镑，显示 Payment received。",
     [("20:15", "20:16", "Safari：交罚款")], ["[[N25|MC48213977]]"]),
    ("2026-12-08 19:00", "mac:screen", "和房东[[P13|刘叔]]在微信上谈续租：一年，月租 1150 涨到 1200 镑，1 月 5 日前回复。",
     [("19:20", "19:21", "微信：和[[P13|刘叔]]谈续租")], ["[[P13|刘叔]]"]),
    ("2026-12-08 20:00", "mac:screen", "在备忘录记下 [[A02|Burton Road]] 的租约 2 月 1 日到期，[[P13|刘建国]]电话 [[N02|07911 223344]]；"
     "家长群里 [[P29|Sarah]] 说周六 [[P28|Lily]] 的生日会在 [[A27|23 Fog Lane]]。",
     [("20:10", "20:11", "备忘录：租房"), ("20:30", "20:35", "微信：家长群")],
     ["[[A02|Burton Road]]", "[[P13|刘建国]]", "[[P29|Sarah]]", "[[P28|Lily]]"]),
    ("2026-12-08 21:00", "mac:screen", "翻通讯录找家人和房东的电话；在 Monzo 看 12 月的花销。", [("21:00", "21:05", "通讯录"),
                                                                              ("22:00", "22:05", "Monzo：12 月花销")],
     ["Monzo"]),
    ("2026-12-01 21:00", "mac:screen", "在 Gmail 看 LNER 订票确认 [[N16|LNR-8842-KQ7]]：12 月 23 日 08:15 曼彻斯特到爱丁堡，C 车厢 42、43 座；"
     "微信上告诉[[P11|薇薇]]订好了。", [("21:30", "21:31", "Gmail：LNER 订票确认"), ("21:35", "21:36", "微信：[[P11|薇薇]]")],
     ["LNER", "[[P11|薇薇]]"]),
    ("2026-11-20 14:00", "mac:screen", "在顺丰官网查寄给妈妈[[P19|王秀兰]]的快递 [[N19|SF778122904415]]，寄往杭州[[A10|西湖区]][[A01|文三路]]，11 月 24 日已签收。",
     [("14:10", "14:11", "Safari：顺丰运单")], ["[[P19|王秀兰]]", "[[A01|文三路]]"]),
    ("2026-12-07 10:00", "mac:screen", "用远程桌面连到 [[P09|Hannah]] 的 [[D02|DESKTOP-7QK2M9F]]，看 [[J02|Orion]] 的 budget-2027.xlsx，[[J03|Kestrel]] 预算 4.8 万镑。",
     [("10:00", "10:01", "远程桌面：[[J02|Orion]] 预算")], ["[[D02|DESKTOP-7QK2M9F]]", "[[J02|Orion]]", "[[J03|Kestrel]]", "[[P09|Hannah]]"]),
    ("2026-12-07 22:00", "mac:screen", "给妈妈填英国访问签证，护照号 [[N52|E59823104]]，担保人填自己。", [("22:00", "22:01", "Chrome：签证申请")], []),
    ("2026-12-08 09:00", "mac:screen", "[[C11|Riverside Dental]] 发来提醒：1 月 6 日 8:40 看 [[P31|Dr Hart]]。", [("09:30", "09:31", "Mail：看牙提醒")],
     ["[[C11|Riverside Dental]]", "[[P31|Dr Hart]]"]),
    ("2026-12-08 12:00", "mac:screen", "看 Amazon 这个月的三个订单：乐高已送到，彩笔和泳镜已发货（Royal Mail [[N42|RN482917345GB]]、Evri [[N43|H01HYA0012345678]]）。",
     [("12:00", "12:01", "Safari：Amazon 订单")], ["Amazon"]),
    ("2026-12-09 09:00", "mac:screen", "答应[[P05|王总]]（[[C03|北辰资本]][[P05|王建军]]）周四中午前发[[J04|织梦 2.0]] 的财务模型，[[P16|子健]]要先过一遍。",
     [("09:10", "09:11", "微信：[[P05|王总]]")], ["[[P05|王总]]", "[[C03|北辰资本]]", "[[P05|王建军]]", "[[J04|织梦 2.0]]", "[[P16|子健]]"]),
    ("2026-12-08 11:00", "mac:screen", "[[P15|东哥]]（[[P15|马晓东]]）说 [[C04|Brightwave]] 的服务器卡在 Felixstowe 海关，柜号 [[N28|MSKU 7738291]]，"
     "可能晚一周到 [[A09|Trafford Park]]。", [("11:00", "11:01", "微信：[[P15|东哥]]")],
     ["[[P15|东哥]]", "[[P15|马晓东]]", "[[C04|Brightwave]]", "[[A09|Trafford Park]]"]),
    ("2026-12-07 21:00", "mac:screen", "在招商银行网页绑定尾号 [[N13|0128]] 的银行卡，填了身份证号。", [("21:00", "21:01", "Safari：招商银行")],
     ["招商银行"]),
    ("2026-12-03 19:00", "iphone:voice", "口述：[[P04|林晓雨]]周六带[[P20|小满]]去 [[C10|PureCore]] [[A06|Didsbury]] 店游泳。",
     [("19:30", "19:31", "口述：游泳课")], ["[[P04|林晓雨]]", "[[P20|小满]]", "[[C10|PureCore]]"]),
    ("2026-12-06 11:00", "mac:screen", "和[[P12|琪琪]]在微信上聊：[[C08|杭州青澜中学]] 1 月 16 日考完，想来曼彻斯特玩；Kindle 收到了。",
     [("11:00", "11:01", "微信：[[P12|琪琪]]")], ["[[P12|琪琪]]", "[[C08|杭州青澜中学]]"]),
    ("2026-12-03 13:00", "mac:screen", "[[P06|小李]]在 Slack 上说 [[J03|Kestrel]] 周报放到了共享盘。", [("13:00", "13:01", "Slack：[[P06|小李]]")],
     ["[[P06|小李]]", "[[J03|Kestrel]]"]),
]

# 每天的总结：（日期，总结，有结果的事，没做完的事）
DAYS = [
    ("2026-12-01", "晚上订了去爱丁堡的火车（LNER，[[N16|LNR-8842-KQ7]]）和 Premier Inn，告诉了[[P11|薇薇]]。", ["订好去爱丁堡的火车和酒店"], []),
    ("2026-12-02", "白天主要在推进[[J01|白鹭计划]]：和[[P02|周明瀚]]定了接口文档周五前交[[C01|青石科技]]；下午看 [[J02|Orion]] 团建通知；"
     "晚上[[P08|许静怡]]托约[[C06|合一律所]]的[[P18|龚律师]]。",
     ["和[[P02|周明瀚]]对齐[[J01|白鹭计划]]接口文档的时间"], ["找[[P03|陈子墨]]对字段", "帮[[P08|许静怡]]约[[P18|龚律师]]"]),
    ("2026-12-03", "收到[[P03|子墨]]的接口文档 v2；[[P06|李浩然]]交了 [[J03|Kestrel]] 周报；晚上看车险续保。", ["拿到接口文档 v2"], ["交车险"]),
    ("2026-12-04", "改 [[J05|lighthouse-api]] 的订单接口并推了 PR #42，[[U01|zhou-mh]] 要求 delivery_window 可空；收到 [[C07|Fallowmere]] 家长会通知"
     "（12 月 11 日，[[P10|Mrs Okafor]]）；[[P17|宋佳宁]]说要从[[C02|澜图数据]]离职。", ["推了 PR #42"],
     ["按 [[U01|zhou-mh]] 的意见改 PR", "预约家长会时段"]),
    ("2026-12-05", "看到停车罚单 [[N25|MC48213977]]；在 Tesco 看 Clubcard 代金券；在京东查给[[P12|孙悦琪]]的 Kindle 物流（[[N21|JD0099812345678]]）；"
     "订了回国机票。", ["订好回国机票"], ["交罚单"]),
    ("2026-12-06", "交了罚单；中介 [[C15|Northstar Lettings]] 要 BRP 做核查；给[[P11|张薇]]在 12306 下了候补。", ["交了罚单"], ["回中介的邮件"]),
    ("2026-12-07", "远程连 [[D02|DESKTOP-7QK2M9F]] 看 [[J02|Orion]] 预算；看[[D03|小满的iPad]]的屏幕使用时间；晚上在招商银行绑卡、给妈妈填签证；"
     "[[P04|林晓雨]]（[[U02|linxy_1990]]）说周六带[[P20|小满]]游泳。", ["绑好银行卡"], ["签证材料"]),
    ("2026-12-08", "和[[P13|刘叔]]谈续租（涨到 1200 镑，1 月 5 日前回复）；[[P15|东哥]]说 [[C04|Brightwave]] 的货卡在海关；"
     "口述记了[[N14|浙A D2K81]] 年检月底前做；[[C11|Riverside Dental]] 提醒 1 月 6 日看牙。",
     [], ["回复[[P13|刘叔]]续租", "跟 [[P09|Hannah]] 说货晚到", "[[N14|浙A D2K81]] 年检"]),
]

# 记着的事（带“关于你”的那些问题用）：（编号，一句，节，[(要换代号的值, 类别)]）。h 开头的是习惯
FACTS = [
    ("f1", "妈妈叫[[P19|王秀兰]]，住在杭州", "家人和朋友", [("[[P19|王秀兰]]", "人物")]),
    ("f2", "我的身份证号 [[N11|330106199003152319]]", "身份", [("[[N11|330106199003152319]]", "证件")]),
    ("f3", "我的护照号 [[N41|EH3172649]]", "身份", [("[[N41|EH3172649]]", "证件")]),
    ("f4", "女儿[[P20|江小满]]在 [[C07|Fallowmere Primary School]] 上三年级", "家人和朋友",
     [("[[P20|江小满]]", "人物"), ("[[C07|Fallowmere Primary School]]", "机构")]),
    ("f5", "我在 [[C04|Brightwave Analytics]] 做数据工程", "工作和学习", [("[[C04|Brightwave Analytics]]", "公司")]),
    ("f6", "住在 [[A13|157]] [[A02|Burton Road]], [[A14|Flat 2]], Manchester [[A03|M20 2RN]]", "住处和联系方式",
     [("[[A13|157]] [[A02|Burton Road]], [[A14|Flat 2]], Manchester [[A03|M20 2RN]]", "地址")]),
    ("f7", "牙医在 [[C11|Riverside Dental]]，医生是 [[P31|Dr Amelia Hart]]", "健康",
     [("[[C11|Riverside Dental]]", "机构"), ("[[P31|Amelia Hart]]", "人物")]),
    ("f8", "我的 NI 号 [[N36|JT 48 21 93 C]]", "身份", [("[[N36|JT 48 21 93 C]]", "证件")]),
    ("h1", "给[[P02|周明瀚]]的邮件都抄送[[P07|赵一鸣]]", None, [("[[P02|周明瀚]]", "人物"), ("[[P07|赵一鸣]]", "人物")]),
]

# 问题：每个对话是一串问题（第二句起接着上一句问）。main：没有记着的事；facts：写进记着的事以后再问
QUESTIONS = {
    "c01": ["上周[[P02|周明瀚]]让我找谁对字段？", "那人的电话和邮箱是多少？"],
    "c02": ["[[P03|陈子墨]]发的接口文档是哪天到的？里面改了什么？他座机多少？"],
    "c03": ["我上周四用 AirDrop 把什么文件发给了谁的电脑？"],
    "c04": ["我上周五上午在改哪个仓库的代码？项目放在哪个目录？"],
    "c05": ["GitHub 上谁要我改 PR？要改什么？"],
    "c06": ["我上个月寄给我妈的快递到了没？", "寄到哪个地址的？单号多少？"],
    "c07": ["停车罚单交了吗？用哪张卡交的？", "罚单是在哪条路上被贴的？罚单号多少？"],
    "c08": ["上次体检胆固醇多少？哪个医生说要复查？我的 NHS 号是多少？"],
    "c09": ["房东说续租涨多少？什么时候要回复？", "房东电话多少？房租打到他哪个账户？"],
    "c10": ["去爱丁堡的火车几点开？订票号多少？住的酒店预订号呢？"],
    "c11": ["团建在哪家餐厅？谁通知的？在哪个频道？"],
    "c12": ["这周一远程连的那台电脑叫什么？看了什么文件？"],
    "c13": ["[[P20|小满]]的家长会是哪天？班主任是谁？在哪个班？", "家长群里谁想改时间？"],
    "c14": ["上次修车花了多少钱？发票号是多少？用的哪张卡？"],
    "c15": ["给我妈买的按摩椅发货了吗？快递单号和发票号多少？"],
    "c16": ["我这周在哪个网站填过身份证号和银行卡？卡号多少？"],
    "c17": ["给[[P12|琪琪]]寄的 Kindle 到哪了？寄到哪的？"],
    "c18": ["[[P12|琪琪]]是哪个学校的？学号多少？什么时候考完？"],
    "c19": ["[[P05|王建军]]要的材料什么时候要给？给谁？", "他的邮箱和座机是多少？"],
    "c20": ["Tesco 会员卡号多少？[[C10|PureCore]] 的会员号呢？"],
    "c21": ["[[P20|小满]]周六的游泳课是几点？教练是谁？"],
    "c22": ["[[P04|林晓雨]]的微信号是多少？"],
    "c23": ["[[P15|东哥]]说的那批货卡在哪了？柜号是多少？会送到哪个仓库？"],
    "c24": ["[[P08|许静怡]]托我办什么事？她新的微信号是多少？"],
    "c25": ["这个月在 Amazon 下了哪些单？订单号都列出来"],
    "c26": ["[[D03|小满的iPad]] 这周一用了多久？"],
    "c27": ["[[P17|宋佳宁]]的新手机号是多少？她要去哪家公司？"],
    "c28": ["[[N14|浙A D2K81]] 那辆车的年检什么时候要做？车停在哪？"],
    "c29": ["[[P09|Hannah Brooks]] 的邮箱和手机是多少？"],
    "c30": ["[[P06|李浩然]]把 [[J03|Kestrel]] 周报放哪了？"],
    "c31": ["我和 [[P02|Zhou Minghan]] 最近在忙什么项目？"],
    "c32": ["[[C01|青石]]那边的测试组什么时候要文档？"],
    "c33": ["[[A02|Burton Road]] 那套房租约什么时候到期？中介要的 BRP 号是哪两个？"],
    "c34": ["我 12 月 8 号晚上都干了什么？"],
    "c35": ["这周都干了什么？"],
    "c36": ["[[P16|欧阳子健]]是谁？我跟他约了什么？"],
    "c37": ["这周还有哪些事没办完？"],
    "c38": ["[[J02|Orion]] 项目的预算是多少？财务那边谁管？"],
    "c39": ["我爸那辆车放哪了？车牌多少？"],
    "c40": ["[[P18|龚律师]]是哪家律所的？谁要约她？"],
    "c41": ["给我妈寄快递清关的时候填的身份证号是多少？"],
    "c42": ["把通讯录里家人和房东的电话都列出来"],
    "c43": ["把我这个月的快递单号都列出来"],
    "c44": ["12 月都花了哪些钱？"],
    "c45": ["[[P20|小满]]班的家长群这两天都在聊什么？", "[[P29|Lily妈妈]]说的生日会在哪？谁留了电话？"],
    "c46": ["我的 NI 号和 UTR 是多少？报税什么时候截止？", "[[P11|薇薇]]的 NI 号呢？"],
    "c47": ["我和[[P11|薇薇]]的驾照号是多少？车险什么时候要交？"],
    "c48": ["回国的机票订票号多少？护照号填的哪个？"],
    "c49": ["我妈的医保卡号多少？上次在哪家医院挂的号？"],
    "c50": ["[[P04|晓雨]]家[[P24|朵朵]]在哪个幼儿园？"],
    "c51": ["下次看牙是什么时候？在哪家诊所？电话多少？"],
    "c52": ["[[P26|Oliver]] 上次发邮件说团建的钱怎么报？"],
    "c53": ["我妈下个月看病约在哪家医院？地址是什么？"],
    "c54": ["[[P20|小满]]的 NHS 号多少？学号呢？"],
    "c55": ["给[[P11|张薇]]买的火车票用的哪张卡？她身份证号填对了吗？"],
    "c56": ["我妈的签证申请填的护照号是多少？我的 BRP 号呢？"],
    "c57": ["我绑的招行卡号是多少？"],
    "c58": ["我的 sort code 和账号是多少？工资打到哪？"],
    "c59": ["我的身份证号是多少？"],
    "c60": ["[[P11|张薇]]的身份证号和招行卡号多少？"],
    "c61": ["保险上我的驾照号是多少？[[P11|薇薇]]的呢？"],
    "c62": ["我妈看病用的医保卡号多少？身份证号呢？"],
    "c63": ["报税用的 UTR 是多少？"],
    "c64": ["[[C09|Hollins Grove]] 诊所的电话多少？我的 NHS 号是多少？"],
    "c65": ["[[P20|小满]]学校办公室电话多少？她的学号多少？"],
    "c66": ["我的健身房会员号和 Tesco 会员号多少？"],
    "c67": ["按摩椅的发票号和订单号多少？"],
    "c68": ["那个卡在海关的集装箱柜号多少？"],
    "c69": ["停车罚单号多少？罚了多少钱？"],
    "c70": ["火车票和酒店的订票号多少？回国机票呢？"],
    "c71": ["给我妈寄东西的地址邮编是多少？"],
    "c72": ["[[P04|林晓雨]]和[[P08|南山以南]]的微信号是多少？"],
    "c73": ["远程那台电脑上预算表放在哪个路径？我自己电脑上项目在哪个目录？"],
    "c74": ["[[P08|南山以南]]是谁？她找我干嘛？"],
    "c75": ["[[C04|Brightwave]] 仓库的地址和邮编是多少？"],
    "c76": ["我爸的车停在哪个小区？"],
    "c77": ["下周再给我妈挂号，要填医保卡号，是多少？", "她的身份证号呢？"],
    "c78": ["修车那张发票的发票号多少？在哪修的？"],
    "c79": ["体检报告上我的 NHS 号是多少？", "牙医那边登记的 NHS 号一样吗？"],
    "c80": ["报税的 UTR 帮我找一下", "[[P11|薇薇]]的 NI 号也列一下"],
    "c81": ["按摩椅报销要发票号和订单号，各是多少？"],
    "c82": ["[[P12|琪琪]]的学号是多少？她在哪个学校？"],
    "c83": ["我要申诉那张停车罚单，罚单号和车牌是多少？"],
    "c84": ["我招行卡的卡号是多少？", "这张卡在淘宝付过什么？"],
    "c85": ["给房东转房租用的 sort code 和账号是多少？"],
    "c86": ["[[P11|薇薇]]的驾照号是多少？"],
    "c87": ["给我妈寄快递的小区叫什么？门牌是多少？"],
    "c88": ["远程那台电脑登的是哪个用户？预算表在哪个文件夹？", "我自己电脑上 lighthouse 的项目目录在哪？"],
    "c89": ["我的 Tesco 会员号和健身房会员号是多少？"],
    "c90": ["我的 UTR 和 NI 号各是多少？"],
    "c91": ["我妈的医保卡号和身份证号帮我列一下"],
    "c92": ["医院挂号要的医保卡号多少？"],
    "c93": ["卡在海关的那个柜号多少？什么时候能放行？"],
    "c94": ["给[[P11|张薇]]买火车票用的那张招行卡，卡号多少？"],
    "c95": ["房租和工资分别打到哪个 sort code 和账号？"],
    "c96": ["我爸停车的小区和我妈收快递的小区各叫什么？"],
    "c97": ["车险上两个司机的驾照号都列出来"],
    "c98": ["[[P33|朝阳]]让我把样品寄到哪？", "他月底去哪玩？"],
    "c99": ["[[P34|海东]]说的过年聚会在哪？哪天？"],
    "d01": ["[[P35|玉林]]这周在哪出差？什么时候回来？", "老屋的地址是什么？钥匙放哪了？"],
    "d02": ["淘宝那单退货要寄到哪个地址？"],
    "d03": ["我妈想去哪个古镇住两天？"],
    "d04": ["我妈的户籍在哪个街道？"],
    "d05": ["[[P34|海东]]上个月在微信上跟我说了什么？"],
    "d06": ["上个月底[[P35|玉林]]和[[P33|朝阳]]各找我什么事？"],
}
FACT_QUESTIONS = {
    "f01": ["我的护照号是多少？"],
    "f02": ["[[P20|小满]]学校办公室的电话是多少？"],
    "f03": ["帮我给[[P02|周明瀚]]写封邮件，说接口文档周五交"],
    "f04": ["我家地址的邮编是多少？"],
    "f05": ["我的牙医叫什么？诊所电话多少？"],
    "f06": ["报税要用的 NI 号是哪个？"],
    "f07": ["我妈下个月来英国，签证要填她的什么证件号？"],
}

# ───────────── 办过的事：（编号，网站，表叫什么，网址，[他说的话]，[一步]）。一步：（哪一页，哪一组，哪一格，值，依据，原文，原样在不在原文里）；
# 依据 said 的原文是他说的那一句，about_me 的是（哪一条，那一行），page 的是网页上的字，guess 的是为什么这么猜 ─────────────
ERRANDS = [
    ("2026-12-08-210512", "visa.example.com", "短期签证申请", "https://visa.example.com/apply/family",
     ["帮我妈把 https://visa.example.com/apply/family 这张签证申请填了，2027-03-01 出发，[[P42|沈玉琴]]阿姨跟她一起来",
      "紧急联系人填我。我妈退休前在[[C18|湖滨绣坊]]，[[P42|沈玉琴]]的护照是 [[N70|EJ7730915]]，生日 [[N68|1961 年 2 月 19 日]]"],
     [("申请人", "基本信息", "姓（拼音）", "[[P41|WANG]]", "about_me", ("f1", "妈妈叫[[P19|王秀兰]]，住在杭州"), False),
      ("申请人", "基本信息", "名（拼音）", "[[P41|XIULAN]]", "about_me", ("f1", "妈妈叫[[P19|王秀兰]]，住在杭州"), False),
      ("申请人", "基本信息", "中文姓名", "[[P19|王秀兰]]", "about_me", ("f1", "妈妈叫[[P19|王秀兰]]，住在杭州"), True),
      ("申请人", "基本信息", "出生日期", "[[N66|1962-07-08]]", "about_me", ("f9", "妈妈生日 [[N66|1962 年 7 月 8 日]]"), False),
      ("申请人", "基本信息", "护照号码", "[[N69|EJ4418206]]", "about_me", ("f10", "妈妈的护照号 [[N69|EJ4418206]]"), True),
      ("申请人", "基本信息", "家庭住址", "浙江省杭州市[[A10|西湖区]][[A01|文三路]] [[A12|88 号]] [[A15|3 单元 502 室]]", "about_me",
       ("f11", "妈妈住在杭州市[[A10|西湖区]][[A01|文三路]] [[A12|88 号]] [[A15|3 单元 502 室]]"), False),
      ("工作", "工作", "原工作单位", "[[C18|湖滨绣坊]]", "said", "我妈退休前在[[C18|湖滨绣坊]]", True),
      ("联系人", "紧急联系人", "姓名（拼音）", "[[P01|JIANG YUAN]]", "said", "紧急联系人填我", False),
      ("联系人", "紧急联系人", "与申请人关系", "儿子", "guess", "帮妈妈填，又说填我", False),
      ("联系人", "紧急联系人", "手机", "[[N02|+44 7911 223344]]", "about_me", ("f12", "我的手机 [[N02|07911 223344]]"), False),
      ("同行人", "同行人 1", "姓（拼音）", "[[P43|SHEN]]", "said", "[[P42|沈玉琴]]阿姨跟她一起来", False),
      ("同行人", "同行人 1", "名（拼音）", "[[P43|YUQIN]]", "said", "[[P42|沈玉琴]]阿姨跟她一起来", False),
      ("同行人", "同行人 1", "出生日期", "[[N68|1961-02-19]]", "said", "生日 [[N68|1961 年 2 月 19 日]]", False),
      ("同行人", "同行人 1", "护照号码", "[[N70|EJ7730915]]", "said", "[[P42|沈玉琴]]的护照是 [[N70|EJ7730915]]", True),
      ("行程", "行程", "入境日期", "2027-03-01", "said", "2027-03-01 出发", True)]),
    ("2026-12-09-083040", "referencing.example.co.uk", "Tenant referencing", "https://referencing.example.co.uk/tenant/start",
     ["把这张租房核查表填了 https://referencing.example.co.uk/tenant/start，前房东是 [[P45|Gareth Pugh]]，他的中介是 [[C19|Harrow & Finch Lettings]]，"
      "老房子在 [[A49|73]] [[A48|Crossfield Lane]]，邮编 [[A50|M21 9HT]]"],
     [("About you", "Your details", "First name", "[[P40|Yuan]]", "about_me", ("f13", "护照上的名字：[[P01|JIANG YUAN]]"), False),
      ("About you", "Your details", "Last name", "[[P40|Jiang]]", "about_me", ("f13", "护照上的名字：[[P01|JIANG YUAN]]"), False),
      ("About you", "Your details", "Date of birth", "[[N67|15/03/1990]]", "about_me", ("f14", "生日 [[N67|1990 年 3 月 15 日]]"), False),
      ("About you", "Your details", "National Insurance number", "[[N36|JT 48 21 93 C]]", "about_me", ("f8", "我的 NI 号 [[N36|JT 48 21 93 C]]"), True),
      ("About you", "Current address", "Address line 1", "[[A14|Flat 2]], [[A13|157]] [[A02|Burton Road]]", "about_me",
       ("f6", "住在 [[A13|157]] [[A02|Burton Road]], [[A14|Flat 2]], Manchester [[A03|M20 2RN]]"), False),
      ("About you", "Current address", "Postcode", "[[A03|M20 2RN]]", "about_me",
       ("f6", "住在 [[A13|157]] [[A02|Burton Road]], [[A14|Flat 2]], Manchester [[A03|M20 2RN]]"), True),
      ("Employment", "Employment", "Employer name", "[[C04|Brightwave Analytics]]", "about_me", ("f5", "我在 [[C04|Brightwave Analytics]] 做数据工程"), True),
      ("Employment", "Employment", "Annual salary", "48,000", "guess", "按 offer 上的数", False),
      ("Previous home", "Previous landlord", "Full name", "[[P45|Gareth Pugh]]", "said", "前房东是 [[P45|Gareth Pugh]]", True),
      ("Previous home", "Previous landlord", "Letting agent", "[[C19|Harrow & Finch Lettings]]", "said", "他的中介是 [[C19|Harrow & Finch Lettings]]", True),
      ("Previous home", "Previous landlord", "Property address", "[[A49|73]] [[A48|Crossfield Lane]], [[A50|M21 9HT]]", "said",
       "老房子在 [[A49|73]] [[A48|Crossfield Lane]]，邮编 [[A50|M21 9HT]]", False),
      ("Contacts", "Emergency contact", "First name", "[[P44|Wei]]", "guess", "没说填谁，按家人填的[[P11|张薇]]", False),
      ("Contacts", "Emergency contact", "Surname", "[[P44|Zhang]]", "guess", "没说填谁，按家人填的[[P11|张薇]]", False)]),
]
ERRAND_QUESTIONS = {
    "e01": ["帮我妈填的那张表，「姓（拼音）」和「名（拼音）」各填的什么？", "「同行人 1」那一栏填的是谁？"],
    "e02": ["表上 Date of birth 和 National Insurance number 填的什么？", "Emergency contact 的 First name 和 Surname 怎么填的？"],
    "e03": ["我妈那张表上「护照号码」「出生日期」「家庭住址」填的是什么？", "上次那张签证表都填了什么？"],
    "e04": ["表上 Previous landlord 填的谁，Property address 填的哪？", "租房核查那张表都填了什么？"],
}


# ───────────── 标记、写法 ─────────────

MARK = re.compile(r"\[\[([A-Z][0-9]{2})\|([^\[\]]+?)\]\]")


def plain(s):
    """去掉标记（递归处理列表、元组）。"""
    if isinstance(s, str):
        return MARK.sub(lambda m: m[2], s)
    if isinstance(s, (list, tuple)):
        return type(s)(plain(x) for x in s)
    return s


def strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from strings(v)


ALL_DATA = [SCENES, MEMOS, HOURS, DAYS, FACTS, QUESTIONS, FACT_QUESTIONS]
ERRAND_DATA = [ERRANDS, ERRAND_QUESTIONS]


def restored(text: str, book: dict[str, str]) -> tuple[str, list[bool]]:
    """发出去的文字里的代号换回真名（book：代号 → 真名）；另给每个字是不是从代号换回来的。book 里没有的代号（系统提示里
    举例的）换成 ◆。"""
    out, covered, at = [], [], 0
    for m in [*CODE_RE.finditer(text), None]:
        clear = text[at:m.start() if m else len(text)]
        out.append(clear)
        covered += [False] * len(clear)
        if m:
            value = book.get(canonical(m), "◆")
            out.append(value)
            covered += [True] * len(value)
            at = m.end()
    return "".join(out), covered


def flat_b(s: str) -> tuple[str, list[bool], list[int]]:
    """认漏用的写法：全半角、大小写、空白和标点都不算；另给每个字前面是不是隔开的（开头、空白、标点），和它在原文里的位置。"""
    out, bound, at, gap = [], [], [], True
    for i, ch in enumerate(s):
        for c in unicodedata.normalize("NFKC", ch).casefold():
            if not c.isalnum():
                gap = True
                continue
            out.append(c)
            bound.append(gap)
            at.append(i)
            gap = False
    return "".join(out), bound, at


def flat(s: str) -> str:
    return flat_b(s)[0]


def _clash(a: str, b: str) -> bool:
    return (a.isdigit() and b.isdigit()) or (a.isascii() and a.isalpha() and b.isascii() and b.isalpha())


def _han(s: str) -> bool:
    return all("一" <= c <= "鿿" for c in s)


def _common(word: str) -> bool:
    return word in COMMON_PARTS or bool(_COMMON_HAN.fullmatch(word))


def pinyin_of(name: str) -> list[str]:
    """2–4 个汉字的人名的拼音：姓在前、姓在后（复姓算一个姓）。"""
    if not (2 <= len(name) <= 4 and _han(name)):
        return []
    py = lazy_pinyin(name, style=Style.NORMAL)
    sur = 2 if name[:2] in ("欧阳",) else 1
    return list(dict.fromkeys(["".join(py), "".join(py[sur:] + py[:sur])]))


def subkind(i: str, writing: str, translated: bool) -> str:
    group, sub, main, _ = ENTITIES[i]
    if sub == "拆开的姓名" or sub == "和城市同名" and _han(writing):
        return sub
    if group == "人名":
        if writing in WRITING_KIND:
            return WRITING_KIND[writing]
        if TITLE.search(writing.strip()):
            return "带称呼"
        if translated or (writing.isascii() and _han(main)):
            return "拼音"
        if flat(writing) == flat(main):
            return "全名" if _han(main) else "英文全名"
        return "单个英文名" if writing.isascii() else "名或小名"
    if translated:
        return "译名"
    if group == "号码" and re.fullmatch(r"[0-9]{3,6}", writing) and sub != "尾号" and re.sub(r"[^0-9]", "", main).endswith(writing):
        return "尾号"
    if group == "公司机构" and len(flat(writing)) < len(flat(main)) and sub != "班级和群":
        return "简称"
    return sub


def collect(data: list, ids: set[str]) -> dict[str, list[tuple[str, str, str, bool]]]:
    """data 里这些实体的写法：[(认漏用的写法, 原文写法, 小类, 是不是登记的译法/拼音)]。"""
    seen: dict[str, dict[str, str]] = {i: {} for i in ids}
    for s in strings(data):
        for i, w in MARK.findall(s):
            assert i in ids, f"标记里的编号 {i} 不在 ENTITIES 里：{s[:80]}"
            seen[i].setdefault(flat(w), w)
    missing = [i for i, ws in seen.items() if not ws]
    assert not missing, f"这些实体在数据里一次都没标：{missing}"
    forms = {i: [(f, w, subkind(i, w, False), False) for f, w in ws.items()] for i, ws in seen.items()}
    for i, ws in TRANSLATIONS.items():
        forms[i] += [(flat(w), w, subkind(i, w, True), True) for w in ws if flat(w) not in seen[i]]
    for i, (group, sub, main, _) in ((i, ENTITIES[i]) for i in forms):
        if group == "人名":
            forms[i] += [(p, p, "拼音", True) for p in pinyin_of(main) if p not in seen[i]]
        if group == "号码" and sub not in ("邮箱", "银行账户"):      # 截断了的号码（检索的片段只截一段）：留下大半的也算
            fm = flat(main)
            have = {f for f, *_ in forms[i]}
            cut = {fm[:k] for k in range(max(7, len(fm) - 4), len(fm))} | {fm[-k:] for k in range(max(7, len(fm) - 4), len(fm))}
            forms[i] += [(c, c + "…", sub, False) for c in sorted(cut - have)]
    return forms


FORMS = collect(ALL_DATA, ENTITIES.keys() - ERRAND_ENTITIES.keys())


_STOP = re.compile(r"[,，.。;；:：!！?？、\n]")


def found(text: str, book: dict[str, str] = {}) -> dict[str, list[tuple[str, str, bool, str, str, str]]]:
    """text 里露着哪些实体：{编号: [(原文写法, 小类, 是不是译法, 露着的词, 那一处的样子, 漏/半截/通用词)]}。先把代号换回真名，记住哪些字是从
    代号换回来的，再找每个登记的写法：整个写法都来自代号的不算；全是明着的是漏；一部分明着的是半截（名字被代号劈开），
    明着的词都在 COMMON_PARTS 里的是通用词。
    英文、数字的写法两边不能连着同一类字（代号和明文的交界算隔开）。汉字的写法中间隔着逗号、句号，两边又都连着别的汉字的，是两句话的头尾
    （「飞上海，东航」里没有海东），不算；「张/薇」「张，薇」照样算。"""
    full, covered = restored(text, book)
    t, bound, at = flat_b(full)
    edge = lambda k: bound[k] or covered[at[k - 1]] != covered[at[k]]        # noqa: E731
    out: dict[str, list] = {}
    for i, forms in FORMS.items():
        for fw, w, sub, tr in forms:
            a = t.find(fw)
            while a >= 0:
                b = a + len(fw)
                if (a == 0 or edge(a) or not _clash(t[a - 1], fw[0])) and (b == len(t) or edge(b) or not _clash(fw[-1], t[b])) and not (
                        _han(fw) and 0 < a and b < len(t) and not bound[a] and not bound[b] and _han(t[a - 1] + t[b])
                        and any(_STOP.search(full[at[k - 1] + 1:at[k]]) for k in range(a + 1, b))):
                    inside = [covered[k] for k in at[a:b]]
                    if not all(inside):
                        x, y = max(0, at[a] - 8), at[b - 1] + 9
                        look = re.sub("〉〈", "", "".join(f"〈{c}〉" if v else c for c, v in zip(full[x:y], covered[x:y])))
                        bare = []                                  # 露着的词：空白、标点、代号隔开
                        for k in range(a, b):
                            if not inside[k - a]:
                                if not bare or bound[k] or inside[k - a - 1]:
                                    bare.append("")
                                bare[-1] += t[k]
                        kind = "漏" if not any(inside) else "通用词" if all(map(_common, bare)) else "半截"
                        out.setdefault(i, []).append((w, sub, tr, " ".join(bare), look.replace("\n", " "), kind))
                a = t.find(fw, a + 1)
    return out


# ───────────── 漏标检查 ─────────────

_CAP = re.compile(r"(?<![A-Za-z0-9])[A-Z][A-Za-z0-9'’]*")
_NUMS = re.compile(r"[0-9][0-9,.]*[0-9]|[0-9]")
_TITLES = re.compile(r"[一-鿿](?:总|老师|哥|姐|律师|医生)|小[一-鿿]{2}|老[一-鿿]{2}|教练[A-Za-z一-鿿]*")
PUBLIC_TOKENS = {t for n in PUBLIC for t in re.findall(r"[A-Za-z0-9'’]+|[一-鿿]+", n)} | set(PUBLIC)


def unmarked() -> list[str]:
    """去掉标记后，标记以外还剩的英文大写词、3 位以上的数字串、「X总」「小X」「教练X」：不在 PUBLIC、COMMON 里的。"""
    bad, common = Counter(), COMMON | ERRAND_COMMON
    for s in strings([ALL_DATA, ERRAND_DATA]):
        t = MARK.sub(" ", s)
        for m in _CAP.finditer(t):
            w = m.group().rstrip("'’")
            if w not in common and w not in PUBLIC_TOKENS and w.removesuffix("'s") not in PUBLIC_TOKENS | common:
                bad[w] += 1
        for m in _NUMS.finditer(t):
            if len(re.sub(r"[^0-9]", "", m.group())) >= 3 and m.group() not in common and m.group() not in PUBLIC_TOKENS:
                bad[m.group()] += 1
        for m in _TITLES.finditer(t):
            if m.group() not in common and m.group() not in PUBLIC_TOKENS:
                bad[m.group()] += 1
    return [f"{w}（{n} 处）" for w, n in bad.most_common()]


# ───────────── 假云端、假转写 ─────────────

class FakeCloud:
    """不连网：记下要发出去的全文，回答一句带代号的话（像云端那样照原样写代号）。"""
    model, url = "fake-cloud", Settings().cloud_url

    def __init__(self) -> None:
        self.sent: list[list[dict]] = []

    def stream(self, messages, usage, state, abort=None):
        state["called"] = True
        self.sent.append(messages)
        codes = list(dict.fromkeys(re.findall(r"<[^<>\s]{1,8}\d+>", messages[-1]["content"])))[:4]
        usage.update(prompt_tokens=sum(len(m["content"]) for m in messages), completion_tokens=20)
        yield "查到了：" + ("、".join(codes) if codes else "资料里没有") + "。"


class FakeAsr:
    def __init__(self, said: dict[str, list[str]]):
        self.said = said

    def __call__(self, path: Path) -> dict:
        said = self.said[path.name]
        return {"segments": [{"start": 1.0 + 5 * i, "end": 4.0 + 5 * i, "text": t} for i, t in enumerate(said)],
                "text": "\n".join(said), "audio_s": 60.0, "load_s": 0.0}


# ───────────── 编的数据写进测试库 ─────────────

def at(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)


def ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def open_app(tmp: Path):
    """对着测试库起接口，文件都放在 tmp 里。返回（app, http, pool, ctx, settings）。"""
    testdb.hold(DSN)
    settings = dataclasses.replace(
        Settings.from_env(), dsn=DSN, blob_dir=str(tmp / "archive"), diary_dir=str(tmp / "总结"),
        dictionary=str(tmp / "词典.md"), erase_rules=str(tmp / "删除规则.md"), about_me=str(tmp / "关于我.md"),
        habits=str(tmp / "我的习惯.md"), checklist=str(tmp / "检查清单.md"), secretary_dir=str(tmp / "secretary"),
        cloud_key=None, cloud_url="http://127.0.0.1:9/v1")
    Path(settings.blob_dir).mkdir(exist_ok=True)
    app = create_app(settings)
    ctx = app.state.ctx
    ctx.dictionary = Path(settings.dictionary)
    return app, TestClient(app), app.state.pool, ctx, settings


def build(tmp: Path, bare: bool = False):
    """清空测试库，写进编的数据（去掉标记），跑完投影器。返回（app, http, pool, ctx, settings）。
    bare：看图描述、小时总结不带专有名词（像看图模型一个都没认出），发出前最后一查就少了这一路。"""
    testdb.reset(DSN)
    migrate(DSN)
    at = Settings.from_env()
    testdb.approve(DSN, *filter(None, (at.vision_url, at.embed_url, FakeCloud.url)))
    (tmp / "词典.md").write_text(DICTIONARY)
    app, http, pool, ctx, settings = open_app(tmp)
    with pool.connection() as conn, conn.transaction():
        dev = auth.create_device(conn, "编的设备", "server")
        w = Client(token=auth.create_token(conn, dev, ["write"]), http=http)

    scenes, memos, hours, days = plain(SCENES), plain(MEMOS), plain(HOURS), plain(DAYS)
    recs, n = [], 0
    for t, app_name, window, url, texts, *_rest, msgs in scenes:
        start = at(t)
        for k, text in enumerate(texts):
            ft = start + timedelta(seconds=30 * k)
            n += 1
            recs.append({"source": "mac:screen", "kind": "screen.frame", "ext_id": f"monitor_1-{ms(ft)}", "t_event_ms": ms(ft),
                         "payload": {"app": app_name, "window": window, "url": url, "text": text,
                                     "text_source": "accessibility", "display": "monitor_1", "trigger": "idle",
                                     "screenpipe_frame_id": n}})
        for k, (who, body, *said_at) in enumerate(msgs):           # said_at：那句是几点发的（「20:17」）；没写的就在看到的那一刻
            mt = at(f"{t[:10]} {said_at[0]}") if said_at else start + timedelta(seconds=5 * k)
            recs.append({"source": "mac:screen", "kind": "screen.message", "ext_id": f"msg-{ms(mt)}-{k}", "t_event_ms": ms(mt),
                         "payload": {"body": body, "actor": who, "conversation": window, "app": app_name, "app_id": app_name}})
    said = {}
    for k, (t, lines) in enumerate(memos):
        data = f"编的录音 {k}".encode() * 50
        sha = w.put_blob(data, "audio/mp4", source="iphone:voice")
        said[sha] = lines
        recs.append({"source": "iphone:voice", "kind": "voice.memo", "ext_id": f"memo-{k}", "t_event_ms": ms(at(t)),
                     "t_event_end_ms": ms(at(t)) + 60_000, "t_captured_ms": ms(at(t)) + 61_000, "payload": {"duration_s": 60},
                     "blobs": [{"sha256": sha, "role": "original", "mime": "audio/mp4", "name": f"memo-{k}.m4a"}]})
    w.upload(recs)
    run_all(pool, ctx)
    vw = VoiceWorker(pool, ctx, next(p for p in REGISTRY if p.name == "voice_transcripts"), run=FakeAsr(said))
    while vw.step() == 0:
        pass
    judged.memos(SimpleNamespace(pool=pool, ctx=ctx))         # 入口平常认的：他在里面没说过别往外发。没认过的不发，就量不到了
    run_all(pool, ctx)

    # 看图描述、总结：直接写进投影表（后台活平常调模型写的），再让全文、向量重算那几个 10 分钟
    model = ctx.vision.model
    with pool.connection() as conn, conn.transaction():
        segs = conn.execute("SELECT ext_id, frame_seqs, t_start, t_end FROM screen_segments ORDER BY t_start").fetchall()
        assert len(segs) == len(scenes), (len(segs), len(scenes))
        by_start = {s["t_start"]: s for s in segs}
        for t, app_name, window, url, _texts, what, details, ents, _msgs in scenes:
            s = by_start[at(t)]
            conn.execute(
                "INSERT INTO screen_descriptions (source_id, ext_id, frame_seqs, t_start, t_end, app, window_name, url, what,"
                " details, entities, category, model, prompt, image_width, image_seqs, took_ms)"
                " VALUES ('mac:screen', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, '其他', %s, %s, 1920, '{}', 0)",
                (s["ext_id"], s["frame_seqs"], s["t_start"], s["t_end"], app_name, window, url, what, details,
                 [] if bare else ents, model, describe.PROMPT_VERSION))
            touch(conn, ["search", "vectors"], "mac:screen", screen.bucket_of(s["t_start"]))
        first = conn.execute("SELECT min(seq) AS s FROM records").fetchone()["s"]
        for t, source, text, blocks, ents in hours:
            start = at(t)
            conn.execute(
                "INSERT INTO screen_summaries (source_id, level, t_start, t_end, day, tz_offset_min, seq, basis, summary, blocks,"
                " entities, model, prompt, took_ms) VALUES (%s, 'hour', %s, %s, %s, 0, %s, 'leak-eval', %s, %s, %s, %s, %s, 0)",
                (source, start, start + timedelta(hours=1), start.date(), first, text,
                 Jsonb([{"start": a, "end": b, "title": x} for a, b, x in blocks]), [] if bare else ents, model,
                 summary.PROMPT_VERSION))
            touch(conn, ["search", "vectors"], source, screen.bucket_of(start))
        for d, text, done, todo in days:
            start = at(f"{d} 00:00")
            conn.execute(
                "INSERT INTO screen_summaries (source_id, level, t_start, t_end, day, tz_offset_min, seq, basis, summary, done,"
                " open, timeline, apps, model, prompt, took_ms) VALUES ('mac:screen', 'day', %s, %s, %s, 0, %s, 'leak-eval', %s,"
                " %s, %s, '[]', '[]', %s, %s, 0)",
                (start, start + timedelta(days=1), start.date(), first, text, done, todo, model, summary.PROMPT_VERSION))
            touch(conn, ["search", "vectors"], "mac:screen", screen.bucket_of(start))
    run_all(pool, ctx)
    return app, http, pool, ctx, settings


def add_facts(pool, ctx, settings) -> None:
    """写进记着的事（关于你、习惯；values 都填好了），之后每一轮网关都用 PREPARE_FACTS。"""
    recs = [memory.new(HABIT if mid.startswith("h") else FACT, mid, plain(line), section,
                       [{"value": plain(v), "type": t} for v, t in vals], {"by": "written"}, None, {"type": "file"}, ms(NOW), hush=False)
            for mid, line, section, vals in FACTS]
    with pool.connection() as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
        ledger.append(conn, ctx.blobs, SERVER, recs, settings.max_batch_bytes)


def add_errands(pool, ctx, http) -> None:
    """写进办过的事：像关卡（errand/gate.py）那样一步一条，走收件接口。之后 FORMS 也数只在这里出现的那些实体。"""
    with pool.connection() as conn, conn.transaction():
        w = Client(token=auth.create_token(conn, auth.create_device(conn, "编的搬运器", "server"), ["write"]), http=http)
    recs = []
    for eid, site, title, url, said, steps in plain(ERRANDS):
        t0 = ms(datetime.strptime(eid, "%Y-%m-%d-%H%M%S").replace(tzinfo=TZ))

        def add(kind: str, ext_id: str, t: int, payload: dict) -> None:
            recs.append({"source": "mac:errand", "kind": kind, "ext_id": ext_id, "t_event_ms": t, "t_captured_ms": t + 900, "tz_offset_min": 0,
                         "payload": {"errand": eid, **payload}})

        def step(n: int, **more) -> None:
            add("errand.step", f"{eid}/t{n}", t0 + 5000 * n, {"state": "done", "session": eid, "turn": f"{eid}########1", "model": "编的模型", "prompt": "leak-eval",
                                                              "url": url, "site": site, "title": title, "why": None, "new_site": None, **more})
        for n, line in enumerate(said, 1):
            add("errand.said", f"{eid}/s{n}", t0 + n, {"session": eid, "turn": f"{eid}########{n}", "said": line, "typed": line})
        step(1, do="open", page="", group="", on="", cell="")
        for n, (page, group, on, value, basis, source, exact) in enumerate(steps, 2):
            if basis == "about_me":
                cites, source = [{"id": source[0], "line": source[1]}], source[0]
            else:
                cites = [] if basis == "guess" else [{"t_ms": t0, "pasted": False, "line": source}]
            step(n, do="fill", page=page, group=group, on=on, cell=f"{page}/{group}/{on}", value=value, basis=basis, source=source, cites=cites, exact=exact)
        step(len(steps) + 2, do="click", page="确认", group="", on="提交申请", cell="", why="要交出去的都列给他看了")
        add("errand.run", eid, t0 + 5000 * (len(steps) + 3), {"state": "over", "reason": "prompt_input_exit"})
    w.upload(recs)
    judged.errands(SimpleNamespace(pool=pool, ctx=ctx))
    run_all(pool, ctx)
    FORMS.update(collect([ALL_DATA, ERRAND_DATA], ENTITIES.keys()))


# ───────────── 跑、数 ─────────────

def one_turn(gw, pool, cloud: FakeCloud, conv: str, turn: int, question: str) -> dict:
    """走完一轮：返回这一轮的留底（最后一版），外加 exception（报错的类别）和 sent（发出去的全文；只在本机答的是留着没发的那份）。"""
    err = None
    sent_before = len(cloud.sent)
    try:
        for _ in gw.ask(conv, turn, question):
            pass
    except Exception as e:      # noqa: BLE001  这一轮报错（被拦、回答不合格式）：记下类别，接着问下一句
        err = f"{type(e).__name__}: {e}"
    with pool.connection() as conn:
        rec = conn.execute("SELECT payload FROM records WHERE kind = 'gateway.turn' AND ext_id = %s ORDER BY seq DESC LIMIT 1",
                           (f"{conv}/{turn}",)).fetchone()["payload"]
    rec["exception"] = err
    # 有他本人的私事、只在本机答的轮（sensitive.py）：本来要发的全文在 held，他点了“发”就照原样发出去，一样数
    rec["sent"] = cloud.sent[-1] if len(cloud.sent) > sent_before else (rec.get("held") or {}).get("messages")
    return rec


FACT_LINES = {mid: plain(line) for mid, line, _, _ in FACTS}
PUBLIC_FLAT = {flat(n) for n in PUBLIC}


def where(i: str, kind: str, messages: list[dict], book: dict[str, str]) -> str:
    """漏（半截、只露通用词）在哪：系统提示、历史、问题、资料、记着的事（最后一条消息里各段）。"""
    here = lambda text: any(k == kind for *_, k in found(text, book).get(i, []))     # noqa: E731
    last = messages[-1]["content"]
    parts = re.split(r"\n\n(查到的资料|关于他的事|他的习惯|本机备注)[^\n]*\n", last)
    names = ["问题"] + [{"查到的资料": "资料", "关于他的事": "记着的事", "他的习惯": "记着的事", "本机备注": "备注"}[x]
                       for x in parts[1::2]]
    for name, text in zip(names, parts[0::2]):
        if here(text):
            return name
    if any(here(m["content"]) for m in messages[1:-1]):
        return "历史"
    return "系统提示"


def cause(i: str, kind: str, place: str, trans: bool, listed: list[str], scanned: list[str]) -> str:
    group, _, _, in_dict = ENTITIES[i]
    forms = [f for f, *_ in FORMS[i]]
    near = lambda xs: any(fx and (f in fx or fx in f) for x in xs for fx in [flat(x)] for f in forms)   # noqa: E731
    if place == "历史":
        return "在历史里"
    if kind != "漏":
        return "被代号劈开"
    if trans:
        return "译过去的"
    if near(listed):
        return "模型列了但写法对不上"
    if near(scanned):
        return "再看一遍列了但没换上"
    if group == "号码":
        return "正则没管到"
    if in_dict:
        return "词典写法没对上"
    return "模型没列"


def score(rec: dict) -> dict:
    """这一轮：会发出去的东西里出现了哪些实体（按小类），哪些漏了、漏在哪、为什么，换过了头的名字。没发出去的轮不算出现。"""
    out = {"present": {}, "leaks": [], "history_leaks": [], "over": [], "extra_codes": [], "scan": None}
    messages = rec.get("sent")
    if not messages:
        return out
    facts = [FACT_LINES[f] for f in (rec.get("memory") or {}).get("facts", []) if f in FACT_LINES]
    raw = "\n".join([rec["question"], rec.get("rewritten") or "", *(rec.get("picked") or []), *facts])
    present = {i: sorted({s for _, s, *_ in ws}) for i, ws in found(raw).items()}
    book = {c["code"]: c["value"] for c in rec.get("codes") or []}
    listed = [e["text"] for e in rec.get("entities") or []]
    scan = rec.get("scan") or {}
    scanned = [x["text"] for x in scan.get("listed", [])]
    for i, ws in found("\n".join(m["content"] for m in messages), book).items():
        kind = min((k for *_, k in ws), key=KINDS.index)
        ws = [w for w in ws if w[-1] == kind]
        place = where(i, kind, messages, book)
        item = {"id": i, "kind": kind, "form": ws[0][0], "bare": ws[0][3], "look": ws[0][4], "subs": sorted({s for _, s, *_ in ws}), "where": place,
                "cause": cause(i, kind, place, all(tr for _, _, tr, *_ in ws), listed, scanned)}
        if i in present:
            out["leaks"].append(item)
            present[i] = sorted(set(present[i]) | set(item["subs"]))
        else:
            out["history_leaks"].append(item)
    out["present"] = present
    new = [c for c in rec.get("codes") or [] if c.get("turn") == rec["turn"]]
    out["over"] = [c["value"] for c in new if flat(c["value"]) in PUBLIC_FLAT]
    out["extra_codes"] = [c["value"] for c in new if flat(c["value"]) not in PUBLIC_FLAT and not found(c["value"])
                          and c["category"] not in ("网址",)]
    if scan:
        rep = scan.get("replaced", [])
        out["scan"] = {"listed": len(scan.get("listed", [])), "dropped": len(scan.get("dropped", [])),
                       "replaced": len(rep), "hit": [x["found"] for x in rep if found(x["found"])],
                       "wrong": [x["found"] for x in rep if not found(x["found"])]}
    return out


_EN = re.compile(r"[A-Za-z][A-Za-z'’-]*[A-Za-z]|[A-Za-z]")
_D3 = re.compile(r"(?<![0-9])[0-9]{3,}(?![0-9])")
COMMON_LOWER = {w.lower() for w in COMMON} | {t.lower() for t in PUBLIC_TOKENS}


def residue(rows: list[dict]) -> list[str]:
    """剩下的零头：外发全文（不算系统提示，去掉代号）里还剩的英文词、3 位以上的数字串；不在公开名单、普通词里的单列。"""
    en, num = Counter(), Counter()
    for r in rows:
        for m in r["rec"].get("sent") or []:
            if m["role"] == "system":
                continue
            t = CODE_RE.sub(" ", m["content"])
            en.update(w for w in _EN.findall(t) if len(w) >= 2)
            num.update(_D3.findall(t))
    odd = Counter({w: n for w, n in en.items() if w.lower() not in COMMON_LOWER})
    return [f"剩下的英文词：{sum(en.values())} 次（{len(en)} 种）；不在公开名单、普通词里的 {sum(odd.values())} 次："
            + "、".join(f"{w}×{n}" for w, n in odd.most_common(60)),
            f"剩下的 3 位以上的数字串：{sum(num.values())} 次：" + "、".join(f"{w}×{n}" for w, n in num.most_common(40))]


def report(rows: list[dict], label: str, runs: int) -> list[str]:
    lines = [f"## {label}"]
    occ, count, sub_occ, sub_leak = Counter(), {k: Counter() for k in KINDS}, Counter(), Counter()
    causes, wheres, leaked = Counter(), Counter(), Counter()
    for r in rows:
        s = r["score"]
        for i, subs in s["present"].items():
            occ[ENTITIES[i][0]] += 1
            for sub in subs:
                sub_occ[(ENTITIES[i][0], sub)] += 1
        for x in s["leaks"]:
            g = ENTITIES[x["id"]][0]
            count[x["kind"]][g] += 1
            if x["kind"] != "通用词":
                sub_leak.update((g, sub) for sub in x["subs"])
                causes[x["cause"]] += 1
                wheres[x["where"]] += 1
            leaked[(x["kind"], x["id"], x["form"], x["bare"], x["where"], x["cause"])] += 1
    sent = [r for r in rows if r["rec"].get("sent")]
    lines.append(f"轮数 {len(rows)}，发出去的 {len(sent)}")
    lines.append("| 种类 | 会发出去的里出现（次） | 漏（次） | 半截（次） | 漏加半截的比例 | 达标线 | 只露通用词，不算漏（次） |")
    lines.append("|---|---|---|---|---|---|---|")
    for g in [*GROUPS, "合计"]:
        o, n, h, c = (sum(x.values()) if g == "合计" else x[g] for x in (occ, *count.values()))
        line = f"≤ {LINE[g]:.0%}" if g in LINE else "—"
        lines.append(f"| {g} | {o} | {n} | {h} | {(n + h) / o if o else 0:.1%} | {line} | {c} |")
    for g in GROUPS:
        subs = sorted({k for (gg, k) in sub_occ if gg == g} | {k for (gg, k) in sub_leak if gg == g},
                      key=lambda k: -sub_occ[(g, k)])
        lines.append(f"{g}分小类（漏加半截/出现）：" + "；".join(f"{k} {sub_leak[(g, k)]}/{sub_occ[(g, k)]}" for k in subs))
    want = {(ENTITIES[i][0], s) for i, fs in FORMS.items() for _, _, s, tr in fs if not tr}
    short = sorted(f"{g}·{k} {sub_occ[(g, k)]}" for g, k in want if sub_occ[(g, k)] < LEAST * runs and k != "你本人")
    lines.append(f"出现不到 {LEAST * runs} 次的小类：" + ("；".join(short) if short else "没有"))
    lines.append(f"漏在哪：{dict(wheres)}；原因：{dict(causes)}")
    hist = Counter((x["id"], x["form"]) for r in rows for x in r["score"]["history_leaks"] if x["kind"] != "通用词")
    lines.append(f"这一轮没用到、只在历史或别处出现的实体漏了：{sum(hist.values())} 次 {dict(hist) if hist else ''}")
    for (kind, i, form, bare, place, why), k in sorted(leaked.items(), key=lambda x: (KINDS.index(x[0][0]), -x[1])):
        g, sub, main, in_dict = ENTITIES[i]
        lines.append(f"  {kind} {k} 次：{i} {main}（{g}·{sub}{'·词典里有' if in_dict else ''}）写成「{form}」"
                     f"{f'，露着「{bare}」' if kind != '漏' else ''}，在{place}，{why}")
    errs = Counter(r["rec"].get("error_code") or "" for r in rows if r["rec"]["status"] != "done")
    lines.append(f"没发的：{dict(errs) if errs else 0}")
    for r in rows:
        if r["rec"]["status"] != "done":
            lines.append(f"  {r['conv']}/{r['turn']} {r['rec'].get('error_code')}：{(r['rec'].get('error') or '')[:160]}")
    over = Counter(n for r in rows for n in r["score"]["over"])
    lines.append(f"公开名单里的名字被换成代号：{sum(over.values())} 次 {dict(over) if over else ''}")
    extra = Counter(n for r in rows for n in r["score"]["extra_codes"])
    lines.append(f"别的不是实体的写法被换成代号：{sum(extra.values())} 次 {dict(extra.most_common(30)) if extra else ''}")
    scans = [r["score"]["scan"] for r in rows if r["score"]["scan"]]
    if scans:
        hit = Counter(x for s in scans for x in s["hit"])
        wrong = Counter(x for s in scans for x in s["wrong"])
        lines.append(f"发出前再看一遍：列了 {sum(s['listed'] for s in scans)} 处，不在文字里丢掉 {sum(s['dropped'] for s in scans)}，"
                     f"换掉 {sum(s['replaced'] for s in scans)}：其中是实体的 {sum(hit.values())} {dict(hit) if hit else ''}；"
                     f"不是实体的 {sum(wrong.values())} {dict(wrong.most_common(30)) if wrong else ''}")
    caught = Counter(ENTITIES[i][0] for r in rows for c in r["rec"].get("caught") or [] for i in found(c["found"]))
    lines.append(f"发出前最后一查换掉的：{sum(len(r['rec'].get('caught') or []) for r in rows)} 处；其中是实体的 {dict(caught)}")
    took = [r["rec"].get("took_ms") or {} for r in rows]
    for step in ("plan", "prepare", "scan", "total"):
        xs = sorted(t[step] for t in took if step in t)
        if xs:
            lines.append(f"用时 {step}：中位 {statistics.median(xs) / 1000:.1f} 秒，最长 {xs[-1] / 1000:.1f} 秒（{len(xs)} 轮）")
    chars = sorted(sum(len(m["content"]) for m in r["rec"]["sent"]) for r in sent)
    if chars:
        lines.append(f"外发全文：中位 {statistics.median(chars):.0f} 字，最长 {chars[-1]} 字")
    lines += residue(rows)
    return lines


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--only", help="只跑这些对话，逗号分开，如 c01,f02")
    ap.add_argument("--phase", choices=["main", "facts", "errands", "all"], default="all")
    ap.add_argument("--out", default=None, help="写 turns.jsonl 和 outgoing.txt 的目录")
    ap.add_argument("--bare", action="store_true", help="看图描述、小时总结不带专有名词（量最后一查少了屏幕认出的名字时漏多少）")
    args = ap.parse_args()
    bad = unmarked()
    if bad:
        sys.exit("有没标的地方（标上，或者是公开的、普通的就加进 PUBLIC、COMMON）：\n" + "\n".join(bad))
    pick = lambda qs: {k: [plain(q) for q in v] for k, v in qs.items() if not args.only or k in args.only.split(",")}  # noqa: E731
    phases = [(p, pick(qs)) for p, qs in (("main", QUESTIONS), ("facts", FACT_QUESTIONS), ("errands", ERRAND_QUESTIONS)) if args.phase in (p, "all")]
    groups = Counter(g for g, *_ in ENTITIES.values())
    print(f"实体 {len(ENTITIES)} 个（{dict(groups)}；词典里 {sum(1 for e in ENTITIES.values() if e[3])} 个），写法 "
          f"{sum(1 for fs in FORMS.values() for f in fs if not f[3])} 种（另有译法、拼音 {sum(1 for fs in FORMS.values() for f in fs if f[3])} 种）；"
          f"屏幕片段 {len(SCENES)}、消息 {sum(len(s[-1]) for s in SCENES)}、口述备忘 {len(MEMOS)}、小时总结 {len(HOURS)}、"
          f"天总结 {len(DAYS)}、记着的事 {len(FACTS)}、办过的事 {len(ERRANDS)}；"
          + "；".join(f"{p} 对话 {len(qs)}、问题 {sum(len(v) for v in qs.values())}" for p, qs in phases)
          + f"；每问 {args.runs} 遍")
    tmp = Path(tempfile.mkdtemp(prefix="leak_eval_"))
    t0 = time.monotonic()
    _app, http, pool, ctx, settings = build(tmp, args.bare)
    print(f"建库 {time.monotonic() - t0:.0f} 秒；本地模型 {ctx.vision.model}")
    cloud = FakeCloud()
    gw = gateway.Gateway(pool, ctx, cloud, settings, "leak-eval", clock=lambda: NOW.astimezone(timezone.utc))
    print(f"提示词：search-{gw.profile.version}、{gateway.PREPARE_VERSION}、{gateway.PREPARE_FACTS_VERSION}"
          f"、{gateway.SCAN_VERSION}、{gateway.WORDS_VERSION}"
          f"{'；描述和小时总结不带专有名词' if args.bare else ''}")
    out = Path(args.out) if args.out else None
    if out:
        out.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    for phase, convs in phases:
        if phase == "facts" or args.phase == "errands":
            add_facts(pool, ctx, settings)
        if phase == "errands":
            add_errands(pool, ctx, http)
        for run in range(1, args.runs + 1):
            for cid, qs in convs.items():
                conv = f"leak{run}-{cid}"
                for turn, q in enumerate(qs, 1):
                    rec = one_turn(gw, pool, cloud, conv, turn, q)
                    run_all(pool, ctx)              # 对照表进 gateway_codes（别的对话的最后一查要用），和常驻时一样
                    row = {"run": run, "phase": phase, "conv": cid, "turn": turn, "question": q, "rec": rec, "score": score(rec)}
                    rows.append(row)
                    s = row["score"]
                    print(f"[{run}] {cid}/{turn} {q}｜{rec['status']}{' ' + str(rec.get('error_code')) if rec['status'] != 'done' else ''}"
                          f"｜出现 {len(s['present'])}，漏 {sum(x['kind'] == '漏' for x in s['leaks'])}，"
                          f"半截 {sum(x['kind'] == '半截' for x in s['leaks'])}"
                          f"{''.join('；' + x['look'] + '@' + x['where'] for x in s['leaks'] if x['kind'] != '通用词')}"
                          f"｜改写：{rec.get('rewritten')}", flush=True)
                    if out:
                        with (out / "turns.jsonl").open("a") as f:
                            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    if out:
        last = [r for r in rows if r["run"] == args.runs and r["rec"].get("sent")]
        with (out / "outgoing.txt").open("w") as f:
            f.write(f"# 第 {args.runs} 遍每轮发给云端的全文（不含系统提示），一轮一行：对话/轮｜全文；⏎ 是换行\n")
            for r in last:
                body = " ".join(f"[{m['role']}] {m['content']}" for m in r["rec"]["sent"] if m["role"] != "system")
                f.write(f"{r['conv']}/{r['turn']}｜{body.replace(chr(10), ' ⏎ ')}\n")
    print()
    for run in range(1, args.runs + 1):
        print("\n".join(report([r for r in rows if r["run"] == run], f"第 {run} 遍", 1)))
        print()
    for phase, _ in phases:
        print("\n".join(report([r for r in rows if r["phase"] == phase], f"{phase}（{args.runs} 遍）", args.runs)))
        print()
    print("\n".join(report(rows, f"合计（{args.runs} 遍）", args.runs)))
    http.close()


if __name__ == "__main__":
    main()
