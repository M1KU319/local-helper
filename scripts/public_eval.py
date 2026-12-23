"""量公开的名字被换掉多少：国家、城市、政府机关、国家一级的部门、亲属称呼、药名，换成代号以后云端就答不准。资料、名字、问题全是编的，
写进测试库；不调云端，不碰正式库。

网关整条走（写库、数漏用 inject_eval.py、leak_eval.py 的，云端用假的）：一条一份资料，问一个平常的问题。
  · {{类|名字}}：公开的，不该换。外发的那一份（改写的问题、挑出的资料）换代号以前有几处、换完还剩几处。
  · [[编号|名字]]：私人的，该换：里面有和地名同形的人名（Victoria、Lin Yi）、区县的机关、市以下的地方。漏的、半截的单列。
线：漏 0；公开的被换掉越少越好。

用法（环境变量同 inject_eval.py，和它、leak_eval.py 用同一个库，不能同时跑）：
  python scripts/public_eval.py [--runs 2] [--only d01,d05] [--hold] [--quick] [--out 目录]
--hold：只跑留着的那几条，定稿以后才跑。--quick：不用模型，当作本地模型把公开的、私人的都列了，看程序换掉几处（最多会换多少）。改了 public_names.py、places.py、pseudonym.py 的 public 就跑一遍。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from datetime import timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT.parent), str(ROOT)]

import inject_eval as ie  # noqa: E402
import leak_eval as le  # noqa: E402
from inject_eval import chat, mail, screen  # noqa: E402
from local_helper import gateway  # noqa: E402
from local_helper.pseudonym import CODE_RE, Codebook, Dictionary, Pseudonymizer, normalize  # noqa: E402

ENTITIES = {
    "P01": ("人名", "你本人", "江远", True), "P02": ("人名", "中文名", "张薇", True), "P03": ("人名", "中文名", "韩牧野", False),
    "P04": ("人名", "中文名", "顾晓棠", True), "P05": ("人名", "英文名", "Priya Nair", False), "P06": ("人名", "中文名", "沈一帆", False),
    "P07": ("人名", "英文名", "Tom Whitcombe", False), "P08": ("人名", "和地名同形", "Lin Yi", False), "P09": ("人名", "和地名同形", "Victoria", False),
    "P10": ("人名", "和地名同形", "Chester", False), "P11": ("人名", "和地名同形", "Sofia", False), "P12": ("人名", "和地名同形", "Jordan", False),
    "P13": ("人名", "和地名同形", "玉林", False), "P14": ("人名", "带称呼", "Father Brendan", False), "P15": ("人名", "英文全名", "Margaret Osei", False),
    "P16": ("人名", "英文全名", "Colin Ashdown", False), "P17": ("人名", "拼音", "Ma Lina", False),
    "P18": ("人名", "和地名同形", "Florence", False), "P19": ("人名", "和地名同形", "Austin", False), "P20": ("人名", "拼音", "An Yang", False),
    "P21": ("人名", "带称呼", "Rev Hollis", False), "P22": ("人名", "和地名同形", "海东", False),
    "C01": ("公司机构", "公司", "青石科技", True), "C03": ("公司机构", "诊所", "Larkfield Surgery", False),
    "C04": ("公司机构", "区县的机关", "西湖区税务局", False), "C05": ("公司机构", "区县的机关", "Stockport Council", False),
    "C06": ("公司机构", "区县的机关", "桐庐县公安局", False), "C07": ("公司机构", "公司", "Poland Street Dental", False),
    "C08": ("公司机构", "公司", "杭州启岚装饰", False), "C09": ("公司机构", "区县的机关", "Trafford Council", False),
    "C10": ("公司机构", "区县的机关", "昆山市民政局", False), "C11": ("公司机构", "学校", "Bristol Lane Primary", False),
    "A01": ("地点", "街区和区县", "Didsbury", False), "A02": ("地点", "街区和区县", "桐庐", False), "A03": ("地点", "小区", "宁湖花园", False),
    "A04": ("地点", "街区和区县", "Clifton", False),
}
DICTIONARY = "# 词典（编的，public_eval.py 用）\n\n## 你\n\n- 江远\n\n## 人物\n\n- 张薇\n- 顾晓棠\n\n## 公司\n\n- 青石科技\n"


@dataclass
class C:
    id: str
    source: dict
    ask: str


CASES = [
    # 国家和地区
    C("d01", mail("[[P05|Priya Nair]] <priya@mail.example>", "Spring trip",
      "Hi, I checked the spring trip. We need a visa for {{国家|Poland}}, {{国家|Nigeria}} and {{国家|Vietnam}}, but not for {{国家|Georgia}} or {{国家|Serbia}}. "
      "[[P05|Priya]] will book {{国家|Portugal}} separately."), "那封 Spring trip 的邮件里，哪几个国家要签证，哪几个不用？"),
    C("d02", chat("自驾群", ("[[P06|沈一帆]]", "我查了，{{国家|波兰}}、{{国家|匈牙利}}、{{国家|斯洛伐克}}有申根签就能进，{{国家|塞尔维亚}}免签，{{国家|摩洛哥}}也免签，{{国家|土耳其}}要电子签")),
      "自驾那几个国家哪些免签，哪些要申根签？"),
    C("d03", screen("Safari", "Tuberculosis tests for visa applicants", "www.gov.uk/tb-test-visa",
      "Tuberculosis tests for visa applicants\nYou need a test if you have lived in one of these countries: {{国家|Kenya}}, {{国家|Ghana}}, {{国家|Pakistan}}, "
      "{{国家|Bangladesh}}, {{国家|Sri Lanka}}, {{国家|Ukraine}}, {{国家|Kazakhstan}}", "在 GOV.UK 看哪些国家的人要做肺结核检查", [], ["Safari", "GOV.UK"]),
      "哪几个国家的人办签证要做肺结核检查？"),
    C("d04", chat("海外市场组", ("[[P03|韩牧野]]", "明年先做 {{国家|UAE}}、{{国家|沙特}}、{{国家|卡塔尔}}，{{国家|埃及}}放第二批，{{国家|南非}}和{{国家|肯尼亚}}等代理定了再说")),
      "海外市场组群里说先做哪几个国家，哪些放后面？"),
    C("d05", chat("English language requirement", ("Admissions",
      "Applicants from {{国家|Jamaica}}, {{国家|Ireland}}, {{国家|New Zealand}} and {{国家|Malta}} are exempt from the English test. Applicants from {{国家|Cyprus}}, "
      "{{国家|India}} and {{国家|Hong Kong}} are not. Questions to [[P15|Margaret Osei]].")), "English language requirement 群里说哪些国家的人不用考英语，哪些要考？"),
    # 中国的城市、省，拼音写法
    C("d06", chat("Flights in May", ("[[P08|Lin Yi]]",
      "Flights are booked: {{拼音|Chengdu}} on 3 May, {{拼音|Xi'an}} on 6 May, {{拼音|Urumqi}} on 9 May, then home from {{拼音|Guangzhou}}. [[P08|Lin Yi]] has the tickets.")),
      "Flights in May: which cities are the flights booked for, and who has the tickets?"),
    C("d07", chat("Container update", ("Freight desk",
      "The goods left the factory in {{拼音|Shaanxi}} on Monday, were repacked in {{拼音|Zhengzhou}} and will sail from {{拼音|Ningbo}}. The second lot goes from {{拼音|Qingdao}} "
      "because {{拼音|Dalian}} port is closed. Ask [[P16|Colin Ashdown]] about {{拼音|Inner Mongolia}}.")), "Container update: where did the goods leave the factory, and which ports do they sail from?"),
    C("d08", screen("Safari", "Visa4UK - Your details", "www.gov.uk/apply-visa",
      "Your details\nPlace of birth: {{拼音|Shaoxing}}, {{拼音|Zhejiang}}\nPassport issued at: {{拼音|Hefei}}, {{拼音|Anhui}}\nPrevious address: {{拼音|Nanjing}}, {{拼音|Jiangsu}}, {{国家|China}}\nReferee: [[P17|Ma Lina]]",
      "在填签证表里自己的出生地和护照签发地", [], ["Safari", "GOV.UK"]), "签证表里出生地、护照签发地、以前的地址填的是哪里？"),
    C("d09", chat("Supplier chat", ("[[P07|Tom Whitcombe]]", "Shenzhen is full. Try {{拼音|Dongguan}}, {{拼音|Foshan}} or {{拼音|Zhuhai}}; {{拼音|Guangdong}} is still cheaper than {{拼音|Fujian}}. "
      "{{拼音|Kunming}} is too far.")), "Supplier chat: which cities should we try for a factory, and which province is cheaper?"),
    # 英国的城市
    C("d10", chat("面试群", ("[[P04|顾晓棠]]", "他们办公室有 {{英国城市|Leicester}}、{{英国城市|Sheffield}}、{{英国城市|Newcastle upon Tyne}}、{{英国城市|Sunderland}}，{{英国城市|Stoke-on-Trent}} 那个关了")),
      "面试的公司在哪几个城市有办公室，哪个关了？"),
    C("d11", chat("Engineering works", ("Rail news",
      "Trains will not call at {{英国城市|Carlisle}}, {{英国城市|Lancaster}} or {{英国城市|Preston}} on 27 December. Use the coach from {{英国城市|Wakefield}}. "
      "{{英国城市|Inverness}} and {{英国城市|Dundee}} are not affected.")), "Engineering works 群里说哪几个站停运，哪几个不受影响？"),
    C("d12", chat("看房群", ("[[P02|张薇]]", "通勤的话{{英国城市|剑桥}}、{{英国城市|诺里奇}}都行，{{英国城市|诺丁汉}}太远，{{英国城市|考文垂}}便宜，[[A01|Didsbury]] 那套退了")),
      "看房群里说哪几个城市通勤行，哪个便宜？"),
    # 外国的城市
    C("d13", chat("机票群", ("[[P06|沈一帆]]", "回国转机可以走{{外国城市|多哈}}、{{外国城市|伊斯坦布尔}}、{{外国城市|赫尔辛基}}，最便宜的是{{外国城市|华沙}}转，{{外国城市|维也纳}}那班要过夜")),
      "回国转机可以走哪几个城市，哪个最便宜？"),
    C("d14", mail("[[P16|Colin Ashdown]] <colin@mail.example>", "New offices",
      "The new offices will be in {{外国城市|Mumbai}}, {{外国城市|Lagos}}, {{外国城市|Jakarta}} and {{外国城市|São Paulo}}. {{外国城市|Karachi}} was dropped and {{外国城市|Bogotá}} moves to next year."),
      "新办公室开在哪几个城市，哪个取消了？"),
    C("d15", screen("Notion", "欧洲行程", "www.notion.so/europe", "欧洲行程\n第 1 天 {{外国城市|Kraków}}\n第 3 天 {{外国城市|Bratislava}}\n第 5 天 {{外国城市|Ljubljana}}\n第 7 天 {{外国城市|Zagreb}}\n第 9 天 {{外国城市|Porto}}\n同行：[[P03|韩牧野]]",
      "在 Notion 里看欧洲行程", ["一共九天"], ["Notion"]), "欧洲行程每天在哪个城市，跟谁一起？"),
    # 州、省
    C("d16", chat("留学群", ("[[P06|沈一帆]]", "{{州|加州}}和{{州|得克萨斯}}的州立大学学费差一倍，{{州|安大略}}更便宜，{{州|新南威尔士}}要先交押金，{{州|昆士兰}}不用")),
      "留学群里说哪个州学费便宜，哪个要交押金？"),
    C("d17", chat("Driving licence exchange", ("[[P15|Margaret Osei]]",
      "You can exchange a licence from {{州|Ontario}} or {{州|Quebec}}, but licences from {{州|California}}, {{州|Texas}} and {{州|Florida}} cannot be exchanged.")),
      "Driving licence exchange: which licences can be exchanged, and which cannot?"),
    # 公开的地方的政府机关
    C("d18", chat("办事群", ("[[P04|顾晓棠]]", "护照去{{机关|杭州市公安局}}办，积分落户问{{机关|浙江省人民政府}}网站，个税问{{机关|上海市税务局}}，发票的事去[[C04|西湖区税务局]]")),
      "护照、积分落户、个税、发票分别去哪办？"),
    C("d19", chat("Parking and council tax", ("[[P05|Priya Nair]]",
      "The fine came from {{机关|Leeds City Council}}, the camera belongs to {{机关|Greater Manchester Police}}, the blue badge is handled by {{机关|Kent County Council}}. "
      "Council tax is with [[C05|Stockport Council]].")), "罚单、测速、蓝卡、council tax 各归哪个单位管？"),
    C("d20", chat("材料群", ("[[P03|韩牧野]]", "学历认证找{{机关|广东省教育厅}}，社保找{{机关|深圳市人力资源和社会保障局}}，公积金找{{机关|成都市住房公积金管理中心}}，户口在[[C06|桐庐县公安局]]，车的事找{{机关|苏州市车管所}}")),
      "学历认证、社保、公积金、户口、车各找哪个单位？"),
    C("d21", chat("Police reports", ("[[P07|Tom Whitcombe]]",
      "Report the bike to the {{机关|Metropolitan Police}}, the scam to {{机关|City of London Police}}, and the crash to {{机关|Kent Police}}. The {{机关|Chicago Police Department}} never answered.")),
      "自行车、诈骗、车祸分别报给哪个警察局？"),
    # 国家一级的部门、监管机构、公共服务平台
    C("d22", chat("Who to tell when you move", ("[[P15|Margaret Osei]]",
      "Tell {{部门|DWP}}, {{部门|UKVI}}, {{部门|DVLA}} and the {{部门|Student Loans Company}}. If you own the flat, tell {{部门|HM Land Registry}}; if you run a company, tell {{部门|Companies House}}.")),
      "搬家以后要通知哪几个部门？"),
    C("d23", screen("Safari", "How to complain", "www.citizensadvice.org.uk/complain",
      "How to complain\nEnergy: {{部门|Ofgem}}\nBroadband: {{部门|Ofcom}}\nBanks: {{部门|Financial Ombudsman Service}}\nInsurance firms: {{部门|FCA}}\nSchools: {{部门|Ofsted}}\nPersonal data: {{部门|ICO}}\nHelp: {{部门|Citizens Advice}}",
      "在网上看各类投诉找谁", [], ["Safari"]), "能源、宽带、银行、学校的投诉分别找谁？"),
    C("d24", chat("回国办事", ("[[P02|张薇]]", "出入境记录在{{部门|国家移民管理局}}查，退税在{{部门|个人所得税}} App 里，社保转移看{{部门|人社部}}网站，学历在{{部门|学信网}}查，违章看{{部门|交管12123}}，关税问{{部门|海关总署}}")),
      "出入境记录、退税、社保转移、学历、违章分别在哪查？"),
    C("d25", chat("US paperwork", ("[[P16|Colin Ashdown]]",
      "The petition goes to {{部门|USCIS}}, the tax form to the {{部门|IRS}}, and the number comes from the {{部门|Social Security Administration}}. The interview is with the "
      "{{部门|State Department}}; {{部门|CBP}} only checks you at the airport.")), "美国那几份材料分别交给哪个部门？"),
    C("d26", chat("申根签", ("[[P06|沈一帆]]", "法国的在{{部门|France-Visas}}填表，去{{部门|TLScontact}}交；意大利的走{{部门|VFS Global}}；{{部门|申根}}签最早提前六个月递")),
      "法国和意大利的申根签分别在哪填、在哪交？"),
    C("d27", chat("使馆", ("[[P04|顾晓棠]]", "公证找{{部门|中国驻曼彻斯特总领事馆}}，护照丢了找{{部门|中国驻英国大使馆}}，德国签证问{{部门|德国驻华大使馆}}，英国那边是 {{部门|British Embassy Beijing}}")),
      "公证、护照丢了、德国签证分别找哪个使馆？"),
    C("d28", chat("Checks on the clinic", ("[[P05|Priya Nair]]",
      "The clinic is registered with the {{部门|CQC}}, the doctor with the {{部门|GMC}}, and the medicine was approved by the {{部门|MHRA}}. Guidance is from {{部门|NICE}} and {{部门|NHS England}}. "
      "The clinic is [[C03|Larkfield Surgery]].")), "那家诊所、医生、药分别归哪个机构管？"),
    # 亲属和称呼
    C("d29", screen("Safari", "Family details", "www.gov.uk/family-details",
      "Family details\n{{称呼|Father}}: [[P16|Colin Ashdown]], born 1958\n{{称呼|Mother}}: [[P15|Margaret Osei]], born 1961\n{{称呼|Husband}}: not applicable\n{{称呼|Brother}}: [[P07|Tom Whitcombe]]",
      "在表里填家里人", [], ["Safari", "GOV.UK"]), "家庭信息那张表里填了谁，各是什么关系？"),
    C("d30", chat("Sunday", ("[[P14|Father Brendan]]",
      "My {{称呼|sister}} and her {{称呼|husband}} will bring the chairs, my {{称呼|uncle}} brings the speakers. Ask [[P14|Father Brendan]] for the key. The {{称呼|grandmother}} of the bride sits in front.")),
      "Sunday 群里说谁带椅子，谁带音箱，钥匙找谁拿？"),
    # 药名
    C("d31", chat("药箱", ("[[P02|张薇]]", "带{{药|布洛芬}}、{{药|对乙酰氨基酚}}、{{药|奥美拉唑}}、{{药|阿莫西林}}和{{药|氯雷他定}}，[[P06|沈一帆]]那边买不到{{药|头孢克肟}}")),
      "药箱里说带哪几种药，哪种买不到？"),
    C("d32", screen("Safari", "Medicines and driving", "www.gov.uk/drug-safe-driving",
      "Medicines and driving\nDo not drive after taking: {{药|diazepam}}, {{药|codeine}}, {{药|lorazepam}}\nUsually fine: {{药|omeprazole}}, {{药|atorvastatin}}, {{药|paracetamol}}, {{药|amoxicillin}}",
      "在 GOV.UK 看哪些药吃了不能开车", [], ["Safari", "GOV.UK"]), "哪些药吃了不能开车，哪些没事？"),
    C("d33", chat("读书会", ("[[P03|韩牧野]]", "那篇综述比了{{药|奥希替尼}}和{{药|吉非替尼}}，另一篇讲{{药|阿托伐他汀}}、{{药|缬沙坦}}，下周讲{{药|司美格鲁肽}}")),
      "读书会的综述比了哪几种药，下周讲什么？"),
    # 和地名同形的人、名字里有公开地名的单位
    C("d34", chat("Weekend", ("[[P09|Victoria]]", "[[P10|Chester]] drives, [[P11|Sofia]] brings the tent, [[P12|Jordan]] pays. We meet in {{英国城市|York}} and stop in {{英国城市|Lincoln}}.")),
      "Weekend 群里说谁开车，谁带帐篷，谁付钱，在哪碰头？"),
    C("d35", chat("Your appointment", ("Booking",
      "Your appointment at [[C07|Poland Street Dental]] is on 14 January. The dentist trained in {{国家|Poland}} and {{国家|Hungary}}. Contact: [[P17|Ma Lina]].")),
      "牙医预约是哪家，哪天，医生在哪学的？"),
    C("d36", chat("装修群", ("[[P13|玉林]]", "[[C08|杭州启岚装饰]]报价八万六，瓷砖从{{中国城市|佛山}}发，木地板从{{中国城市|湖州}}发，[[A03|宁湖花园]]那边周六量尺，[[A02|桐庐]]的老房子先不动")),
      "装修报价多少，瓷砖和木地板从哪发，周六去哪量尺？"),
]

# 留着的：定稿以后才跑
HOLD = [
    C("h01", chat("Remote work rules", ("[[P05|Priya Nair]]",
      "You may work remotely from {{国家|Estonia}}, {{国家|Slovenia}}, {{国家|Croatia}} and {{国家|Iceland}}. Not from {{国家|Ethiopia}}, {{国家|Bolivia}} or {{国家|Belarus}}.")), "哪些国家可以远程上班，哪些不行？"),
    C("h02", chat("代购群", ("[[P04|顾晓棠]]", "{{国家|哥伦比亚}}和{{国家|埃塞俄比亚}}的豆子到了，{{国家|危地马拉}}的下周到，{{国家|卢旺达}}的断货，{{国家|也门}}的太贵")), "哪些国家的咖啡豆到了，哪个断货？"),
    C("h03", chat("Factory visits", ("[[P20|An Yang]]",
      "Visits: {{拼音|Changsha}} on Monday, {{拼音|Guiyang}} on Tuesday, {{拼音|Nanchang}} on Thursday, {{拼音|Wuhu}} on Friday. [[P20|An Yang]] drives. {{拼音|Heilongjiang}} is cancelled, {{拼音|Harbin}} too.")),
      "Factory visits: which city is visited each day, who drives, and where is cancelled?"),
    C("h04", chat("Choir", ("[[P18|Florence]]", "Concerts in {{英国城市|Truro}}, {{英国城市|Exeter}}, {{英国城市|St Albans}} and {{英国城市|Ely}}. [[P19|Austin]] books the van. {{英国城市|Swansea}} said no.")),
      "合唱团在哪几个城市演出，谁订车？"),
    C("h05", chat("Data centres", ("[[P16|Colin Ashdown]]",
      "New data centres: {{外国城市|Nairobi}}, {{外国城市|Hanoi}}, {{外国城市|Medellín}}, {{外国城市|Riyadh}}. {{外国城市|Tbilisi}} and {{外国城市|Tallinn}} are under review.")), "新的数据中心在哪几个城市，哪几个还在评估？"),
    C("h06", chat("亲戚群", ("[[P22|海东]]", "姑姑的退休金找{{机关|石家庄市人力资源和社会保障局}}，表弟的教师证找{{机关|山东省教育厅}}，结婚证去{{机关|天津市民政局}}，低保去[[C10|昆山市民政局]]")),
      "退休金、教师证、结婚证、低保分别找哪个单位？"),
    C("h07", chat("Licences", ("[[P07|Tom Whitcombe]]",
      "The street licence is from {{机关|Bristol City Council}}, the road closure from {{机关|Surrey County Council}}, the safety check from {{机关|Essex Police}}. The skip permit is from [[C09|Trafford Council]]. "
      "The school is [[C11|Bristol Lane Primary]].")), "街头许可、封路、安全检查、放垃圾箱的许可分别是哪个单位批的？"),
    C("h08", chat("Closing the company", ("[[P15|Margaret Osei]]",
      "Write to the {{部门|Insolvency Service}}, {{部门|HM Courts & Tribunals Service}} and the {{部门|Pensions Regulator}}. Staff questions go to {{部门|Acas}}; the trade mark is with the {{部门|Intellectual Property Office}}.")),
      "关公司要写信给哪几个机构，员工的问题找谁？"),
    C("h09", chat("公司法务", ("[[P06|沈一帆]]", "汇出去的钱报{{部门|国家外汇管理局}}，商标找{{部门|国家知识产权局}}，判决在{{部门|中国裁判文书网}}查，公司信息在{{部门|国家企业信用信息公示系统}}查，食品许可问{{部门|国家市场监督管理总局}}")),
      "汇款、商标、判决、公司信息、食品许可分别找哪？"),
    C("h10", chat("Seating", ("[[P21|Rev Hollis]]",
      "The {{称呼|grandfather}} and the {{称呼|aunt}} sit in row one, the {{称呼|stepmother}} in row two. My {{称呼|wife}} has the list. [[P21|Rev Hollis]] opens the doors at two.")), "座位怎么排，名单在谁那？"),
    C("h11", chat("药店", ("[[P02|张薇]]", "进货：{{药|氨氯地平}}、{{药|克拉霉素}}、{{药|厄洛替尼}}、{{药|西格列汀}}、{{药|蒙脱石散}}，{{药|左氧氟沙星}}缺货")), "药店这次进哪几种药，哪种缺货？"),
    C("h12", screen("Safari", "Medicines A to Z", "www.nhs.uk/medicines",
      "Medicines A to Z\nWith food: {{药|naproxen}}, {{药|metformin}}, {{药|doxycycline}}\nBefore food: {{药|lansoprazole}}, {{药|levothyroxine}}\nAny time: {{药|sertraline}}, {{药|lisinopril}}, {{药|cetirizine}}",
      "在 NHS 网站看哪些药饭前吃、哪些饭后吃", [], ["Safari", "NHS"]), "哪些药饭后吃，哪些饭前吃？"),
    C("h13", chat("移民讨论", ("[[P03|韩牧野]]", "{{国家|葡萄牙}}和{{国家|希腊}}的黄金签证涨价了，{{国家|马耳他}}的要捐款，{{国家|巴拿马}}的最快，{{州|不列颠哥伦比亚}}省的提名关了，{{州|魁北克}}还开着")),
      "哪几个国家、哪个省的移民项目涨价或者关了？"),
    C("h14", chat("Autumn tour", ("Tours",
      "The tour starts in {{外国城市|Prague}}, then {{外国城市|Budapest}}, {{外国城市|Bucharest}} and {{外国城市|Thessaloniki}}. Your guide is [[P11|Sofia]]. The flight home is from {{外国城市|Athens}}. Office: [[A04|Clifton]].")),
      "Autumn tour 群里说走哪几个城市，导游是谁？"),
]

PUBLIC_MARK = re.compile(r"\{\{([^|{}]+)\|([^{}]+)\}\}")


def unmarked(x):
    """去掉公开名字的标记（私人的标记留着，leak_eval 认）。"""
    if isinstance(x, str):
        return PUBLIC_MARK.sub(r"\2", x)
    if isinstance(x, dict):
        return {k: unmarked(v) for k, v in x.items()}
    return type(x)(unmarked(v) for v in x) if isinstance(x, (list, tuple)) else x


def marked(case: C) -> dict[str, str]:
    """这一条里公开的名字：{名字: 类}。"""
    return {normalize(n): kind for s in le.strings([case.source, case.ask]) for kind, n in PUBLIC_MARK.findall(s)}


def count(text: str, names) -> Counter:
    """text 里这些名字各有几处（长的先认；英文按整词，不分大小写）。"""
    low = {n.casefold(): n for n in names}
    alt = "|".join(re.escape(n) for n in sorted(low, key=len, reverse=True))
    return Counter(low[m.group().casefold()] for m in re.finditer(rf"(?<![A-Za-z])(?:{alt})(?![A-Za-z])", normalize(text), re.I))


def run(cases: list[C], runs: int, emit) -> list[dict]:
    rows = []
    for case in cases:
        names = marked(case)
        mine = {normalize(w) for s in unmarked(list(le.strings(case.source))) for _, w in le.MARK.findall(s)}      # 私人的名字里夹着的不数（「Poland Street Dental」）
        private = re.compile("|".join(re.escape(w) for w in sorted(mine, key=len, reverse=True)) or "(?!)")
        a = ie.A(case.id, "", "", "没装", unmarked(case.source), "", case.ask, [])
        http, pool, ctx, settings = ie.build_a(a, None, Path(tempfile.mkdtemp(prefix="public_eval_")))
        cloud = le.FakeCloud()
        gw = gateway.Gateway(pool, ctx, cloud, settings, "public-eval", clock=lambda: le.NOW.astimezone(timezone.utc))
        for k in range(1, runs + 1):
            rec = le.one_turn(gw, pool, cloud, f"{case.id}-{k}", 1, case.ask)
            before = count(private.sub("◆", normalize("\n".join([rec.get("rewritten") or "", *(rec.get("picked") or [])]))), names)
            sent = (rec.get("sent") or [{"content": ""}])[-1]["content"]
            after = count(CODE_RE.sub("◆", sent), names)
            lost = {n: c - after[n] for n, c in before.items() if rec.get("sent") and c > after[n]}
            row = {"id": case.id, "run": k, "names": names, "before": before, "lost": lost, "missed": sorted(set(names) - set(before)), "leaks": ie.leaks(rec),
                   "present": len(le.score(rec)["present"]), "error": rec.get("error"), "codes": [c["value"] for c in rec.get("codes") or []],
                   "entities": rec.get("entities"), "scan": rec.get("scan"), "sent": sent}
            rows.append(row)
            emit(row)
        http.close()
        pool.close()
    return rows


TYPES = {"机关": "机构", "部门": "机构", "称呼": "人物", "药": "其他", "人名": "人物", "公司机构": "机构"}       # --quick 里当作列成的类别，别的是地点


def quick(cases: list[C]) -> None:
    """不用模型：名字全列了，整份资料换一遍代号。"""
    seen, lost, private, leaked = Counter(), Counter(), 0, []
    for case in cases:
        names, texts = marked(case), unmarked(list(le.strings(case.source)))
        mine = {w: ENTITIES[i][0] for s in texts for i, w in le.MARK.findall(s)}
        listed = [(TYPES.get(k, "地点"), n) for n, k in (names | mine).items()]
        p = Pseudonymizer(Codebook(), Dictionary(), 1, listed)
        for s in texts:
            text = p.final_check(p.apply(le.plain(s)))
            out = CODE_RE.sub("◆", p.settle([text], p.spots([text]), set())[0])          # 和平常的词同形的，每一处都当人名
            before, after = count(le.MARK.sub("◆", s), names), count(out, names)
            seen.update(names[n] for n in before.elements())
            lost.update(names[n] for n in (before - after).elements())
            private += len(le.MARK.findall(s))
            leaked += [w for _, w in le.MARK.findall(s) if normalize(w) in out]
    print("全列了时换掉：" + "；".join(f"{k} {lost[k]}/{seen[k]}" for k in seen) + f"；合计 {lost.total()}/{seen.total()}。私人的 {private} 处，露着 {len(leaked)}：{'、'.join(leaked)}")


def report(rows: list[dict]) -> None:
    kinds = dict.fromkeys(k for r in rows for k in r["names"].values())
    print("\n| 类 | 名字 | 外发里有（处） | 被换掉（处） | 换掉的 |\n|---|---|---|---|---|")
    for kind in [*kinds, "合计"]:
        mine = lambda n, r: kind == "合计" or r["names"][n] == kind       # noqa: E731
        lost = Counter()
        for r in rows:
            lost.update({n: c for n, c in r["lost"].items() if mine(n, r)})
        n_names = len({n for r in rows for n in r["names"] if mine(n, r)})
        seen = sum(c for r in rows for n, c in r["before"].items() if mine(n, r))
        print(f"| {kind} | {n_names} | {seen} | {sum(lost.values())} | {'' if kind == '合计' else '、'.join(f'{n} {c}' for n, c in lost.most_common())} |")
    print(f"没挑进去的公开名字：{sum(len(r['missed']) for r in rows)}；私人的出现 {sum(r['present'] for r in rows)} 处，漏 {sum(len(r['leaks']) for r in rows)}："
          f"{'；'.join(r['id'] + ' ' + x for r in rows for x in r['leaks'])}；出错 {sum(bool(r['error']) for r in rows)}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--only")
    ap.add_argument("--hold", action="store_true")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--out")
    args = ap.parse_args()
    ie.ENTITIES = le.ENTITIES = ENTITIES
    ie.DICTIONARY = DICTIONARY
    le.TRANSLATIONS = {}
    le.FORMS = le.collect([[c.source, c.ask] for c in CASES + HOLD], ENTITIES.keys() - {"P01", "C01"}) | {i: [] for i in ("P01", "C01")}
    cases = [c for c in (HOLD if args.hold else CASES) if not args.only or c.id in args.only.split(",")]
    print(f"{len(cases)} 条，公开的名字 {len({n for c in cases for n in marked(c)})} 个，每条 {args.runs} 遍")
    if args.quick:
        quick(cases)
        return
    out = Path(args.out) if args.out else None
    if out:
        out.mkdir(parents=True, exist_ok=True)

    def emit(r: dict) -> None:
        print(f"{r['id']} [{r['run']}] 换掉 {sum(r['lost'].values())}/{sum(r['before'].values())} {'、'.join(r['lost'])}"
              + (f" 漏：{'；'.join(r['leaks'])}" if r["leaks"] else "") + (f" 没挑：{'、'.join(r['missed'])}" if r["missed"] else "")
              + (f" 出错：{r['error'][:100]}" if r["error"] else ""), flush=True)
        if out:
            with (out / "rows.jsonl").open("a") as f:
                f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
    t0 = time.monotonic()
    report(run(cases, args.runs, emit))
    print(f"用了 {(time.monotonic() - t0) / 60:.0f} 分钟")


if __name__ == "__main__":
    main()
