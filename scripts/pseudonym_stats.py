"""在真数据上量换代号的每一样规则（local_helper/pseudonym.py 的 Pseudonymizer.rules）各换了多少：只打数字，不打任何文字。

  .venv/bin/python -m dotenv -f .env run -- .venv/bin/python scripts/pseudonym_stats.py

读词典（.env 的 LOCAL_HELPER_DICTIONARY，默认 docs/词典.md）和库里检索的正文（屏幕片段 screen.segment、看图描述 screen.description），
每段正文照秘书网关的 apply 走一遍（不调模型、不写库），打出：扫了多少万字；每一样规则换了几处、每 10 万字几处、几种不同的写法；
紧挨着地址的门牌零头并了几处；用时。看哪一样换得多、写法又杂，就是可能换过了头的，再编例子去查。
"""

from __future__ import annotations

import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from local_helper.config import Settings  # noqa: E402
from local_helper.db import make_pool  # noqa: E402
from local_helper.pseudonym import Codebook, Dictionary, Pseudonymizer, key  # noqa: E402

KINDS = ["screen.segment", "screen.description"]
DOORS = "门牌零头（并进地址）"


class Counting(Pseudonymizer):
    """每一样规则换了几处、几种写法（只在内存里记写法的摘要，不打出来）。"""

    hits: Counter
    forms: defaultdict

    def rules(self, text, guess=True):
        return [(name, self._counted(name, find)) for name, find in super().rules(text, guess)]

    def _counted(self, name, find):
        def run(piece):
            for a, b, new in find(piece):
                self.hits[name] += 1
                self.forms[name].add(hash(key(piece[a:b])))
                yield a, b, new
        return run

    def _doors(self, ps):
        before = {t for t, done in ps if done}
        out = super()._doors(ps)
        for t, done in out:
            if done and t not in before:
                self.hits[DOORS] += 1
                self.forms[DOORS].add(hash(self.book.get(t)["value"]))
        return out


def stats(conn, dictionary: Dictionary) -> dict:
    t0 = time.monotonic()
    p = Counting(Codebook(), dictionary, 1)
    p.hits, p.forms = Counter(), defaultdict(set)
    chars = docs = 0
    with conn.cursor(name="pseudonym_stats") as cur:
        cur.execute("SELECT body FROM search_docs WHERE kind = ANY(%s)", (KINDS,))
        for r in cur:
            chars += len(r["body"])
            docs += 1
            p.removed.clear()
            p.caught.clear()
            p.apply(r["body"])
    order = [name for name, _ in p.rules("")] + [DOORS]
    return {"chars": chars, "docs": docs, "seconds": round(time.monotonic() - t0, 1),
            "rules": [(n, p.hits[n], len(p.forms[n])) for n in dict.fromkeys(order + list(p.hits)) if p.hits[n]]}


def main() -> None:
    s = Settings.from_env()
    dictionary = Dictionary.load(Path(s.dictionary))
    pool = make_pool(s.dsn, max_size=1)
    try:
        with pool.connection() as conn, conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            out = stats(conn, dictionary)
    finally:
        pool.close()
    n = out["chars"]
    print(f"扫了 {out['docs']} 段、{n} 个字（{n / 1e4:.1f} 万字，检索里屏幕片段、看图描述的正文），{out['seconds']} 秒")
    print("规则｜换了几处｜每 10 万字｜几种写法")
    for name, hits, forms in out["rules"]:
        print(f"{name}｜{hits}｜{hits / n * 1e5:.1f}｜{forms}" if n else f"{name}｜{hits}｜-｜{forms}")


if __name__ == "__main__":
    main()
