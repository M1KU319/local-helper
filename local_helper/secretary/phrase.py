"""文字格式归一化和隐私编号转换。"""
import re
import unicodedata

DAYS = "一二三四五六日"


def flat(s: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


def norm(s: str) -> str:
    return flat(s).casefold()


_ONE = {c: i for i, c in enumerate("零一二三四五六七八九")} | {"〇": 0, "两": 2}


def number(s: str) -> int | None:
    """「二十五」「105」「一百零二」→ 数；「三四」「一三五」这种连着写的不是一个数：None。"""
    if s.isascii():
        return int(s) if s.isdigit() else None
    if len(s) == 1 and s in _ONE:
        return _ONE[s]
    m = re.fullmatch("(?:([一二两三四五六七八九])百)?(?:(?:([一二三四五六七八九])?(十))?([一二三四五六七八九])?|[零〇]([一二三四五六七八九]))", s)
    if not s or m is None or (m[1] and m[4] and not m[3]):          # 「一百二」是一百二十：不猜
        return None
    return 100 * _ONE.get(m[1], 0) + (10 * _ONE.get(m[2], 1) if m[3] else 0) + _ONE.get(m[4] or m[5], 0)
