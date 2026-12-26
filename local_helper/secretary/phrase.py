"""结构化文字格式归一化和星期显示。"""
import re
import unicodedata

DAYS = "一二三四五六日"


def flat(s: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


def norm(s: str) -> str:
    return flat(s).casefold()
