"""给本地模型的 JSON Schema 和提示词末尾那个示范 JSON 对得上：字段、次序一样。Schema 管着输出，两边不一样，模型就写不成提示词要的样子。"""

from __future__ import annotations

import json
import re

import jsonschema
import pytest

from local_helper import gateway, sensitive, inference
from local_helper.projections import describe, summary
from local_helper.secretary import memory, why

TEMPLATES = inference.profile(None).templates


def demo(prompt: str) -> dict:
    """提示词里「只输出一个 JSON」后面的那个（花括号在模板里写成两个）。"""
    text = prompt.replace("{{", "{").replace("}}", "}")
    return json.JSONDecoder().raw_decode(text, text.index("{", text.rindex("只输出一个 JSON")))[0]


def shape(x: object) -> object:
    return [(k, shape(v)) for k, v in x.items()] if isinstance(x, dict) else [shape(x[0]) if x else None] if isinstance(x, list) else None


def written(s: dict) -> object:
    if s["type"] == "object":
        assert s["required"] == list(s["properties"]) and s["additionalProperties"] is False
        return [(k, written(v)) for k, v in s["properties"].items()]
    return [written(s["items"])] if s["type"] == "array" else None


@pytest.mark.parametrize("prompt, schema", [
    (TEMPLATES["prepare"], gateway.PREPARE_SCHEMA),
    (TEMPLATES["prepare:facts"], gateway.PREPARE_FACTS_SCHEMA), (TEMPLATES["scan"], gateway.SCAN_SCHEMA),
    (TEMPLATES["answer:open"], gateway.LOCAL_SCHEMA), (TEMPLATES["answer:opened"], gateway.LOCAL_OPENED_SCHEMA), (describe.PROMPT, describe.SCHEMA),
    (summary.HOUR_PROMPT, summary.SCHEMA["hour"]), (summary.HOUR_MEMO_PROMPT, summary.SCHEMA["hour"]),
    (summary.DAY_PROMPT, summary.SCHEMA["day"]),
    (TEMPLATES["why"], why.which_schema(1)),
    (TEMPLATES["fill"], memory.FILL_SCHEMA), (TEMPLATES["fill:habits"], memory.FILL_HABITS_SCHEMA),
], ids=["挑资料", "挑资料带关于你", "再看一遍", "本机回答", "本机打开看以后", "看图描述", "小时", "小时带备忘", "天", "问的是哪一件", "填名字", "手写习惯与条件"])
def test_schema_matches_the_example_in_the_prompt(prompt, schema):
    assert shape(demo(prompt)) == written(schema)


@pytest.mark.parametrize("errand", [False, True], ids=["秘书", "办事"])
def test_every_unit_must_be_answered_with_the_topics_in_the_prompt(errand):
    """认私事：有几段就有几个必填的编号，值只能是提示词里列的那几类。"""
    ((text, sch, part),) = sensitive.asks(gateway.user_message("降压药还剩几天", ["工资到了没有"]))
    prompt = TEMPLATES["privacy:errand" if errand else "privacy"].format(text=text)
    assert sch["required"] == list(sch["properties"]) == [str(n) for n in range(1, len(part) + 1)] and sch["additionalProperties"] is False
    jsonschema.validate(demo(prompt), sch)
    assert re.findall(r"^- (.+?)：", prompt.split(">>>", 1)[1], re.M) == list(sensitive.KEYS) == sch["properties"]["1"]["items"]["enum"]
    assert list(sensitive.KEYS.values()) == list(sensitive.TOPICS)


def test_categories_are_the_ones_in_the_prompt():
    assert demo(describe.PROMPT)["category"].split("|") == describe.SCHEMA["properties"]["category"]["enum"]
