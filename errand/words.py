"""字面上就认得出的几样。gate.py 用，不叫模型。按下去做的是什么、花不花钱，是问模型的（judge.py）。

  decoded(url)          解开的网址，给他看的
  sums(text)            写着的钱数，免费的 0 元不算
  costly(label, value)  这一项选上就要花钱、以后自动扣钱、放弃权利、公开出去
"""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import quote, unquote


def decoded(url: str) -> str:
    """%E5%… 解到不再变；看不见的字、换行留着 % 的写法。"""
    while (more := unquote(url)) != url:
        url = more
    return re.sub(r"[\x00-\x1f\x7f-\xa0\u00ad\u1680\u2000-\u200f\u2028-\u202f\u205f-\u206f\u3000\ufeff]", lambda m: quote(m[0]), url)


_COIN = r"rmb|cny|usd|gbp|eur|hkd|jpy|aud|cad|sgd|chf"
SUM = re.compile(rf"[¥￥$£€₩₹]\s*\d[\d,.]*\d|[¥￥$£€₩₹]\s*\d|(?<![\d.,])\d(?:[\d,.]*\d)?\s*[万千百]?\s*(?:元|块钱?|人民币|港币|美[元金]|英镑|欧元|日元|澳元|加元|新币|(?:{_COIN}|pounds?|dollars?|euros?)(?![a-z]))|\b(?:{_COIN})\s*\d[\d,.]*", re.I)
BARE_SUM = re.compile(r"(?:总[价计额]|合计|共计|应付|实付|小计|每[晚天月年人]|\b(?:total|amount due|subtotal|balance due))[^\d\n，。]{0,8}?(\d[\d,.]*\d|\d)(?![\d%])", re.I)      # 没写币种的：「总价 1900」


def sums(text: str) -> list[str]:
    """字里写着的钱数，大于 0 的，照原样。没写币种的，只认「总价」「合计」后面跟着的。"""
    s = unicodedata.normalize("NFKC", text)
    got = [m[0].strip() for m in SUM.finditer(s)] + [m[0].strip() for m in BARE_SUM.finditer(s) if not SUM.search(m[0]) and not SUM.match(s, m.start(1))]
    return [x for x in dict.fromkeys(got) if re.search(r"[1-9]", x)]


# 选上就要花钱的、以后自动扣钱的、放弃权利的、公开出去的：选项自己写着；或者那一格问的是这个，选的是「开启」「是」
_COSTS = re.compile(r"购买|加购|投保|付费|收费|自动续|续[费订]|年付|月付|包[年月]|订阅|升级|放弃|公开(?!课|日|信息$)|\b(?:buy|purchase|add (?:\w+ ){0,2}(?:insurance|cover|protection)|paid|premium|auto-?(?:matically )?renew\w*|subscribe|upgrade|waive\w*|give up|(?:make|be|is)\b.{0,12}\bpublic)\b|^public$", re.I)
_COSTS_ASKED = re.compile(r"(?:购买|加购|投保|增加|添加).{0,8}险|自动(?:续|扣)|续[费订]|增值|付费|公开|放弃|\b(?:(?:add|buy|purchase|include)\b.{0,20}\b(?:insurance|cover|protection)|auto-?(?:matic )?renew\w*|paid|waive\w*|public)\b", re.I)
_ON = re.compile(r"开启|打开|开通|是的?|要|需要|勾上|好|同意|yes|on|enabled?|true|agree|ok", re.I)


NEWS = re.compile(r"订阅[^，。；]{0,10}(?:邮件|简报|资讯|周报|日报|月报|通讯|推送|消息|新闻|动态|通知)|\bsubscribe\b[^.;]{0,40}\b(?:newsletters?|news|e-?mails?|updates|mailing list|alerts)\b", re.I)      # 收邮件的订阅，不花钱


def costly(label: str, value: str) -> bool:
    label, s = NEWS.sub("", label), NEWS.sub("", unicodedata.normalize("NFKC", value)).strip()
    return not re.match(r"不|无|否|暂不|没|no\b|none|don't|without", s, re.I) and (bool(sums(s)) or bool(_COSTS.search(label if s == "勾上" else s)) or bool(_ON.fullmatch(s) and _COSTS_ASKED.search(unicodedata.normalize("NFKC", label))))
