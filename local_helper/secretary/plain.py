"""Remove the structured validity suffix of an on-disk memory entry."""

import re

_SAID_ON = re.compile(r"(?<!\s)(?:\s*+（\s*[0-9]{4}\s*年\s*[0-9]{1,2}\s*月\s*[0-9]{1,2}\s*日(?:说的|起|起不是了)\s*）)+\s*$")


def undated(line: str) -> str:
    """去掉 dated 加的那一截，和从哪天起、从哪天起不是了的那一截（period.py）。"""
    return _SAID_ON.sub("", line)
