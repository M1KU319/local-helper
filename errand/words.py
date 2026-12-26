"""Conservative warning signals. Page text never grants permission to submit."""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import unquote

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
          r"|set (as|up|to|my|default)|make (a|an|this|it|my|default)|mark (as|all|this)|clock (in|out)|rotate|regenerate|connect|link|sync|import|install|execute|run|launch|deploy|verify|certify|attest|remind|notify|alert|call|dial|ping|poke|nudge|like|react|endorse|recommend|tip|gift|borrow|lend|rent|lease|hire|fire|promote|demote|ban|mute|lock|seal|stamp|issue|charge|deposit|schedule|arrange|reply|comment|rate|(?P<output>print)"
          r"|confirm|approve|reject|decline|refuse|accept|agree|consent|authori[sz]e|allow|grant|permit|sign(?! ?(in|language)\b)|signout|log ?(out|off)|log \w+ (out|off)"
          r"|(un)?subscribe|opt[ -]?(in|out)|unlink|disconnect|unfollow|follow|invite|book|reserve|hold|re-?schedule|re-?book|pay|buy|purchase|re-?order|donate|pledge|transfer|redeem|renew"
          r"|upgrade|downgrade|activate|enable|enrol+|register|create (an )?account|join|leave|quit|exit|resign|abandon|forfeit|give up|drop|vote|bid|place|claim|request|lodge|finish|complete|done|end|stop|switch (account|user)\w*"
          r"|turn (on|off)|start (over|again|afresh)|replace|overwrite|merge|generate|forget|change (plan|password|email|phone|card)|update (payment|card|password)|add (to|a card|card|funds|money)|start (an? |the |my )?(exam|test|quiz|trial|free|membership|subscription|order|timer|game)|begin (exam|test)|refresh .*(key|token|code)|refund|release|return (?!to\b)\w+|close (?!this|the|window|message|menu)\w+|check[ -]?(in|out)|file (a|my|your|for)|agreed|no longer|never|lose|cannot|can't|will be|without")
ORDER_EN = re.compile(rf"(^|[,;:.!?&/(]\s*|\b(and|then|or|to|i|please|yes|no|now)\s+)({_VERBS})\b")      # 当命令用的：一句的开头、and 后面
WIPE_EN = re.compile(r"\b(delete|remove|erase|unsubscribe|log ?(out|off)|signout|sign out|cancel|withdraw|deactivate|revoke|terminate|opt[ -]?out)\b")
ABOUT_EN = re.compile(r"^(how|what|when|why|where|who|about|guidance|guide|help(?! me| us)|information|can i|do i)\b"
                      r"|^(refund|transfer|claim|request|exchange|order|purchase|booking|deposit|charge|issue|report|rent|lease|call|vote|renew\w+|transaction|trade)s? "
                      r"(policy|policies|rules?|guidance|information|history|terms|conditions|help|faqs?|process|status|fees?|charges|options|times|records?|statistics|centre|center|prices?|cent\w+|management)$")
PATH = re.compile(r"(?<![a-z])(log-?_?out|log-?_?off|sign-?_?out|delete|remove|cancel|unsubscribe|opt-?_?out|withdraw|revoke|terminate|deactivate|disconnect|unlink|confirm|submit|reset|approve|reject|accept|agree|void|discard|clear|pay|checkout|renew|redeem|release)(?![a-z])")


def plain(text: str) -> str:
    """全角当半角、小写、空白合一，去掉两头的箭头和符号。"""
    s = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).casefold().replace("’", "'")
    return re.sub(r"^[^\w(]+|[^\w)]+$", "", s)


def action_path(path: str) -> bool:
    """同一目的地的直接打开与链接点击采用同一检查。"""
    return bool(PATH.search(plain(unquote(path))))


SAFE, APPROVAL, CHANGE = range(3)


def risk(text: str, path: str = "") -> int:
    """授权和已提交结果是否可能改变分开。输出设备也须确认，但不能据此推翻网站回执。"""
    if action_path(path):
        return CHANGE
    level = SAFE
    for part in re.split(r"[/;:!?。！？\n]", unicodedata.normalize("NFKC", text)):
        s = plain(part)
        if WIPE_ZH.search(s) or ACT_ZH.search(s) and not ABOUT_ZH.match(s):
            return CHANGE
        if not ABOUT_EN.search(s):
            if WIPE_EN.search(s):
                return CHANGE
            for match in ORDER_EN.finditer(s):
                if not match["output"]:
                    return CHANGE
                level = APPROVAL
    return level
