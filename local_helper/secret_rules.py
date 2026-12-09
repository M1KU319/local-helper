"""gitleaks 的密钥规则表（rules/gitleaks.toml，取自 github.com/gitleaks/gitleaks 的 config/gitleaks.toml，
2026-12-09 下载，MIT 许可见 rules/gitleaks-LICENSE）。规则是 RE2 写法，用 google-re2 跑（和 gitleaks 同一个引擎）。

照 gitleaks 的做法用：先看关键词（keywords）在不在，再跑正则；密钥是 secretGroup 那一组，没写就是第一个非空的组，
没有组就是整段；写了 entropy 的，密钥的香农熵不够就不算；规则自己的 allowlists 和全局 allowlist 照用
（只看密钥、整段匹配、整行三种目标和 stopwords；按文件路径的那些不适用）。只认文件路径的规则不用。
"""

from __future__ import annotations

import math
import tomllib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import re2

RULES_FILE = Path(__file__).parent / "rules" / "gitleaks.toml"


def entropy(s: str) -> float:
    """香农熵，每个字几比特。"""
    n = len(s)
    return -sum(c / n * math.log2(c / n) for c in Counter(s).values()) if n else 0.0


@dataclass
class _Allow:
    target: str              # secret / match / line
    regexes: list
    stopwords: list[str]

    def allows(self, secret: str, match: str, line: str) -> bool:
        text = {"secret": secret, "match": match, "line": line}[self.target]
        return (any(r.search(text) for r in self.regexes)
                or any(w in secret.lower() for w in self.stopwords))


def _allow(a: dict) -> _Allow | None:
    """按文件路径的 allowlist（含 AND 条件里带路径的）不适用：返回 None。"""
    if "paths" in a:
        return None
    return _Allow(a.get("regexTarget", "secret"), [re2.compile(r) for r in a.get("regexes", [])],
                  [w.lower() for w in a.get("stopwords", [])])


@dataclass
class Rule:
    id: str
    regex: object
    keywords: list[str]
    entropy: float | None
    group: int | None
    allows: list[_Allow]


def load() -> tuple[list[Rule], _Allow]:
    d = tomllib.loads(RULES_FILE.read_text(encoding="utf-8"))
    rules = []
    for r in d["rules"]:
        if "regex" not in r or "path" in r:
            continue
        rules.append(Rule(r["id"], re2.compile(r["regex"]), [k.lower() for k in r.get("keywords", [])],
                          r.get("entropy"), r.get("secretGroup"),
                          [a for a in map(_allow, r.get("allowlists", [])) if a]))
    g = d["allowlist"]
    return rules, _Allow("secret", [re2.compile(r) for r in g.get("regexes", [])], [w.lower() for w in g.get("stopwords", [])])


RULES, GLOBAL_ALLOW = load()


def rules_for(text: str) -> list[Rule]:
    """这段文字里出现了关键词的规则（没写关键词的规则都算）。不同规则的结果可能重叠，调用方一条规则一遍。"""
    low = text.lower()
    return [r for r in RULES if not r.keywords or any(k in low for k in r.keywords)]


def matches(rule: Rule, text: str) -> Iterator[tuple[int, int]]:
    """（开始，结束）：这条规则认出的每个密钥。"""
    for m in rule.regex.finditer(text):
        g = rule.group or next((i for i in range(1, m.re.groups + 1) if m.group(i)), 0)
        secret = m.group(g)
        if not secret or (rule.entropy and entropy(secret) < rule.entropy):
            continue
        end = text.find("\n", m.end())
        line = text[text.rfind("\n", 0, m.start()) + 1: len(text) if end < 0 else end]
        if any(a.allows(secret, m.group(), line) for a in [*rule.allows, GLOBAL_ALLOW]):
            continue
        yield m.start(g), m.end(g)
