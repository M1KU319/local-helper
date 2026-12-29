"""Shared response shapes and typed failures. No runtime, profile or provider imports."""
from __future__ import annotations


class ModelError(Exception):
    """问模型没问成。话里不抄模型答的、服务回的原文：里面可能有屏幕上的字、真名，写进错误列、状态、日志，彻底删除（erase.py）清不到。
    原文在 answer 上，只给 scripts/ 里的评测看（shown）。看状态、ping 的请求里没有他的内容，服务回的照写。"""

    def __init__(self, what: str, answer: str | None = None):
        super().__init__(what)
        self.answer = answer

    def shown(self) -> str:
        """连着原文头上的一段：只给评测打印，话都是编的。"""
        return f"{self}：{self.answer[:300]}" if self.answer else str(self)


class ModelUnavailable(ModelError):
    """连不上、服务出错：后台活过一会儿再试。"""


class Silent(ModelUnavailable):
    """连上了，SILENCE 秒没有动静。"""


class ModelChoiceUnreadable(ModelUnavailable):
    """在用哪个型号读不出来：一个请求都没发。"""


class NotPermitted(ModelUnavailable):
    """用户的授权不许把这些资料给这个模型（authorization.py）：一个请求都没发。模型本身没有坏。"""


class ContextLimit(ModelError):
    """The trusted renderer could not admit this request. No inference took place."""
    def __init__(self, stage: str, budget: dict):
        super().__init__(f"context_limit ({stage}, not dispatched)")
        self.evidence = {**budget, "stage": stage, "code": "context_limit", "dispatched": False}


class BadAnswer(ModelError):
    """这一次的回答不能用（断在半截，或意思上不对）：记下来，跳过。"""


class CutOff(BadAnswer):
    """写到 max_tokens，断在半截。"""


class Rejected(BadAnswer):
    """模型不收这一个请求（格式不对）。多半是这一个请求的错，再问别的照样能答；服务换了参数、什么都不收，也是这个：拿 ping 分。"""


class TooLong(Rejected):
    """提示加上回答的上限，超过这个型号的上下文。"""


class Interrupted(Rejected):
    """这一个请求没答完（没有动静、断在半截、5xx）；极小的请求却答得成，不是模型断了。"""


STRING, STRINGS = {"type": "string"}, {"type": "array", "items": {"type": "string"}}


def schema(**props) -> dict:
    """给 ask(schema=…) 用的一个对象：这些字段都要有，照这个次序写，不许多别的。"""
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
