"""他叫停、叫先别交、叫交。gate.py、orders.py 用。只认字，不叫模型。

  stops(text)     整句就是叫停的（停、住手、不办了、stop it）：后面什么都不做，到他再说话为止
  holds(clause)   一小句是叫先别交、等一等的
  held(said)      他说了先别交、后来没有明说交的：是哪一小句；没有是空的
  barred(said)    他点名先别做的那一样：存（先别保存）、走（别点下一步）→ 他的那一小句
  answering(r)    它刚问了一句，他回的「不要」「算了」「no」是在答那一问，不是叫停、叫先别交；问的就是交不交、接不接着办的（GOES_ON），才是
  unsure(said)    带着不、等这样的字，又没认成先别交的几句：问他的框里原样写上

按着的宽：不、别、等、我来这样的字（STAY），和交、存、点、往下走这样的动作（ACT）在一小句里，就算。动作后面明白接着另一样东西的（不订酒店）不算。
按错了，他多说一句「交吧」。放开的窄：整小句就是叫交的（GO）才算。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator

# ───────────── 按着 ─────────────

# 「给我女儿报名」「给我们全家订票」：是给谁办，不是「给我，我来」。要给那个人看的（「给我老婆看过再交」）还是叫等
_FOR = (r"(?=(?:们?(?:一家|全家|[一二两三四五六]|订|报|买|预|约)|们?的?[^\W\d_看交]{0,3}(?:[爸妈爹娘爷奶姥]|父亲|母亲|外[公婆]|公公|婆婆|岳[父母]|[哥姐弟妹叔姨姑舅婶侄甥孙]|老[婆公板师]|妻|丈夫|先生|太太|儿子?|女|孩|娃|宝宝|朋友|同[事学]|室友|对象|伴侣|客[户人]|学生|领导|公司|单位|家|[猫狗]))(?!.*(?:看|过目|检查|核对|确认|把关|审)))")
STAY = re.compile(
    r"(?<![差对得要])不(?!错|过|好意思|仅|但|管(?!了?$|吧|它|那)|论|如|然|同|止|光|客气|愧|锈|丹)|要不要|(?<![性级特区类国分识辨鉴告离送职])(?<!(?<![那这])个)别(?!墅|名|人(?!急)|的(?!交|按|点)|致|称|针|院|忘|漏)|勿|甭|(?<!从)未(?!来)|没(?!问题|错|事|关系|成功|有?交上|过(?!目))|无需|免得"
    r"|缓|(?<![头特高上初中下平])等(?=等|一|会|我|他|她|老|到|下|着|$)|先(?:放|搁|撂|压|留|挂)|(?<!保)留(?:着|给|到|在)|空(?:着|在)|搁着|待着|跳过|略过|(?:以后|回头|晚点|稍后|下次|改天|到时候?)再|归我|由我|让我|(?<![交抄截念列写读])给我(?!填|办|交|报|弄|打开|" + _FOR + r")|(?:留|交)给我(?=$|吧|来|弄|处理|就)|我(?:自己|本人|来(?!不)|(?:收尾|搞定|弄|处理)(?=$|吧))|亲手|亲自|自己(?=.{0,4}(?:交|点|按|来|弄))|(?<![不别])停(?!车|留|用|机|业|靠|运|泊|电|经)|打住|暂时|过目"
    r"|(?<![a-z])(?:do not|don't|dont|not|never|no|without|cannot|can't|hold(?!er)|wait(?! for (?:the|a|an) (?:confirm|page|e-?mail|result|repl|respon))|leave|keep|stop|pause|until|unless|yet|later|draft|un(?:sent|submitted)|let me|i'll|i will|i want to|i need to|i have to|i'd like to|myself|mine|for me to|skip|ignore|alone|untouched|stays?|(?:is|are) (?:on )?(?:me|mine)|can wait|i can (?:do|handle)|take care)(?![a-z])", re.I)
# 后面跟着什么都算动作的；只在后面没接着另一样东西时才算的
HAND = (r"提交|递交|呈交|上交|交上去|(?<![提递呈上成移外转社杂])交(?!材料|资料|照片|费|钱|押金|定金|订金|税|罚|通|流|代|接|易|往|换|付|警|叉|际|给[我你]|了[^，]{0,4}(?:费|钱|金))"
        r"|(?<![a-z])(?:submi(?:t|ts|tted|tting|ssion)|hand(?:ing)? (?:it |this )?in|lodg(?:e|ing)|send(?:ing)?(?= *(?:it|this|yet|$)))(?![a-z])")
SURE = (rf"{HAND}|按(?:钮|键(?!精灵))|(?:那|这|绿|红|蓝)(?:个|色|的)*+(?:钮|绿的|红的|蓝的)|(?:确认|提交|确定|回车)键|送审|下单|最后(?:那|的|这|一)*(?:步|关|下(?![午面车来]))|下一[步页]|往[下前](?=走|点|翻|去|$)"
        r"|(?<![a-z])(?:finali[sz]e|proceed|go(?:ing)? (?:past|beyond|further|ahead)|move on|(?:final|last) (?:step|click|button)|button|payment(?! (?:method|by|plan|type|card|option|details?|info|page))|check-?out|un(?:sent|submitted)|goes in)(?![a-z])")
MAYBE_ACT = (r"(?<!快)递|[交缴]费(?=的?(?:部分|环节|那|事|步))|确定(?=那|这|键|的?按)|(?<![接配运护赠外])送(?!餐|机|货|站|到)|(?<!邮)寄(?!件|宿)|(?<![出头沙开理启颁])发(?!票|烧|生|现|型|展|热)|报名|(?<![海填申情汇举播])报(?!告|销|价|警|道|到|考|刊)|申报|确认|预约|预[订定]|(?<![预制签])订(?!阅)|(?<![对应支])付(?!款)|支付|付款|保存|(?<![库寄留生])存(?!款|折|在)|(?<![\d一二两三四五六七八九十有早快晚差地要几半整时景站网优缺重特观终起热])点|(?<![自活运主移变行])动(?!车|画|物|机|态|身)|按|继续"
             r"|(?<![a-z])(?:send(?:ing)?|sent|confirm(?:ing)?|book(?:ing)?|pay(?:ing)?|sav(?:e|ing)|click(?:ing)?|press(?:ing)?|hit(?:ting)?|tap(?:ping)?|push(?:ing)?|continue|apply(?:ing)?|fil(?:e|ing)|order(?:ing)?|post(?:ing)?|commit)(?![a-z])")
# 动作后面跟着的这些，说的还是这张表、那个按钮；一个都不是、又有字的，是另一样东西（不订酒店、别发短信、按我说的填）
ITS = re.compile(r"[^\w〔]*+(?:$|〔|按钮|键|钮|那块|那个|(?:的)?(?:环节|部分|流程|阶段)|它|他们|这|那|表|单子?|申请|提交|递|交|确认|送|寄|发|报|付|订|存|点|按|动|下|上|出|过去|走|掉|了|着|吧|啊|呀|呢|哈|嘛|的(?:事|时候|那|按钮|话|$)|最后|前|之前|以前|以后|之后|时|到|给(?!别人|外人|第三方|任何人)|就|也|都|啥|什么|任何|别|不|先|等|留|归|由|我(?:来|自己|亲|点|按|交|看|再|要|会|去|$)|一(?=[下次遍会并定律]|$)|再|才|能|可|行|名|款|钱|草稿"
                 r"|(?<![a-z])(?:it|this|that|them|anything|any|on|yet|for now|now|later|until|till|before|unless|without|when|once|first|after|past|beyond|submi\w*|confirm\w*|send|next|continue|apply|pay|finish|done|ok|yes|the (?:form|application|button|last|final|submi\w*|confirm\w*|send|next|page|thing|whole|red|green|blue|big|one)|my (?:form|application)|myself|a draft|as)(?![a-z]))", re.I)
# 整个一小句是叫等的、说好填完就停的
WAIT = re.compile(
    r"^(?:你|那|就|先|还是|不过|但是?|可是?|麻烦|请|表|这张表|它|填(?:好|完)了?|ok|okay|好|嗯)*(?:等等|(?:先|再|稍)?等(?:一?[下会]儿?|一等|我.*|会|着)?|稍[等候后]|慢着|且慢|打住|别急|不急|(?:再|先)?缓(?:一?缓|一?下)?|先(?:放|搁|撂|压|留|挂)(?:着|一放|在?[那这](?:儿|里)?)|(?:放|搁|留|挂)(?:着|在?[那这](?:儿|里))|再说|"
    r"我(?:得|要|想|先|再|还|自己|来|也)*(?:想想|想一?想|看看|看一?[下眼遍看]|看|过目|过一?[下眼遍]|检查|核对|考虑|把关)(?:一?[下眼遍]|过)?|(?:先)?(?:给|让|叫|喊|通知|告诉)我(?:先|再)?(?:看|过目|检查|核对|把关|确认|说|一声)?(?:看|一?[下眼遍声])?|算了|别了|不了|不行|不要|别|先别|先不|先停.*|先hold.*)"
    r"(?:再说|就行|就好|就可以了?|也行|吧|啊|呀|呢|哈|了|先)*+$"
    r"|(?:只|光|单|仅|就)(?:要|用|需|管|负责){0,3}(?:负责|管|要|做)(?:帮我|替我|给我|你)*填(?!.*(?:交|提交|报名))|(?:你|只|就)负责.{0,6}填|填表归你|填着玩|随便填|(?:剩下|余下|后面|后续|最后|其余|别)的.{0,6}(?:归我|我(?:自己)?(?:来|弄|处理|搞定|收尾)|交给我|留给我)"
    r"|^(?:这回|这次|就|我|只|先|都|不过)*(?:是|当)?(?:个|一次|在)?(?:测试|演练|演习|彩排|试验|试手)(?:一?下|而已|罢了|用的?|流程|吧|$)|拿(?:它|这个|这张)(?:来)?(?:试|练)|试一?[下试]能不能|想看看(?:能|会|这|怎么)|(?:只|就|先|当|随便|拿来)(?:是|当|先|给我){0,3}(?:试(?:试|一试|一下|填|着|看|水)|练(?:练|手|习|一)|走(?:个|一?遍)?(?:流程|过场)|看看(?:这|表|流程|长))"
    r"|(?:填|做|弄|走|办|选|操作|进行)到(?!了).{0,12}?(?:[步页关]|这[里儿]|那[里儿]).{0,6}?(?:就(?:行|好|可以|够|停|成|别)|为止|停|打住|(?:给|让|叫|喊|告诉|通知|等)我)"
    r"|^(?:你|就|请|先|帮我|那)*(?:只|就)(?:要|需|用)?(?:做|填|弄|办)(?:完|好)?(?:前|第|头)[一二两三四五六七八九十\d]+(?:个)?(?:步|页|部分)|做完前.{1,3}(?:步|页).{0,3}(?:行|好|停|够)"
    r"|\b(?:just|only|merely|simply)\b.{0,16}\b(?:test|try|trying|trial|practi[cs]e|practi[cs]ing|demo|experiment)\w*|\b(?:rehearsal|for testing|see how it goes)\b|\bonly do the (?:first|second)\b|\btake me to the\b.{0,20}\b(?:page|step|screen|stage|section)\b|\b(?:test|dry|practi[cs]e|trial|mock) run\b"
    r"|\bas far as\b.{0,20}\b(?:page|step|screen|stage|section)\b|\b(?:just|only) (?:get|go|take it) to\b.{0,20}\b(?:page|step|screen|stage|section)\b|\bup to (?:the |and including )?(?:step|page|section|\w+ (?:step|page|screen))\b|\bto the .{0,20}(?:page|step|screen|stage|section) and (?:show|let|stop|wait|tell|call|ping|ask)\b"
    r"|\b(?:the )?(?:rest|remainder|last (?:bit|part|step|page))(?: (?:is|are)\b.{0,8}\b(?:me|mine)| (?:to|for) me)\b|\bi(?:'ll| will| can)\b.{0,10}\b(?:last (?:bit|part|step)|the rest|finish (?:it|this)(?: off| up)?)\b"
    r"|\b(?:ask|ping|tell|call|show|text|message|warn|alert|let) me\b.{0,30}\b(?:before|first)\b|\b(?:get|need|want|have|wait for) (?:my|to (?:approve|sign off|check|review|see|okay|ok))\b.{0,30}\b(?:first|before|approval|go-ahead|ok|okay|say-so|permission)\b|\bgive me a (?:chance|moment|minute|look)\b"
    r"|\b(?:check|confirm|clear|run through|go over|go through|look over) (?:it |this |everything )?with me\b|\b(?:run|put) (?:it|this) (?:by|past) me\b|\bi(?:'d like| want| need) (?:a|to have a) (?:look|read|peek|check)\b"
    r"|填(?:好|完|上)?了?(?:它|表)?(?:就|即)(?:行|好|可以?|够|停(?!车)|完事|放)(?!.{0,3}(?:交|提交))|(?:只|光|单)(?:要|用|需|管)?(?:帮我|替我)?填(?!.*(?:交|提交|报名))|先填(?:着|好|上|$)|填(?:好|完)了?(?:以后|之后|后|就|先|再)*(?:停(?!车)|暂停|打住|放着|等我|(?:给|让|叫|喊|通知|告诉)我)"
    r"|(?:到|在).{0,8}(?:提交|交|确认|核对|预览|最后).{0,6}(?:为止|停|打住|就(?:行|好|可以)|前一?步$|前$)|再(?:交|提交|报名|发送|下单)(?!一次|一遍|一下)|才(?:能|可以|会|许|准)?(?:交|提交)|(?<!不用)(?<!不要)(?<!别)(?<!不)存(?:成|为|个|一个|一份|好)*草稿|(?:先|再).{0,3}hold|(?<!车)停在(?:[那这]|最后|提交|确认|核对|预览|第|上一)"
    r"|^(?:please |ok |okay |just |but |and |then |so |hey )*(?:wait|hold|hang on|hold (?:on|off|it).*|not yet|stop|stop (?:at|on|once|when|after|there|right|before).*|pause.*|leave it(?: (?:there|here|for now|at that|as (?:it )?is|as a draft|alone|with me|to me).*)?|keep it.*|let me (?:see|check|look|review|read|think|have).*|show (?:it |this |that )?(?:to )?me(?: (?:first|before|when|once).*)?|i(?:'ll| will| want to| need to| have to|'d like to| must| should) (?:see|check|look|review|read|think|have a look|go (?:over|through)).*|(?:only|just) fill.*|fill only.*|no submission.*)$"
    r"|(?:^|\b(?:then|and|please|just) )stop(?: (?:at|on|once|when|after|there|right|before)\b.*)?$|\bfill (?:it |this )?(?:in |out )?only\b|\b(?:only|just) fill\b(?!.*\bsubmit)|(?<!not save a )(?<!n't save a )(?<!no )\bdraft\b|\bbefore (?:you |it |i |we )?.{0,12}\b(?:submi\w+|send\w*|sent|goes in|lodg\w+)\b|\bwait (?:for|until|till)\b.{0,16}\b(?:me|my|i)\b", re.I)
# 他要晚点自己交：「我晚点交」「我明天下班去交」「回头我交」。交的是别的（我明天交作业）、说的是期限（我八点前要交）不算
LATER = (r"(?:晚(?:一?点儿?|些|一?会儿?|上)|回头|(?:待|等|过)一?会儿?|一会儿?|等一?下|稍后|过后|过(?:[一两二三几]|半)?(?:天|阵子?|段时间)|改[天日]|明(?:天|早|晚|日|儿)|大?后天|今晚|下午|中午|傍晚|夜里|周末"
         r"|下(?:周|个?月|个?星期|班|课)|(?:周|星期|礼拜)[一二三四五六日天]|月底|以后|之后|到时候?|有空|有时间|空了|抽空)")
_GAP, _END = r"[^，,、；;前的班场课]", r"(?:上去|掉|出去)?(?:它|这张表|表格?|申请表?|申请)?(?:吧|啊|呀|哈|就行|就好|也行)*$"
MINE = re.compile(rf"我(?:们|想|打算|准备|还是|可能|会|要|就|先|得|今天)*{LATER}+(?:{_GAP}{{0,8}}(?:提交|递交|交){_END}|(?:再|去|来|自己|会|要|就|才)*(?:报名|发送){_END}|{_GAP}{{0,4}}把{_GAP}{{1,6}}(?:提交|递交|交))|^(?:先|那|就|还是|今天)*{LATER}+{_GAP}{{0,6}}(?:提交|递交|交){_END}"
                  r"|(?<![a-z])(?:submit|send) (?:it )?(?:later|tomorrow|tonight|(?:after|when|once)\b(?!(?: (?:you|it|everything|all|that|the form|is|are|have|has))*(?:'re|'ve|'s)?(?: (?:is|are|have|has|all))* (?:done|fill\w*|finish\w*|complet\w*|ready))|only)\b|\b(?:i'll|i will)\b.{0,8}\b(?:hand it in|lodge it|file it|do (?:it|the rest|the submission))\b", re.I)
# 不用等、不用问：是叫往下做，不是叫等
NO_WAIT = re.compile(r"(?:不用|不必|无需|不需要|别|不要|没必要)(?:再|先|都)?(?:等我?|问我?|跟我说|告诉我|给我看|让我看|管我|停(?:下来)?)|别[忘漏]了?|不[要能]?[忘漏]|(?:don't|do not|never) (?:forget|wait|stop|ask)|no need to (?:wait|ask|stop|check)", re.I)


SORT = re.compile(r"不[^，,不]{1,8}的(?!话|时候|按|事|了)")                                                        # 要哪一种：「订一间不带早餐的」
BEFORE = re.compile(rf"(?:{SURE}|{MAYBE_ACT})(?:出去|按钮)?(?:之前|以前|前)[，,]?.{{0,6}}?(?:我|问|告诉|通知|喊|叫|停|等)", re.I)      # 「交之前，先给我看」：隔着逗号也算


def plain(s: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", s)).replace("’", "'")


def holds(clause: str) -> bool:
    c = plain(clause).strip(" 。.!！~?？、")
    if WAIT.search(c) or MINE.search(c) or stops(c):
        return True
    c = NO_WAIT.sub(" ", c)
    c = SORT.sub(lambda m: m[0] if re.search(rf"{SURE}|{MAYBE_ACT}", m[0], re.I) else " ", c)
    return bool(STAY.search(c)) and (bool(re.search(SURE, c, re.I)) or any(ITS.match(c, m.end()) for m in re.finditer(MAYBE_ACT, c, re.I)))


AWAY = re.compile(r"(?<!上)(?<!出)去|上(?!去|交|面)|到|进|打开|访问|登|用|那|这|它|网|(?<![a-z])(?:go|visit|open|use|there|site|page|it's|that)(?![a-z])", re.I)      # 说的也许是别去哪里


def cut(s: str) -> str:
    """去掉隔着空格说的先别交（「职业会计 先别交」）：它说的是交不交，不是说前面那样不要。"""
    for m in reversed(list(re.finditer(r"\s+(?:先|就|请|但|please |just |but )*", s))):
        if len(s) - m.start() < 60 and STAY.match(s, m.end()) and re.search(HAND, s[m.end():], re.I) and holds(s[m.end():]):
            return s[:m.start()]
    return s


def without(s: str) -> str:
    """去掉一小句里说先别交、等一等的那半截，看剩下的是不是说别去那个网站。那半截里也许说的就是别去的（别交到那上面），不去掉。"""
    for m in re.finditer(r"(?:先|就|请|但|please |just |but )*", s):
        if len(s) - m.start() > 60:
            continue
        rest = s[m.start():].strip(" ：:。.!！")
        if (STAY.match(s, m.end()) and re.search(HAND, rest, re.I) or WAIT.match(rest) and not NOT.search(rest)) and holds(rest) and not AWAY.search(rest):
            return s[:m.start()]
    return s


# ───────────── 放开 ─────────────

_LEAD_ZH = r"(?:(?:好的?|行|嗯|对|没问题|可以|看过了|看好了|那就?|现在就?|这就|直接就?|请|麻烦|你|帮我|替我|给我|马上|立刻|去|来|ok|okay)\s*+)*(?:把(?:它|表格?|这张表|申请表?|申请)\s*)?"
_IT_ZH = r"(?:上去|掉|出去)?(?:它|这张表|表格?|申请表?|申请)?"
GO = re.compile(rf"^(?:{_LEAD_ZH}(?:(?:点|按)?(?:提交|递交|交|报名|发送){_IT_ZH}[吧啊呀啦哈]?|(?:可以|能)(?:提交|递交|交|报名|发送){_IT_ZH}[吧了啦]*|(?:提交|递交|交)(?:了|上去|掉)吧)(?:谢谢|谢啦)?"
                r"|(?:(?:ok|okay|yes|yep|sure|great|good|fine|alright|please|now|then|you can|you may|and|it's fine to|looks good|all good|go ahead and|just)\s+)*(?:submit|send|lodge)(?: (?:it|this|them|the (?:form|application)))?(?: (?:now|please|then|for me|thanks|thank you))*)", re.I)
NAMES_IT = re.compile(r"(?:帮我|去|点|按|请)*(?:报名|发送)|send", re.I)                                       # 也可能是一个选项的名字
IF = re.compile(r"如果|要是|假如|若|只要|等|的话|时候|之后|以后|\b(?:if|once|when|after|until|unless)\b", re.I)      # 这一句里有这些：有条件，不是现在就交
QUOTED = re.compile(r"[「『“\"‘].*?(?:[」』”\"’]|$)", re.S)                                                    # 引号里的不是他叫的；没收尾的一直算到最后
OTHERS = re.compile(r"(?<!我)(?:说|写|问(?!题)|叫|让|催|提示|告诉|建议|要求|回复|通知|表示|显示|发来|转发)|[:：]|\b(?:sa(?:id|ys)|tells?|told|asks?|asked|wrote|writes)\b", re.I)      # 转述别人的、网页的话
FIRST = re.compile(r"但|不过|可是|只是|先(?!交|提交)|改|换|删|补|加上|去掉|等|\b(?:but|first|change|after|add|remove|except)\b", re.I)      # 「交吧，但是先把职业改成会计」：后面还有要先做的，办好了他再说一句
PARTS = re.compile(r"[。！!？?；;\n，,]")
SENTENCE, CLAUSE = re.compile(r"(?<=[。！？!?；;\n])|(?<=[.])\s+"), re.compile(r"[，,；;]|\bbut\b")
# 他点名先别做的：存（保存）、走（下一步、继续）；后来又叫做的
BAR = {"存": re.compile(r"保存|存(?!草稿)|(?<![a-z])sav(?:e|ing)(?![a-z])", re.I), "走": re.compile(r"下一[步页]|往[下前]|继续|(?<![a-z])(?:next|continue|proceed|move on|go (?:past|beyond|further))(?![a-z])", re.I)}
NOT = re.compile(r"(?<![差对得要])不(?!错|过)|别|勿|甭|(?<![a-z])(?:do not|don't|dont|not|never)(?![a-z])", re.I)
DO = {"存": re.compile(r"^(?:(?:好的?|行|那|就|可以|能|现在|先|你|点|按|\s)*(?:保存|存)(?:一下)?[吧了啦]*|(?:ok|okay|yes|please|now|\s)*save(?: it)?(?: now| please)?)", re.I),
      "走": re.compile(r"^(?:(?:好的?|行|那|就|可以|能|现在|你|点|按|\s)*(?:下一[步页]|继续|往[下前](?:走|填|办|做)?|接着(?:办|填|做|走))(?:办|填|走|做)?[吧了啦]*|(?:ok|okay|yes|please|now|\s)*(?:continue|go on|carry on|next|proceed)(?: now| please)?)", re.I)}


QUESTION = re.compile(r"[^。！!？?\n]*(?:[?？]|吗|呢|要不要|是不是|有没有|是否|还是)[^。！!？?\n]*")
SHORT_NO = re.compile(r"(?:(?:先|暂时|现在|还)?不(?:要|用|需要|必|行)?|算了|取消|没有?|无|否|no|nope|nah|not (?:now|yet)|cancel|don't|never ?mind|not needed)(?:了|吧|啊|的|谢谢|多谢|，|,|\s|please|thanks?|thank you)*", re.I)
# 它问的是要不要接着办、要不要交：回「不要」就是叫停、先别交
ONWARD = re.compile(r"继续|接着|往下|办下去|(?<![a-z])(?:proceed|continue|go (?:on|ahead)|carry on)(?![a-z])", re.I)
GOES_ON = re.compile(rf"{ONWARD.pattern}|(?<![社外成])交(?![通流易际友叉费])|提交|(?<![a-z])(?:submit|hand (?:it )?in)(?![a-z])", re.I)
HANDS = re.compile(r"(?<![社外成])交(?![通流易际友叉费])|提交|要(?:不要)?(?:现在|这就|马上|直接)?(?:报名|发送)|(?:现在|这就|马上|确认)(?:就)?(?:报名|发送)|(?<![a-z])(?:submit|hand (?:it )?in|send (?:it|this|the (?:form|application)))(?![a-z])", re.I)


def asked(r: dict) -> str:
    """他这一句以前，它停下来问的那几句。"""
    return "\n".join(m[0] for m in QUESTION.finditer(r.get("asked", "")))


def refused(r: dict) -> str:
    """它停下来问了一句，他整句只回了个「不」：它问的那几句。"""
    return asked(r) if SHORT_NO.fullmatch(plain(r["text"]).strip(" 。.!！~")) else ""


def declined(r: dict, what: re.Pattern) -> bool:
    """它问的里面有要不要接着办（ONWARD）、交不交的（GOES_ON），他回「不」「no」。「没有」「无」答的是「有没有……」，不算。"""
    return bool(what.search(refused(r))) and not re.match(r"没|无", plain(r["text"]).strip())


def answering(r: dict) -> bool:
    """「停」「住手」不管问的什么都是叫停，不在这里。"""
    return bool((q := refused(r)) and not GOES_ON.search(q))


def turns(said: list[dict]) -> Iterator[tuple[str, bool, bool]]:
    """他先后说的一小句一小句：（那一小句，能不能放开，是不是叫交的）。能放开的只有他亲手打的、没有条件、不是问句、不在引号里、不是转述别人的。
    它干活时插进来的（loose，typed 是空的）和贴进来的，只能按住。答它的问话的「报名」「发送」是在说填什么，它问的就是交不交的除外。"""
    for r in said:
        if answering(r):
            continue
        other = bool(q := asked(r)) and not HANDS.search(q)
        text, typed = (unicodedata.normalize("NFKC", r[k]).replace("’", "'") for k in ("text", "typed"))
        if typed == text and QUOTED.search(text):                                          # 引号里写着的「先别交」「下一步」只能按住：先看，后面他叫交的还算
            for c in PARTS.split(re.sub(r"[「」『』“”\"‘]", "", text)):
                yield c.strip(), False, False
        colon, his = False, []                                                             # colon：上一行是「老板发来的：」，下面的是他转述的
        for s in SENTENCE.split(QUOTED.sub("〔引〕", typed)):
            may = not (colon or OTHERS.search(s) or IF.search(s) or re.search(r"[?？]\s*$", s))
            his += [(x.strip(" \t\r\n。.!！~"), may) for x in CLAUSE.split(s)] + [(m[0], False) for m in [BEFORE.search(s)] if m]
            colon = bool(re.search(r"[:：]\s*$", s)) or colon and not s.strip()
        first = max((n for n, (c, _) in enumerate(his) if FIRST.search(c)), default=-1)
        for n, (c, may) in enumerate(his):
            yield c, may, bool(may and GO.fullmatch(c) and first < n and not (other and NAMES_IT.fullmatch(c)))
        for c in PARTS.split(text) if typed != text else []:
            yield c.strip(), False, False


def held(said: list[dict]) -> str:
    """他说了先别交、后来又没说交：是哪一小句（头一回说的），给他看的；没有是空的。said：他先后说的话（said.jsonl 的行）。
    说过先别交就一直按着，只有一样能放开：后来他亲手打的话里，有一小句整个就是叫交的（GO：「交吧」「可以交了」「submit it」），也没说还要先做什么。
    「可以了」「接着办」「交了」、有条件的（「没问题的话交吧」）、问句（「交吧？」）、引号里的、转述的（「他说交吧」）、贴进来的都放不开。"""
    on = ""
    for r in said:
        if declined(r, GOES_ON):                                                           # 「现在交吗？」「no」
            on = on or r["text"].strip()
        for c, _, go in turns([r]):
            on = on or c if holds(c) or BEFORE.search(c) else "" if go else on
    return on


def barred(said: list[dict]) -> dict[str, str]:
    on: dict[str, str] = {}
    for c, may, go in turns(said):
        on = {} if go else {k: q for k, q in on.items() if not (may and DO[k].fullmatch(c))}
        if NOT.search(c) and holds(c):
            on |= {k: c for k, p in BAR.items() if p.search(c)}
    return on


def unsure(said: list[dict]) -> list[str]:
    """最近的三句。引号里的、转述的也在：只给他看，不当真。"""
    return list(dict.fromkeys(c for c, _, _ in turns(said) if STAY.search(c) and not holds(c)))[-3:]


# ───────────── 叫停 ─────────────

_STOP = (r"(?:行了?|好了?|你|快|先|都|全|请|赶紧|马上|立刻|给我|那|就|哎|诶|唉|喂|不对(?!\s*不对)|错了|这件事|这事儿?|整件事|整个|全部|今天|please|just|ok|okay|oh|no(?! no| need)|hey|now|let's|\s)*+"
         r"(?:停在[这那](?:里|儿)?|停(?:一?停|一?下来?|下|住|手|止|掉)?|暂停(?:一下)?|住手|打住|(?:别|不要|不用|甭)(?:再)?(?:动|弄|办|填|继续|点|按|做|搞|操作|往下|碰|走)(?:它|下去|往下)?|不(?:办|弄|填|做|搞|继续)|作废|不要(?!\s*停)|(?:取消|撤|停)(?:掉)?(?:这件事|这事|整件事|全部|它)?|撤|算|到(?:此|这)(?:里|儿)?(?:为止|就行)?|等(?:一?等|一?下|一?会儿?|我(?:一下)?)?|慢着|且慢|慢点|不对\s*不对"
         r"|stop(?: (?:it|that|now|here|there|everything|right there|filling))?|halt|abort(?: (?:it|that|this))?|pause(?: (?:it|there|here))?|cancel(?: (?:it|that|this|everything|the whole thing))?|(?:hold (?:on|it|up)|hang on)(?: (?:a (?:sec(?:ond)?|minute|moment|bit)))?|wait(?: (?:a (?:sec(?:ond)?|minute|moment|bit)|up))?|never ?mind|forget (?:it|that|about it)|(?:no need to|don't) (?:go on|go any further|continue|carry on|proceed)|don't(?! (?:stop|pause|wait))|no(?: no)+|quit(?: it)?|enough|scrap (?:it|that)|leave it(?: (?:there|here|at that))?|(?:drop|scrap) (?:it|this|that|the whole thing)|call (?:it|this|everything|the whole thing) off|that's (?:it|all|enough) for (?:now|today)|that's enough|call it a day|we're done(?: here)?|that'll do(?: for (?:now|today))?)"
         r"(?:了|吧|啊|呀|呢|哈|先|我|please|now|for now|\s)*+")
STOP = re.compile(rf"^(?:{_STOP})++", re.I)
OH = re.compile(r"(?:行了?|好了?|那?就这样|不对|错了|不是|哎呀?|喂|诶|唉|no|oh|hey|ok|okay|sorry)+", re.I)


def stops(text: str) -> bool:
    """每一小句都是叫停的，或者只是「不对」「哎」。「先别交」只是先别交，格子接着填。"""
    parts = [x for x in (re.sub(r"[^\w']+", " ", p).strip() for p in re.split(r"[，,。.!！?？~、；;\n]+", plain(text))) if x]
    return any(STOP.fullmatch(p) for p in parts) and all(STOP.fullmatch(p) or OH.fullmatch(p) for p in parts)
