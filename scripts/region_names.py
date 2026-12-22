"""生成国家和地区名 local_helper/rules/regions.tsv（换代号时认“公开的地名”用，open_names.py）。

来源：macOS 自带的 ICU（/usr/lib/libicucore.dylib）里的 CLDR 地区名，和 Swift 的 Locale.Region.isoRegions、localizedString(forRegionCode:)
是同一份数据；直接读它是因为简称（UK、Myanmar）和别名（Turkey、Czech Republic、象牙海岸）Swift 不给。
中文、英文各取全名、简称、别名；两个字母的是国家和地区，三位数字的是各洲（东南亚、Europe），「世界」不要。

python scripts/region_names.py
"""

import ctypes as c
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "local_helper/rules/regions.tsv"
TABLES = (b"Countries", b"Countries%short", b"Countries%variant")
icu = c.CDLL("/usr/lib/libicucore.dylib")
for f in (icu.ures_open, icu.ures_getByKey, icu.ures_getNextResource):
    f.restype = c.c_void_p
icu.ures_getKey.restype, icu.ures_getString.restype, icu.ures_hasNext.restype = c.c_char_p, c.c_void_p, c.c_byte


def table(locale: bytes, name: bytes) -> dict[str, str]:
    """ICU 地区名数据里 locale 的一张表：{代码: 名字}。"""
    raw = (c.c_char * 4)()
    icu.u_getVersion(raw)
    e, n, out = c.c_int(0), c.c_int32(0), {}
    bundle = icu.ures_open(f"icudt{raw.raw[0]}l-region".encode(), locale, c.byref(e))
    rows = c.c_void_p(icu.ures_getByKey(c.c_void_p(bundle), name, None, c.byref(e)))
    assert e.value <= 0, (locale, name, e.value)
    while icu.ures_hasNext(rows):
        row = c.c_void_p(icu.ures_getNextResource(rows, None, c.byref(e)))
        text = icu.ures_getString(row, c.byref(n), c.byref(e))
        out[icu.ures_getKey(row).decode()] = c.string_at(text, n.value * 2).decode("utf-16-le")
    return out


def main() -> None:
    zh, en = ([table(loc, t) for t in TABLES] for loc in (b"zh", b"en"))
    en.append(table(b"en_GB", TABLES[0]))
    names = lambda ts, code: "|".join(dict.fromkeys(t[code] for t in ts if code in t))      # noqa: E731
    codes = sorted(set(zh[0]) - {"001", "ZZ", "XA", "XB"})
    OUT.write_text("# 国家和地区、各洲：代码、中文名、英文名（| 隔开的是简称、别名），macOS 自带的 CLDR；scripts/region_names.py 生成\n"
                   + "".join(f"{x}\t{names(zh, x)}\t{names(en, x)}\n" for x in codes), encoding="utf-8")
    print(f"{len(codes)} 个地区 → {OUT}")


if __name__ == "__main__":
    main()
