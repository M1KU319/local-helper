"""按钮和链接上的字：按了会怎样。gate.py 用。只认字，不叫模型。认不出的不当没事：关卡停下来问，或者不做。

  undoable(text)  整句认得出、能改回：拆成一小句一小句，每一句都整句是能改回的意思才算（下一步、保存、查看某某……）。
                  多出一句别的、宾语里有动作、括号里不是页数，都不算：“返回并放弃申请”“继续（将扣除 1 次机会）”。
  onward(text)    认得出的里面，往前走一页、存下的（下一步、继续、保存、跳过）；剩下的是看、返回、改一处。
  starts(text)    开始办理、去申请、Start now：往前走的里面，一格都没填的时候只是进到表里去。
  draft(text)     写明是存草稿、以后再填的。
  acts(text)      字里有动作（退订、撤销申请、Log out）。只用来多问：真链接不按、直接去它的地址，字里有动作的先问；标签页、展开也是。
                  讲一件事的名词不算：“提交记录”“退票规则”“Cancellation policy”“How to cancel”。
  moves(url)      打开这个网址就把一件事做了（/order/3/cancel、?action=del、/tijiao、/buy/3、/activate?token=…）；decoded(url) 解开的网址，给他看的。
  final(heads, words) 网页写着按下去就是交、就算同意、会扣钱的那一句（「点击继续即表示提交」「By continuing you agree」「核对并提交」）。
  midway(text)    网页写着第几步共几步、后面还有。
  strange(heads, words, plain) 这一页说的里面，认不出没事的那一句：没写第几步、只是同样的按钮按过一次去了又一页表，才看它。标题认不认得出，另看 topics.titled。
  to_come(says)   一句话说了会怎样、不能怎样、要花钱，又认不出是在教他怎么填。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from urllib.parse import parse_qsl, quote, unquote, urlsplit

# ───────────── 动作 ─────────────

ACT_ZH = re.compile(
    r"提交|递交|呈交|送审|上报|交卷|发送|发出|寄出|重发|发布|发表|发起|转发|分享|点赞|投票|举报|邀请"
    r"|删|移除|移出|清空|清除|清零|抹[除去掉]|擦除|销毁|作废|废除|撤|取消|放弃|终止|中止|停止|停用|停办|暂停|禁用|注销|销户|关闭.{0,4}(账|户|订单|申请|工单|续费|服务|自动)"
    r"|退(?!休|役|伍)|登出|解绑|解除|解约|解散|换绑|绑定|断开|切换.{0,2}(账|帐|用户|身份)"
    r"|同意|接受|认可|签署|签名|签字|签收|签约|授权|授予|允许|批准|审批|驳回|拒|确认|确定|完成|办结|生效|视为|表示|承诺|知悉|知晓|已阅读"
    r"|预约|预订|预定|订购|订阅|下单|购买|抢|候补|秒杀|支付|付款|缴|还款|转账|汇款|提现|充值|打赏|捐|赎回|兑换|领取|扣"
    r"|激活|启用|开通|开户|冻结|解冻|挂失|升级|升舱|降级|改签|改期|改约|续[费订签租期保]|延期|延长|申报|报名|报考|注册|加入|参加|抽签|摇号|挂号|换号|值机|锁定|转让|转移|转出|赠送"
    r"|覆盖|替换|合并|重置|重新(开始|填|申请|提交|生成|发|来|办)|恢复|还原|格式化|拉黑|屏蔽|拨打|归档|生成"
    r"|弃|申诉|上诉|投诉|签[到退]|打卡|[上下]架|结束|完结|结清|清理|过户|移交|更换|变更|置[空顶]|催|开始(考试|答题|测试|作答|计时)|认领|申领|补[交领办缴]|报[停废损修销]|核销|设[为成置定]为?默认|设[为成]|标记|归还|续借"
    r"|加[急购]|停机|复机|卖|出售|出价|竞拍|交易|租赁|执行|运行|导入|同步|启动|卸载|安装|借款|提取|质押|过账|评[价分]|打分|代扣|代付|调剂|换[货票乘座]|占座|释放|叫[号车]|呼叫|加入|入群|入会|入驻|无误|属实|完毕"
    r"|不再|不保存|未保存|不可|不能|不得|无法|将[会被]?(?!来|近)|立即|马上|一键")
WIPE_ZH = re.compile(r"删|移除|移出|清空|清除|抹|擦除|销毁|重置|恢复|同意|接受|确认|确定|签署|退出|登出|解绑|不再|立即|马上|一键|停止|注销|提交说明|发送|放弃|撤销|覆盖|合并|归档|转移|导入|同步|更新|生成|支付(?!说明|记录|方式|指南)|缴纳|付清|结清|扣")
ABOUT_ZH = re.compile(r"^(如何|怎么|怎样|为什么|什么是|什么情况|关于).*|^我的.{1,6}$|.*(记录|规则|政策|须知|流程|指南|历史|进度|说明|标准|制度|办法|攻略|指引|常见问题)$")

_VERBS = (r"submit\w*|(re)?send|publish|post|share|un(register|enrol+|publish|send|pair|install|like|pin|mark|lock|tag|assign|do|hide|follow|freeze|share|join|book|archive|friend|map|bind|mute)|delete|remove|erase|wipe|clear|reset|discard|cancel|withdraw|revoke|void|terminate|deactivate|disable|suspend|freeze|(un)?block|archive|pause|empty|purge|rescind|relinquish|waive|dissolve|dispute|appeal|extend|prolong|repay|settle|top[ -]?up|swap|exchange|convert|trade|sell|auction|express|nominate|assign|reassign|delegate"
          r"|set (as|up|to|my|default)|make (a|an|this|it|my|default)|mark (as|all|this)|clock (in|out)|rotate|regenerate|connect|link|sync|import|install|execute|run|launch|deploy|verify|certify|attest|remind|notify|alert|call|dial|ping|poke|nudge|like|react|endorse|recommend|tip|gift|borrow|lend|rent|lease|hire|fire|promote|demote|ban|mute|lock|seal|stamp|issue|charge|deposit|schedule|arrange|reply|comment|rate|print"
          r"|confirm|approve|reject|decline|refuse|accept|agree|consent|authori[sz]e|allow|grant|permit|sign(?! ?(in|language)\b)|signout|log ?(out|off)|log \w+ (out|off)"
          r"|(un)?subscribe|opt[ -]?(in|out)|unlink|disconnect|unfollow|follow|invite|book|reserve|hold|re-?schedule|re-?book|pay|buy|purchase|re-?order|donate|pledge|transfer|redeem|renew"
          r"|upgrade|downgrade|activate|enable|enrol+|register|join|leave|quit|exit|resign|abandon|forfeit|give up|drop|vote|bid|place|claim|request|lodge|finish|complete|done|end|stop|switch (account|user)\w*"
          r"|turn (on|off)|start (over|again|afresh)|replace|overwrite|merge|generate|forget|change (plan|password|email|phone|card)|update (payment|card|password)|add (to|a card|card|funds|money)|start (an? |the |my )?(exam|test|quiz|trial|free|membership|subscription|order|timer|game)|begin (exam|test)|refresh .*(key|token|code)|refund|release|return (?!to\b)\w+|close (?!this|the|window|message|menu)\w+|check[ -]?(in|out)|file (a|my|your|for)|agreed|no longer|never|lose|cannot|can't|will be|without")
ACT_EN = re.compile(rf"\b({_VERBS}|report|apply)\b")                                   # 出现在哪儿都算：按钮的宾语里
ORDER_EN = re.compile(rf"(^|[,;:.!?&/(]\s*|\b(and|then|or|to|i|please|yes|no|now)\s+)({_VERBS})\b")      # 当命令用的：一句的开头、and 后面
WIPE_EN = re.compile(r"\b(delete|remove|erase|unsubscribe|log ?(out|off)|signout|sign out|cancel|withdraw|deactivate|revoke|terminate|opt[ -]?out)\b")
ABOUT_EN = re.compile(r"^(how|what|when|why|where|who|about|guidance|guide|help(?! me| us)|information|can i|do i)\b"
                      r"|^(refund|transfer|claim|request|exchange|order|purchase|booking|deposit|charge|issue|report|rent|lease|call|vote|renew\w+|transaction|trade)s? "
                      r"(policy|policies|rules?|guidance|information|history|terms|conditions|help|faqs?|process|status|fees?|charges|options|times|records?|statistics|centre|center|prices?|cent\w+|management)$")
MONEY = re.compile(r"\b(payments?|checkout|purchase|deposit|fees?|google|facebook|apple|microsoft|wechat|paypal|alipay)\b|支付|付款|缴|结算|下单|微信|支付宝")


def plain(text: str) -> str:
    """全角当半角、小写、空白合一，去掉两头的箭头和符号。"""
    s = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).casefold().replace("’", "'")
    return re.sub(r"^[^\w(]+|[^\w)]+$", "", s)


def acts(text: str) -> bool:
    s = plain(text)
    if ABOUT_EN.search(s):
        return False
    if WIPE_ZH.search(s) or WIPE_EN.search(s) or ORDER_EN.search(s):
        return not re.match(r"如何|怎么|怎样|为什么|什么|关于", s)
    if ABOUT_ZH.match(s):
        return False
    return bool(ACT_ZH.search(s))


# ───────────── 网址里的动作 ─────────────

# 写在哪儿都算动作的，拼音的也在这里
DOES = (r"log(?:out|off)|sign(?:out|off)|quit|exit|leave|delete|del|rm|remove|destroy|erase|purge|wipe|trash|cancel|unsubscribe|opt(?:in|out)|withdraw|revoke|terminate|deactivate|disconnect|un(?:link|bind)|confirm|submit|reset|approve|reject|decline|accept|agree|void|discard|clear|pay|checkout|renew|redeem|release|ban|block"
        r"|tijiao|queren|queding|shanchu|quxiao|zhifu|fukuan|jiaofei|fasong|xiadan|tuiding|tuipiao|tuikuan|zhuxiao|tuichu|chexiao|chehui|tongyi|jujue|zhuanzhang|tixian|chongzhi|jiebang|fangqi|qingkong|qiandao")
DONE = re.compile(rf"(?:{DOES})(?:all|now|me|it|user|account|order|item|form|request|application|appointment|booking|reservation|subscription|ticket|payment|invite|invitation|cart|visit|confirm)?s?|(?:tijiao|queren|shanchu|quxiao|zhifu|fasong|tuiding|zhuxiao|chexiao)[a-z]+|[a-z]+(?:tijiao|queren|shanchu|quxiao|zhifu|fasong|tuiding|zhuxiao|chexiao)")
# 单独一个多半是一张表的页面（/apply、/booking/create、/register）；带着编号、一长串字母数字的，是对着那一样东西做
FORM = re.compile(r"(?:apply|register|signup|create|new|add|start|begin|open|enter|claim|request|edit|update|change|shenqing|zhuce|baoming|yuyue)(?:now)?")
GIVE = re.compile(r"(?:buy|purchase|book|reserve|donate|transfer|send|share|publish|vote|like|(?:un)?follow|join|enroll?|subscribe|activate|enable|disable|verify|validate|mute|archive|restore|invite|rsvp|bid|rent|hire|gift|tip|extend|prolong|upgrade|downgrade|assign|import|launch|run|execute|trigger|complete|finish|end|stop|pause|resume|save|merge|refund|exchange|flag|reply|mark"
                  r"|close|check-?in|answer|choice|choose|switch|turn(?:on|off)|set|authori[sz]e|grant|allow"
                  r"|goumai|dinggou|goupiao|toupiao|huanqian|duihuan|lingqu)(?:now)?")
# 开、关、升、降：网址里还写着是哪一样（/turn-off/alerts、/upgrade/pro、/disable-notifications），没有编号也算
SWITCH = re.compile(r"(?:up|down)grade|enable|disable|(?:de)?activate|(?:turn|switch)(?:on|off)|(?:un)?mute|unfollow")
REF = re.compile(r"ref|reference|source|src", re.I)      # 多半是从哪儿来的（?ref=home123456）；也有拿它放预订号的（/check-in?ref=ABC123）
HOW = re.compile(r"action|act|do|op|cmd|command|method|operation|func|event|task")                                                 # ?action=del：叫它做什么
SHOW = re.compile(r"get|view|show|list|index|search|details?|info|read|display|home|browse|preview|page|print")                     # ?action=view：只是看
TITLE = re.compile(r"an?|the|your|how|to|for|and|of|help|times|guides?|guidance|polic(?:y|ies)|rules|fees|faqs?|terms|conditions|advice|info(?:rmation)?|hours|deadlines?|parking")      # 一截里有这些字：是一页的标题（/submit-an-application）
MACHINE = re.compile(r"api|ajax|graphql|rpc|webhooks?|xhr")
PLACE = re.compile(r"page|p|pg|step|section|part|tab|lang|locale|hl|lc|sort|utm\w*|gclid|fbclid|msclkid|ref|referrer|source|src|channel|spm|sid|session(?:id)?|jsessionid|phpsessid|csrf|nonce|v|ver|version|theme|q|query|keywords?|kw|wd|search")      # 问号后面这几样说的是第几页、哪种语言、从哪儿来，不是对着什么做
READ = re.compile(r"(?:help|guidance|guides?|faqs?|about|polic(?:y|ies)|blog|news|docs|terms|legal|info(?:rmation)?|articles?|wiki)/")      # 讲一件事的地方：/help/cancel-a-booking
DATED = re.compile(r"/(?:19|20)\d\d(?:/\d{1,2}){0,2}(?=/|$)")                                                                          # /blog/2027/03/12/…


def code(x: str) -> bool:
    """编号、一长串：3、room-12、A12B34C5、9f8a7c6b-…。tier-4-visa、visas-2027、step-2 不是。"""
    if m := re.fullmatch(r"([a-z]*)[-_]?(\d+)", x, re.I):
        return not (m[1] and (PLACE.fullmatch(m[1].lower()) or re.fullmatch(r"(?:19|20)\d\d", m[2])))
    return any(len(p) > 4 and (p.isdigit() or re.search(r"\d", p) and re.search(r"[a-z]", p, re.I)) or len(p) > 23 and p.isalnum() for p in re.split(r"[-_~.]", x))


def decoded(url: str) -> str:
    """%E5%… 解到不再变；看不见的字、换行留着 % 的写法。"""
    while (more := unquote(url)) != url:
        url = more
    return re.sub(r"[\x00-\x1f\x7f-\xa0\u00ad\u1680\u2000-\u200f\u2028-\u202f\u205f-\u206f\u3000\ufeff]", lambda m: quote(m[0]), url)


def moves(url: str) -> bool:
    """打开这个网址，是不是就把一件事做了（/order/3/cancel、/buy/3、?action=del、/tijiao、/api/…、/activate?token=…）。"""
    u = urlsplit(decoded(url))
    cut = lambda s: [w for w in re.split(r"[^a-z0-9]+", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", s).lower()) if w]                  # noqa: E731    cancelOrder 是两个词
    read = READ.match(u.path.lower().lstrip("/").split("/")[0] + "/")
    path = [re.sub(r"\.(?:php|aspx?|jsp|html?|do|action|cgi)$", "", x.split(";")[0]) for x in f"{DATED.sub('', u.path) if read else u.path}/{u.fragment}".split("/") if x.split(";")[0]]
    asked = [(k, v) for k, v in parse_qsl(u.query.replace(";", "&"), keep_blank_values=True) if not PLACE.fullmatch(k.lower())]
    says = [cut(x) for x in [*path, *(x for kv in asked for x in kv)]]
    codes = [x for k, x in enumerate(path) if code(x) and not (k and PLACE.fullmatch(path[k - 1].lower()))] + [v for _, v in asked if code(v)]
    if any(MACHINE.fullmatch(w) for ws in says for w in ws) or any(HOW.fullmatch(k.lower()) and not SHOW.fullmatch(v.lower()) for k, v in asked):
        return True
    if read and not codes and not asked:
        return False
    if not codes and not asked:                                               # 对着哪一样都没说：写成标题的那几截只是在讲它
        says = [ws for ws in says if not any(map(TITLE.fullmatch, ws))]
    if any(DONE.fullmatch(w) for ws in says for w in [*ws, *map("".join, zip(ws, ws[1:]))]):
        return True
    if any(SWITCH.fullmatch("".join(ws[:n])) and (len(ws) > n or len(says) > 1) for ws in says for n in (1, 2)):
        return True
    heads = [w for ws in says if ws for w in {ws[0], ws[-1], "".join(ws)}]
    booked = [v for k, v in parse_qsl(u.query) if REF.fullmatch(k) and code(v)]
    if any(re.fullmatch(r"[A-Z0-9]{5,10}", v) for v in booked) and any(FORM.fullmatch(w) for w in heads) or booked and any(GIVE.fullmatch(w) for w in heads):
        return True
    return bool(codes and any(FORM.fullmatch(w) or GIVE.fullmatch(w) for w in heads) or asked and any(GIVE.fullmatch(w) for w in heads))


# ───────────── 能改回的整句 ─────────────

def _any(*patterns: str) -> re.Pattern:
    return re.compile("^(?:" + "|".join(patterns) + ")")


WHOLE = _any(                                                              # 整句就这几个字
    r"(点击|进入|前往)?(下|上|前|后)一?个?(步|步骤|页|项|题|条|章|节|月|年|周|天|日)", r"继续|(继续|开始|去)(填写?|填报|编辑|修改|浏览|查看|查询|办理|申请|补充|录入)(申请表?|表单|表格|信息|资料|下一?个?[页步项题])?",
    r"返回|后退|取消全选|全选|全不选|反选|今天|本月|首页|末页|第 ?\d+ ?页", r"(自动|先)?(保存|暂存|存)(为|到|至|成|入)?(草稿箱?|本页|此页|当前页面?|本步|进度|修改|更改|内容|表单|表格|申请表|数据|答案)?",
    r"(保存|修改|编辑|更改|补充|核对|检查)(本页|当前|以上|已填|填写|基本|个人|联系|行程|申请|旅客|学历|工作|家庭)?的?(信息|资料|内容|答案|行程|日期|地址|经历|情况)?",
    r"(清除|清空|重置|取消)(全部|所有)?(筛选|过滤|搜索|查询|排序)(条件|内容|项|框|结果)?", r"(应用|确定)?(筛选|排序|过滤)(条件|结果)?",
    r"关闭(此|该|本)?(窗口|页面|页|弹窗|提示|消息|对话框|详情|菜单|搜索|面板|公告|帮助|日历)?", r"(暂时|先)?跳过(此步|这一?步|本步|此页|本页|这一?页|此项|该步骤?)?|(以后|稍后|下次)再(说|填|看)|暂不(填写|处理)?|(我)?知道了|不(用|了|用了)?",
    r"(添加|新增|增加)(一|另一|更多)?(行|项|条|个|位|段|名)?(同行人|旅客|乘客|乘机人|申请人|家庭成员|成员|子女|地址|行程|经历|记录|学历|工作经历|教育经历|信息)?", r"(帮助|菜单|更多|详情|目录)(选项|信息|内容)?",
    r"(简体|繁體|繁体)?中文|english", r"(填写|办理|申请|使用|操作|缴费|报名|预约|收费|退票|退改签?)(说明|须知|指南|流程|规则|标准)",
    r"(go |move )?(to )?(the )?(next|prev|previous|back|forward)( one)?( (step|page|section|question|item|screen|tab|month|year|week|day))?", r"proceed|continue|go|today|page \d+",
    r"(continue|keep|resume|carry on)( (with|filling( in| out)?|editing|reading|browsing))?( (the|this|my|your))?( (application|form|section|page|editing|here|later))?", r"continue as (a )?guest",
    r"(save|store)( (as|a|an|my|your|the|this|all|it|for))*( (draft|progress|changes|page|form|application|answers|details|information|later|section))?", r"(come back|return|finish|continue|resume|complete (it|this)) later",
    r"(edit|change|modify|amend|update)( (my|your|the|this|these))?( (answers?|details|information|dates?|search|filters?|results|address|entry|trip|section|page|response|language|currency|view))?",
    r"add( (a|an|another|more|new|one more))*( (row|line|entry|person|traveller|traveler|passenger|applicant|dependant|child|address|trip|country|job|record|education|employment|work))*( (history|details|information|entry|record))?",
    r"skip( (for now|this( (step|page|section|question))?|step|section|question))?|not now|(maybe )?later|got it|no|stay on (this )?page",
    r"(close|dismiss|hide)( (this|the))?( (window|message|dialog|pop-?up|panel|menu|tab|details|help|banner|notice|alert|calendar|map|filters?))?",
    r"(apply|clear|reset|remove)( (all|the|my|your))?( (filters?|search|sorting))", r"(select|deselect) all", r"(start|begin)( (now|the application|your application|application|form))|get started",
    r"(refresh|reload)( (this|the))?( (page|results|list|table|view|search))?|刷新(本页|页面|列表|结果)?", r"help|menu|more|details|faqs?|more (options|information|info|details|results)", r"zoom (in|out)|open (menu|calendar|map|details)")
LOOK = re.compile(                                                         # 看、找、算、选、去哪一页：后面跟着的东西里没有动作就行
    r"(去|前往|点击)?(查看|浏览|预览|显示|展开|收起|隐藏|查询|搜索|重新搜索|检索|查找|筛选|加载|了解|阅读|核对|检查|校验|试算|计算|估算|测算|比较|对比|选择(?!此|该|这|本)|返回到?|回到|下一步:? ?|上一步:? ?|下一页:? ?|继续:)(?P<zh>.{0,14})"
    r"|(view|see|show|preview|review|read|search|find|look up|filter|sort|load more|browse|compare|calculate|estimate|check|learn|expand|collapse|choose(?! (this|plan|file))|select(?! (this|plan|file))"
    r"|(go|skip|jump) (back )?to|back to|return to(?= (?:(?:the|my|your|this) )?(?:previous |main |home |search |application |task )?(?:page|list|home|homepage|search|results?|menu|form|application|site|website|top|previous|dashboard|overview|account|start|step|section)\b)"
    r"|(continue|proceed|skip|next|previous|back)( to|:| -| –))(?P<en>( [^ ]+){0,6})")
TO = re.compile(r"下一步|继续|(continue|proceed|next|skip|go to|jump to)\b")                  # 往前走的：去的地方和钱、别家账号有关也不算
LEFT = re.compile(r"退出|关闭|离开|exit|quit|leave|close")                     # 存了再走
PAGES = re.compile(r"(step|page|第|共|步|页|of|optional|recommended|选填|可选|推荐|esc|enter|[\d\s/,\-])+")


def about(s: str) -> bool:
    return bool(ABOUT_ZH.match(s)) and not WIPE_ZH.search(s)


def _clause(s: str) -> bool:
    if WHOLE.fullmatch(s):
        return True
    m = LOOK.fullmatch(s)
    if not m:
        return False
    rest = (m["zh"] or m["en"] or "").strip()
    if re.search(r"^(选择|choose|select|back|return|continue|go).*(方案|套餐|报价|优惠|plan|package|offer|quote|winner)$|^show interest", s):      # 选定一个，不是挑着看
        return False
    if not TO.match(s) and (about(rest) or ABOUT_EN.search(rest)):           # 查看退票规则、view refund policy
        return True
    return not ACT_ZH.search(rest) and not ACT_EN.search(s) and not (TO.match(s) and MONEY.search(rest))


def _parts(text: str) -> list[str]:
    s = re.sub(r"\([^()]*\)", " ", plain(text))
    return [p for p in (plain(x) for x in re.split(r"[,;.!?。、;/|&+]|并且?|然后|以后(?!再)|之后|(?<=存)后|\b(?:and|then|or)\b", s)) if p]


def undoable(text: str) -> bool:
    if not all(PAGES.fullmatch(inner) for inner in re.findall(r"\(([^()]*)\)", plain(text))):
        return False
    parts = _parts(text)
    saved = bool(parts) and re.match(r"(先)?(保存|暂存|存)|save\b", parts[0]) is not None
    ok = [_clause(p) or (saved and n > 0 and LEFT.fullmatch(p) is not None) for n, p in enumerate(parts)]
    return bool(parts) and all(ok) and parts not in (["no"], ["不"])


# ───────────── 往前走 ─────────────

START = re.compile(r"(?:开始|去)(?:办理|申请)|(?:start|begin)\b|get started")
ON = re.compile(START.pattern + r"|(?:点击|进入|前往)?下一?个?(?:步|步骤|页|项|题|条|章|节)|继续(?!填(?!写?下)|编辑|浏览|查|录入|添加|增加)|(?:自动|先)?(?:保存|暂存|存)|(?:暂时|先)?跳过|修改|更改|补充"
                r"|(?:go |move )?(?:to )?(?:the )?(?:next|forward)\b(?! (?:month|year|week|day)\b)|proceed|(?:continue|resume|keep|carry on)(?! (?:filling|editing|reading|browsing))|go$|(?:save|store|skip|update|change|modify|amend)\b|(?:go|jump) to")
DRAFT = re.compile(r"草稿|暂存|(?:以后|稍后|下次|回头)再?(?:填|继续|办)|进度|\bdraft\b|\bprogress\b|\b(?:finish|continue|resume|come back|return|complete (?:it|this)|for) later\b|\bsave for later\b")
# 一小句里又说了按下去、又说了会怎样
PRESSED = re.compile(r"点击?|按下?|单击|轻触|选择|继续|下一步|保存"
           r"|\bby (?:click|press|continu|select|proceed|submit|sav|tapp|go|choos)\w*|\b(?:when|once|if|as soon as) you (?:click|press|continue|select|proceed|tap|save|choose)\b|\b(?:clicking|pressing|selecting|continuing|tapping|proceeding)\b|\b(?:click|press|select|tap)\b")
THEN = re.compile(r"(?:即|就|将|会|则|视为|视同|表示|代表|等于|意味着|表明)[^，,。；;]{0,8}(?:提交|递交|交上|发送|送出|同意|接受|确认(?!页|信息|函|邮件|号)|知悉|承诺|声明|授权|扣|收取|支付|付款|缴|生效|完成|预订|预约|下单|报名)|视为|视同|即(?:表示|代表)"
        r"|\b(?:you|i|we)(?:'re| are|'ll| will)?(?: be)?(?: hereby| also| fully)? (?:agree|accept|confirm|consent|certify|declar|acknowledg|submit|authori[sz]|sign|complet|book|order|purchas|giv\w* (?:us )?(?:your )?(?:consent|permission))\w*"
        r"|\b(?:will|shall) (?:be |then |automatically |immediately )*(?:submit|sent|send|charg|book|confirm|process|lodg|debit|complet|bill)\w*|\b(?:submits|sends|confirms|completes|books|places|lodges|finalises|finalizes|charges)\b")
NOT_THEN = re.compile(r"不会|不代表|不表示|不等于|并不|并非|尚?未(?:提交|扣)|不(?:提交|扣)|\b(?:won't|will not|does not|doesn't|do not|don't|not be|not yet|without)\b")
FINAL = re.compile(r"(?:这|本页?|此)(?:页|步)?(?:就)?是(?:申请的?|表格的?|整个流程的?)?最后一?[步页]|\bthis is (?:the |your )?(?:last|final) (?:step|page|stage)\b")
HEAD = re.compile(r"(?:核对|确认|检查|审核|审阅|预览|复核|查看)[^，,。]{0,10}?(?:并|后|和|与|、|&|/|\+|然后|再|以便?)[^，,。]{0,4}(?:提交|递交|发送|确认|签|付款|支付)(?:报名|申请|订单|预订|预定|预约|付款|支付|提交|入住|表格)?|(?:确认|正式|最终|最后)(?:并)?(?:提交|递交|发送)[^，,。]{0,6}|(?:提交|递交)(?:您|你)?的?(?:本次)?(?:申请|表格|报名|订单|预约|资料)?|.{0,6}最后一步.{0,8}|(?:申请人|本人|您的|最后|最终)?(?:声明|承诺|保证|签署|签名|签字)(?:书|与|和|及|并|、)*(?:声明|承诺|签名|签字|签署|提交|同意|授权)?"
                  r"|.{0,40}\b(?:check|review|confirm|verify|preview|sign|read)\b.{0,30}(?:\band\b|\bbefore\b|\bthen\b|&|/|,)\s*(?:you |we |to )*(?:(?:submit|send|pay|sign|declare|accept|lodge)\w*.{0,40}|confirm(?: (?:your |the |this )?(?:application|booking|order|registration))?)|(?:now )?(?:submit|send|lodge|confirm|complete|finish)(?: (?:your|the|this|my))?(?: (?:application|form|request|booking|order|registration|claim|details|answers))?"
                  r"|.{0,20}\b(?:final|last) (?:step|stage|page|check|review|confirmation|submission)\b.{0,20}|(?:(?:your|final|applicant|applicant's) )?(?:declarations?|statement of truth|terms and conditions|consent|undertaking|signature)(?: (?:and|&) (?:signature|consent|submission|declaration|submit|sign))?|(?:your )?signature|sign (?:the|your|this) .{0,20}")


PREFIX = re.compile(r"(?:步骤 ?|第? ?)[\d一二三四五六七八九十]+ ?(?:[步部]分?)?[.、:：)） ]*|(?:step|section|part) \d+\W*")      # 标题前面的「3.」「第 5 步」


def onward(text: str) -> bool:
    return undoable(text) and any(ON.match(p) for p in _parts(text))


def starts(text: str) -> bool:
    return undoable(text) and all(START.match(p) for p in _parts(text))


def draft(text: str) -> bool:
    return undoable(text) and bool(DRAFT.search(plain(text)))


def final(heads: list[str], words: list[str]) -> str:
    """heads：这一页的大标题（h1、h2），整句是在核对提交、声明、最后一步的；words：这张表单里的字，一句说了按下去就怎样的。返回那一句，没有是空的。"""
    for h in heads:
        if HEAD.fullmatch(plain(h)) or (m := PREFIX.match(plain(h))) and HEAD.fullmatch(plain(h)[m.end():]):
            return h
    return next((w for w in words for s in re.split(r"[。；;！!？?\n]|(?<=[a-z0-9)])[.](?=\s|$)", unicodedata.normalize("NFKC", w).casefold().replace("’", "'"))
                 if FINAL.search(s) or PRESSED.search(s) and THEN.search(s) and not NOT_THEN.search(s)), "")


STEP = re.compile(r"(?:步骤?|页|题|部分|环节|阶段|进度|\bsteps?|\bpages?|\bquestions?|\bsections?|\bparts?|\bstages?)\W{0,3}(?:第\s*)?(\d{1,3})\s*(?:/|of|out of|共|之)\s*(\d{1,3})(?!\s*/|\d)"
                  r"|第\s*(\d{1,3})\s*(?:步|页|题|部分|环节|阶段)[^\n\d]{0,4}?[/,，(（、]?\s*(?:共|总共|一共)\s*(?:有\s*)?(\d{1,3})\s*(?:步|页|题|部分|环节|阶段)"
                  r"|(?:共|总共|一共)\s*(\d{1,3})\s*(?:步|页|题|部分|环节|阶段)[^\n\d]{0,6}第\s*(\d{1,3})\s*(?:步|页|题|部分|环节|阶段)|(?<![\d/])(\d{1,3})\s*/\s*(\d{1,3})\s*(?:步|页|题|部分)(?!\d)", re.I)


def midway(text: str) -> bool:
    """写着的每一处都是后面还有；有一处到头了、一处都没写，就不算。"""
    at = []
    for m in STEP.finditer(unicodedata.normalize("NFKC", text)):
        n, of = (m[6], m[5]) if m[5] else next((m[k], m[k + 1]) for k in (1, 3, 7) if m[k])
        at.append((int(n), int(of)))
    return bool(at) and all(0 < n < of for n, of in at)

# ───────────── 按过一次、去的是又一页表的：这一页说的，认不认得出没事 ─────────────

SOUNDS_FINAL = re.compile(r"确认|核对|检查|提交|递交|最后|最终|完成|即将|声明|承诺|签(?!证|发)|同意|条款|协议|知情|付"
                          r"|汇总|小结|预览|完毕|收尾|告成|成功(?!案例|经[历验])|生效(?!日|时间)|结束(?!日|时间)|就[差绪]|只差|还差|马上就好|真实(?!姓名)|属实|无误|核[实验]|回执|结果$|提报|誓|保证|授权|委托|订单|下单|购物车|结[账帐算]|缴|^费用$|费用(?:明细|合计|总计|清单)|恭喜|感谢|谢谢|[不无][可能得法]|撤"
                          r"|\b(?:summary|preview\w*|nearly|one (?:more|last) (?:thing|step)|wrap(?:ping)?(?: \w+)? up|all set|good to go|before you go|done|that's (?:everything|all|it)|the end(?! of (?:your|the|this) (?:trip|stay|visit|course|contract|lease|tenancy)\b)"
                          r"|(?<!birth )(?<!in )orders?|bid(?:s|ding)?|deal|basket|cart|checkout(?! (?:date|time|day)\b)|total(?! number| income)|buy|purchas\w*|reserve|book (?:it|now|your|this|tickets?)|oath|undertaking|disclaimer|legal(?! (?:name|guardian|status|address))|acknowledg\w*|certif(?:y|ication)|authori[sz]ation|verif\w*|thank\w*|congrat\w*)\b"
                          r"|\b(?:submi\w*|send\w*|sent|confirm\w*|check(?![ -]?(?:in|out)\b)\w*|review\w*|final\w*|last(?! name)|almost|ready|about to|agree\w*|consent\w*|terms|declar\w*|sign(?:s|ed|ing|atures?)?|complet\w*|finish\w*|pay(?:s|ing|ments?)?)\b")
TOLD = re.compile(r"点击|单击|轻触|点(?=一?下|按|[「“\"'【]|下一|继续|保存|按钮|这里|此处)|按(?!照|护照|当地|[您你](?:平时|现在|护照|证件)|时|期|月|年|日|天|周|季|比例|揭|摩|需|规定|要求|顺序|实际)|继续(?!教育)|下一[步页题项]|保存|存(?=[为成好草下])|最后一?[步页题项关]"      # 说到按按钮、往下走、存下，说到最后一页
                  r"|\b(?:click|press(?!ure)|tap|hit|continu(?!ous)|proceed|sav(?:e|ing)|next(?! of kin| (?:year|month|week|day))|button|(?:last|final) (?:step|page|section|question|stage|part|screen))")
# 没提到按按钮，只说交了就改不了、撤不回的；说到提交的也看
_EDIT = r"(?:chang|edit|amend|alter|modif|undo|undone|correct|(?:go|come) back|return|withdraw|cancel|revers)\w*"
FIXED = re.compile(r"提交|递交|交上去|撤[销回]|反悔|不可逆|概不|不予|不接受|一经|即生效|无法补|扣除|换不[了回]|不能换|[改退]不[了回]|[改退][不没]?回不来|锁(?:定|住|死)|视为|最终(?:选择|决定|结果)|只有一次|仅有?一次|唯一(?:的)?(?:一次)?机会|扣款|扣费|从.{0,8}卡[里中上]|永久"
                   r"|(?:不[可能得许再予]|不允许|不接受|不受理|不支持|无法|没法|没办法|禁止|严禁|没有(?=.{0,4}(?:机会|余地|可能)))[^，,。；;]{0,8}(?:[修更]改|改[动正回]?|更[正换]|变更|编辑|退|返回|撤|恢复|重来|重填)|没有[修更]?改.{0,3}(?:机会|余地|可能)"
                   r"|(?:同步|共享|提供|转发|发送|公开|披露)给|只能.{0,8}(?:客服|人工).{0,4}(?:修改|更改|处理)|(?:修改|更改|改签|退改).{0,4}(?:收费|付费|扣)"
                   rf"|\bsubmi|irrevers|\bundo(?:ne)?\b|\bbinding\b|\block(?:s|ed)?\b|\bcharged?\b|\bcommits? you\b|\bone (?:chance|attempt|try|go)\b|\bonly (?:chance|attempt|try)\b|\bfinal (?:answer|choice|decision)|\b(?:is|are|be) (?:final|permanent)\b|\bdisabled after\b|\bnot allowed after\b"
                   rf"|\bno (?:changes|refunds?|way back|going back)\b|\bnot accept (?:\w+ )?changes\b|\b(?:changes?|edits?|amendments?) .{{0,20}}\b(?:cost|fee|charge)|\bnow permanent\b|\blost if you\b|\bcommitting\b|\bshared with\b|\blose your\b|\bshare .{{1,20}} with\b|\b(?:not|no longer|im)\W?possible\b(?! to upload)|(?:\b(?:cannot|can not|unable to|not be able to|no longer|no way to|(?:may|must|could) not)\b|\b(?:can|won|couldn)'t\b)[^,.;]{{0,30}}\b{_EDIT}", re.I)
# 说会怎样、不能怎样、只有这一回、要花钱的：去掉认得出是在教他怎么填的（USUAL），还剩下这样的字，就当成认不出
AHEAD = re.compile(r"不[可能得许准予再]|不允许|无法|没法|没办法|将|会|限.{0,6}[一1] ?次|一次|即止|回不了|费|钱|款|冻结|注销|作废|失效|公示|公开|下单|放弃|通知|代[您你为]|自动|立即|即时|马上|归.{0,6}(?:所有|了)|就[^，,。；;]{1,8}了$|默认同意|回头路|影响[您你]|生效"
                   r"|\b(?:will|shall|cannot|can not|(?:may|can) only|only (?:once|one (?:chance|time|go|try))|once(?=\.?$| (?:only|per|sent|done|gone|paid|made|chosen|it))|no (?:turning|way|going|amend\w*|chang\w*|refund\w*|cancel\w*|exception\w*|further|second)|(?:may|must|is|are|be) not|not (?:be )?(?:permitted|allowed|returned|refunded|accepted|possible|reopen\w*|repeat\w*)"
                   r"|permanent\w*|final\w*|clos(?:es?|ed|ing)|waiv\w*|forfeit\w*|bill(?:s|ed|ing)?|fees?|costs?|money|pay\w*|deduct\w*|straight to|stays?(?= (?:sent|locked|as))|use up|expires?|expired|automatically|immediately|instantly|becomes?|takes? effect|counts? as|giv(?:e|ing) up|gets? (?:your|deleted|cancel\w*)|pass(?:es|ed)? (?:this|it|your .{1,20}) (?:to|on)|nobody can|(?:is|are) kept|ends? (?:when|once|if)|one shot|stands|accept\w*|agree\w*|notif\w*|leaving|go(?:es|ing) (?:to|on|live))\b|(?:\b(?:can|won|mustn|shan)'t|'ll)\b")
USUAL = re.compile(r"不[可能得要](?:为空|留空|空着?|超过|多于|少于|大于|小于|早于|晚于|低于|高于|短于|包含|含有?|只[填写]|[填写漏用]|使用|输入|[带加]空格|有(?:空格|横线|标点|符号)|相同|一样|重名|模糊|[多单]选|选择?(?:周末|节假日|过去|以前|早于)|确定|过期|为?负|是|[与跟和]|重叠|看不清|出现)|无法(?:上传|显示|看到|看清|确定|提供|记起|记得|填写)|没有?办法提供"
                   r"|会(?:议|员|计|话|说|讲)|[社工商协]会|将来|(?:我们|信息|资料|号码|邮箱|这[些个]?|它|该信息|只|仅|才)*+(?:会|将)(?:只|仅)?(?:用[于来它这]|联系[您你]|给[您你]打|打[给这]|发(?:邮件|短信|信)?给[您你]|问[您你到]|用到|看到|显示)|通知[您你](?!的)"
                   r"|第一次|[上每多几]一?次|一次[以及]|自动(?:计算|填[充入好]|补全|带出|保存|识别|换算)|(?:[生学住保路]|住宿|医药|生活)费(?:由|来源|是|谁|多少)|费用(?:来源|由|是|谁)|存款|[付出]钱的?人|谁(?:出钱|付钱|付费|承担)"
                   r"|\b(?:(?:we|this|it|they)(?: will|'ll) (?:only |also |never |not |then )*(?:use(?! up)|ask|contact|call|email|text|need|show|help|send you|be used|share)|you(?: will|'ll) (?:also |only |then )?(?:need|find|be asked|see|get|be able to (?:change|edit|come back|go back|return|save|add))|you will not be able to (?:use|enter)|will you|who (?:will|is going to) (?:pay|cover)"
                   r"|(?:cannot|can not|must not|may not|can't|mustn't) (?:be (?:before|after|blank|empty|more|less|longer|shorter|earlier|later|in the|older|younger|larger|smaller|bigger|over|under|negative|zero|an?|the)|enter|use|include|contain|remember|find|exceed|upload|see|read|choose (?:an?|the|dates?|more|both))|(?:not |un)(?:be )?able to (?:use|enter|choose|upload|find)|(?:is|are|do|does) not (?:required|needed|sure|have|need|include)|school fees|tuition fees|stays? (?:in|at|with)|going to (?:stay|visit|study|work))\b")
NOT_SENT = re.compile(r"(?:不会|并?不|尚未|还未|还没|没有)(?:立即|马上|直接|自动|真的)?(?:被)?(?:提交|递交|交上去|发送|扣款|扣费|收费)(?:您的?|你的?|任何)?(?:申请|表格|信息|资料|内容|东西)?"
                      r"|\bnothing (?:is|will be) (?:submitted|sent) until you (?:(?:press|click|select|tap) )?submit\b(?: (?:button )?(?:on|at) the (?:last|final) page)?|\bnothing (?:is|will be) (?:submitted|sent|charged)\b(?: (?:when|until) you)?|(?:\b(?:we|it|this|your (?:application|form|answers)) )?\b(?:has|have) not (?:yet )?(?:been )?(?:submitted|sent)\b(?: anything)?(?: yet)?|(?:\b(?:we|it|this|your (?:application|form|answers)) )?\b(?:will not|won't|does not|doesn't|do not|don't|is not|isn't|are not|aren't) (?:be )?(?:yet )?(?:submit(?:ted)?|sen[dt]|charged?|lodged?)\b(?: yet\b)?(?: (?:your |the |this |any)?(?:application|form|answers|thing|information)?\b)?")
STAKE = re.compile(r"送|寄|转交|交给|通知|联系(?!方式|人|电话|信息|地址)|核对|无误|检查|完毕|全部|所有|最后|最终|即将|声明|签(?!证|发)|条款|协议|知情|付|费|扣|款|钱|收取|订单|占用|名额|机会|失效|审|代表|意味|等于|无须|一旦|账[号户]|套餐|方案|优惠|券|车票|机票|门票|选课|合同|将|会(?!议|员)|即(?!可)|自动|锁|排队|名单|我们|人员|系统|使馆|视"
                   r"|\b(?:sen[dt]\w*|final\w*|last(?! name)|complet\w*|finish\w*|done|charg\w*|bill\w*|fees?|lodg\w*|process\w*|review\w*|case\w*|cannot|can't|unable|no longer|undone|lock\w*|claim\w*|h[eo]ld|register\w*|join\w*|trial|attempts?|will|we|us|our|they|correct|everything|only|draw|lottery|ballot|queue|waiting|competition|refund\w*|bookings?|accounts?|plans?|packages?|offers?|tickets?|deals?|subscriptions?)\b|'ll\b")
_OBJ = r"(?:(?:右|左|上|下|旁)(?:侧|方|边|面|上角|下角)?的?)?(?:[「“\"'【][^「」“”\"'【】]{1,12}[」”\"'】]|下一[步页]|继续|保存|添加|地图|图片|照片|头像|日历|加号|问号|\+|下拉|姓名|已填.{0,3}|添加.{0,4}(?=按钮)|输入框?|空格|这里|此处|此|链接)?(?:按钮|图标|键|链接|箭头|框|菜单)?"
_PRESS = rf"(?:本页|信息|内容|资料)?(?:请|您|你|可以?|再|然后|接着|先|随时)*+(?:点击?|单击|轻触|按下?){_OBJ}|(?:本页|信息|内容|资料)?(?:请|您|你|可以?|再|然后|接着|先|随时)*+(?:继续|保存|下一[步页])"
_SEE = (r"(?:填写?|录入|输入|查看|浏览|预览|阅读|了解|选择?|挑选|暂存|上传|添加|增加|新增|修改|编辑|返回|回到|打开|展开|收起|关闭|放大|缩小|切换|搜索|查询|筛选|下载|打印|跳过)(?![「“\"'【]?(?:继续|下一|保存))[^后并就被已给由]{0,16}"
        r"|(?:进入|前往|去|到)(?:下一.{0,3}|.{0,8}(?:信息|页面?|部分|环节|资料|方式|情况|说明|经历|行程)|第 ?\d+ ?[步页题])|继续(?:(?:填写?|编辑|修改).{0,8})?")
_FILLED = r"(?:请|每)?(?:在下方|在下面|先)?(?:填(?:写|好|完)?|选(?:择|好)?|上传|输入|添加)(?:好|完整?)?(?:以下|下面|下方|本页|这一?页|此页|上面|以上|您的)?(?:的)?(?:信息|内容|资料|各项|照片|姓名|一页)?"
_BY = r"(?:by |when you |once you |if you )?(?:please |you can |then |just |now |simply )*+"
_THING = r"(?:the |an? |on )*+(?:[\"'“][^\"'“”]{1,20}[\"'”]|「这个」|tab|back|edit|next|continue|save(?: and continue)?|add|here|(?:(?!and |to )\w+ ){0,3}(?:button|icon|map|image|photo|link|arrow|calendar|question mark|(?:plus|minus) sign|\+|day|date|box|field))(?: button| icon)?(?: below| above)?"
_DO = r"(?:fill (?:in|out)|answer|type|see|view|look at|read|choose|select|pick|upload|add|edit|change|open|close|expand|hide|show|search|filter|download|print|(?:keep|save) your (?:progress|answers|work|draft)|enter (?:your|another|an?|the)|(?:go|move) (?:back |on )?to the (?:next|previous)|come back|return to)\b(?!.*\b(?:and|then|which|that|to|for|with)\b).{0,40}|continue"
_LATER = r"later|at any time|any ?time|whenever you (?:like|want)"
# 一小句认得出没事的几样：按了去填、去看、去选；填好这一页再按；先准备好什么；以后还能改、下次接着填
CALM = _any(
    rf"(?:{_PRESS})(?:后|之后|以后)?(?:您|你|即?可以?|就?能|来|以便?|便可)*+(?:{_SEE})", rf"(?:{_PRESS})(?:即可)?",
    rf"{_FILLED}(?:后|之后|以后)?(?:{_PRESS})?(?:即可)?", rf"(?:在?(?:{_PRESS})(?:之前|以前|前))?(?:请|您|你|需要?|先|提前|务必)*+(?:准备|备|带|拿)(?:好|齐).{{1,24}}",
    r"(?=.{0,20}(?:可以?|能|随时|下次|以后|稍后|后面))(?:(?:本页|信息|内容|资料)?保存(?:后|以后|之后)?|之后|以后|后面|后续|下次|稍后|随时|您|你|也|都|仍|还|可以?|能|先|再|回来|返回|登录后?|继续|接着|来)*+(?:(?:修改|更改|编辑|改|填写?|补填)(?:内容|信息|答案)?)?",
    rf"{_BY}(?:click|press|tap|select|hit|choose|use)(?: on)? {_THING}(?: (?:to|and) (?:{_DO})| for (?:help|an example|more (?:information|details|help))| (?:if you want to|to) (?:come back|continue|finish) later| (?:when|once) you have (?:answered|filled in) (?:this|the) (?:page|question|section))?", rf"(?:please |then |you can )*continue to the next (?:page|step|section)", rf"(?:再|请|然后)*+(?:{_SEE})", r"(?:your )?(?:answers?|progress|changes|drafts?|work) (?:is|are|will be) (?:automatically )?saved(?: automatically)?(?: as you go)?",
    r"(?:please )?(?:once you have |once you've |when you have |after you have )?(?:fill(?:ed)? (?:in|out)|enter(?:ed)?|answer(?:ed)?|choose|chosen|select(?:ed)?) (?:this|the|your|an?)\b.{0,30}",
    r"(?:please )?(?:(?:have|get|keep) .{1,40}? (?:ready|to hand|at hand|handy)|(?:gather|prepare) .{1,40}?)(?: before (?:you )?(?:continu\w+|proceed\w*|start\w*|(?:click|press|select)\w* (?:next|continue)))?",
    rf"(?:you |can |may |also |always |still |please |and )*+(?:save(?: (?:your|this|the) \w+)?(?: and )?)?(?:(?:come back|return|continue|(?:finish|complete) (?:it|this)|(?:go back )?(?:and )?change (?:this|it|them|your answers?)|edit (?:this|it|them|your answers?))(?: to (?:it|this))? (?:{_LATER}))", rf"save your (?:progress|answers|work|draft)")
NAMED = re.compile(r"(?:下一步|继续)\W{0,2}(?:填写?|选择?|查看|上传|添加)?.{0,6}(?:信息|资料|方式|经历|行程|情况|地址|住址|职业|学历|教育|家庭|日期|照片|材料|联系人)|(?:continue|proceed|next|skip|go to|jump to)(?: to|:| -| –)* (?:(?:the|your|my|a) )?(?:\w+ )?(?:page|step|section|questions?|details|information|address|trip|travel|passport|contacts?|education|employment|job|family|dates?|documents?|photos?|form)")
LEAD = _any(rf"(?:在)?(?:{_PRESS})(?:之前|以前|前|后|之后|以后)", r"[如若](?:果)?(?:有|需要?)(?!问).{1,10}", rf"{_FILLED}(?:后|之后|以后)", r"before (?:you )?(?:continu\w+|proceed\w*|start\w*)", r"to (?:add|change|edit|see|view|upload) .{1,30}", r"(?:by )?(?:saving|continuing|clicking \w+|pressing \w+)( this page)?")      # 半句：后面那半句说了什么才算


# 整句说到提交、撤回，认得出没事的：提交以前还能改、能看；要交哪些材料；填错了能撤回
SPOKEN = _any(
    r"(?:您的?|本页)?(?:草稿|内容|进度|信息|答案|资料)?(?:已|会|将)?(?:经)?自动保存(?:草稿|内容|进度)?",
    r"(?:(?:您|你|都|还|也|仍|可以?|能|在)*+(?:最后一页|正式|最终)*+提交(?:之前|以前|前)[,，]?)(?:您|你|都|还|也|仍|可以?|能|随时|再|先|返回|回来|进行)*+(?:修改|更改|编辑|检查|查看|核对)(?:所有|全部|已填)?的?(?:内容|信息|答案|资料)?",
    r"(?:您|你|需要?|须|应|请)*+提交的?(?:以下|下列)?(?:材料|资料|文件|证件|照片|证明)(?:的)?(?:清单|说明|列表|要求)?(?:如下)?", r"(?:填错了?|您|你|都|也|还|以后|之后|随时)*+(?:可以?|能)(?:随时)?撤[回销](?:上一步|修改|更改)?",
    r"(?:the )?(?:documents?|files?) you(?: will|'ll)? (?:need|have) to submit", r"you (?:do not|don't) (?:need|have) to submit \w+(?: \w+)? (?:now|yet|today|at this stage)", r"(?:您|你|的|还|现在|目前|本页|此页|这一页|申请|表格|内容|信息|资料)++",
    r"you (?:can|may|will be able to) (?:still |also |always )*+(?:change|edit|review|check|undo|go back and (?:change|edit|check))(?: (?:this|it|them|your (?:answers?|details|information)))?(?: (?:at any time|any time|later))?(?: before (?:you )?submit(?:ting)?(?: (?:it|your application|the form))?)?")


def harmless(says: str) -> bool:
    """说到按按钮、说到提交的一句，每一小句都认得出没事：按了去填、看、选、传、加，先准备好什么，写明不会交、以后还能改、下次接着填。"""
    s = unicodedata.normalize("NFKC", says).casefold().replace("’", "'").strip()
    of, _, which = s.rstrip("。.;；").partition(":")
    if SPOKEN.fullmatch(of.strip()) and not any(p.search(which) for p in (STAKE, ACT_ZH, ACT_EN, TOLD, FIXED)) and (FIXED.search(of) or not which):
        return True
    if undoable(s) and not STAKE.search(s) and (WHOLE.fullmatch(s) or not TO.match(s) or NAMED.fullmatch(s)):
        return True
    rest = NOT_SENT.sub(" ", re.sub(r"(填写?|选择?|上传|添加|输入)完成(?=后|以后|之后|[,，])", r"\1好", s))
    rest = re.sub(r"\b(?:finish|complete) (?:it|this) later\b", "continue later", rest)
    if STAKE.search(rest) or ACT_ZH.search(rest) or ACT_EN.search(re.sub(r"\breturn(?= at any ?time)|\badd(?= to (?:add|enter|fill|see|upload)\b)", " ", rest)):
        return False
    parts = [x for x in (p.strip() for p in re.split(r"[,;:.!?。、]", re.sub(r"[「“\"'【][^「」“”\"'【】]{1,12}[」”\"'】]", "「这个」", rest))) if x]
    sent = rest != s and bool(NOT_SENT.search(s))
    return all(CALM.fullmatch(p) or LEAD.fullmatch(p) or WHOLE.fullmatch(p) or sent and SPOKEN.fullmatch(p) for p in parts) and (sent or any(not LEAD.fullmatch(p) for p in parts))


def strange(heads: list[str], words: list[str], plain: Callable[[str], bool]) -> str:
    """这一页上认不出没事的那一句：大标题里有确认、提交、最后、声明、汇总、订单这些字的，不管整句像不像；这张表单里说到按按钮、往下走、存下，或者说到提交、说改不了撤不回，或者说了会怎样、不能怎样（to_come），又不是 harmless 的。没有是空的。
    plain：这一句只是一格的名字、表上平常的几个字（「Expiry date」「每月费用」），不看它说会怎样。提交、按下去这些照看。
    只在「下一步」没写第几步、放行的凭据只是按过一次的时候看。句子太长、太多，browser.mjs 没给全的，也算认不出。"""
    low = lambda x: unicodedata.normalize("NFKC", x).casefold().replace("’", "'")          # noqa: E731
    return next((h for h in heads if SOUNDS_FINAL.search(low(h))), "") or next((w for n, w in enumerate(words) if n >= 200 or (TOLD.search(low(w)) or FIXED.search(low(w)) or to_come(low(w)) and not plain(w)) and (len(w) >= 300 or not harmless(w))), "")


def to_come(says: str) -> bool:
    """一句话说了会怎样、不能怎样，又认不出是在教他怎么填。问他的一句（「您会说哪些语言？」）不算。"""
    return not says.rstrip().endswith(("?", "？")) and bool(AHEAD.search(USUAL.sub(" ", NOT_SENT.sub(" ", says))))
