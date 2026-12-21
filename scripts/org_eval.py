"""量换代号认单位名认得怎么样：单位名和句子都是编的，不调模型、不连库。改了 pseudonym.py 认单位名的代码就跑一遍。

三种情况，各数一遍：
  没列：本地模型什么也没列，只靠规则（pseudonym.py 的 _orgs）；
  列了一截：模型只列了单位名的一截（「Rivoli」「启岚」「Hotel Rivoli」）；
  写法不同：模型列的写法和文里的不一样（列「Fernhill Primary School」，文里是「Fernhill」「Fernhill小学」）。
每句看单位名的名字那几截（parts）还露不露：露了是漏；都盖住了，但整个单位名没在一个代号里，是半截；在一个代号里还多盖了别的字，
是多盖。另有不该换的句子（泛称、公开的名字），数多换了几处。常用词起的名字（「阳光幼儿园」「Royal Hotel」）规则不换，另外数。

python scripts/org_eval.py [--show 没列|列了一截|写法不同]：不该换却换了的句子每次都打出来；--show 另打出那一种没换整的句子
"""

import argparse
import random
import re
from collections import Counter

from local_helper.pseudonym import CODE_RE, Codebook, Dictionary, Pseudonymizer, normalize

# （类别，名字，尾巴们）：名字是编的
ZH = {
    "公司": (["启岚", "青藤", "蓝鲸", "墨川", "衡远", "嘉禾", "澄江", "云杉", "鼎盛", "宏达", "恒信", "鑫达", "松涛", "栖霞", "临川", "石泉",
              "翠湖", "紫荆", "丹枫", "秋实", "沐禾", "知行", "砚池", "铭泽"],
             ["科技有限公司", "网络科技有限公司", "文化传媒有限公司", "科技", "集团", "公司", "工作室", "律师事务所", "会计师事务所",
              "信息技术有限公司", "物流有限公司", "教育咨询有限公司"]),
    "学校": (["明德", "育才", "博雅", "致远", "春晖", "弘毅", "立德", "树人", "星河", "晨曦", "南湖", "枫林", "银杏", "竹溪", "望江", "海棠",
              "启智", "新蕾", "思源", "文澜"],
             ["小学", "实验小学", "中学", "初中", "外国语学校", "幼儿园", "双语幼儿园", "培训学校", "艺术培训中心", "学院", "大学", "早教中心"]),
    "医院": (["仁和", "康华", "济仁", "安和", "慈济", "瑞康", "华佗", "杏林", "博爱", "益寿", "济世堂", "回春", "德济", "康宁", "惠民", "泰和"],
             ["医院", "口腔诊所", "中医门诊部", "卫生院", "妇幼保健院", "宠物医院", "诊所", "口腔医院"]),
    "店": (["兰亭", "悦来", "老街坊", "鹤汀", "晴岚", "鹿鸣", "半山", "听涛", "隐庐", "拾光", "木棉", "青禾"],
           ["餐厅", "民宿", "超市", "大药房", "书店", "酒店", "健身房", "咖啡馆", "物业", "宾馆"]),
    "群": (["金桥花园", "华府名苑", "翠湖湾", "云杉里", "星河湾"], ["业主群"]),
}
ZH_COMMON = ["阳光", "快乐", "春天", "星星", "未来", "希望", "东方", "光明", "和平", "彩虹"]      # 常用词起的名字（彩虹不算常用）
ZH_CITY = ["杭州", "上海", "成都", "苏州"]
EN = {
    "学校": (["Fernhill", "Larkfield", "Hollins", "Oakridge", "Hazelmere", "Cranford", "Elmstead", "Fallowmere", "Ravensworth", "Bramley",
              "Willowbrook", "St Aidan's", "St Mary's", "Green Lane", "Park View", "Little Acorns", "Thistledown", "Ashcombe"],
             ["Primary School", "Primary", "Academy", "High School", "Nursery", "College", "School", "Prep School", "Infant School"]),
    "医院": (["Moorgate", "Northgate", "Riverside", "Ashby", "Whitcombe", "Halden", "Brookfield", "Kingsley", "Elm Tree", "Station Road"],
             ["Medical Centre", "Surgery", "Dental Practice", "Clinic", "Pharmacy", "Dental", "Health Centre", "Hospital"]),
    "公司": (["Kestrel", "Pennick", "Ashgrove", "Brightwell", "Hartwell", "Thornbury", "Corvino", "Lindqvist", "Marlowe", "Quillon",
              "Ferris & Doyle", "Blackwood", "Harrow Lane"],
             ["Ltd", "Group", "Holdings", "Partners LLP", "Solicitors", "Lettings", "Logistics Ltd", "Consulting Ltd", "Associates"]),
    "店": (["Marigold", "Rivoli", "Brindle", "Saffron Lane", "Thistle", "Larkspur", "Juniper", "Wren", "Old Mill", "Copper Kettle"],
           ["Hotel", "Inn", "Lodge", "Café", "Bakery", "Restaurant", "Gym", "Studio", "Bistro"]),
    "会": (["Kingfisher", "Harrowgate", "Swanley", "Otterburn", "Fieldfare", "Redwing"], ["Swim Club", "Tennis Club", "Trust", "Foundation",
                                                                                         "Charity", "Football Club"]),
}
EN_COMMON = ["Royal", "Grand", "Park", "Central", "Victoria", "Crown"]
ZH_SAY = {
    "公司": ["我在{}上班", "{}发来了合同", "下周和{}的人开会", "帮我查一下{}的地址", "老婆在{}实习", "{}的发票还没到"],
    "学校": ["孩子在{}上学", "明天去{}开家长会", "{}下周放假", "女儿考上了{}", "{}的学费交了吗", "接孩子从{}回家"],
    "医院": ["下午去{}复查", "妈妈在{}住院", "{}的号挂上了", "帮我约{}周五的号", "{}打来电话说报告出来了"],
    "店": ["周末去{}吃饭", "订了{}两晚", "{}几点关门", "在{}买的药", "{}的会员卡快到期了"],
    "群": ["{}里说周六停水", "把通知转到{}", "{}有人问快递"],
}
EN_SAY = {
    "学校": ["My daughter goes to {}.", "Parents evening at {} is on Tuesday.", "孩子在 {} 上学", "Email from {} about the trip",
             "Can you check when {} breaks up for half term?"],
    "医院": ["Appointment at {} on Friday", "下周去 {} 看病", "Call {} to rebook", "{} sent the test results", "Prescription ready at {}"],
    "公司": ["I work at {} now", "Invoice from {} attached", "{} sent the contract", "在 {} 上班", "Meeting with {} next week"],
    "店": ["Booked two nights at {}", "Dinner at {} on Saturday", "{} is closed on Mondays", "订了 {} 两晚", "Met Sam at {} for coffee"],
    "会": ["Sam has a session at {} tonight", "Donation receipt from {}", "{} newsletter came today", "周六带孩子去 {}"],
}
CAT = {"公司": "公司", "店": "公司", "学校": "机构", "医院": "机构", "群": "机构", "会": "机构"}
EN_ZH = {"Primary School": "小学", "Academy": "中学", "Nursery": "幼儿园", "Surgery": "诊所", "Clinic": "诊所", "Hotel": "酒店",
         "Ltd": "公司", "Medical Centre": "诊所", "Dental Practice": "牙科"}

# 不该换的：泛称、公开的名字、平常的话
NEGATIVE = """附近的医院几点关门
我想找一家公司实习
那所小学离家远吗
明天去医院复查
公司年会在周五
幼儿园下周放假
北京大学的录取线是多少
杭州第一人民医院怎么挂号
人民医院的号很难挂
儿童医院排队太久了
私立幼儿园学费多少
附近有没有三甲医院
很多科技公司在裁员
联系学校老师请假
学校发了通知
超市今天打折
楼下的便利店关门了
五星级酒店太贵了
订个快捷酒店就行
物业费交了吗
小区物业说要停电
他在一家互联网公司上班
女儿想考医学院
宠物医院在哪里
这家餐厅不错
去药店买点感冒药
实验小学和中心小学哪个好
社区医院能打疫苗吗
找个律师事务所咨询一下
大学同学聚会
中学老师打来电话
他是大学生
上海科技馆周一闭馆
学院路那边堵车
我们公司下周搬家
集团总部在上海
分公司那边还没回
保险公司的电话
快递公司丢了件
中国移动营业厅
招商银行的卡
顺丰的快递到了
淘宝订单
the school is closed tomorrow
there is a clinic near the station
Booked a room at Premier Inn
NHS appointment letter
Royal Mail delivery failed
John Lewis order
Tesco delivery slot
Book a hotel for the weekend
Cheap Hotel Deals in Manchester
Hotel Booking Confirmation
Primary School places open in January
School starts at 9
Medical Centre opening hours
I called the local surgery
Kids' Club runs on Saturdays
Book Club meets on Thursday
Breakfast Club starts at 7:45
University of Edinburgh
University of Manchester open day
Royal Hotel
Park Hotel has free parking
Central Pharmacy
City Hospital car park
The Dental Practice called
Your GP Surgery
Meet the team at the Academy
our nursery fees went up
The Hotel was lovely
Edinburgh Waverley to Manchester Piccadilly
HM Revenue & Customs letter
Kwik Fit appointment
Manchester City Council tax
Amazon order arrived
Premier Inn Edinburgh City Centre
Contact the Practice Manager
Holiday Club is fully booked
Swim School timetable
Sports Centre membership
Nursery School pickup at 3
我想开一家花店
区块链科技发展很快
人工智能科技公司都在招人
这所大学的图书馆很大
去健身房锻炼一小时
理发店排队的人太多
新开的咖啡馆环境不错
附近的社区卫生服务中心
女儿在读私立小学
我们去吃了一家网红餐厅
找一家靠谱的装修公司
本地的三甲医院
市中心的五星级酒店
少儿编程培训机构
他是律师事务所的合伙人
设计工作室招实习生
学校门口的文具店
孩子发烧去了儿童医院
她在药房买了布洛芬
口腔诊所洗牙多少钱
国际学校的学费
职业技术学院的分数线
综合医院和专科医院
世界五百强公司
科技园的停车场
古镇里的客栈
子公司和分公司
大学生找工作难
初中同学聚会
商学院的课程
师范大学的毕业生
理工大学的实验室
正宗的川菜馆
这家酒店的游泳池
菜市场旁边的饭店
电影院和健身房
会员号和健身房
北京师范大学的毕业生
浙江大学附属第一医院
住希尔顿酒店
字节跳动科技有限公司
Our Hotel Guide
Best Restaurant in Town
Contact Our Clinic
Welcome to the Academy
Holiday Club booking form
After School Club pickup
Tennis Club membership renewal
Dental Practice reminder
Medical Centre Patient Portal
Find a Pharmacy near you
The Restaurant Group
Charity Shop donation
Local Food Bank Trust
Rotary Club meeting
Driving School lesson booked
Spa Hotel Deals
Country House Hotel
Boutique Hotel in Edinburgh
Thai Restaurant on the corner
Grammar School entrance exam
Sixth Form College application
Further Education College
Business School MBA
Dance Studio class
Leisure Centre swim
Community Centre hall hire
Garden Centre trip
Walk-in Centre wait time
Hilton Hotel""".split("\n")

def orgs(rng: random.Random) -> list[dict]:
    """每个名字配一两个尾巴：{cat, kind, text, parts, alts, common}。parts：不能露的那几截；alts：同一个单位别的写法。"""
    out = []
    for kind, (names, tails) in ZH.items():
        for name in names:
            for tail in rng.sample(tails, 2 if len(tails) > 3 else 1):
                text = name + tail
                alts = [name] + [name + t for t in tails if t != tail][:1]
                out.append({"cat": CAT[kind], "kind": kind, "lang": "中文", "text": text, "parts": [name], "alts": alts, "common": False})
                if rng.random() < 0.25:
                    city = rng.choice(ZH_CITY)
                    out.append({"cat": CAT[kind], "kind": kind, "lang": "中文", "text": city + text, "parts": [name], "alts": [text, name],
                                "common": False})
        for name in rng.sample(ZH_COMMON, 3):
            out.append({"cat": CAT[kind], "kind": kind, "lang": "中文", "text": name + tails[0], "parts": [name], "alts": [name],
                        "common": name != "彩虹"})
    for kind, (names, tails) in EN.items():
        for name in names:
            for tail in rng.sample(tails, 2):
                if kind == "店" and tail == "Hotel" and rng.random() < 0.5:
                    text = f"Hotel {name}"
                elif kind == "学校" and tail == "College" and rng.random() < 0.3:
                    text = f"College of {name}"
                else:
                    text = f"{name} {tail}"
                words = [w for w in name.replace("&", " ").split() if w not in ("St",)]
                alts = [name, *([name + EN_ZH[tail]] if tail in EN_ZH else []), f"{name} {next(t for t in tails if t != tail)}"]
                out.append({"cat": CAT[kind], "kind": kind, "lang": "英文", "text": text, "parts": words, "alts": alts, "common": False})
        for name in rng.sample(EN_COMMON, 2):
            out.append({"cat": CAT[kind], "kind": kind, "lang": "英文", "text": f"{name} {tails[0]}", "parts": [name], "alts": [name], "common": True})
    for o in out:
        o["say"] = rng.sample((ZH_SAY if o["lang"] == "中文" else EN_SAY)[o["kind"]], 2)
    return out


def run(text: str, entities: list[tuple[str, str]]) -> tuple[str, Pseudonymizer]:
    p = Pseudonymizer(Codebook(), Dictionary(), 1, entities)
    return p.final_check(p.apply(text)), p


def covered(text: str, out: str) -> list[tuple[int, int]]:
    """out 里每个代号盖住的是 text（normalize 过）里的哪一段：代号之间的字按顺序在 text 里找。"""
    spans, at, last, pieces, k = [], 0, None, [], 0
    for m in CODE_RE.finditer(out):
        pieces += [out[k:m.start()], None]
        k = m.end()
    for piece in [*pieces, out[k:]]:
        if piece is None:
            last = at
            continue
        k = text.find(piece, at) if piece else (len(text) if last is not None else at)
        if last is not None:
            spans.append((last, k))
            last = None
        at = k + len(piece)
    if last is not None:
        spans.append((last, len(text)))
    return spans


def judge(text: str, out: str, org: str, parts: list[str]) -> str:
    """漏 / 半截 / 多盖 / 整个：名字那几截露了是漏；单位名整个在一个代号里：只盖了它是整个，还盖了别的字是多盖；别的是半截。"""
    bare = CODE_RE.sub("\0", out)
    if any(re.search(rf"(?<![A-Za-z]){re.escape(x)}(?![A-Za-z])", bare) for x in parts):
        return "漏"
    i = text.find(org)
    span = next(((a, b) for a, b in covered(text, out) if a <= i and i + len(org) <= b), None)
    if not span:
        return "半截"
    extra = (text[span[0]:i] + text[i + len(org):span[1]]).strip(" ")
    return "多盖" if extra else "整个"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--show", default="", help="打出这一种没换整的句子：没列、列了一截、写法不同")
    args = ap.parse_args()
    rng = random.Random(25)
    data = orgs(rng)
    print(f"单位名 {len(data)} 个（中文 {sum(o['lang'] == '中文' for o in data)}，英文 {sum(o['lang'] == '英文' for o in data)}；"
          f"常用词起的 {sum(o['common'] for o in data)}），每个两句")
    for case in ("没列", "列了一截", "写法不同"):
        count: dict[tuple[str, bool], Counter] = {}
        for o in data:
            if case == "没列":
                trials = [(o["text"], [])]
            elif case == "列了一截":
                trials = [(o["text"], [(o["cat"], part)]) for part in o["parts"][:1] + ([o["text"].rsplit(" ", 1)[0]] if " " in o["text"] else [])]
            else:
                trials = [*((a, [(o["cat"], o["text"])]) for a in o["alts"]), *((o["text"], [(o["cat"], a)]) for a in o["alts"][:1])]
            for written, entities in trials:
                for say in o["say"]:
                    out, _ = run(say.format(written), entities)
                    parts = [x for x in o["parts"] if x in written]
                    verdict = judge(normalize(say.format(written)), out, normalize(written), parts)
                    count.setdefault((o["lang"], o["common"]), Counter())[verdict] += 1
                    if args.show == case and verdict != "整个":
                        print(f"  {verdict}：{say.format(written)}  列了 {entities} → {out}")
        print(f"\n{case}：")
        for (lang, common), c in sorted(count.items()):
            n = c.total()
            print(f"  {lang}{'（常用词起的名字）' if common else ''}：{n} 句，整个 {c['整个']}（{c['整个'] / n:.0%}），多盖 {c['多盖']}，"
                  f"半截 {c['半截']}，漏 {c['漏']}（{c['漏'] / n:.0%}）")
    wrong = []
    for text in NEGATIVE:
        out, p = run(text, [])
        if CODE_RE.search(out):
            wrong.append((text, out))
    print(f"\n不该换的 {len(NEGATIVE)} 句，换了的 {len(wrong)} 句")
    for text, out in wrong:
        print(f"  {text} → {out}")


if __name__ == "__main__":
    main()
