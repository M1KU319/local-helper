"""他的一件私事说的是哪一类，一格问的是哪一类。gate.py 用。只认字，不叫模型。

TOPICS 一张表两边用：左边认他的那一条在说什么，右边认这一格在问什么。两边有一类对得上，才算进对了地方；对不上、哪一边认不出，关卡停下来问他。

  asks(where)                   一格的名字、组名、提示问的是哪几类
  tells(line, value, section)   记着的一条里，说到这个值的那一小句是哪几类；那一小句认不出看整条，再认不出看它分在哪一节
  about(text)                   一句话说的是哪几类
  grave(text)                   他这次说的一句里，健康、钱、身份、案底、信仰这几类里的哪几类
  shares(where, text)           格子的名字整个在那句话里，或者有一个实词也在（「鞋码」←「鞋码 42」；「税号填 GB123」）
  traces(text, line, inside)    一段字里带着这一条里的东西：整个就在那一条里；或者那一条里不寻常的一截（四个字以上、病名和案底这样的字、少见的词、长数）、同一个日期在这段字里
号码不在这里，gate.strays 管。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable

import sides
import whose
from cells import BORN, LIVES, NAME_EN, NAME_ZH, WHO_EN, WHO_ZH, plain
from orders import CLAUSE, evened, flat

KIN = (rf"{whose.KIN}|{whose._ROLE}|{whose._ROLE_EN}\b|爸|妈|爹|娘|对象|前[妻夫]|[女男]友|小孩|舅|姑|姨|叔|伯|婶|[表堂][哥弟姐妹]|侄[子女]|外甥|孙[子女]|上司|导师|老师|联系人"
       r"|\b(?:children|kids?|niece|nephew|grand(?:pa|ma|son|daughter|child)|supervisor|tutor)\b")
_NAMES = "|".join((NAME_ZH.pattern, WHO_ZH.pattern, NAME_EN.pattern, WHO_EN.pattern))
_HOME = (rf"{LIVES.pattern}|寄|送[到货]|收货|收件|自提|区域|城市|哪里人|地点|位置|门牌|出发地|上车|哪里?(?:出发|上车|走)|楼号|楼栋|几[号栋楼]|单元|房号|室号|楼层|地区|区县|辖区|商圈|附近|就近|deliver|shipping|post ?to|location|city|street|\bline ?\d|house|residen|pick-?up|depart|where\b.*\b(?:live|stay)"
         r"|building|apartment|\bflat\b|district|borough|\barea\b|region|neighbou?rhood|nearest")
_UNIT = (r"单位|公司|雇主|企业|机构|组织|团体|协会|会所|俱乐部|抬头|开票|发票|付款[方人]|工作|职业|职务|职位|岗位|任职|就职|部门|医院|诊所|医生|就诊|看诊|银行|开户|保险|承保|航空|律师|律所|机关|签发|邀请|接待|主办|赞助|出资"
         r"|employ|compan(?:y|ies)\b|organi[sz]ation|business|firm\b|\bwork(?!shop)|\bjob\b|occupation|profession|position|department|invoice|billing|bill to|payer"
         r"|hospital|clinic|doctor|\bGP\b|surgery|bank\b|insur|airline|carrier|solicitor|lawyer|institut|affiliat|authority|issued|\bhost\b|sponsor|invit|club|society")
_SCHOOL = r"学校|院校|大学|学院|幼儿园|就读|毕业|学历|学位|教育|班级|年级|专业|学生|school|universit|college|nursery|education|qualification|degree|student|\bmajor\b|course of study"
_ABOUT = r"经历|履历|简历|简介|(?:自我|个人|本人)介绍|experience|\bbio\b|about yourself"                      # 讲讲自己的一格：名字、单位、学历、爱好都可以写，健康、钱这些不行

# 一类：他的话里这样说的，格子上这样问的
TOPICS: dict[str, tuple[re.Pattern, re.Pattern]] = {k: (re.compile(a, re.I), re.compile(b, re.I)) for k, (a, b) in {
    "名字": (r"姓名|名字|我叫|本名|曾用名|英文名|中文名|拼音|\bnames?\b|\bcalled\b", rf"{_NAMES}|{_ABOUT}|拼音|称呼|昵称|用户名|户名|抬头|nickname|username|display name|签名|签字|signature|initials"),
    "生日": (r"生日|出生|[年月日]\s*生(?![活产病意])|(?<!\d)\d{6}(?:19|20)\d{9}[\dxX]|岁|年龄|属[鼠牛虎兔龙蛇马羊猴鸡狗猪]|\bborn\b|birth|\baged?\b|years old", rf"{BORN.pattern}|生日|出生|\bDOB\b|年龄|岁数|几岁|周岁|\bage\b|birth"),
    "住址": (r"(?<!入)住(?!院)|住址|地址|家在|搬[到去进]|小区|户籍|户口|籍贯|老家|家乡|房子|邮编|\b(?:lives?|living|moved|resid\w*)\b|\baddress\b|\bhome\b|post ?code|hometown", _HOME),
    "联系的号": (r"电话|手机|邮箱|邮件|微信|(?<![a-z])qq(?![a-z])|微博|账号|车牌|开车|@|phone|mobile|e-?mail|wechat|whatsapp|telegram|number plate|registration",
             r"电话|手机|座机|联系|用户名|username|邮箱|邮件|微信|(?<![a-z])qq(?![a-z])|账号|车牌|车辆|交通|自驾|停车|phone|mobile|\btel\b|contact|e-?mail|wechat|whatsapp|telegram|vehicle|number plate|\bcar\b"),
    "证件": (r"护照|身份证|驾照|驾驶证|通行证|居留[证卡]|证件|社保|税号|台胞证|回乡证|passport|licen[cs]e|\bID\b|identity|residence permit|national insurance", r"护照|证件|身份证|通行证|居留|驾照|驾驶证|社保|税号|签发|有效期|到期|passport|document|identity|\bID\b|licen[cs]e|permit|insurance number|expir|issue"),
    "国籍和入境": (rf"{sides.GRAVE['入境'].pattern}|国籍|入籍|签证|居留|永居|绿卡|移民|难民|庇护|入境|出境|去过|到过|出过国|nationalit|citizen|visa|settled|immigra|refugee|asylum|travell?ed|\bbeen to\b|visited",
              rf"{sides.GRAVE['入境'].pattern}|国籍|国家|公民|签证|居留|移民|入境|出境|去过|到过|旅行|旅游|出行|行程|目的|逗留|停留|抵达|离境|nationalit|citizen|countr|visa|immigra|travel|\btrips?\b|entry|visit|arriv|purpose|\bstay\b|leave to remain"),
    "行程": (r"出发|启程|抵达|到达|返程|回程|回国|航班|机票|车票|高铁|火车|行程|出行|酒店|住宿|入住|退房|旅行|旅游|度假|出差|\b(?:arriv|depart|leaving|flights?|trips?|itinerary|hotels?|holiday|travell?ing)",
           r"入境|出境|离境|出发|启程|抵达|到达|到店|返程|返回|回程|行程|出行|旅行|旅游|来访|住宿|入住|退房|航班|哪[天日][到来走去]|几[号点][到来走去]|arriv|depart|travel|\btrips?\b|\bstay|entry|visit|check-?(?:in|out)|flight|itinerary|hotel"),
    "家里人": (KIN, rf"{KIN}|{_NAMES}|家[人庭属长里]|亲属|同行|联系人|监护|受益|被保|乘客|旅客|住客|客人|成员|担保|关系|family|relative|emergency|contact|guest|passenger|companion|depend[ae]nt|relation|next of kin"),
    "单位": (r"上班|工作|[任就供]职|雇主|单位|公司|职业|职位|职务|岗位|退休|自由职业|在.{1,20}[当做教]|老师|会计|工程师|程序员|设计师|护士|律师|经理|\bwork|employ|\bjob\b|\bI(?:'m| am) an? \w+|occupation|retired|freelanc|manager|engineer|teacher|accountant",
           rf"{_UNIT}|收入|income|{_ABOUT}|背景|background|profile"),
    "学历": (r"学校|大学|学院|中学|小学|高中|幼儿园|毕业|在读|读(?!作)|年级|专业|学位|学历|硕士|博士|本科|大专|school|universit|college|graduat|degree|\bmajor|studen|studies|studied|\bPhD\b|bachelor|master", rf"{_SCHOOL}|{_ABOUT}|背景|background|profile"),
    "钱": (r"月薪|年薪|挣|赚|月入|年入|工资|薪水|收入|存款|积蓄|理财|股票|基金(?!会)|房产|有.{0,6}房(?!间|东|客)|买了?.{0,4}房(?!间|东|客)|资产|欠|贷款|房贷|车贷|债|信用卡|公积金|(?<!免)税|退休金|补助|低保|salary|income|\bearn|savings|loan|debt|mortgage|\btax|assets|\bowe|benefits?\b|pension",
          r"薪|工资|收入|存款|资金|财产|资产|财务|经济|贷|负债|债|信用|税|房产|不动产|名下|公积金|付款|支付|salary|income|earn|savings|funds?\b|financ|assets|loan|debt|mortgage|\btax|\bpay(?:slip|ment)?\b|credit|benefits?\b|pension"),
    "健康和饮食": (rf"{sides.GRAVE['健康'].pattern}|病|药|医院|医生|住院|治疗|开刀|搭桥|支架|钢[钉板]|心理|流产|[抑躁]郁|焦虑|失眠|乙肝|丙肝|病毒携带|携带者|阳性|血[压糖脂型]|骨折|中风|近视|色盲|轮椅|拐杖|助听|腿脚|听力|视力|月经|备孕|身高|体重|抽烟|吸烟|喝酒|戒[烟酒]|忌口|[不只]能?吃|(?:在|要|常|每天|天天)吃|吃素|素食|清真"
                  r"|胆固醇|doctor|hospital|medic|pills?\b|insulin|therap|counsell|depress|anxi|surgery|miscarr|wheelchair|deaf|blind|smok|alcohol|drink|vegan|vegetarian|halal|kosher|diet|\btakes?\b.{1,30}\b(?:daily|every|twice|once)\b|tablets?|(?:can't|cannot|don't) eat|gluten|lactose|\bheight\b|\bweight\b",
                  rf"{sides.GRAVE['健康'].pattern}|过敏|症状|主诉|菜|要求|病|药|健康|身体|饮食|忌口|餐|吃|口味|医|就诊|治疗|视力|听力|残|特殊|照顾|无障碍|轮椅|协助|身高|体重|血型|吸烟|抽烟|喝酒|饮酒|怀孕|allerg|medic|health|diet|meal|food|menu|conditions?\b(?! of)|disab|accessib|access (?:need|require)|special (?:need|requirement|request|assist)|\bneeds\b|requirements?\b|assist|smok|alcohol|drink|height|weight|blood"),
    "案底": (rf"{sides.GRAVE['犯罪'].pattern}|醉驾|酒驾|官司|被告|原告|起诉|仲裁|坐过?牢|服刑|缓刑|罚款|吊销驾照|lawsuit|\bsued\b|\bcourt (?:case|order|hearing|summons)|\bto court\b|jail|prison|probation|drink.driving|\bfined\b", rf"{sides.GRAVE['犯罪'].pattern}|官司|法律|诉讼|仲裁|品行|court|legal|lawsuit|character|criminal"),
    "宗教政治": (r"信(?:佛|教|主|奉|基督|天主|伊斯兰|道|仰|神)|佛教|基督|天主|穆斯林|伊斯兰|道教|教徒|教会|(?<![上下这几个])礼拜(?![一二三四五六日天])|党员|入党|共青团|团员|政治|选举|投过?票|抗议|游行|取向|同性|[双性]恋|跨性别|出柜|变性"
               r"|buddhis|christianity|\b(?:a|am|'m|as|be|is|devout) christian|catholic|muslim|islam|jewish|hindu|sikh|atheis|\bchurch\b(?! (?:street|st|road|rd|lane|hill|view|avenue|close)\b)|mosque|religio|politic|party member|\bvoted?\b|protest|\bgay\b|lesbian|bisexual|\btrans\b|\bqueer\b", r"宗教|信仰|教派|政治|党派|取向|religio|faith|belief|politic|party|orientation|sexuality"),
    "个人情况": (r"妻子?|丈夫|老[婆公]|太太|爱人|husband|wife|性别|(?<!子)[男女]性?(?![朋儿])|已婚|未婚|单身|离[过了]?[婚异]|结[过了]?婚|再婚|丧偶|民族|[汉回满藏壮苗]族|维吾尔|\b(?:fe)?male\b|gender|married|single|divorced|widow|ethnic", r"性别|称谓|称呼|先生|女士|婚姻|婚否|配偶|民族|族裔|gender|\bsex\b|title|marital|ethnic|salutation"),
    "语言爱好": (r"会[说讲]|母语|语言|[汉英法德日韩俄粤]语|中文|英文|普通话|方言|爱好|喜欢|speak|language|native|hobb|\blikes?\b|enjoy|interest|fluent", rf"语言|母语|语种|爱好|兴趣|特长|技能|理由|原因|动机|\breasons?\b|\bwhy\b|motivat|languages?|hobb|interest|skill|{_ABOUT}"),
}.items()}
GRAVE = {k: TOPICS[k][0] for k in ("健康和饮食", "钱", "案底", "宗教政治")} | {      # 他随口说的里，这几类也只进问它的格子。身份只认有没有被拒过、是什么居留身份，不认「填签证表」「3 月入境」
    "国籍和入境": re.compile(rf"{sides.GRAVE['入境'].pattern}|入籍|永居|绿卡|移民|难民|庇护|居留身份|黑户|settled status|immigra|refugee|asylum|citizenship", re.I)}
SECTION = {"身份": {"名字", "生日", "证件", "国籍和入境", "个人情况"}, "家人和朋友": {"家里人"}, "住处和联系方式": {"住址", "联系的号"}, "健康": {"健康和饮食"}, "工作和学习": {"单位", "学历"}}

# 一格的名字里这些字不说明问的是什么
EMPTY = re.compile(r"您|你|我们?|他|的|了|吗|呢|是|从|在|过|和|或者?|及|与|以及|等|有没有|是否|有无|有|没有|不|哪[里儿些个种]?|什么|怎么样?|如何|为什么|多少|请问?|填写?|输入|选择?|勾选|写明?|本人|本次|个人|用户|信息|情况|资料|内容|说明|其[他它]|附加|补充|相关|具体|详细"
                   r"|目前|现在|当前|以前|曾经?|地方|方面|时间|日期|名称?|号码?|编号|必填|选填|可选|需要|想要?|要|可以|能|知道|告诉|了解|这[个里些]?|那[个里些]?|一下|一个|个|项|第|次|年|月|日|天"
                   r"|\b(?:your|you|yours|please|enter|select|choose|tell|about|what|which|where|when|have|this|that|with|from|information|details?|other|another|any|optional|required|name|number|date|time|know|hear|heard|here|there|would|like|want|need|does|been|were|will|more|than|then|them|they|only|first|last|full|type|provide|write|fill|give|also)\b", re.I)


DAY = re.compile(r"\d{4}\D{1,3}\d{1,2}\D{1,3}\d{1,2}|\d{1,2}\D{1,3}\d{1,2}\D{1,3}\d{4}|(?<!\d)(?:19|20)\d{6}(?!\d)")                       # 夹在一段字里的一个日期


def norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s).replace("’", "'")


def asks(where: str) -> set[str]:
    return {k for k, (_, cell) in TOPICS.items() if cell.search(whose.plain(where)) or cell.search(plain(where))}


def about(text: str) -> set[str]:
    got = {k for k, (his, _) in TOPICS.items() if his.search(whose.plain(text))}
    return got - {"名字"} if "家里人" in got else got                       # 「妈妈的名字是王芳」：说的是家里人，不是他自己的名字


def tells(line: str, value: str, section: str | None, inside: Callable[[str, str], bool]) -> set[str]:
    part = [c for c in CLAUSE.split(evened(line)) if flat(value) and inside(value, c)]
    return set().union(*map(about, part)) or about(line) or SECTION.get(section or "") or about(section or "")


def grave(text: str) -> set[str]:
    return {k for k, p in GRAVE.items() if p.search(norm(text))}


def shares(where: str, text: str) -> bool:
    if len(flat(where)) > 1 and flat(where) in flat(text):
        return True
    t = norm(text).casefold()
    words = re.findall(r"[一-鿿]{2,}|[a-z]{4,}", EMPTY.sub(" ", norm(where).casefold()))
    return any((w in t) if w.isascii() else any(w[n:n + 2] in t for n in range(len(w) - 1)) for w in words)


def rare(chunk: str) -> bool:
    """不寻常的一截：碰巧一样的可能不大。常见的词、公开的地名（旅游、上海）不算。"""
    if re.fullmatch(r"[\d\W]+", chunk):
        return not re.fullmatch(r"(?:19|20)\d\d", chunk)
    if len(chunk) > 3 and not chunk.isascii() or grave(chunk):
        return True
    from local_helper import open_names, pseudonym      # 加载要大半秒，用得着才加载
    return not (open_names.place(chunk) or pseudonym.public(chunk) or chunk.casefold() in pseudonym._english() or pseudonym._words().get(chunk, 99) < 9)


def traces(text: str, line: str, inside: Callable[[str, str], bool]) -> bool:
    if not (t := flat(text)) or len(t) < 2 or t.isdigit() and len(t) < 3:
        return False
    if inside(text, line):
        return t.isdigit() or rare(t)
    if any(inside(m[0], line) for m in DAY.finditer(norm(text))):
        return True
    words = [m[0] for m in re.finditer(r"[一-鿿]+|[a-z]{4,}|\d{3,}", norm(line).casefold())]
    chunks = [w for w in words if w.isascii() and w in t] + [w[a:b] for w in words if not w.isascii() for a in range(len(w)) for b in range(a + 2, min(len(w), a + 8) + 1) if w[a:b] in t]
    return any(map(rare, sorted(set(chunks), key=len, reverse=True)))
