"""给本地模型的 JSON Schema 和提示词末尾那个示范 JSON 对得上：字段、次序一样。Schema 管着输出，两边不一样，模型就写不成提示词要的样子。"""

from __future__ import annotations

import json

import pytest

from local_helper import gateway, sensitive
from local_helper.projections import describe, summary
from local_helper.secretary import asked, correct, memos


def demo(prompt: str) -> dict:
    """提示词里「只输出一个 JSON」后面的那个（花括号在模板里写成两个）。"""
    text = prompt.replace("{{", "{").replace("}}", "}")
    return json.JSONDecoder().raw_decode(text, text.index("{", text.rindex("只输出一个 JSON")))[0]


def shape(x: object) -> object:
    return [(k, shape(v)) for k, v in x.items()] if isinstance(x, dict) else [shape(x[0])] if isinstance(x, list) else None


def written(s: dict) -> object:
    if s["type"] == "object":
        assert s["required"] == list(s["properties"]) and s["additionalProperties"] is False
        return [(k, written(v)) for k, v in s["properties"].items()]
    return [written(s["items"])] if s["type"] == "array" else None


@pytest.mark.parametrize("prompt, schema", [
    (gateway.PLAN, gateway.PLAN_SCHEMA), (gateway.PREPARE, gateway.PREPARE_SCHEMA),
    (gateway.PREPARE_FACTS, gateway.PREPARE_FACTS_SCHEMA), (gateway.SCAN, gateway.SCAN_SCHEMA),
    (gateway.LOCAL_OPEN, gateway.LOCAL_SCHEMA), (gateway.LOCAL_OPENED, gateway.LOCAL_OPENED_SCHEMA), (sensitive.PROMPT, sensitive.SCHEMA), (describe.PROMPT, describe.SCHEMA),
    (summary.HOUR_PROMPT, summary.SCHEMA["hour"]), (summary.HOUR_MEMO_PROMPT, summary.SCHEMA["hour"]),
    (summary.DAY_PROMPT, summary.SCHEMA["day"]),
    (asked.PROMPT, asked.SCHEMA), (asked.PROMPT_H, asked.SCHEMA_H), (correct.PROMPT, correct.SCHEMA),
    (memos.PROMPT, memos.SCHEMA), (memos.PROMPT_H, memos.SCHEMA_H),
], ids=["定查什么", "挑资料", "挑资料带关于你", "再看一遍", "本机回答", "本机打开看以后", "认私事", "看图描述", "小时", "小时带备忘", "天", "摘提醒", "摘提醒带习惯", "认改动", "口述备忘", "口述备忘带习惯"])
def test_schema_matches_the_example_in_the_prompt(prompt, schema):
    assert shape(demo(prompt)) == written(schema)


def test_categories_are_the_ones_in_the_prompt():
    assert demo(describe.PROMPT)["category"].split("|") == describe.SCHEMA["properties"]["category"]["enum"]
