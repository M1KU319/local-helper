"""健康、犯罪、入境这几样，一句话说的是有还是没有。格子里填的「是 / 否」和他的话对得上才直接填，反着的、看不出的弹框问他（gate.fill）。

每个字都要有着落才算认出来：去掉说的那几样（THINGS）、直接连着它的否定（「没被拒签过」）、下面几张词表里不影响有没有的字，还剩下字的就是看不出，None。
没有认出否定，不等于是「有」。词表短，认不出就多问他一句。

  grave(words)               说到健康、犯罪、入境里的哪几样
  side(text, kinds)          他的一段话说的是有（True）、没有（False）、看不出（None）
  states(label)              一句声明、同意里替他说了有还是没有的（「我声明没有犯罪记录」）是哪几样；「同意处理健康资料」不是。fact：去掉声明、确认这些字
  asking(question, kinds)    格子、它问的话：答「是」等于说有，还是说没有（「我没有犯罪记录」）
  short(text)                整段就是一个短答（「没有」「No, never」「2 次」）：有还是没有
  claimed(label, group, value, check, kinds)      格子里填了这个，等于说有还是没有
  answered(text, asked, kinds)                    他回的短话，照它问的那几句，说的是有还是没有
  covers(said, question, kinds, yes)              说的和问的是不是同一样东西：「没逾期过」不是「没被拒签过」，「有高血压」不是「有传染病」
"""

from __future__ import annotations

import re

import whose
from orders import CLAUSE, evened, flat

GRAVE = {k: re.compile(p, re.I) for k, p in {
    "健康": r"健康|身体|疾病|患病|[患生得]过?病|病史|传染病?|不?过敏|残疾人?|怀孕|孕[期妇]|妊娠|手术|精神(?:疾?病|障碍|状况)|慢性病|高血压|糖尿病|心脏病|肺?结核|肝炎|艾滋病?|癌症?|肿瘤|哮喘|癫痫|抑郁症"
           r"|health|medical|disease|illness|disab|pregnan|allerg|tubercul|hypertension|blood pressure|diabet|hepatitis|\bhiv\b|\baids\b|cancer|asthma|epilep|heart condition",
    "犯罪": r"犯[过了]?罪|刑事|案底|前科|判[过了]?刑|定罪|逮捕|被捕|拘留|违法|处罚|诉讼|非法(?!滞留|入境|居留|停留)|恐怖|吸毒|毒品|crim|convict|arrest|offen[cs]e|terror|\bdrugs?\b",
    "入境": r"被?拒[过了]?签|拒绝入境|被拒|逾期|滞留|驱逐|遣返|遣送|吊销|非法(?:滞留|入境|居留|停留)|refus|\bdenied\b|overstay|deport|removed from"}.items()}
# 每一样东西：是哪一样里的、叫法、算在哪一样里面。说没有：问的每一样，他说的要是它，或者它算在里面的那一样；说有：他说的那一样，要是问的，或者算在问的里面
THINGS = {t: (k, re.compile(p, re.I), up) for k, t, p, up in (
    ("健康", "病", r"疾病|患病|[患生得]过?病|病史|medical|disease|illness|(?:健康|身体)问题|health (?:condition|problem|issue)", None), ("健康", "慢性病", r"慢性|chronic", "病"),
    ("健康", "传染病", r"传染|infectious|contagious", "病"), ("健康", "精神病", r"精神(?:疾?病|障碍)|mental", "病"), ("健康", "抑郁症", r"抑郁症", "精神病"),
    ("健康", "高血压", r"高血压|hypertension|high blood pressure", "慢性病"), ("健康", "糖尿病", r"糖尿病|diabet", "慢性病"), ("健康", "心脏病", r"心脏病|heart condition", "慢性病"),
    ("健康", "哮喘", r"哮喘|asthma", "慢性病"), ("健康", "癫痫", r"癫痫|epilep", "慢性病"), ("健康", "癌", r"癌|肿瘤|cancer", "病"), ("健康", "结核", r"结核|tubercul", "传染病"),
    ("健康", "肝炎", r"肝炎|hepatitis", "传染病"), ("健康", "艾滋", r"艾滋|\bhiv\b|\baids\b", "传染病"), ("健康", "过敏", r"过敏|allerg", None), ("健康", "残疾", r"残疾|disab", None),
    ("健康", "怀孕", r"怀孕|孕[期妇]|妊娠|pregnan", None), ("健康", "手术", r"手术", None),
    ("犯罪", "犯罪", r"犯[过了]?罪|刑事|案底|前科|判[过了]?刑|定罪|crim|offen[cs]e|convict", None), ("犯罪", "拘捕", r"逮捕|被捕|拘留|arrest", None),
    ("犯罪", "违法", r"违法|(?<!刑事)处罚|非法(?!滞留|入境|居留|停留)", None), ("犯罪", "诉讼", r"诉讼", None), ("犯罪", "恐怖", r"恐怖|terror", None), ("犯罪", "毒品", r"吸毒|毒品|\bdrugs?\b", None),
    ("入境", "被拒", r"被拒(?!签|绝入境)|(?:refus|\bdenied\b)(?![^,.;]*\b(?:visa|entry|enter))", None),
    ("入境", "拒签", r"拒[过了]?签|(?:refus|\bdenied\b)(?=[^.;]*\bvisa)|\bvisa refus", "被拒"), ("入境", "拒绝入境", r"拒绝入境|(?:refus|\bdenied\b)(?=[^.;]*\b(?:entry|enter)\b)", "被拒"),
    ("入境", "逾期", r"逾期|滞留|overstay", None), ("入境", "遣返", r"驱逐|遣返|遣送|deport|removed from", None), ("入境", "吊销", r"吊销", None), ("入境", "非法入境", r"非法(?:入境|居留|停留)", None))}
TOPIC = re.compile(r"(?:健康|身体)(?!问题)|精神状况|\b(?:health\w*|medical)\b(?! (?:condition|treatment|problem|issue))", re.I)      # 只说了是哪方面，没说有什么：「身体健康」

_WORD = "(?:" + "|".join(p.pattern for p in GRAVE.values()) + r")[a-z]*+"
_ANY = rf"{_WORD}(?:(?: (?=[a-z]))?(?!被){_WORD})*"                             # 「刑事犯罪」「criminal convictions」是一样
NOT = re.compile(r"不|没|无|未|非(?!法)|否|别|\b(?:no|not|never|none|nor|neither|without|false|nil|nope|cannot)\b|n't\b", re.I)
_NOT = r"(?:没有?|无|未曾?|不(?:曾|存在|具有|患有|是|(?=过敏))|非(?!法)|\b(?:no|not|never|none|nor|neither|without)\b|n't\b)"
_FILL = (r"(?:有|被|受到?|遭|过|得|患|犯|做|曾|因|任何|什么|哪个|国家|其[他它]|重大|严重|慢性|遗传|这[些类样]|那[些类样]|上述|以上|以下|下列|的|\s|\b(?:been|be|have|has|had|having|am|is|are|was|were|ever|any|an?|the|of|by|previous(?:ly)?|prior"
         r"|known|other|such|suffer(?:ed|ing)?|from|serious|major|chronic|current(?:ly)?|get|got|to|past|with|infectious|contagious|history|records?)\b)")
_TAIL = r"(?:记录|史|经历|情况|的|过|[两几三这那]|[项样个]|\s|\b(?:history|records?|conditions?|a|an|visas?|entry|for|to|any|of)\b)"
_MORE = (rf"(?:{_TAIL}*(?:(?:或者?|\bor\b)\s*+{_FILL}*|(?:和|、|及|以及|与|/|\band\b)\s*(?!被|有))|\s+(?:of|by|for|from|with|to)\s+(?:any |an? |the )?)")      # 否定管到后面的几样；「没有犯罪记录、被拒签过」的后一半不归它管
JOINED = re.compile(rf"{_NOT}{_FILL}*{_ANY}(?:{_MORE}{_ANY})*{_TAIL}*|{_ANY}(?:记录|史|经历|情况|的[事话]?|这?回?事|\s|history|records?)*+[:：]?\s*+(?:都|是|也|全|从来)*(?:没有?过?|无|否|none|no|nil)\W*$", re.I)      # 「没被拒签过」「没有犯罪记录和拒签史」；「犯罪记录：无」
LISTED = re.compile(rf"(?<=[a-z]),\s*(?:or\s+|and\s+)?(?={_ANY}\b[^,.;]*\b(?:or|and)\b|(?<=, or ){_ANY}|(?<=, and ){_ANY})", re.I)                             # 「arrested, convicted or charged」是一串，不是三小句
ASKING = re.compile(r"有无|有没有|是否|是不是|有否|有或(?:没有|无)|有/无|是/否|\byes ?(?:/|or) ?no\b|\b(?:whether )?or not\b|过没有?(?=\W*$)"
                    r"|(?:如果?|若|要是)?(?:没有|无)(?:的话|者|则)?\s*[，,]?\s*(?:请|可以?|就)?(?:填写?|写|选|勾|留空|跳过|不填)[^，。；）)]{0,6}|\bif (?:none|not|no)\b[^.)]*", re.I)      # 问法里的这些不是说没有

# 不影响有没有的字
COUNTRY = r"英国|美国|法国|德国|中国|韩国|泰国|日本|加拿大|澳大利亚|澳洲|新西兰|新加坡|意大利|西班牙|瑞士|荷兰|俄罗斯|印度|申根|欧盟|香港|\b(?:uk|united kingdom|usa|united states|canada|australia|new zealand|france|germany|japan|ireland|schengen)\b"
WHEN = (r"[\d一二两三四五六七八九十几]+|[年月日号次]|年[初底]|[去前今]年|上个月|以前|之前|过去|最近|\b(?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec"
        r"|once|twice|years?|months?|last|past|ago)\b")
SAY = r"我自己|本人|自己|我|从来?|一直|真的|确实|都|也|是|的|了|过|啊|\b(?:i|my|have|had|am|been|do|did|ever|really|also|before|or|and|charged?|visas?|entry|any|to|by|the|a)\b|'(?:ve|m|d)\b"      # 他说没有的那一句里
NONE_OF = rf"{SAY}|什么|任何|既往"
HAD = rf"{WHEN}|{SAY}|对[^\W\d_]{{1,6}}(?=过敏)|(?<=allergic )to [a-z ]+|{COUNTRY}|有|被|受到?|遭到?|曾经?|得|患|犯|做|在|国家|签证|申请|记录|史|经历|\b(?:was|were|got|in|on|at|from|for|of|an|when|applying|application|country|history|records?)\b"      # 他说有的那一句里
ASK = (rf"次数|您|你|申请人|请问?|选择|说明|如有|若有|入境|出境|境外|地区|任何|下列|以下|上述|哪[些个]|其[他它]|存在|严重|重大|慢性|目前|现在|当前|包括|含|或者?|和|及|以及|与|内|近|里|吗|原因|日期|时间|详情|情况|既往|这|样|[个项]|必填"
       r"|\b(?:has|you|your|applicant|be|are|is|does|countries|including|enter|leave|remain|border|applications?|applied|previous(?:ly)?|within|records?|offen[cs]es?|treatment|conditions?|problems?|issues?|known|serious|major|chronic|infectious"
       r"|contagious|current(?:ly)?|suffer(?:ed|ing)?|other|following|please|select|state|anywhere|that|it|true|number|how|many|times|reasons?|dates?|details|yes|received?|require|with|abroad|overseas|immigration|if|give)\b" + rf"|{HAD}")
LIMITS = re.compile(r"(?:过去|最近|近|前)\s*[\d一二两三四五六七八九十几]+\s*个?[年月]|[\d一二两三四五六七八九十]+\s*个?[年月](?:以|之)?[内来]|\b(?:last|past|within)\b[^,.;]{0,16}\b(?:years?|months?)\b|\bsince\b|严重|重大|目前|现在|当前|\b(?:serious|major|current(?:ly)?)\b", re.I)
ANYWHERE = re.compile(r"任何|其[他它]国|包括|\b(?:any (?:other )?country|anywhere|including|other countr)", re.I)
ME = re.compile(r"我|本人|\b(?:i|my)\b", re.I)
WE = re.compile(r"我们|同行|一起去|替(?!我)|代(?:[填办理]|为)|的人|(?-i:(?<!am )(?<!is )(?<!'m )\b(?!United|New|South|Hong)[A-Z][a-z]+ [A-Z][a-z]+\b)|\b(?:we|on behalf)\b", re.I)      # whose.anyone 之外，也说不准是他一个人的
NAMED = re.compile(r"(?:^|[\W叫是给帮替和跟陪])(?<!我叫)(?<!我是)(?![叫是给帮替和跟陪]|马上)((?:(?![我你他她它这那])[一-鿿]){2,4}?)(?=\W|\d|$|[是住今说有没要也在的填办申买订写])")                # 像是点了名的人，姓由 pseudonym 认
MINE = re.compile(r"\W*(?:我自己|我|本人)(?:叫|姓|是|住|出生|今年|去年|前年|以前|之前|曾|从|\d|申请|去过|工作|上班|毕业|打算|准备|要去|想去)|\W*(?:my name is|i(?: am|'m| was| live| lived| work| worked| applied| apply| went| visited| study| studied| travelled| plan))\b", re.I)      # 以他本人为主语开头的一小句
_N = r"(?:\d+|[一二两三四五六七八九十半几]{1,3})"
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
# 只在说这一趟、这张表的字：去掉它们，剩下的只有公开的地名，这一小句就没有说到别人。「两个人」「小满去」「如果」都会剩下字
TRIP = re.compile(rf"https?://[^\s，,。；;]+|我?(?:一个人|自己|独自)|[帮给替]我(?=[把填办看写打申])|我(?=[要想打准计去从到])"
                  rf"|{_N}\s*(?:个?多?(?:星期|礼拜|月|小时|工作日)|周|天|晚上?|夜|日|号|年|次|趟|份|张)(?:左右|以内|[初底中])?|\d[\d\-/.:]*|[上下这本]个?(?:月|周|星期|礼拜)[初底中]?|[今明后]年|[今明后]天"
                  r"|出发|启程|动身|返回|返程|回来|回国|回程|抵达|到达|离开|入境|出境|单次|多次|往返|旅游|旅行|度假|探亲|出差|开会|读书|上学|留学|游玩|玩|短期|停留|逗留|待|去过|到过|以前|之前|去|到|从(?!化)|飞|走"
                  r"|(?:网站|网页|表格?)[上里]|签证|申请表?|表格?|[这那][张份个]|网站|网页|打开|填(?:好|完|写)?|办(?:好|完|理)?|把|请|麻烦|一下|的(?!黎)|在|先别交|别交|要|想|打算|准备|计划"
                  rf"|\b(?:\d{{1,2}}(?:st|nd|rd|th)?(?: of)? {_MONTH}|{_MONTH} \d{{1,4}}|in {_MONTH}|my (?=visa|trip|form|application)|i(?:'m| am|'ll| will|(?= (?:leave|go|fly|travel|depart|return)\b))|(?:by|for) myself|on my own|(?:one|two|three|four|five|six|seven|eight|nine|ten|a few) (?:days?|weeks?|months?|nights?)"
                  r"|for|from|to|on|in|at|the|an?|this|please|fill(?:ing)?|out|complete|open|visa|application|form|trip|go(?:ing)?|travel(?:l?ing)?|fly(?:ing)?|leav(?:e|ing)|depart(?:ing)?|return(?:ing)?|back|alone|solo|single|multiple|entry|tourism|tourist|holiday|vacation|business|study(?:ing)?|days?|weeks?|months?|nights?|and)\b", re.I)
FOR_ME = re.compile(r"[帮给替]我|\b(?:for|help) me\b", re.I)      # 「帮我填好」里的「我」是叫谁办，不是在说谁
LEAD = re.compile(r"\W*(?:另外|还有|对了|补充一下|also|by the way)\W*", re.I)
TITLE = re.compile(r"(?:记录|史|经历|情况|\b(?:records?|history))\W*$", re.I)                    # 只是个名目：「犯罪记录」「my criminal record」
HAS = re.compile(r"有|被|受|遭|过(?!敏)|\b(?:have|has|had|was|were|been|got)\b|'ve\b", re.I)
ABOUT = re.compile(r"^\W*(?:(?:我?[说指讲]的?|[那这就])?是|不是|我[指说]|才怪|开玩笑|骗你|逗你|假的|你猜|希望|但愿|好像|大概|可能|也许|应该(?=\W*$|[是没有])|吧\W*$|(?:just )?kidding|(?:that|it|this) (?:was|is)|(?:that|it)'s|not really|not sure|maybe|probably|i (?:mean|think|guess|hope)\b)"
                   r"|[说记写填搞弄]错|[瞎乱]说|记不[清得]|不(?:太)?(?:记得|确定|清楚)|梦", re.I)      # 后面的一小句是在说前面那一句：说的是谁、说错了、拿不准
HEALED = re.compile(r"[得患]过(?!敏)|过敏过|曾|以前|好了|治好|痊愈|\b(?:had|used to|cured|recovered)\b", re.I)
EVER = re.compile(r"曾|过(?!敏)|过敏过|史|记录|经历|既往|\b(?:ever|history|had|previous|past)\b", re.I)
ELSE = re.compile(r"其[他它]|别的|other|another|else", re.I)
NARROW = re.compile(rf"重大|严重|遗传|刑事|这[些类样个]|那[些类样个]|上述|以上|以下|下列|目前|现在|当前|\b(?:serious|major|current(?:ly)?|such|drugs?|food|{ELSE.pattern})\b|{ELSE.pattern}", re.I)
_ALLERGEN = r"食物|食品|药[物品]|青霉素|头孢|磺胺|阿司匹林|麻醉[药剂]?|花粉|花生|坚果|海鲜|虾蟹?|螃蟹|牛奶|乳制品|鸡蛋|小麦|麸质|大豆|芒果|酒精|乳胶|尘螨|粉尘|猫毛|狗毛|紫外线"
ALLERGIC = re.compile(rf"对([^\W\d_不没]{{1,8}}?)(?=过敏)|((?:{_ALLERGEN})(?:(?:以及|或者?|[和与及、])(?:{_ALLERGEN}))*)(?=过敏)")      # 对什么过敏。没写「对」的只认这些：「朋友花生过敏」里的「朋友」要留着
SAVE = re.compile(r"除[了去开非]|唯一|但|不过(?!敏)|可是|就|只|仅|[一1两2二]次|那次|\b(?:except|apart from|other than|aside from|unless|but|only|once|twice|however)\b", re.I)      # 说没有的那一句，前后跟着例外
APART = re.compile(r"\W*(?:但|可是|不过|而且|后来|另外|去年|前年|我|有|得过|患|\d|but\b|however\b|i\b|in \d)", re.I)      # 另起一头说的一小句

NO = re.compile(r"(?:我|以上|这[几些][条样个项]|[两三几][条样个项]|都|全|均|皆|也|从来?|一直)*(?:没有?过?|没得过|无|否|不是|从未有?过?|不存在)(?:上述|以上|此类?|这种)?(?:情况)?[的了啊]*|不适用"
                r"|no|nope|never|none(?: of (?:the above|these|them))?|not applicable|n|n/a|nil|false|(?:no )?i (?:have ?n[o']t|do ?n[o']t|am not|did ?n[o']t|have never|never have)", re.I)
YES = re.compile(r"(?:我)?(?:有|有的|有过|是|是的|对|对的|曾有|曾经有过|得过|患过)[啊]?|y|yes|yep|yeah|true|(?:yes )?i (?:have|do|did|am)", re.I)
ALL_YES = re.compile(r"(?:[两三几这][几些]?[条样个项])?(?:都|全都?|均)(?:有|是)[的过]?|both|all of (?:them|these)|yes to (?:both|all)", re.I)
TIMES = re.compile(r"[1-9]\d{0,2}|(?:[1-9]\d?|[一两二三四五六几])\s*次|once|twice", re.I)      # 问几次的格子


def grave(words: str) -> set[str]:
    """说的是健康、犯罪、入境里的哪几样。"""
    return {k for k, p in GRAVE.items() if p.search(words)}


SWEAR = re.compile(r"(?:我|本人)?(?:在此|郑重|谨此)*(?:声明|确认|承诺|保证|证明|同意|确保)[:：，,]?|以上.{0,6}(?:属实|真实)|(?:情况)?属实|\bi (?:hereby )?(?:confirm|declare|certify|agree|state|swear)(?: that)?\b", re.I)


def fact(label: str) -> str:
    return SWEAR.sub(" ", label)


def states(label: str) -> set[str]:
    return {k for m in re.finditer(rf"(?:{_NOT}|有|患|曾|得过|\b(?:have|had|has|been)\b){_FILL}*({_ANY})", evened(label), re.I) for k in grave(m[1])}


def clear(x: str, words: str) -> bool:
    """去掉说的那几样、words 里的字、标点（问号除外），什么都不剩。"""
    return not re.sub(rf"{_ANY}|{words}|[^\w?？]|_", "", x, flags=re.I)


def bearing(x: str, kinds: set[str], yes: str, no: str) -> bool | None:
    """这一小句说的那一样是有、是没有。yes、no：两种说法里各自放过的字。对什么过敏不影响有没有，covers 比。"""
    x = ALLERGIC.sub("", x)
    if not NOT.search(x):
        return True if clear(x, yes) else None
    rest = JOINED.sub(" ", x)
    return False if not NOT.search(rest) and not kinds & grave(rest) and clear(rest, no) else None


def one(sides: list[bool | None]) -> bool | None:
    """几处都在同一边的是哪一边；没有、不在一边、有看不出的，都是看不出。"""
    return sides[0] if len(set(sides)) == 1 else None


def clauses(text: str) -> list[list[str]]:
    """一段话里的一句一句，每句里的一小句一小句。"""
    out = [[]]
    for x in CLAUSE.split(LISTED.sub(" or ", TOPIC.sub(" ", evened(text)))):
        out[-1] += [x] * bool(flat(x))
        if re.search(r"[。！!？?\n.]\s*$", x):
            out.append([])
    return [s for s in out if s]


def known(x: str) -> bool:
    """这一小句每个字都认得，又没说到别人：说的还是他本人。"""
    return short(x) is not None or bool(LEAD.fullmatch(x)) or clear(x, HAD) or bearing(x, set(GRAVE), HAD, NONE_OF) is not None


def others(x: str) -> bool:
    """说到了别人：亲属、朋友、同行的人、他、她，点了名的人。"""
    from local_helper import pseudonym                             # 加载要三分之一秒，前面还有别的话时才用得着
    return bool(whose.anyone(x) or WE.search(x)) or any(pseudonym._surname_len(m[1]) for m in NAMED.finditer(x))


def trip(x: str) -> bool:
    """这一小句只在说这一趟、这张表：每个字都认得，剩下的只有公开的地名（和人名同一个写法的不算）。"""
    from local_helper import open_names                            # 加载要大半秒，前面还有别的话时才用得着
    return all(open_names.place(w, sure=False) for w in re.findall(r"\w+", TRIP.sub(" ", x)))


def himself(before: list[str], front: list[str], x: str) -> bool:
    """这一小句说的是他本人：自己有主语；或者同一句里前面的每一小句（front）都认得、都是说他的。同一段话里前面的整句（before）提到了别人，这一句里又没有他本人作主语的，不知道说的是谁。"""
    if ME.search(x):                                               # x 里每个字都认得才会走到这里，「我妈」「我朋友」过不了
        return True
    mine = [bool(MINE.match(p)) and not others(p) for p in front]
    return all(m or known(p) or trip(p) for m, p in zip(mine, front)) and (any(mine) or any(ME.search(FOR_ME.sub("", p)) for p in front) or not any(others(p) for p in before))


def about(after: str) -> bool:
    """紧跟的一小句是在说前面那一句；或者只剩一个人（「被拒签过，我妈」）。"""
    return bool(ABOUT.search(after)) or bool(whose.PEOPLE.search(after)) and not flat(re.sub(rf"{whose.PEOPLE.pattern}|[我的啊呢]", "", after, flags=re.I))


def side(text: str, kinds: set[str], kept: bool = False) -> bool | None:
    """说到这几样的每一小句都在同一边、说的都是他本人才算。前后挨着的一小句会改它意思的看不出：说没有的，跟着例外（「没被拒签过，就一次」）；说有的，旁边有否定、又不是另起一头（「被拒签过？从来没有」）；
    后面那一小句是在说这一句的（「被拒签过，是我妈」「……，开玩笑的」）。只提了名目的（「犯罪记录」）不是有。kept：记着的一条，开头的「他」就是他本人。"""
    if kept:
        text = whose.HIM.sub("我", evened(text))
    parts, out, told = clauses(text), [], []
    every = [x for s in parts for x in s]
    for s in parts:
        for n, x in enumerate(s):
            if not kinds & grave(x):
                continue
            k = len(told) + n
            before, after = every[k - 1] if k else "", every[k + 1] if k + 1 < len(every) else ""
            got = bearing(x, kinds, HAD, NONE_OF)
            reach = NOT.search(before) and not APART.match(x) or NOT.search(after) and not grave(after)
            save = SAVE.search(before) and not grave(before) or SAVE.search(after) and not grave(after)
            unsure = got and (reach or TITLE.search(x) and not HAS.search(x)) or got is False and save or about(after)
            out.append(None if unsure or got is not None and not himself(told, s[:n], x) else got)
        told += s
    return one(out)


def asking(question: str, kinds: set[str]) -> bool | None:
    parts = [x.rstrip("?？ ") for s in clauses(ASKING.sub(" ", question)) for y in s for x in re.split(r"[:：\n]", y) if kinds & grave(x)]
    return one([bearing(x, kinds, ASK, ASK) for x in parts])


def short(text: str) -> bool | None:
    parts = [p for x in re.split(r"[，,。.!！；;\n]+", evened(text)) if (p := x.strip())]
    return one([False if NO.fullmatch(p) or p == "0" else True if YES.fullmatch(p) or ALL_YES.fullmatch(p) or TIMES.fullmatch(p) else None for p in parts])


def claimed(label: str, group: str, value: str, check: bool, kinds: set[str]) -> bool | None:
    """问的带着期限、国家、程度的（「过去十年」「被英国拒签」「严重疾病」）：填的是说有，他说的那一回算不算在里面看不出。"""
    q = label if kinds & grave(label) else group
    if check:
        means = asking(q, kinds) if q == label or not NOT.search(label) else short(label)
        got = means if value == "勾上" or means is None else not means
    elif kinds & grave(value):                                     # 填的自己就是一句整话，不看怎么问的
        got = side(value, kinds)
    else:
        means, v = asking(q, kinds), short(value)
        got = None if means is None or v is None else v is means
    return None if got and (LIMITS.search(q) or re.search(COUNTRY, q, re.I) and not ANYWHERE.search(q)) else got


def answered(text: str, asked: str, kinds: set[str]) -> bool | None:
    """text：他那一整段话，要整段就是一个短答。问法带否定的（「你没有犯罪记录，对吗？」）看不出；问了两样以上，他只回「有」的，也看不出是哪一样。"""
    got = short(text) if asking(asked, kinds) is True and not re.fullmatch(r"[\W\d]*", text) else None      # 只回一个数字的，多半是在挑第几个
    several = len([x for x in asked.splitlines() if x.strip()]) > 1 or len(things(asked, set(GRAVE))) > 1
    return None if got and several and not ALL_YES.fullmatch(flat(text)) else got


def things(text: str, kinds: set[str]) -> set[str]:
    return {t for t, (k, p, _) in THINGS.items() if k in kinds and p.search(evened(text))}


def within(t: str | None) -> set[str]:
    """它自己，和它算在里面的那几样。"""
    return {t} | within(THINGS[t][2]) if t else set()


SORTS = dict.fromkeys(("食物", "食品"), "花生|坚果|海鲜|虾|蟹|牛奶|乳制品|鸡蛋|小麦|麸质|大豆|芒果") | dict.fromkeys(("药物", "药品"), "青霉素|头孢|磺胺|阿司匹林|麻醉")      # 说对花生过敏的，问有没有食物过敏，是有


def allergens(text: str) -> set[str]:
    """写明了对什么过敏的：食物、花生。"""
    return {t for m in ALLERGIC.finditer(evened(text)) for t in re.split("以及|或者?|[和与及、]", m[1] or m[2]) if t}


def covers(said: str, question: str, kinds: set[str], yes: bool) -> bool:
    """说有：以前得过的，不当现在有，问的是以前有没有过才算。说没有：带着把范围说窄的字（「没有严重疾病」），问的也得带着同一个；「其他」是说有一个，不算。
    对什么过敏：问的写明了哪一样的，他说的得是它，或者是它里面的一样（花生是食物，SORTS）；他只说「没有过敏」的，哪一样都没有。"""
    his, asks = things(said, kinds), things(question, kinds)
    to, of = allergens(said), allergens(question)
    sort = any(re.search(SORTS[q], t) for q in of & SORTS.keys() for t in to)
    if of and not (to & of or sort if yes else to >= of or not to) or to and not of and not yes:
        return False
    if yes:
        return any(asks & within(t) for t in his) and not ("健康" in kinds and HEALED.search(said) and not EVER.search(question))
    narrow = {w.casefold() for s in clauses(said) for x in s if kinds & grave(x) for w in NARROW.findall(x)}
    return bool(asks) and all(his & within(t) for t in asks) and not narrow - {w.casefold() for w in NARROW.findall(evened(question)) if not ELSE.fullmatch(w)}
