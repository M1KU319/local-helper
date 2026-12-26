"""本地模型服务：局域网 Windows 上的 Basalt（OpenAI 格式），加载、换型号、排队都归它管。接口见 docs/模型接口.md。

问的都是在用的那一个型号（models.Choice）：每个请求发以前现读，换了，下一个请求就用新的，常驻服务不用重启。读不出来是哪个（ModelChoiceUnreadable）：
什么都不发，连状态也不看。跟着结果存的，是真问了的那个：usage 里的 "model"。
  · ask(content, schema=…)：出一个 JSON 对象。每次都带 JSON Schema：输出按它的语法约束，字段、次序、类型、可选值都只能照它写，
    所以拿到的回答不再查形状，只查意思。think 是想要多少思考（none、low、high……），写成这个型号最近的一档；关不掉思考的，给思考的另加（models.Model）。
  · stream(content, schema=…)：同一个请求，边写边出（只有秘书在本机答用，gateway.py）。读半截的 JSON 用 pydantic 自带的 from_json。
  · room(…)、tokens(…)：提示最多放得下多少、一段字占多少，写长提示的先看。
  · ping()：极小的请求（1 个 token），让模型别因为空闲被卸载；没加载、加载着别的型号时，服务会先换上它。
  · 给 abort（abort.py）：点停止时马上断开。
  · asking(vision, call, tries)：后台为一件事问，没问成的分清是模型断了，还是这一件的事；是这一件的事，当场再问，一共 tries 次。
排队、加载、换型号都是在等，不是没问成：请求一律边写边收，服务每隔一会儿来一行 keep-alive，来着就一直等，没有总时限；SILENCE 秒什么都没来才算断了。
没问成的分几种，类的名字就是哪一种：ModelUnavailable 连不上、服务出错、服务的回答里缺了要用的（正在换程序、别的服务）；Silent 没有动静了；ModelChoiceUnreadable 不知道在用哪个；
Rejected 不收这个请求，TooLong 太长，Interrupted 只有这一个没答完；CutOff 断在半截；BadAnswer 别的不能用的回答。
发出去的是原文、截图：直连，不看系统和环境变量里的代理（trust_env=False；httpx 默认连 127.0.0.1 也走代理）。
"""

from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar

import httpx
from pydantic_core import from_json

from .abort import Abort
from .client import lines, storable
from .config import Settings
from .models import THINK_TOKENS, Choice, Model, Status  # noqa: F401 —— THINK_TOKENS 从这里也引得到

T = TypeVar("T")
log = logging.getLogger("local_helper.vision")

SILENCE = 60.0              # 这么多秒一行都没来：断了（keep-alive 最多隔 10 秒一行）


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


class Vision:
    def __init__(self, url: str, model: str = "", *, key: str | None = None, choice: Path | None = None, env: Path | None = None,
                 transport: httpx.BaseTransport | None = None):
        self.url = url.rstrip("/")                 # OpenAI 格式的根，…/v1
        self.choice = Choice(choice, model, env)
        headers = {"Connection": "close", **({"Authorization": f"Bearer {key}"} if key else {})}   # 每个请求新连接：abort.py
        self._http = httpx.Client(headers=headers, transport=transport, timeout=httpx.Timeout(10.0, connect=5.0), trust_env=False)

    def active(self) -> str:
        """在用的型号。要问它的都先过这里。"""
        try:
            return self.choice.read()
        except (OSError, ValueError) as e:
            raise ModelChoiceUnreadable(f"不知道在用哪个本地模型，什么都没问：{self.choice.path} 读不出来（{e}）。用 local-helper model use 型号 重新定") from e

    @property
    def model(self) -> str | None:
        """在用的型号，写进留底用；读不出来是 None。"""
        try:
            return self.active()
        except ModelChoiceUnreadable:
            return None

    @contextmanager
    def _reached(self) -> Iterator[None]:
        """这里面发请求：没连上的、断了的写成 ModelUnavailable，等不到动静的写成 Silent。"""
        try:
            yield
        except httpx.ReadTimeout as e:
            raise Silent(f"模型 {self.url} 没有动静了") from e
        except httpx.HTTPError as e:
            raise ModelUnavailable(f"连不上模型 {self.url}：{type(e).__name__} {e}") from e

    def _json(self, method: str, url: str, read: Callable[[Any], T], **kw) -> T:
        """不碰模型的几个请求：看状态、型号，数 token。read 读回答；里面缺了要用的、不是该有的样子，是服务这会儿用不了，和连不上一样。"""
        with self._reached():
            r = self._http.request(method, url, **kw)
        if r.status_code != 200:
            raise ModelUnavailable(f"{url} 返回 {r.status_code}", r.text)
        try:
            return read(r.json())
        except KeyError as e:
            raise ModelUnavailable(f"模型服务这会儿用不了：{url} 的回答里没有 {e.args[0]}", r.text) from e
        except (ValueError, TypeError, AttributeError) as e:
            raise ModelUnavailable(f"模型服务这会儿用不了：{url} 的回答不是该有的样子", r.text) from e

    def models(self) -> dict[str, Model]:
        """服务上有的型号，照它说的。只有这一个不用先知道在用哪个：读不出来的时候，要靠它换。"""
        return self._json("GET", f"{self.url}/models", lambda d: {m.name: m for m in map(Model.read, d["data"])})

    @property
    def spec(self) -> Model:
        """在用的型号能做什么。"""
        name = self.active()
        if name not in (have := self.models()):
            raise ModelUnavailable(f"服务上没有 {name}（有的是 {'、'.join(have)}）：用 local-helper model use 换一个")
        return have[name]

    def status(self) -> Status:
        self.active()
        return self._json("GET", f"{self.url}/status", Status.read)

    def ready(self, st: Status) -> bool:
        """加载着的是不是在用的型号。"""
        return st.loaded and st.model == self.model

    def room(self, max_tokens: int, think: str = "none") -> int:
        """提示最多放多少 token：上下文减去回答、思考。"""
        return self.spec.room(max_tokens, think)

    def tokens(self, text: str) -> int:
        """在用的型号把这段字切成多少 token。"""
        return self._json("POST", f"{self.url.removesuffix('/v1')}/tokenize", lambda d: len(d["tokens"]), json={"model": self.active(), "content": text})

    def ping(self) -> None:
        """极小的请求，写法和 ask 的一样（只要一个 token）。两处用它：隔一阵发一个，模型就不会因为空闲被卸载（秘书网关要它随时能答）；
        一个请求被拒、报错了，拿它分是那个请求的事，还是服务的事（换了参数，什么都不收）。没答成：ModelUnavailable。"""
        try:
            for _ in self._pieces(self.spec, [{"type": "text", "text": "1"}], 1, {}, None, schema(answer=STRING), "none"):
                pass
        except CutOff:
            pass
        except Rejected as e:
            raise ModelUnavailable(f"极小的请求也没问成：{e}", e.answer) from e

    def ask(self, content: list[dict], max_tokens: int = 1024, abort: Abort | None = None, *, schema: dict,
            think: str = "none", system: str = "") -> tuple[dict, dict, float]:
        """返回（回答的 JSON 对象，用了多少 token、问的是哪个型号，用了几秒）。max_tokens 是给回答的，思考的另加。"""
        t0, usage, m = time.monotonic(), {}, self.spec
        text = "".join(self._pieces(m, content, max_tokens + m.thinking(think), usage, abort, schema, think, system))
        return _parsed(text), usage, time.monotonic() - t0

    def stream(self, content: list[dict], max_tokens: int, usage: dict, abort: Abort | None = None, *, schema: dict,
               think: str = "none") -> Iterator[dict]:
        """和 ask 一样问，边写边出：每来一块，吐一次写到这里的对象（最后那个字符串可以是半截；转义切在中间的，那一个字先不算）；
        最后吐的是写完的，和 ask 返回的一样。用了多少 token、问的是哪个型号写进 usage。中途断线、断在半截：照 ask 那样报错。"""
        text, m = "", self.spec
        for piece in self._pieces(m, content, max_tokens + m.thinking(think), usage, abort, schema, think):
            text += piece
            if text.strip():                         # 开头可以先来几个空白
                yield _parsed(text, lambda x: from_json(x, allow_partial="trailing-strings"))
        yield _parsed(text)

    def _pieces(self, m: Model, content: list[dict], most: int, usage: dict, abort: Abort | None, schema: dict, think: str, system: str = "") -> Iterator[str]:
        """问 m 一次，写的字来一块吐一块。most：思考和回答一共最多多少 token。没写完的（断线、断在半截）最后报错。"""
        effort = m.effort(think)
        usage["model"] = m.name
        with self._reached():
            yield from self._sent({
                "model": m.name, "messages": ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": content}], "temperature": 0.2, "max_tokens": most,
                **({"reasoning_effort": effort} if effort else {}),
                "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": schema}},
                "stream": True, "stream_options": {"include_usage": True}}, usage, abort)

    def _sent(self, body: dict, usage: dict, abort: Abort | None) -> Iterator[str]:
        with self._http.stream("POST", f"{self.url}/chat/completions", json=body, timeout=httpx.Timeout(SILENCE, connect=5.0),
                               extensions={"trace": abort.trace()} if abort else None) as r:
            if r.status_code != 200:
                raise _refused(r.status_code, r.read().decode(errors="replace"))
            end = None
            for line in lines(r):
                if line == "data: [DONE]":
                    break
                if not line.startswith("data: "):            # 空行；排队、加载、读提示时的 ": keep-alive"
                    continue
                try:
                    chunk = json.loads(line[6:])
                    if "error" not in chunk:
                        piece = "".join(c["delta"].get("content") or "" for c in chunk["choices"])
                        end = next((c["finish_reason"] for c in chunk["choices"] if c.get("finish_reason")), end)
                        usage.update(chunk.get("usage") or {})
                except (ValueError, KeyError, TypeError, AttributeError) as e:       # 断在一行中间，或者中间坏了一块：少了字，不能当写完的
                    raise ModelUnavailable(f"模型 {self.url} 答到一半断了", line) from e
                if "error" in chunk:
                    said = json.dumps(chunk["error"], ensure_ascii=False)
                    raise _refused(400, said) if "invalid_request" in said else ModelUnavailable("模型答到一半报错", said)
                if piece:
                    yield piece
            else:                                            # 流里不写总长：断了线看着和正常结束一样，只差最后这一行
                raise ModelUnavailable(f"模型 {self.url} 答到一半断了")
        if end == "length":
            raise CutOff(f"写到 {body['max_tokens']} 个 token，回答断在半截")


def _refused(status: int, body: str) -> ModelError:
    """不是 200 的分两种：服务那边的（5xx，忙：409、429，等太久：408，钥匙、地址、型号不对：401、403、404——换哪个请求都一样）是连不上；
    别的 4xx 是这一个请求的错，太长的单说。"""
    if status >= 500 or status in (401, 403, 404, 408, 409, 429):
        return ModelUnavailable(f"模型返回 {status}", body)
    return TooLong(f"模型返回 {status}：太长", body) if "context window" in body else Rejected(f"模型返回 {status}", body)


def _parsed(text: str, read: Callable[[str], Any] = json.loads) -> dict:
    """回答的字 → JSON 对象。没有字、不是 JSON、不是对象：BadAnswer。
    数据库存不下的字（NUL、落单的代理项）在这里换掉（storable）：不然写的时候才出错，这一件一直做不完。"""
    text = storable(text)
    try:
        ans = read(text)
    except ValueError as e:
        raise BadAnswer(f"回答不是 JSON（{len(text)} 字）" if text else "回答是空的", text) from e
    if not isinstance(ans, dict):
        raise BadAnswer(f"回答不是 JSON 对象（{len(text)} 字）", text)
    return storable(ans)


def asking(vision: Vision, call: Callable[[], T], tries: int = 1) -> T:
    """后台为一件事问模型（call），没问成的当场再问，一共最多 tries 次。连不上、报错、不收：先发那个极小的请求（ping）。它也不成，是模型断了，
    或者换了参数什么都不收：抛 ModelUnavailable，不算在这一件上。它成了，是这一件的事：不收的再问也一样，马上抛 Rejected；没答完的、回答不能用的再问，
    最后一次还不成，抛 Interrupted、那一次的 BadAnswer。日志里不写模型答的字。"""
    for i in range(1, tries + 1):
        try:
            return call()
        except Rejected:
            vision.ping()
            raise
        except ModelUnavailable as e:
            vision.ping()
            failed: BadAnswer = Interrupted(str(e), e.answer)
        except BadAnswer as e:
            failed = e
        log.warning("问模型第 %d 次没问成（%s），一共问 %d 次", i, type(failed).__name__, tries)
    raise failed


STRING, STRINGS = {"type": "string"}, {"type": "array", "items": {"type": "string"}}


def schema(**props) -> dict:
    """给 ask(schema=…) 用的一个对象：这些字段都要有，照这个次序写，不许多别的。"""
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def make_vision(s: Settings) -> Vision | None:
    if not s.vision_url:
        return None
    return Vision(s.vision_url, key=s.vision_key, choice=s.model_choice and Path(s.model_choice), env=s.model_env and Path(s.model_env))
