"""在真数据上量后台扫名字（local_helper/projections/name_scan.py）要扫多少：只打数字，不打名字，也不打原文。只读，不写库、不调模型。

  .venv/bin/python -m dotenv -f .env run -- .venv/bin/python scripts/name_scan_stats.py

照投影器的做法从总账算（当前版本、没删的、手机上没删的）：每条记录要扫的字（name_scan.text）切成行（name_scan.lines_of），
口述备忘取转出的文字，办事一件一篇。打出：每种记录几条、几行、几个字；整份去重后几行、几个字；
按一次 name_scan.CHARS 个字凑段，要问模型几次，照 scripts/name_scan_eval.py 量的每次的秒数估一共多久。
投影器已经在跑的话，另打 name_lines 里扫了多少、还剩多少。
"""

from __future__ import annotations

import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from local_helper.blobstore import blob_key, make_blobstore  # noqa: E402
from local_helper.config import Settings  # noqa: E402
from local_helper.db import make_pool  # noqa: E402
from local_helper.projections import errand, name_scan  # noqa: E402

SECONDS = 1.4      # 一次 1000 字左右的请求要几秒（scripts/name_scan_eval.py，2026-12-21）


def stats(conn, blobs) -> dict:
    t0 = time.monotonic()
    kinds: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])      # 种类 → [条, 行, 字]
    seen: dict[int, int] = {}                                            # 行的指纹 → 字数

    def add(kind: str, body: str) -> None:
        lines = name_scan.lines_of(body)
        k = kinds[kind]
        k[0] += 1
        k[1] += len(lines)
        k[2] += sum(map(len, lines))
        for x in lines:
            seen.setdefault(name_scan.line_hash(x), len(x))

    with conn.cursor(name="name_scan_stats") as cur:
        cur.execute("SELECT * FROM (SELECT DISTINCT ON (source_id, kind, ext_id) * FROM records WHERE erased_by IS NULL"
                    " ORDER BY source_id, kind, ext_id, t_captured DESC, seq DESC) r WHERE NOT gone AND source_id <> %s"
                    " AND (kind = ANY(%s) OR kind NOT LIKE 'screen.%%') ORDER BY seq", (errand.SOURCE, ["screen.frame", "screen.message"]))
        for head in cur:
            if head["kind"] == "email":
                head["blobs"] = conn.execute("SELECT sha256, role FROM record_blobs WHERE record_seq = %s", (head["seq"],)).fetchall()
            add(head["kind"], name_scan.text(_Blobs(blobs), head))
    for r in conn.execute("SELECT v.text FROM voice_transcripts v JOIN records r ON r.seq = v.record_seq"
                          " WHERE r.erased_by IS NULL AND NOT r.gone AND v.text <> ''"):
        add("voice.transcript", r["text"])
    ids = [r["id"] for r in conn.execute("SELECT DISTINCT split_part(ext_id, '/', 1) AS id FROM records WHERE source_id = %s"
                                         " AND erased_by IS NULL", (errand.SOURCE,))]
    for _, title, body in errand.docs(conn, ids):
        add(errand.DOC, f"{title}\n{body}")
    requests, n = 0, 0
    for size in seen.values():
        if n and n + size > name_scan.CHARS:
            requests, n = requests + 1, 0
        n += size + 1
    done = conn.execute("SELECT to_regclass('name_lines') IS NOT NULL AS ok").fetchone()["ok"] and conn.execute(
        "SELECT count(*) AS lines, count(scanned_at) AS scanned, count(error) AS failed,"
        " count(*) FILTER (WHERE jsonb_array_length(names) > 0) AS named FROM name_lines").fetchone()
    return {"kinds": dict(kinds), "lines": len(seen), "chars": sum(seen.values()), "requests": requests + (n > 0),
            "seconds": round(time.monotonic() - t0, 1), "done": done}


class _Blobs:
    def __init__(self, store) -> None:
        self.store = store

    def get_blob(self, sha256: str) -> bytes:
        return self.store.get_bytes(blob_key(sha256))


def main() -> None:
    s = Settings.from_env()
    pool = make_pool(s.dsn, max_size=1)
    try:
        with pool.connection() as conn, conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            out = stats(conn, make_blobstore(s))
    finally:
        pool.close()
    print("种类｜条｜行｜字")
    for kind, (recs, lines, chars) in sorted(out["kinds"].items(), key=lambda x: -x[1][2]):
        print(f"{kind}｜{recs}｜{lines}｜{chars}")
    total = [sum(x[i] for x in out["kinds"].values()) for i in range(3)]
    print(f"合计｜{total[0]}｜{total[1]}｜{total[2]}")
    print(f"整份去重后：{out['lines']} 行、{out['chars']} 字（{out['chars'] / max(total[2], 1):.0%}）")
    h = out["requests"] * SECONDS / 3600
    print(f"一次 {name_scan.CHARS} 字：要问模型 {out['requests']} 次，每次约 {SECONDS} 秒，共约 {h:.1f} 小时（模型空着时才扫）")
    if out["done"]:
        d = out["done"]
        print(f"已经扫的（name_lines）：{d['lines']} 行，扫了 {d['scanned']} 行（没扫成 {d['failed']} 行），列出名字的 {d['named']} 行")
    print(f"用了 {out['seconds']} 秒")


if __name__ == "__main__":
    main()
