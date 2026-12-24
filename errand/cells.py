"""一格在问什么：看标签和组名认字。gate.py 用。

  personal(i, value)  问的是人名、生日还是住址：真有答案、只有他知道、填错就是假的，不许猜。只写“紧急联系人”“担保人”“配偶”的也是问人名；
                      公司名称、酒店名称、用户名不是，问是不是、有没有的，问类型、语言、关系的，都不是。别的是 None
  piece(i, value)  值是单独一个数，这一格要的是日期里的月还是日；看不出是哪一样的，两样都算
  notes(i)        选填的备注框：备注、留言、补充说明、Notes、Comments……
认不出的当不是：关卡放行，值照样列在清单里。
"""

from __future__ import annotations

import re
import unicodedata

from same import MON

NAME, BIRTH, HOME = "人名", "生日", "住址"

YES_NO = re.compile(r"是|否|有|无|没有|yes|no|true|false", re.I)
WHETHER = re.compile(r"是否|有无|有没有|是不是|能否|^(is|are|was|were|do|does|did|have|has|had|will|would|can|could|should|may)\b")
ABOUT_IT = re.compile(r"(类型|类别|种类|格式|语言|方式|颜色|关系|人数|数量|\b(type|format|language|colou?r|method|relationship))$|^(relationship|number|type|how many)\b")

# ───────────── 人名 ─────────────

THING_ZH = r"公司|单位|企业|机构|雇主|学校|银行|酒店|宾馆|项目|文件|产品|商品|品牌|店铺?|用户|账号|群|课程|域|宠物|猫|狗|设备|网站|团队|队|部门|活动|会议"
THING_NAME_ZH = re.compile(rf"({THING_ZH})(的|叫什么)?([中英]文)?(名字|名称|全名|名)|[起取]个?名字")
NAME_ZH = re.compile(r"姓名(?!牌|卡|章|贴)|姓氏|^[姓名/]+$|名字|全名|曾用名|的姓$|[中英]文名(?!称)|(?<!账)户名|真名|别名|谁")
WHO_ZH = re.compile(r"((?<![几每成老数])人(代表)?|代表|配偶|丈夫|妻子|爱人|伴侣|父亲|母亲|爸爸|妈妈|家长|孩子|儿子|女儿|亲属|家属|户主|房东|老师|导师|班主任|医生|主管|经理|乘客|旅客|患者|朋友|同伴|领队|导游|司机|新郎|新娘)(信息|资料|签收)?\d*[是为]?$")

THING_EN = (r"(company|employer|organi[sz]ation|business|school|university|college|hotel|accommodation|property|user|account|display|nick|screen|file|document|folder|project|product|course|event|activity|team|group|club"
            r"|domain|site|website|device|brand|shop|store|bank|restaurant|institution|conference|qualification|trading|log-?in|pet|ship|agency|hospital|clinic|template|list|trip|tour|city|country)")
THING_NAME_EN = re.compile(rf"\b{THING_EN}('s)? ?names?\b|\bnames? of ((the|your|a|current) )*{THING_EN}\b(?! (contact|manager|owner|representative))|^name (this|your)\b|\bname (tag|badge|plate|label|format|display|change)\b")
NAME_EN = re.compile(r"\bnames?\b|\b(sur|fore)names?\b|^(who|whom|person)\b")
WHO_EN = re.compile(r"^((?!(of|to|with|for|by|as|from|per)\b)[a-z'-]+ ){0,2}"                        # Previous landlord、Head teacher
                    r"((?!(email|e-mail|phone|telephone|preferred) )[a-z]+ contact|contact person|next of kin|guarantor|spouse|partner|husband|wife|mother|father|parent|guardian|carer|child|son|daughter|brother"
                    r"|sister|sibling|relative|dependant|beneficiary|sponsor|witness|referee|referrer|inviter|host|landlord|landlady|tenant|applicant|passenger|travell?er|guest|companion|patient|teacher|tutor|doctor|gp"
                    r"|physician|supervisor|manager|colleague|friend|recipient|sender|addressee|attendee|participant|representative|agent|adult|driver|collector|bride|groom|card ?holder|account holder|policy ?holder)"
                    r"( or (parent|guardian|partner|carer|spouse))?( (person|details))?( \d+)?$")

# ───────────── 生日、住址 ─────────────

BORN = re.compile(r"出生(?!证|地|国|城市|省|顺序|体重|医院)|生日(?!蛋糕|优惠|礼|会|派对|祝福|提醒|折扣)|\bbirth ?(date|day|month|year)\b(?! (offer|gift|discount|cake|party|card))|\b(date|day|month|year) of birth\b|\bd\.?o\.?b\b|\bborn\b")
PART_OF_DATE = re.compile(r"年份?|月份?|日|year|month|day|d{1,2}|m{1,2}|(yy){1,2}")
CALENDAR = re.compile(r"日期|日子|生日|出生(?!证|地|国|城市|省|顺序|体重|医院)|\bdate\b|\bbirth\b|\bd\.?o\.?b\b")
PIECE = {"m": re.compile(r"(?<![几每个半年])月份?$|\b(?:month|mm)\b"), "d": re.compile(r"(?:(?<=出生)|(?<![几每半整生作节假月]))日$|\b(?:day|dd)\b"), "y": re.compile(r"年份?$|\b(?:year|y{2,4})\b")}
LIVES = re.compile(r"住址|(?<!邮箱)(?<!邮件)(?<!电子)(?<!网站)(?<!网页)(?<!网络)(?<!ip)(?<!mac)地址(?!簿|标签|栏)|住所|住在?哪|居住[地城国省市区]|[常现]住|现居|所在(地|城|省|市|区)|小区|楼栋|出生[地国城省]|户籍|户口|籍贯|门牌|街道|邮编|邮政编码"
                   r"|(?<!email )(?<!e-mail )(?<!web )(?<!website )(?<!ip )(?<!mac )\baddress\b(?! (book|label))|\bpost ?code\b|\bpostal code\b|\bzip\b|\bwhere (do|are) you (currently |now )?liv(e|ing)\b"
                   r"|\btown\b|\bsuburb\b|\bstreet\b(?! (parking|food|view))|\b(house|flat|apartment|building) (number|name|no)\b|\b(city|country|place|town|county|state) of (residence|birth)\b")
PART_OF_HOME = re.compile(r"((省份?|市|区|县|镇|乡|城市|街道|详细|楼[层栋号]?|单元|室|房间号?|国家|city|town|county|state|province|region|street|line ?\d|suburb|district|country|flat|building|unit|number|postcode|or)[/、 ]*)+")

NOTES = re.compile(r"备注(?!名)|留言|附言|补充(说明|信息|内容)?$|[其][他它](说明|信息|补充|备注)|附加说明|告诉我们|对我们说|意见|建议|反馈"
                   r"|(?<!please )\bnotes?\b(?! (that|your|the))|\bcomments?\b|\bremarks?\b|\bfeedback\b|\bsuggestions?\b|\bmessage\b|\b(additional|other|further) (information|info|details)\b|\banything else\b|\b(tell|let) us\b")


def plain(s: str) -> str:
    """全角当半角、小写；去掉括号里的、汉字中间的空格、两头的标点。"""
    s = re.sub(r"\([^()]*\)", " ", unicodedata.normalize("NFKC", s)).casefold().replace("’", "'")
    s = re.sub(r"(?<=[一-鿿]) +(?=[一-鿿\d])", "", re.sub(r"\s+", " ", s))
    return re.sub(r"(?<=[a-z]) ?/ ?(?=[a-z])", " or ", s.strip(" *:?.,-_/"))


def free(i: dict) -> bool:
    """自己打字的一格，不是从几样里选。"""
    return i["choice"] is None and not i["options"] and i["role"] not in ("checkbox", "switch", "menuitemcheckbox")


def personal(i: dict, value: str) -> str | None:
    label, group = plain(i["label"]), plain(i["group"])
    if i["role"] in ("checkbox", "switch", "menuitemcheckbox") or WHETHER.search(label) or ABOUT_IT.search(label) or (not free(i) and YES_NO.fullmatch(value.strip())):
        return None
    if BORN.search(label) or (BORN.search(group) and PART_OF_DATE.fullmatch(label)):
        return BIRTH
    if LIVES.search(label) or (LIVES.search(group) and PART_OF_HOME.fullmatch(label)):
        return HOME
    if free(i) and re.search(r"[^\W\d_]", value):
        zh, en = THING_NAME_ZH.sub("", label), THING_NAME_EN.sub("", label)
        if NAME_ZH.search(zh) or WHO_ZH.search(zh) or NAME_EN.search(en) or WHO_EN.search(en):
            return NAME
    return None


def piece(i: dict, value: str) -> set[str]:
    """年月日拆成几格的：值是单独一个数（11、11月、2日、November），这一格要的是月（m）还是日（d）。看值自己带的字，再看标签，标签没说的看组名；
    是问日期的、哪儿都没说的，两样都算（要两样都对得上）。不是拆开的日期：空的。年是四位的，不会和月、日弄混，不归这里。"""
    v = plain(value).replace(" ", "")
    if not (m := re.fullmatch(r"(\d{1,2})(?:(月份?)|([日号]))?", v)) and not re.fullmatch(MON, v):
        return set()
    calendar = CALENDAR.search(plain(f"{i['label']} {i['group']}"))
    own = {"m"} if not m or m[2] else {"d"} if m[3] == "日" or m[3] and calendar else set()      # 11号：不是问日期的，多半是门牌
    asks = next((got for s in (i["label"], i["group"]) if len(got := {k for k, p in PIECE.items() if p.search(plain(s))}) == 1), set())
    if own or asks:
        return own | asks - {"y"}
    if not calendar:
        return set()
    return {"d"} if i["role"] == "gridcell" or int(m[1]) > 12 else {"m", "d"}      # gridcell：日历里的一天

def notes(i: dict) -> bool:
    return free(i) and not i["required"] and bool(NOTES.search(plain(i["label"])))
