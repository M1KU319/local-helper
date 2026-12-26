"""给本地模型的 JSON Schema 和提示词末尾那个示范 JSON 对得上：字段、次序一样。Schema 管着输出，两边不一样，模型就写不成提示词要的样子。"""

from __future__ import annotations

import json
import re

import jsonschema
import pytest

from local_helper import gateway, sensitive
from local_helper.projections import describe, summary
from local_helper.secretary import asked, correct, followups, memory, memos, remember, standing, why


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
    (gateway.PLAN, gateway.PLAN_SCHEMA), (gateway.PREPARE, gateway.PREPARE_SCHEMA),
    (gateway.PREPARE_FACTS, gateway.PREPARE_FACTS_SCHEMA), (gateway.SCAN, gateway.SCAN_SCHEMA),
    (gateway.LOCAL_OPEN, gateway.LOCAL_SCHEMA), (gateway.LOCAL_OPENED, gateway.LOCAL_OPENED_SCHEMA), (describe.PROMPT, describe.SCHEMA),
    (summary.HOUR_PROMPT, summary.SCHEMA["hour"]), (summary.HOUR_MEMO_PROMPT, summary.SCHEMA["hour"]),
    (summary.DAY_PROMPT, summary.SCHEMA["day"]),
    (asked.PROMPT, asked.SCHEMA), (asked.PROMPT_H, asked.SCHEMA_H), (correct.PROMPT, correct.SCHEMA), (why.WHICH, why.which_schema(1)),
    (memos.PROMPT, memos.SCHEMA), (memos.PROMPT_H, memos.SCHEMA_H),
    (remember.PROMPT, remember.SCHEMA), (memory.FILL, memory.FILL_SCHEMA), (standing.PROMPT, standing.SCHEMA), (standing.ASIDE, standing.ASIDE_SCHEMA),
], ids=["定查什么", "挑资料", "挑资料带关于你", "再看一遍", "本机回答", "本机打开看以后", "看图描述", "小时", "小时带备忘", "天", "摘提醒", "摘提醒带习惯", "认改动", "问的是哪一件", "口述备忘", "口述备忘带习惯", "记住的事", "填名字", "叫助手以后照办的", "旁边的话"])
def test_schema_matches_the_example_in_the_prompt(prompt, schema):
    assert shape(demo(prompt)) == written(schema)


@pytest.mark.parametrize("forms", [asked.FORMS, followups.FORMS, memos.FORMS, memos.INFER_FORMS], ids=["摘提醒", "找跟进", "备忘摘提醒", "备忘找跟进"])
def test_the_form_that_asks_which_topic_matches_its_example(forms):
    """有只管哪一类事的习惯时用的那两份：例子和 schema 一样，每件都多一样 topics。"""
    for habits in (False, True):
        prompt, schema = forms[habits, True]
        assert shape(demo(prompt)) == written(schema) and "topics" in str(written(schema)) and "topics" not in str(written(forms[habits, False][1]))


@pytest.mark.parametrize("errand", [False, True], ids=["秘书", "办事"])
def test_every_unit_must_be_answered_with_the_topics_in_the_prompt(errand):
    """认私事：有几段就有几个必填的编号，值只能是提示词里列的那几类。"""
    ((prompt, _, sch, part),) = sensitive.asks(gateway.user_message("降压药还剩几天", ["工资到了没有"]), errand)
    assert sch["required"] == list(sch["properties"]) == [str(n) for n in range(1, len(part) + 1)] and sch["additionalProperties"] is False
    jsonschema.validate(demo(prompt), sch)
    assert re.findall(r"^- (.+?)：", prompt.split(">>>", 1)[1], re.M) == list(sensitive.KEYS) == sch["properties"]["1"]["items"]["enum"]
    assert list(sensitive.KEYS.values()) == list(sensitive.TOPICS)


def test_categories_are_the_ones_in_the_prompt():
    assert demo(describe.PROMPT)["category"].split("|") == describe.SCHEMA["properties"]["category"]["enum"]
