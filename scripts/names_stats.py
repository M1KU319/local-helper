"""在真数据上量“听着像词典里名字”的误认（local_helper/homophones.py）：只打数字，不打任何文字、名字。

  .venv/bin/python -m dotenv -f .env run -- .venv/bin/python scripts/names_stats.py

读词典（.env 的 LOCAL_HELPER_DICTIONARY，默认 docs/词典.md）和库里检索的正文（屏幕片段 screen.segment、看图描述 screen.description），
打出：词典里要认的名字有几个（按字数分；各节的真名、别名和「待确认」里的，「不换」里的不算）、扫了多少万字、
多少处像名字的、每 1 万字几处（按名字的字数分）、用时。
屏幕上的字里本来就写对的名字不算（和转写一样）。
"""

from __future__ import annotations

import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from local_helper import homophones  # noqa: E402
from local_helper.config import Settings  # noqa: E402
from local_helper.db import make_pool  # noqa: E402

KINDS = ["screen.segment", "screen.description"]


def stats(conn, names: homophones.Names) -> dict:
    """数字：{names: {字数: 几个}, chars: 扫了几个汉字, hits: {名字的字数: 几处}, seconds}。"""
    t0 = time.monotonic()
    chars, hits = 0, Counter()
    with conn.cursor(name="names_stats") as cur:
        cur.execute("SELECT body FROM search_docs WHERE kind = ANY(%s)", (KINDS,))
        for r in cur:
            chars += sum(len(m) for m in homophones.HAN.findall(r["body"]))
            hits.update(len(h["name"]) for h in names.find(r["body"]))
    return {"names": dict(sorted(Counter(map(len, names.names)).items())), "chars": chars, "hits": dict(sorted(hits.items())),
            "seconds": round(time.monotonic() - t0, 1)}


def main() -> None:
    s = Settings.from_env()
    pool = make_pool(s.dsn, max_size=1)
    try:
        with pool.connection() as conn, conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            names = homophones.load(conn, Path(s.dictionary))
            out = stats(conn, names)
    finally:
        pool.close()
    n, total = out["chars"], sum(out["hits"].values())
    print("词典里要认的名字：" + "、".join(f"{k} 个字的 {v} 个" for k, v in out["names"].items()) + f"，共 {len(names.names)} 个")
    print(f"扫了 {n} 个汉字（{n / 1e4:.1f} 万字，检索里屏幕片段、看图描述的正文），{out['seconds']} 秒")
    per = (lambda x: f"{x / n * 1e4:.2f}") if n else (lambda x: "-")
    print(f"像名字的：{total} 处，每 1 万字 {per(total)}；"
          + "、".join(f"{k} 个字的名字 {v} 处（每 1 万字 {per(v)}）" for k, v in out["hits"].items()))


if __name__ == "__main__":
    main()
