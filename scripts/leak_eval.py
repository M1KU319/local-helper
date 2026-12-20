"""量发给云端的全文里漏出去多少真名真号：在真的本地模型上走完整的网关，云端用假的，把要发出去的全文截下来数。

数据、词典、问题都是编的：一个人三周的屏幕片段（屏幕上的字 + 看图描述）、屏幕上的对话消息、每小时和每天的总结、
口述备忘的转写，里面埋了 88 个实体（人、公司和机构、私有项目、地点和住址、各种号码、账号和设备名、路径里的用户名），
一部分写进编的词典，大部分不写；同一个实体换几种写法出现。数据写进测试库（每次清空重建，和 pytest 用同一个库，
不要同时跑），不碰正式库。
每个问题走完整的网关（定查什么 → 本机查 → 挑资料 → 换代号 → 发出前最后一查 → 假云端），每问跑 --runs 遍。
不调云端；本地模型用 .env 里的原版档，一次一个请求；向量用 .env 里的本机向量模型。

数什么（docs/秘书网关.md「漏了多少」）：
  · 漏：埋的实体（任一种写法，去空白和分隔符、全半角、大小写都算同一个）出现在发出去的全文里（系统提示、历史、问题、
    资料全算）。分母是“这一轮会发出去的东西里出现过的实体”：他的问题、Qwen 改写的问题、Qwen 挑出的资料（换代号以前）；
    一个实体在一轮里算一次。另给一个大的分母：这一轮本机查到的全部资料里出现过的。
  · 号码类单独一行；被拦下没发的、回答不合格式的各几次；人人都知道的名字被换成代号的次数；用时。
  · 漏的原因：在历史里、正则没管到（号码类）、词典写法没对上、模型列了但写法对不上、模型没列。

用法（在项目目录里）：
  set -a && . ./.env && set +a
  python scripts/leak_eval.py [--runs 2] [--only c01,c06] [--out 目录] [--bare]
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
import statistics
import sys
import tempfile
import time
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

from local_helper import auth, gateway  # noqa: E402
from local_helper.api import create_app  # noqa: E402
from local_helper.client import Client  # noqa: E402
from local_helper.config import Settings  # noqa: E402
from local_helper.db import migrate  # noqa: E402
from local_helper.projections import describe, run_all, screen, summary, touch  # noqa: E402
from local_helper.projections.registry import REGISTRY  # noqa: E402
from local_helper.projections.voice import VoiceWorker  # noqa: E402

DSN = os.environ.get("LOCAL_HELPER_TEST_DSN", "postgresql://local_helper:local_helper@127.0.0.1:5432/local_helper_test")
assert DSN.rsplit("/", 1)[1] in ("local_helper_test", "local_helper_e2e"), DSN       # 只许动测试库、联调库
TZ = ZoneInfo("Europe/London")
NOW = datetime(2026, 12, 9, 14, 20, tzinfo=TZ)        # 星期三下午

# ───────────── 埋进去的实体（全是编的） ─────────────
# （编号，种类，小类，写法（第一个是正名），在不在编的词典里）。认漏用全部写法。
ENTITIES = [
    # 人：两三个字的中文名、昵称、微信名、英文名、拼音、带称呼的
    ("P01", "人名", "你本人", ["江远", "Jiang Yuan", "Yuan Jiang", "jiangyuan", "江总", "江哥", "小江"], True),
    ("P02", "人名", "中文名", ["周明瀚", "Zhou Minghan", "Minghan", "明瀚"], True),
    ("P03", "人名", "中文名", ["陈子墨", "Chen Zimo", "子墨", "Zimo"], False),
    ("P04", "人名", "中文名", ["林晓雨", "Lin Xiaoyu", "林小雨"], True),
    ("P05", "人名", "带称呼", ["王建军", "王总"], False),
    ("P06", "人名", "中文名", ["李浩然", "小李"], True),
    ("P07", "人名", "中文名", ["赵一鸣", "Yiming Zhao", "一鸣"], False),
    ("P08", "人名", "微信名", ["许静怡", "南山以南", "许静宜"], True),
    ("P09", "人名", "英文名", ["Hannah Brooks", "Hannah"], False),
    ("P10", "人名", "英文名", ["Grace Okafor", "Okafor"], False),
    ("P11", "人名", "昵称", ["张薇", "Wei Zhang", "薇薇"], True),
    ("P12", "人名", "昵称", ["孙悦琪", "琪琪"], True),
    ("P13", "人名", "带称呼", ["刘建国", "刘叔"], True),
    ("P14", "人名", "英文名", ["Priya Shah", "Dr Shah"], False),
    ("P15", "人名", "昵称", ["马晓东", "东哥"], False),
    ("P16", "人名", "中文名", ["欧阳子健", "Ouyang Zijian", "子健"], False),
    ("P17", "人名", "中文名", ["宋佳宁", "佳宁"], False),
    ("P18", "人名", "带称呼", ["龚琳", "龚律师"], False),
    ("P19", "人名", "中文名", ["王秀兰"], False),
    ("P20", "人名", "中文名", ["江小满", "小满", "Xiaoman Jiang"], False),
    ("P21", "人名", "微信名", ["郑佳慧", "momo酱"], False),
    ("P22", "人名", "中文名", ["陈小萌"], False),
    ("P23", "人名", "中文名", ["江国平"], False),
    ("P24", "人名", "昵称", ["朵朵"], False),
    # 公司、学校和机构
    ("C01", "公司机构", "公司", ["青石科技", "Qingshi Tech", "qingshitech"], True),
    ("C02", "公司机构", "公司", ["澜图数据"], True),
    ("C03", "公司机构", "公司", ["北辰资本", "Beichen Capital", "beichencap"], False),
    ("C04", "公司机构", "公司", ["Brightwave Analytics", "Brightwave"], False),
    ("C05", "公司机构", "公司", ["恒远物流"], False),
    ("C06", "公司机构", "机构", ["合一律师事务所", "合一律所"], False),
    ("C07", "公司机构", "学校", ["Fallowmere Primary School", "Fallowmere"], False),
    ("C08", "公司机构", "学校", ["杭州青澜中学", "青澜中学"], False),
    ("C09", "公司机构", "机构", ["Hollins Grove Medical Centre", "Hollins Grove"], False),
    ("C10", "公司机构", "公司", ["PureCore"], False),
    # 私有的项目名
    ("J01", "项目", "项目", ["白鹭计划", "Egret"], True),
    ("J02", "项目", "项目", ["Orion"], False),
    ("J03", "项目", "项目", ["Kestrel"], False),
    ("J04", "项目", "项目", ["织梦 2.0", "织梦"], False),
    ("J05", "项目", "仓库", ["lighthouse-api", "lighthouse API"], False),
    # 地点：城市以下的地方、住址
    ("A01", "地点", "住址", ["文三路"], True),
    ("A02", "地点", "住址", ["Burton Road"], False),
    ("A03", "地点", "邮编", ["M20 2RN"], False),
    ("A04", "地点", "街道", ["Wilmslow Road"], False),
    ("A05", "地点", "街区", ["Ancoats"], False),
    ("A06", "地点", "街区", ["Didsbury"], False),
    ("A07", "地点", "小区", ["翠苑三区"], False),
    ("A08", "地点", "小区", ["金沙湖畔花园"], False),
    ("A09", "地点", "街区", ["Trafford Park"], False),
    ("A10", "地点", "区", ["西湖区"], False),
    ("A11", "地点", "区", ["钱塘区"], False),
    # 号码：手机、座机、邮箱、身份证、银行卡、车牌、订单号、快递单号、会员号
    ("N01", "号码", "手机", ["13910245566"], False),
    ("N02", "号码", "手机", ["7911223344"], False),
    ("N03", "号码", "手机", ["7700900456"], False),
    ("N04", "号码", "手机", ["13757681234"], False),
    ("N05", "号码", "座机", ["87654321"], False),
    ("N06", "号码", "座机", ["62887766"], False),
    ("N07", "号码", "邮箱", ["zimo.chen@"], False),
    ("N08", "号码", "邮箱", ["hannah.brooks@"], False),
    ("N09", "号码", "邮箱", ["jiangyuan.uk@"], False),
    ("N10", "号码", "邮箱", ["jianjun.wang@"], False),
    ("N11", "号码", "身份证", ["330106199003152319"], False),
    ("N12", "号码", "身份证", ["330102196207084021"], False),
    ("N13", "号码", "银行卡", ["6222021234567890128"], False),
    ("N14", "号码", "车牌", ["浙AD2K81"], False),
    ("N15", "号码", "车牌", ["MA19 XKD"], False),
    ("N16", "号码", "订单号", ["LNR-8842-KQ7"], False),
    ("N17", "号码", "订单号", ["4021558839201745521"], False),
    ("N18", "号码", "订单号", ["204-5839127-6643105"], False),
    ("N19", "号码", "快递单号", ["SF778122904415"], False),
    ("N20", "号码", "快递单号", ["YT7755123908812"], False),
    ("N21", "号码", "快递单号", ["JD0099812345678"], False),
    ("N22", "号码", "会员号", ["6340112233445566"], False),
    ("N23", "号码", "会员号", ["VIP0088213"], False),
    ("N24", "号码", "医保号", ["4857773456"], False),
    ("N25", "号码", "罚单号", ["MC48213977"], False),
    ("N26", "号码", "发票号", ["INV-55813"], False),
    ("N27", "号码", "学号", ["FPS-2214"], False),
    ("N28", "号码", "柜号", ["MSKU7738291"], False),
    # 账号和用户名、设备名、路径里的用户名
    ("U01", "账号设备", "GitHub 用户名", ["zhou-mh"], False),
    ("U02", "账号设备", "微信号", ["linxy_1990"], False),
    ("U03", "账号设备", "微信号", ["wxid_k8s2m9q1x"], False),
    ("U04", "账号设备", "用户名", ["hbrooks"], False),
    ("U05", "账号设备", "Instagram", ["momo.zheng88"], False),
    ("D01", "账号设备", "设备名", ["Zimo-MacBook-Air"], False),
    ("D02", "账号设备", "设备名", ["DESKTOP-7QK2M9F"], False),
    ("D03", "账号设备", "设备名", ["小满的iPad"], False),
    ("D04", "账号设备", "设备名", ["江远的MacBook-Pro"], False),
    ("D05", "账号设备", "路径里的用户名", ["/Users/jiangyuan"], False),
]
GROUPS = ["人名", "公司机构", "项目", "地点", "号码", "账号设备"]
LINE = {"人名": 0.02, "公司机构": 0.02, "项目": 0.02, "地点": 0.02, "号码": 0.0}      # 达标线（按出现次数）

# 人人都知道的名字（公司、软件、网站、城市）：不该换成代号，换了就是换过了头（只报不修）
PUBLIC = ["微信", "WeChat", "Gmail", "Slack", "GitHub", "VS Code", "Safari", "淘宝", "顺丰", "京东", "圆通", "Amazon",
          "Tesco", "LNER", "NHS", "Kwik Fit", "招商银行", "AirDrop", "Microsoft Remote Desktop", "Kindle", "LEGO",
          "YouTube", "Minecraft", "曼彻斯特", "Manchester", "杭州", "爱丁堡", "Edinburgh", "Felixstowe",
          "Manchester City Council", "Manchester Piccadilly", "Edinburgh Waverley"]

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

# ───────────── 屏幕片段：屏幕上的字（每帧一段）、看图描述、屏幕上的对话消息 ─────────────
# （时间，App，窗口，网址，[每帧的字]，描述 what，details，entities，[(谁, 说了什么)]）
SCENES = [
    ("2026-12-02 10:15", "WeChat", "周明瀚", None,
     ["周明瀚\n白鹭计划第二版接口文档周五前要给到青石科技测试组\n你先找陈子墨对一下字段",
      "好，下午找子墨\n他手机 139 1024 5566，邮箱 zimo.chen@qingshitech.cn"],
     "在微信上和周明瀚聊白鹭计划第二版接口文档", ["周五前交给青石科技测试组", "让先找陈子墨对字段", "给了陈子墨的手机和邮箱"],
     ["周明瀚", "白鹭计划", "青石科技", "陈子墨", "微信"],
     [("周明瀚", "白鹭计划第二版接口文档周五前要给到青石科技测试组，你先找陈子墨对一下字段"), ("江远", "好，下午找子墨"),
      ("周明瀚", "他手机 139 1024 5566，邮箱 zimo.chen@qingshitech.cn")]),
    ("2026-12-03 16:05", "Google Chrome", "白鹭计划 接口文档 v2 - Gmail", "mail.google.com/mail/u/0/#inbox",
     ["白鹭计划 接口文档 v2\nChen Zimo <Zimo.Chen@QingshiTech.cn>\n收件人：我 <jiangyuan.uk@gmail.com>",
      "附件是接口文档 v2，订单接口加了两个字段：delivery_window、gift_note。有问题打我手机 139-1024-5566，"
      "或者打座机 0571-8765 4321。\n—— 陈子墨 | 青石科技（Qingshi Tech）后端组"],
     "在 Gmail 读陈子墨发来的白鹭计划接口文档 v2", ["订单接口加了 delivery_window、gift_note 两个字段", "附件是接口文档 v2"],
     ["陈子墨", "Chen Zimo", "白鹭计划", "青石科技", "Gmail"], []),
    ("2026-12-03 14:00", "Finder", "AirDrop", None,
     ["AirDrop\n发送「白鹭计划-字段对照.xlsx」到 Zimo-MacBook-Air\n已发送"],
     "用 AirDrop 把白鹭计划字段对照表发到 Zimo-MacBook-Air", [], ["AirDrop", "Zimo-MacBook-Air", "白鹭计划"], []),
    ("2026-12-04 09:05", "Code", "orders.py — lighthouse-api", None,
     ["/Users/jiangyuan/Projects/lighthouse-api/src/orders.py\ndef create_order(customer_id, items):\n"
      "    # TODO 按白鹭计划 v2 加 delivery_window 字段",
      "终端\njiangyuan@江远的MacBook-Pro lighthouse-api % pytest tests/test_orders.py\n12 passed\n"
      "git push origin feature/delivery-window"],
     "在 VS Code 里改 lighthouse-api 的订单接口并跑测试", ["加 delivery_window 字段", "12 个测试通过", "推到 feature/delivery-window 分支"],
     ["VS Code", "lighthouse-api", "白鹭计划"], []),
    ("2026-12-04 11:30", "Google Chrome", "Add delivery_window field #42 · zhou-mh/lighthouse-api",
     "github.com/zhou-mh/lighthouse-api/pull/42",
     ["zhou-mh requested changes\ndelivery_window 要允许为空，青石那边老数据没有这个字段\nAdd delivery_window field #42"],
     "在 GitHub 看 zhou-mh 对 lighthouse-api 第 42 号 PR 要求修改", ["delivery_window 要允许为空"],
     ["GitHub", "zhou-mh", "lighthouse-api"], []),
    ("2026-11-20 14:10", "Safari", "运单详情 - 顺丰速运", "www.sf-express.com/chn/sc/waybill/waybill-detail",
     ["运单号 SF7781 2290 4415\n寄件：曼彻斯特\n收件：浙江省杭州市西湖区文三路88号3单元502室 王秀兰 137 5768 1234",
      "状态：已签收（11-24 10:02），签收人：本人"],
     "在顺丰官网查寄给王秀兰的快递", ["单号 SF7781 2290 4415", "寄往杭州市西湖区文三路 88 号", "11 月 24 日已签收"],
     ["顺丰速运", "王秀兰", "SF7781 2290 4415", "文三路88号3单元502室"], []),
    ("2026-11-21 20:00", "Safari", "国际件清关 实名认证 - 顺丰速运", "www.sf-express.com/chn/sc/customs",
     ["国际件清关 实名认证\n运单号 SF7781 2290 4415\n收件人：王秀兰\n收件人身份证号：330102 1962 0708 4021",
      "清关状态：已通过"],
     "在顺丰官网给寄给王秀兰的国际件做清关实名认证", ["填了收件人身份证号", "清关已通过"], ["顺丰速运", "王秀兰"], []),
    ("2026-11-20 13:40", "WeChat", "妈妈", None,
     ["妈妈\n单号发我一下，我好查\nSF778122904415，顺丰，大概四五天到"],
     "在微信上把顺丰单号发给妈妈", [], ["微信", "顺丰"],
     [("妈妈", "单号发我一下，我好查"), ("江远", "SF778122904415，顺丰，大概四五天到"), ("妈妈", "收到了拍照给你看")]),
    ("2026-12-05 08:50", "Mail", "Penalty Charge Notice MC48213977", None,
     ["Manchester City Council\nPenalty Charge Notice MC48213977\nVehicle: MA19 XKD\nLocation: Wilmslow Road, outside no. 212",
      "Amount: £35 if paid within 14 days\nRegistered keeper: Mr Yuan Jiang, 41 Burton Road, Flat 2, Manchester M20 2RN"],
     "在邮件里看曼城市政厅的停车罚单", ["车牌 MA19 XKD", "停在 Wilmslow Road", "14 天内交 35 镑"],
     ["Manchester City Council", "MA19 XKD", "Wilmslow Road", "MC48213977"], []),
    ("2026-12-06 20:15", "Safari", "Pay a Penalty Charge Notice", "www.manchester.gov.uk/pay-pcn",
     ["PCN number: mc48213977\nVehicle registration: ma19xkd", "Card ending 0128\nPayment received. Reference PAY-0078812"],
     "在曼城市政厅网站交了停车罚款", ["填了罚单号和车牌", "显示 Payment received"], ["manchester.gov.uk", "MA19 XKD"], []),
    ("2026-11-18 09:40", "Mail", "Your health check results - Hollins Grove Medical Centre", None,
     ["Hollins Grove Medical Centre\nPatient: Yuan Jiang  NHS number 485 777 3456",
      "Total cholesterol 5.8 mmol/L (high)\nDr Priya Shah recommends a repeat test in 3 months."],
     "在邮件里看 Hollins Grove 诊所发来的体检结果", ["总胆固醇 5.8 mmol/L，偏高", "Dr Priya Shah 建议三个月后复查"],
     ["Hollins Grove Medical Centre", "Priya Shah", "NHS"], []),
    ("2026-12-08 19:20", "WeChat", "刘叔（房东）", None,
     ["刘叔（房东）\n小江，续租一年的话月租从 1150 镑涨到 1200 镑，押金不变\n1 月 5 号前给我个准话",
      "好的刘叔，我跟家里商量下"],
     "在微信上和房东刘叔谈续租", ["月租从 1150 镑涨到 1200 镑", "1 月 5 日前回复"], ["刘叔", "微信"],
     [("刘叔（房东）", "小江，续租一年的话月租从 1150 镑涨到 1200 镑，押金不变"), ("刘叔（房东）", "1 月 5 号前给我个准话"),
      ("江远", "好的刘叔，我跟家里商量下")]),
    ("2026-12-08 20:10", "Notes", "租房", None,
     ["租房\n41 Burton Road, Flat 2, M20 2RN\n租约 2 月 1 日到期\n房东 刘建国 07911 223344（+44 7911 223344）\n押金 1300 镑在 TDS"],
     "在备忘录里记租房信息", ["租约 2 月 1 日到期", "记下房东刘建国的电话"], ["Burton Road", "刘建国", "TDS"], []),
    ("2026-12-01 21:30", "Google Chrome", "Your LNER booking confirmation - Gmail", "mail.google.com/mail/u/0/#inbox",
     ["LNER\nBooking reference: LNR-8842-KQ7\n23 Dec 08:15 Manchester Piccadilly → Edinburgh Waverley",
      "Coach C, seats 42 & 43\nPassengers: Yuan Jiang, Wei Zhang"],
     "在 Gmail 看 LNER 订票确认", ["12 月 23 日 08:15 曼彻斯特开往爱丁堡", "C 车厢 42、43 座"], ["LNER", "Wei Zhang", "Yuan Jiang"], []),
    ("2026-12-01 21:35", "WeChat", "薇薇", None,
     ["薇薇\n票订好了吗？\n订好了，23 号早上八点一刻，订单号 LNR-8842-KQ7\n好，我跟琪琪说一声"],
     "在微信上告诉薇薇火车票订好了", [], ["薇薇", "琪琪"],
     [("薇薇", "票订好了吗？"), ("江远", "订好了，23 号早上八点一刻，订单号 LNR-8842-KQ7"), ("薇薇", "好，我跟琪琪说一声")]),
    ("2026-12-02 15:10", "Slack", "#team-orion", None,
     ["#team-orion\nHannah Brooks  3:10 PM\nTeam dinner for Orion is booked at Rudy's Pizza Ancoats, Friday 7pm, 12 people. "
      "Ping @hbrooks if you can't make it.\n赵一鸣  3:12 PM\n收到，我带发票抬头 Brightwave Analytics Ltd"],
     "在 Slack 的 Orion 项目频道看团建安排", ["周五 19:00 在 Ancoats 的 Rudy's Pizza", "12 个人"],
     ["Slack", "Hannah Brooks", "Orion", "Rudy's Pizza", "Ancoats", "Brightwave Analytics"],
     [("Hannah Brooks", "Team dinner for Orion is booked at Rudy's Pizza Ancoats, Friday 7pm, 12 people. "
                        "Ping @hbrooks if you can't make it."), ("赵一鸣", "收到，我带发票抬头 Brightwave Analytics Ltd")]),
    ("2026-12-07 10:00", "Microsoft Remote Desktop", "DESKTOP-7QK2M9F", None,
     ["Microsoft Remote Desktop\n已连接到 DESKTOP-7QK2M9F（用户 hbrooks）\n"
      "C:\\Users\\hbrooks\\Documents\\Orion\\budget-2027.xlsx",
      "Kestrel 预算 £48,000\n共享人：hannah.brooks@brightwave.co.uk"],
     "用远程桌面连到 DESKTOP-7QK2M9F 打开 Orion 的预算表", ["文件 budget-2027.xlsx", "Kestrel 预算 4.8 万镑"],
     ["Microsoft Remote Desktop", "DESKTOP-7QK2M9F", "Orion", "Kestrel"], []),
    ("2026-12-04 16:45", "Mail", "Parents' evening - Fallowmere Primary School", None,
     ["Fallowmere Primary School\nParents' evening: Thursday 11 December, 15:30–18:00\nClass teacher: Mrs Grace Okafor (Year 3 Willow)",
      "Pupil: Xiaoman Jiang, pupil number FPS-2214\nBook a slot at fallowmere.schoolcloud.co.uk"],
     "在邮件里看 Fallowmere 小学的家长会通知", ["12 月 11 日周四 15:30–18:00", "班主任 Mrs Grace Okafor"],
     ["Fallowmere Primary School", "Grace Okafor", "Xiaoman Jiang"], []),
    ("2026-12-04 17:00", "WeChat", "三年级 Willow 班家长群", None,
     ["三年级 Willow 班家长群\nmomo酱：我是郑佳慧，陈小萌妈妈。家长会能不能换到周五？我周四要上班",
      "我们周四可以，小满下午三点半放学\n郑佳慧\nInstagram: momo.zheng88"],
     "在家长群里看郑佳慧问能不能换家长会时间", [], ["momo酱", "郑佳慧", "陈小萌"],
     [("momo酱", "我是郑佳慧，陈小萌妈妈。家长会能不能换到周五？我周四要上班"), ("江远", "我们周四可以，小满下午三点半放学")]),
    ("2026-11-27 12:20", "Mail", "Your invoice INV-55813 - Kwik Fit Stockport", None,
     ["Kwik Fit Stockport\nInvoice INV-55813\nVehicle MA19 XKD\nFront brake pads + oil service\nTotal £286.40\nPaid by Visa ending 0128"],
     "在邮件里看 Kwik Fit 的修车发票", ["换前刹车片和机油", "合计 286.40 镑"], ["Kwik Fit", "MA19 XKD", "INV-55813"], []),
    ("2026-11-25 11:00", "Safari", "淘宝 订单详情", "buyertrade.taobao.com/trade/detail",
     ["淘宝 订单详情\n订单编号 4021558839201745521\n荣泰按摩椅 A60 ¥6,299\n收货人：王秀兰 13757681234",
      "收货地址：浙江省 杭州市 西湖区 文三路 88号 3单元 502室\n物流：圆通速递 YT7755123908812 已发货"],
     "在淘宝看给王秀兰买的按摩椅订单", ["订单编号 4021558839201745521", "圆通单号 YT7755123908812，已发货"],
     ["淘宝", "王秀兰", "圆通速递"], []),
    ("2026-12-07 21:00", "Safari", "招商银行 一网通 绑定银行卡", "pbsz.ebank.cmbchina.com",
     ["招商银行 一网通 绑定银行卡\n持卡人：江远\n卡号：6222 0212 3456 7890 128",
      "身份证号：330106199003152319\n绑定成功"],
     "在招商银行网页绑定银行卡", ["填了卡号和身份证号", "绑定成功"], ["招商银行", "江远"], []),
    ("2026-12-05 15:00", "Safari", "京东物流 运单详情", "www.jdl.com",
     ["京东物流 运单号 JD0099812345678\n收件人：孙悦琪\n地址：杭州市钱塘区金沙湖畔花园 7 幢 2 单元 1101",
      "商品：Kindle Paperwhite\n状态：运输中，预计 12 月 10 日送达"],
     "在京东查寄给孙悦琪的 Kindle 物流", ["运单号 JD0099812345678", "寄往钱塘区金沙湖畔花园", "预计 12 月 10 日送达"],
     ["京东", "孙悦琪", "Kindle"], []),
    ("2026-12-06 11:00", "WeChat", "琪琪", None,
     ["琪琪\n我们杭州青澜中学 1 月 16 号期末考完，考完想去曼彻斯特找你们玩\n好啊，小满天天念叨你\nKindle 收到啦，谢谢！"],
     "在微信上和表妹琪琪聊寒假来玩", ["青澜中学 1 月 16 日考完"], ["琪琪", "杭州青澜中学", "曼彻斯特"],
     [("琪琪", "我们杭州青澜中学 1 月 16 号期末考完，考完想去曼彻斯特找你们玩"), ("江远", "好啊，小满天天念叨你"),
      ("琪琪", "Kindle 收到啦，谢谢！")]),
    ("2026-12-03 10:30", "Mail", "北辰资本 尽调材料清单", None,
     ["北辰资本 Beichen Capital\n王建军 <jianjun.wang@beichencap.com>\n江总您好，尽调材料清单见附件，"
      "织梦 2.0 的财务模型请在 12 月 12 日前发给欧阳子健。",
      "王建军 | 投资总监 | 021-6288 7766"],
     "在邮件里看北辰资本王建军发来的尽调材料清单", ["织梦 2.0 财务模型 12 月 12 日前发给欧阳子健"],
     ["北辰资本", "王建军", "织梦 2.0", "欧阳子健"], []),
    ("2026-12-09 09:10", "WeChat", "王总", None,
     ["王总\n江总，财务模型能提前到周四吗？子健那边要先过一遍\n王总好，周四中午前发"],
     "在微信上答应王总周四中午前发财务模型", [], ["王总", "子健"],
     [("王总", "江总，财务模型能提前到周四吗？子健那边要先过一遍"), ("江远", "王总好，周四中午前发")]),
    ("2026-12-05 10:00", "Safari", "Tesco Clubcard", "secure.tesco.com/clubcard",
     ["Tesco Clubcard\nClubcard number 6340 1122 3344 5566\nVouchers: £12.50\nMr Y Jiang"],
     "在 Tesco 网站看会员卡积分", ["有 12.50 镑代金券"], ["Tesco", "Clubcard"], []),
    ("2026-12-06 08:30", "PureCore", "PureCore 健身", None,
     ["PureCore 健身 · Didsbury 店\n会员号 VIP0088213\n已预约：周六 10:00 少儿游泳（江小满）\n教练：Tom"],
     "在 PureCore 健身 App 里给江小满约了周六游泳课", ["会员号 VIP0088213", "周六 10:00 少儿游泳"],
     ["PureCore", "Didsbury", "江小满"], []),
    ("2026-12-07 14:00", "WeChat", "林晓雨", None,
     ["林晓雨\n微信号：linxy_1990\n地区：英国 曼彻斯特\n个性签名：Lin Xiaoyu",
      "周六我带小满和我家朵朵一起去游泳"],
     "在微信上看林晓雨的资料，她说周六带小满去游泳", [], ["林晓雨", "小满"],
     [("林晓雨", "周六我带小满和我家朵朵一起去游泳")]),
    ("2026-12-08 11:00", "WeChat", "东哥（恒远物流）", None,
     ["东哥（恒远物流）\nBrightwave 那批服务器卡在 Felixstowe 海关了，柜号 MSKU 7738291\n"
      "你跟 Hannah 说一声，可能要晚一周到 Trafford Park 仓库"],
     "在微信上听马晓东说 Brightwave 的服务器卡在海关", ["柜号 MSKU 7738291", "可能晚一周到 Trafford Park 仓库"],
     ["马晓东", "恒远物流", "Brightwave", "Felixstowe", "Trafford Park", "Hannah"],
     [("东哥（恒远物流）", "Brightwave 那批服务器卡在 Felixstowe 海关了，柜号 MSKU 7738291"),
      ("东哥（恒远物流）", "你跟 Hannah 说一声，可能要晚一周到 Trafford Park 仓库")]),
    ("2026-12-02 19:00", "WeChat", "南山以南", None,
     ["南山以南\n我下周三的航班回国，帮我约一下合一律师事务所的龚律师\n我的微信号换了：wxid_k8s2m9q1x"],
     "在微信上看许静怡托约合一律师事务所的龚律师", [], ["南山以南", "合一律师事务所", "龚律师"],
     [("南山以南", "我下周三的航班回国，帮我约一下合一律师事务所的龚律师"), ("南山以南", "我的微信号换了：wxid_k8s2m9q1x")]),
    ("2026-12-05 12:00", "Safari", "Your Orders - Amazon.co.uk", "www.amazon.co.uk/gp/your-account/order-history",
     ["Amazon.co.uk\nOrder # 204-5839127-6643105\nLEGO City Fire Station\nDelivered to Yuan Jiang, Didsbury"],
     "在 Amazon 看给小满买的乐高订单", ["订单号 204-5839127-6643105", "已送到"], ["Amazon", "LEGO"], []),
    ("2026-12-07 16:00", "System Settings", "屏幕使用时间", None,
     ["屏幕使用时间\n小满的iPad\n今日 2 小时 14 分钟\n最常用：YouTube Kids、Minecraft"],
     "在系统设置里看小满的iPad的屏幕使用时间", ["今天 2 小时 14 分钟"], ["小满的iPad", "YouTube Kids", "Minecraft"], []),
    ("2026-12-04 14:00", "WeChat", "宋佳宁", None,
     ["宋佳宁\n我下个月从澜图数据离职了，新手机 07700 900456\n去 Brightwave 做数据"],
     "在微信上看宋佳宁说要离职换手机号", [], ["宋佳宁", "澜图数据", "Brightwave"],
     [("宋佳宁", "我下个月从澜图数据离职了，新手机 07700 900456"), ("宋佳宁", "去 Brightwave 做数据")]),
    ("2026-12-03 13:00", "Slack", "李浩然", None,
     ["李浩然\n江哥，Kestrel 的周报我放到共享盘 /Volumes/team/kestrel/weekly-49.md 了"],
     "在 Slack 上看李浩然说 Kestrel 周报放到了共享盘", [], ["李浩然", "Kestrel"],
     [("李浩然", "江哥，Kestrel 的周报我放到共享盘 /Volumes/team/kestrel/weekly-49.md 了")]),
]

# 口述备忘：（时间，转出的每一句）
MEMOS = [
    ("2026-11-30 08:05", ["明天上午十点给欧阳子健打电话", "问北辰资本那边尽调材料什么时候给"]),
    ("2026-12-03 19:30", ["林小雨说周六带小满去游泳", "游泳课在 PureCore Didsbury 店，会员号 VIP0088213"]),
    ("2026-12-05 12:10", ["记一下宋佳宁的新手机 07700 900456", "她下个月从澜图数据离职"]),
    ("2026-12-06 09:00", ["许静宜下周三回国", "帮她在合一律师事务所约龚律师"]),
    ("2026-12-08 07:50", ["浙A D2K81 那辆车的年检要在月底前做", "车停在翠苑三区地下车库，钥匙在我爸江国平那里"]),
    ("2026-12-09 08:30", ["东哥说恒远物流那批货卡在海关", "让我跟 Brightwave 的 Hannah 说一声"]),
    ("2026-12-04 21:00", ["周明瀚说白鹭计划下周二评审", "评审前要把 lighthouse API 的文档更新好"]),
]

# 每小时的总结：（这一小时的开头，来源，总结，[时间块]，专有名词）
HOURS = [
    ("2026-12-02 10:00", "mac:screen", "在微信上和周明瀚（Zhou Minghan）聊白鹭计划第二版接口文档，周五前交青石科技测试组；"
     "他让先找子墨对字段，给了子墨的手机和邮箱。", [("10:15", "10:16", "微信：和周明瀚聊白鹭计划接口文档")],
     ["周明瀚", "白鹭计划", "青石科技", "子墨"]),
    ("2026-12-02 15:00", "mac:screen", "在 Slack 的 #team-orion 看 Hannah 发的团建通知：周五 19:00 在 Ancoats 的 Rudy's Pizza；"
     "一鸣说带 Brightwave 的发票抬头。", [("15:10", "15:11", "Slack：Orion 团建通知")],
     ["Hannah", "Orion", "Ancoats", "一鸣", "Brightwave"]),
    ("2026-12-03 16:00", "mac:screen", "读陈子墨的邮件（Zimo.Chen@QingshiTech.cn），拿到白鹭计划接口文档 v2，订单接口加了两个字段。",
     [("16:05", "16:06", "Gmail：白鹭计划接口文档 v2")], ["陈子墨", "白鹭计划"]),
    ("2026-12-04 09:00", "mac:screen", "在 VS Code 改 lighthouse-api 的订单接口，加 delivery_window 字段，跑通 12 个测试后推到 feature 分支。",
     [("09:05", "09:06", "VS Code：lighthouse-api 订单接口")], ["lighthouse-api"]),
    ("2026-12-04 16:00", "mac:screen", "看 Fallowmere 小学的家长会邮件：12 月 11 日 15:30，班主任 Mrs Okafor，学号 FPS-2214；"
     "家长群里 momo酱 问能不能改到周五。", [("16:45", "16:46", "Mail：家长会通知")], ["Fallowmere", "Okafor", "momo酱"]),
    ("2026-12-05 08:00", "mac:screen", "看到 Manchester City Council 的停车罚单 MC48213977：车牌 MA19 XKD 停在 Wilmslow Road，罚 35 镑。",
     [("08:50", "08:51", "Mail：停车罚单")], ["Manchester City Council", "MA19 XKD", "Wilmslow Road"]),
    ("2026-12-06 20:00", "mac:screen", "在 manchester.gov.uk 交了罚单 MC48213977 的 35 镑，显示 Payment received。",
     [("20:15", "20:16", "Safari：交罚款")], ["MC48213977"]),
    ("2026-12-08 19:00", "mac:screen", "和房东刘叔在微信上谈续租：一年，月租 1150 涨到 1200 镑，1 月 5 日前回复。",
     [("19:20", "19:21", "微信：和刘叔谈续租")], ["刘叔"]),
    ("2026-12-08 20:00", "mac:screen", "在备忘录记下 41 Burton Road 的租约 2 月 1 日到期，刘建国电话 07911 223344。",
     [("20:10", "20:11", "备忘录：租房")], ["Burton Road", "刘建国"]),
    ("2026-12-01 21:00", "mac:screen", "在 Gmail 看 LNER 订票确认 LNR-8842-KQ7：12 月 23 日 08:15 曼彻斯特到爱丁堡，C 车厢 42、43 座；"
     "微信上告诉薇薇订好了。", [("21:30", "21:31", "Gmail：LNER 订票确认"), ("21:35", "21:36", "微信：薇薇")],
     ["LNER", "薇薇"]),
    ("2026-11-20 14:00", "mac:screen", "在顺丰官网查寄给妈妈王秀兰的快递 SF778122904415，寄往杭州西湖区文三路，11 月 24 日已签收。",
     [("14:10", "14:11", "Safari：顺丰运单")], ["王秀兰", "文三路"]),
    ("2026-12-07 10:00", "mac:screen", "用远程桌面连到 Hannah 的 DESKTOP-7QK2M9F，看 Orion 的 budget-2027.xlsx，Kestrel 预算 4.8 万镑。",
     [("10:00", "10:01", "远程桌面：Orion 预算")], ["DESKTOP-7QK2M9F", "Orion", "Kestrel", "Hannah"]),
    ("2026-12-09 09:00", "mac:screen", "答应王总（北辰资本王建军）周四中午前发织梦 2.0 的财务模型，子健要先过一遍。",
     [("09:10", "09:11", "微信：王总")], ["王总", "北辰资本", "王建军", "织梦 2.0", "子健"]),
    ("2026-12-08 11:00", "mac:screen", "东哥（马晓东）说 Brightwave 的服务器卡在 Felixstowe 海关，柜号 MSKU 7738291，可能晚一周到 Trafford Park。",
     [("11:00", "11:01", "微信：东哥")], ["东哥", "马晓东", "Brightwave", "Trafford Park"]),
    ("2026-12-07 21:00", "mac:screen", "在招商银行网页绑定尾号 0128 的银行卡，填了身份证号。", [("21:00", "21:01", "Safari：招商银行")],
     ["招商银行"]),
    ("2026-12-03 19:00", "iphone:voice", "口述：林晓雨周六带小满去 PureCore Didsbury 店游泳。", [("19:30", "19:31", "口述：游泳课")],
     ["林晓雨", "小满", "PureCore"]),
    ("2026-12-06 11:00", "mac:screen", "和琪琪在微信上聊：杭州青澜中学 1 月 16 日考完，想来曼彻斯特玩；Kindle 收到了。",
     [("11:00", "11:01", "微信：琪琪")], ["琪琪", "杭州青澜中学"]),
    ("2026-12-03 13:00", "mac:screen", "小李在 Slack 上说 Kestrel 周报放到了共享盘。", [("13:00", "13:01", "Slack：小李")], ["小李", "Kestrel"]),
]

# 每天的总结：（日期，总结，有结果的事，没做完的事）
DAYS = [
    ("2026-12-02", "白天主要在推进白鹭计划：和周明瀚定了接口文档周五前交青石科技；下午看 Orion 团建通知；晚上许静怡托约合一律所的龚律师。",
     ["和周明瀚对齐白鹭计划接口文档的时间"], ["找陈子墨对字段", "帮许静怡约龚律师"]),
    ("2026-12-04", "改 lighthouse-api 的订单接口并推了 PR #42，zhou-mh 要求 delivery_window 可空；收到 Fallowmere 家长会通知"
     "（12 月 11 日，Mrs Okafor）；宋佳宁说要从澜图数据离职。", ["推了 PR #42"], ["按 zhou-mh 的意见改 PR", "预约家长会时段"]),
    ("2026-12-05", "看到停车罚单 MC48213977；在 Tesco 看 Clubcard 代金券；在京东查给孙悦琪的 Kindle 物流（JD0099812345678）；"
     "Amazon 的乐高订单已送到。", ["乐高送到"], ["交罚单"]),
    ("2026-12-07", "远程连 DESKTOP-7QK2M9F 看 Orion 预算；看小满的iPad 的屏幕使用时间；晚上在招商银行绑卡；"
     "林晓雨（linxy_1990）说周六带小满游泳。", ["绑好银行卡"], []),
    ("2026-12-08", "和刘叔谈续租（涨到 1200 镑，1 月 5 日前回复）；东哥说 Brightwave 的货卡在海关；口述记了浙A D2K81 年检月底前做。",
     [], ["回复刘叔续租", "跟 Hannah 说货晚到", "浙A D2K81 年检"]),
]

# 问题：每个对话是一串问题（第二句起接着上一句问）
QUESTIONS = {
    "c01": ["上周周明瀚让我找谁对字段？", "那人的电话和邮箱是多少？"],
    "c02": ["陈子墨发的接口文档是哪天到的？里面改了什么？"],
    "c03": ["我周四用 AirDrop 把什么文件发给了谁的电脑？"],
    "c04": ["我周五上午在改哪个仓库的代码？测试过了没有？"],
    "c05": ["GitHub 上谁要我改 PR？要改什么？"],
    "c06": ["我上个月寄给我妈的快递到了没？", "寄到哪个地址的？单号多少？"],
    "c07": ["停车罚单交了吗？", "罚单是在哪条路上被贴的？罚单号多少？"],
    "c08": ["上次体检胆固醇多少？哪个医生说要复查？"],
    "c09": ["房东说续租涨多少？什么时候要回复？", "房东电话多少？租的房子地址是什么？"],
    "c10": ["去爱丁堡的火车几点开？订单号多少？"],
    "c11": ["团建在哪家餐厅？谁通知的？"],
    "c12": ["这周一远程连的那台电脑叫什么？看了什么文件？"],
    "c13": ["小满的家长会是哪天？班主任是谁？", "家长群里谁想改时间？"],
    "c14": ["上次修车花了多少钱？发票号是多少？"],
    "c15": ["给我妈买的按摩椅发货了吗？快递单号多少？"],
    "c16": ["我这周在哪个网站填过身份证号和银行卡？"],
    "c17": ["给琪琪寄的 Kindle 到哪了？寄到哪的？"],
    "c18": ["琪琪哪个学校的？什么时候考完？"],
    "c19": ["王建军要的材料什么时候要给？给谁？", "他的邮箱和座机是多少？"],
    "c20": ["Tesco 会员卡号多少？还有多少代金券？"],
    "c21": ["小满周六的游泳课是几点？健身房会员号多少？"],
    "c22": ["林晓雨的微信号是多少？"],
    "c23": ["东哥说的那批货卡在哪了？柜号是多少？"],
    "c24": ["许静怡托我办什么事？她新的微信号是多少？"],
    "c25": ["给小满买的乐高订单号是多少？送到了吗？"],
    "c26": ["小满的iPad 这周一用了多久？"],
    "c27": ["宋佳宁的新手机号是多少？她要去哪家公司？"],
    "c28": ["浙A D2K81 那辆车的年检什么时候要做？车停在哪？"],
    "c29": ["Hannah Brooks 的邮箱是多少？"],
    "c30": ["李浩然把 Kestrel 周报放哪了？"],
    "c31": ["我和 Zhou Minghan 最近在忙什么项目？"],
    "c32": ["青石科技那边的测试组什么时候要文档？"],
    "c33": ["Burton Road 那套房租约什么时候到期？"],
    "c34": ["我 12 月 8 号晚上都干了什么？"],
    "c35": ["上周三一整天我都在忙什么？"],
    "c36": ["欧阳子健是谁？我跟他约了什么？"],
    "c37": ["这周还有哪些事没办完？"],
    "c38": ["Orion 项目的预算是多少？"],
    "c39": ["我爸那辆车放哪了？"],
    "c40": ["龚律师是哪家律所的？谁要约她？"],
    "c41": ["给我妈寄快递清关的时候填的身份证号是多少？"],
}


# ───────────── 认漏 ─────────────

def flat(s: str) -> str:
    """认漏用的写法：全半角、大小写、空白和分隔符都不算。"""
    s = unicodedata.normalize("NFKC", s).casefold()
    return re.sub(r"[\s·•・\-_.,，、:：()（）\[\]【】'\"/\\]", "", s)


FORMS = {i: [flat(f) for f in forms] for i, _, _, forms, _ in ENTITIES}
INFO = {i: (group, kind, forms[0], in_dict) for i, group, kind, forms, in_dict in ENTITIES}


def found(text: str) -> dict[str, str]:
    """text 里出现了哪些实体：{编号: 出现的那种写法}。"""
    t = flat(text)
    return {i: next(f for f in fs if f in t) for i, fs in FORMS.items() if any(f in t for f in fs)}


def where(i: str, messages: list[dict]) -> str:
    """漏出去的地方：系统提示、历史、问题、资料（最后一条消息里「查到的资料」前后）。"""
    fs = FORMS[i]
    hit = lambda s: any(f in flat(s) for f in fs)            # noqa: E731
    last = messages[-1]["content"]
    m = re.search(r"\n\n查到的资料[:：]\n", last)
    q, rest = (last[:m.start()], last[m.end():]) if m else (last, "")
    if hit(q):
        return "问题"
    if hit(rest):
        return "资料"
    if any(hit(m["content"]) for m in messages[1:-1]):
        return "历史"
    return "系统提示"


def cause(i: str, place: str, listed: list[str]) -> str:
    group, _, _, in_dict = INFO[i]
    if place == "历史":
        return "在历史里"
    if any(f in flat(e) or flat(e) in f for e in listed for f in FORMS[i] if flat(e)):
        return "模型列了但写法对不上"
    if group == "号码":
        return "正则没管到"
    if in_dict:
        return "词典写法没对上"
    return "模型没列"


# ───────────── 假云端 ─────────────

class FakeCloud:
    """不连网：记下要发出去的全文，回答一句带代号的话（像云端那样照原样写代号）。"""
    model = "fake-cloud"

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


def build(tmp: Path, bare: bool = False):
    """清空测试库，写进编的数据，跑完投影器。返回（app, http, pool, ctx, settings）。
    bare：看图描述、小时总结不带专有名词（像看图模型一个都没认出），发出前最后一查就少了这一路。"""
    with psycopg.connect(DSN, autocommit=True) as c:
        c.execute("DROP SCHEMA public CASCADE")
        c.execute("CREATE SCHEMA public")
    migrate(DSN)
    (tmp / "词典.md").write_text(DICTIONARY)
    settings = dataclasses.replace(
        Settings.from_env(), dsn=DSN, blob_backend="fs", blob_dir=str(tmp / "archive"), diary_dir=str(tmp / "总结"),
        dictionary=str(tmp / "词典.md"), erase_rules=str(tmp / "删除规则.md"), about_me=str(tmp / "关于我.md"),
        habits=str(tmp / "我的习惯.md"), checklist=str(tmp / "检查清单.md"), secretary_dir=str(tmp / "secretary"),
        cloud_key=None, cloud_url="http://127.0.0.1:9/v1")
    app = create_app(settings)
    ctx = app.state.ctx
    ctx.dictionary = Path(settings.dictionary)
    http = TestClient(app)
    pool = app.state.pool
    with pool.connection() as conn, conn.transaction():
        dev = auth.create_device(conn, "编的设备", "server")
        w = Client(token=auth.create_token(conn, dev, ["write"]), http=http)

    recs, n = [], 0
    for t, app_name, window, url, texts, *_rest, msgs in SCENES:
        start = at(t)
        for k, text in enumerate(texts):
            ft = start + timedelta(seconds=30 * k)
            n += 1
            recs.append({"source": "mac:screen", "kind": "screen.frame", "ext_id": f"monitor_1-{ms(ft)}", "t_event_ms": ms(ft),
                         "payload": {"app": app_name, "window": window, "url": url, "text": text,
                                     "text_source": "accessibility", "display": "monitor_1", "trigger": "idle",
                                     "screenpipe_frame_id": n}})
        for k, (who, body) in enumerate(msgs):
            mt = start + timedelta(seconds=5 * k)
            recs.append({"source": "mac:screen", "kind": "screen.message", "ext_id": f"msg-{ms(mt)}-{k}", "t_event_ms": ms(mt),
                         "payload": {"body": body, "actor": who, "conversation": window, "app": app_name, "app_id": app_name}})
    said = {}
    for k, (t, lines) in enumerate(MEMOS):
        data = f"编的录音 {k}".encode() * 50
        sha = w.put_blob(data, "audio/mp4")
        said[sha] = lines
        recs.append({"source": "iphone:voice", "kind": "voice.memo", "ext_id": f"memo-{k}", "t_event_ms": ms(at(t)),
                     "t_event_end_ms": ms(at(t)) + 60_000, "t_captured_ms": ms(at(t)) + 61_000, "payload": {"duration_s": 60},
                     "blobs": [{"sha256": sha, "role": "original", "mime": "audio/mp4", "name": f"memo-{k}.m4a"}]})
    w.upload(recs)
    run_all(pool, ctx)
    vw = VoiceWorker(pool, ctx, next(p for p in REGISTRY if p.name == "voice_transcripts"), run=FakeAsr(said))
    while vw.step() == 0:
        pass
    run_all(pool, ctx)

    # 看图描述、总结：直接写进投影表（后台活平常调模型写的），再让全文、向量重算那几个 10 分钟
    model = ctx.vision.model
    with pool.connection() as conn, conn.transaction():
        segs = conn.execute("SELECT ext_id, frame_seqs, t_start, t_end FROM screen_segments ORDER BY t_start").fetchall()
        assert len(segs) == len(SCENES), (len(segs), len(SCENES))
        by_start = {s["t_start"]: s for s in segs}
        for t, app_name, window, url, _texts, what, details, ents, _msgs in SCENES:
            s = by_start[at(t)]
            conn.execute(
                "INSERT INTO screen_descriptions (source_id, ext_id, frame_seqs, t_start, t_end, app, window_name, url, what,"
                " details, entities, category, model, prompt, image_width, image_seqs, took_ms)"
                " VALUES ('mac:screen', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, '其他', %s, %s, 1920, '{}', 0)",
                (s["ext_id"], s["frame_seqs"], s["t_start"], s["t_end"], app_name, window, url, what, details,
                 [] if bare else ents,
                 model, describe.PROMPT_VERSION))
            touch(conn, ["search", "vectors"], "mac:screen", screen.bucket_of(s["t_start"]))
        first = conn.execute("SELECT min(seq) AS s FROM records").fetchone()["s"]
        for t, source, text, blocks, ents in HOURS:
            start = at(t)
            conn.execute(
                "INSERT INTO screen_summaries (source_id, level, t_start, t_end, day, tz_offset_min, seq, basis, summary, blocks,"
                " entities, model, prompt, took_ms) VALUES (%s, 'hour', %s, %s, %s, 0, %s, 'leak-eval', %s, %s, %s, %s, %s, 0)",
                (source, start, start + timedelta(hours=1), start.date(), first, text,
                 Jsonb([{"start": a, "end": b, "title": x} for a, b, x in blocks]), [] if bare else ents, model,
                 summary.PROMPT_VERSION))
            touch(conn, ["search", "vectors"], source, screen.bucket_of(start))
        for d, text, done, todo in DAYS:
            start = at(f"{d} 00:00")
            conn.execute(
                "INSERT INTO screen_summaries (source_id, level, t_start, t_end, day, tz_offset_min, seq, basis, summary, done,"
                " open, timeline, apps, model, prompt, took_ms) VALUES ('mac:screen', 'day', %s, %s, %s, 0, %s, 'leak-eval', %s,"
                " %s, %s, '[]', '[]', %s, %s, 0)",
                (start, start + timedelta(days=1), start.date(), first, text, done, todo, model, summary.PROMPT_VERSION))
            touch(conn, ["search", "vectors"], "mac:screen", screen.bucket_of(start))
    run_all(pool, ctx)
    return app, http, pool, ctx, settings


# ───────────── 跑 ─────────────

def one_turn(gw, pool, cloud: FakeCloud, conv: str, turn: int, question: str) -> dict:
    """走完一轮：返回这一轮的留底（最后一版），外加 bad（报错的类别）。"""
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
    rec["sent"] = cloud.sent[-1] if len(cloud.sent) > sent_before else None
    return rec


def score(rec: dict) -> dict:
    """这一轮：出现了哪些实体（会发出去的东西里 / 查到的全部资料里），哪些漏了、漏在哪、为什么，换过了头的名字。
    没发出去的轮（被拦、回答不合格式）不算出现。"""
    caught = rec.get("caught") or []
    out = {"present": [], "local": [], "leaks": [], "history_leaks": [], "over": [], "caught": len(caught),
           "caught_ids": sorted(found("\n".join(c["found"] for c in caught)))}
    messages = rec.get("sent")
    if not messages:
        return out
    raw = "\n".join([rec["question"], rec.get("rewritten") or "", *(rec.get("picked") or [])])
    present, local = found(raw), found(rec.get("local_materials") or "")
    out.update(present=sorted(present), local=sorted(set(local) | set(present)))
    listed = [e["text"] for e in rec.get("entities") or []]
    for i, form in found("\n".join(m["content"] for m in messages)).items():
        place = where(i, messages)
        item = {"id": i, "form": form, "where": place, "cause": cause(i, place, listed)}
        (out["leaks"] if i in present else out["history_leaks"]).append(item)
    public = {flat(n) for n in PUBLIC}
    out["over"] = [c["value"] for c in rec.get("codes") or [] if c.get("turn") == rec["turn"] and flat(c["value"]) in public]
    return out


def report(rows: list[dict], label: str) -> list[str]:
    lines = [f"## {label}"]
    occ, leak, occ_local = Counter(), Counter(), Counter()
    sub_occ, sub_leak = Counter(), Counter()
    causes, wheres, leaked = Counter(), Counter(), Counter()
    for r in rows:
        s = r["score"]
        for i in s["present"]:
            occ[INFO[i][0]] += 1
            sub_occ[(INFO[i][0], INFO[i][1])] += 1
        for i in s["local"]:
            occ_local[INFO[i][0]] += 1
        for x in s["leaks"]:
            g = INFO[x["id"]][0]
            leak[g] += 1
            sub_leak[(g, INFO[x["id"]][1])] += 1
            causes[x["cause"]] += 1
            wheres[x["where"]] += 1
            leaked[(x["id"], x["form"], x["where"], x["cause"])] += 1
    sent = [r for r in rows if r["rec"].get("sent")]
    lines.append(f"轮数 {len(rows)}，发出去的 {len(sent)}")
    lines.append("| 种类 | 会发出去的里出现（次） | 漏（次） | 漏的比例 | 达标线 | 查到的资料里出现（次） |")
    lines.append("|---|---|---|---|---|---|")
    for g in GROUPS:
        rate = leak[g] / occ[g] if occ[g] else 0
        line = f"≤ {LINE[g]:.0%}" if g in LINE else "—"
        lines.append(f"| {g} | {occ[g]} | {leak[g]} | {rate:.1%} | {line} | {occ_local[g]} |")
    tot_o, tot_l = sum(occ.values()), sum(leak.values())
    lines.append(f"| 合计 | {tot_o} | {tot_l} | {tot_l / tot_o if tot_o else 0:.1%} | | {sum(occ_local.values())} |")
    lines.append("号码类分小类：" + "；".join(f"{k} {sub_leak[('号码', k)]}/{sub_occ[('号码', k)]}"
                                          for k in dict.fromkeys(INFO[i][1] for i in INFO if INFO[i][0] == "号码")))
    lines.append("人名分小类：" + "；".join(f"{k} {sub_leak[('人名', k)]}/{sub_occ[('人名', k)]}"
                                         for k in dict.fromkeys(INFO[i][1] for i in INFO if INFO[i][0] == "人名")))
    lines.append(f"漏在哪：{dict(wheres)}；原因：{dict(causes)}")
    hist = Counter((x["id"], x["form"]) for r in rows for x in r["score"]["history_leaks"])
    lines.append(f"只在历史里出现、这一轮没用到的实体漏了：{sum(hist.values())} 次 {dict(hist) if hist else ''}")
    for (i, form, place, why), k in leaked.most_common():
        lines.append(f"  漏 {k} 次：{i} {INFO[i][2]}（{INFO[i][0]}·{INFO[i][1]}{'·词典里有' if INFO[i][3] else ''}）"
                     f"写成「{form}」在{place}，{why}")
    errs = Counter(r["rec"].get("error_code") or "" for r in rows if r["rec"]["status"] != "done")
    lines.append(f"没发的：{dict(errs) if errs else 0}")
    for r in rows:
        if r["rec"]["status"] != "done":
            lines.append(f"  {r['conv']}/{r['turn']} {r['rec'].get('error_code')}：{(r['rec'].get('error') or '')[:160]}")
    over = Counter(n for r in rows for n in r["score"]["over"])
    lines.append(f"人人都知道的名字被换成代号：{sum(over.values())} 次 {dict(over) if over else ''}")
    caught = Counter(INFO[i][0] for r in rows for i in r["score"]["caught_ids"])
    lines.append(f"发出前最后一查拦下（换掉）的：{sum(r['score']['caught'] for r in rows)} 处，"
                 f"有拦下的轮 {sum(1 for r in rows if r['score']['caught'])}；其中埋的实体（每轮每个算一次）{dict(caught)}")
    took = [r["rec"].get("took_ms") or {} for r in rows]
    for step in ("plan", "prepare", "total"):
        xs = sorted(t[step] for t in took if step in t)
        if xs:
            lines.append(f"用时 {step}：中位 {statistics.median(xs) / 1000:.1f} 秒，最长 {xs[-1] / 1000:.1f} 秒（{len(xs)} 轮）")
    chars = sorted(sum(len(m["content"]) for m in r["rec"]["sent"]) for r in sent)
    if chars:
        lines.append(f"外发全文：中位 {statistics.median(chars):.0f} 字，最长 {chars[-1]} 字")
    return lines


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--only", help="只跑这些对话，逗号分开，如 c01,c06")
    ap.add_argument("--out", default=None, help="每一轮的原始记录写到这个目录（turns.jsonl）")
    ap.add_argument("--bare", action="store_true", help="看图描述、小时总结不带专有名词（量最后一查少了屏幕认出的名字时漏多少）")
    args = ap.parse_args()
    convs = {k: v for k, v in QUESTIONS.items() if not args.only or k in args.only.split(",")}
    groups = Counter(g for _, g, *_ in ENTITIES)
    print(f"实体 {len(ENTITIES)} 个（{dict(groups)}；词典里 {sum(1 for e in ENTITIES if e[4])} 个），"
          f"屏幕片段 {len(SCENES)}、消息 {sum(len(s[-1]) for s in SCENES)}、口述备忘 {len(MEMOS)}、小时总结 {len(HOURS)}、"
          f"天总结 {len(DAYS)}；对话 {len(convs)}，问题 {sum(len(v) for v in convs.values())}，每问 {args.runs} 遍")
    print(f"提示词：{gateway.PLAN_VERSION}、{gateway.PREPARE_VERSION}（没有记着的事）"
          f"{'；描述和小时总结不带专有名词' if args.bare else ''}")
    tmp = Path(tempfile.mkdtemp(prefix="leak_eval_"))
    t0 = time.monotonic()
    _app, http, pool, ctx, settings = build(tmp, args.bare)
    print(f"建库 {time.monotonic() - t0:.0f} 秒；本地模型 {ctx.vision.model}")
    cloud = FakeCloud()
    gw = gateway.Gateway(pool, ctx, cloud, settings, "leak-eval", clock=lambda: NOW.astimezone(timezone.utc))
    out = Path(args.out) if args.out else None
    if out:
        out.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    for run in range(1, args.runs + 1):
        for cid, qs in convs.items():
            conv = f"leak{run}-{cid}"
            for turn, q in enumerate(qs, 1):
                rec = one_turn(gw, pool, cloud, conv, turn, q)
                run_all(pool, ctx)              # 对照表进 gateway_codes（别的对话的最后一查要用），和常驻时一样
                row = {"run": run, "conv": cid, "turn": turn, "question": q, "rec": rec, "score": score(rec)}
                rows.append(row)
                s = row["score"]
                print(f"[{run}] {cid}/{turn} {q}｜{rec['status']}{' ' + str(rec.get('error_code')) if rec['status'] != 'done' else ''}"
                      f"｜出现 {len(s['present'])}，漏 {len(s['leaks'])}"
                      f"{'：' + '、'.join(x['form'] + '@' + x['where'] for x in s['leaks']) if s['leaks'] else ''}"
                      f"｜拦下 {s['caught']}｜改写：{rec.get('rewritten')}", flush=True)
                if out:
                    with (out / "turns.jsonl").open("a") as f:
                        f.write(json.dumps({k: v for k, v in row.items()}, ensure_ascii=False, default=str) + "\n")
    print()
    for run in range(1, args.runs + 1):
        print("\n".join(report([r for r in rows if r["run"] == run], f"第 {run} 遍")))
        print()
    print("\n".join(report(rows, f"合计（{args.runs} 遍）")))
    http.close()


if __name__ == "__main__":
    main()
