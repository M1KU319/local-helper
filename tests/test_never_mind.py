"""「算了，看牙不用提前了」：光秃秃的「算了」「取消吧」「不要了」没说不要的是什么，别的小句说着这一条的，认得出是不去了、不办了、写明了的
缘由才取消，认不出的一律不动、问他（plain.change；例子在 never_mind.txt）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from test_orders import run

FORMS = ["算了，{}", "{}，算了", "取消吧，{}", "{}，取消吧", "不要了，{}", "{}，不要了", "算了算了。{}", "{}。算了吧", "哎，算了，{}"]


def rows() -> list[tuple[str, str, str]]:
    out, section = [], ""
    for line in Path(__file__).with_name("never_mind.txt").read_text().splitlines():
        if line.startswith("### "):
            section = line[4:]
        elif line and not line.startswith("#"):
            out.append((section, *line.split("|")))
    return out


@pytest.mark.parametrize("section, name, said", [pytest.param(*r, id="|".join(r)) for r in rows()])
def test_never_mind(section, name, said):
    for form in FORMS:
        got = run(f"取消 {name}；句：{form.format(said)}")
        assert (got == "取消") == (section == "取消") and (got == "取消" or got.startswith("问：")), (form.format(said), got)
