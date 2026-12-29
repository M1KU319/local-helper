"""压力测试：灌入大量细粒度数据，量入库、投影和查询各要多久。

  LOCAL_HELPER_TEST_DSN=…/local_helper_test python scripts/bench.py [--hr 500000] [--track-days 7] [--notes 20000]

清空测试库，在上面起一个收件接口（真的 HTTP），灌完跑投影器，再查。只有测试库这一个去处：总账只增不改，灌进正式库就拿不出来了。
"""

from __future__ import annotations

import argparse
import random
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import testdb  # noqa: E402
import uvicorn  # noqa: E402

from local_helper import auth  # noqa: E402
from local_helper.api import create_app  # noqa: E402
from local_helper.client import Client  # noqa: E402
from local_helper.config import Settings  # noqa: E402
from local_helper.db import migrate  # noqa: E402
from local_helper.projections import run_all  # noqa: E402
from local_helper.projections.registry import REGISTRY  # noqa: E402

T0 = 1764547200000          # 2026-12-01T00:00:00Z
WORDS = ("会议 机场 航班 出票 报销 发票 快递 订单 酒店 入住 合同 周报 体检 牙医 房租 水电 健身 跑步 "
         "晚饭 电影 生日 礼物 签证 护照 保险 银行 转账 工资 项目 上线 评审 设计 测试 部署").split()


def timed(label: str, fn):
    t = time.perf_counter()
    out = fn()
    dt = time.perf_counter() - t
    print(f"{label}: {dt:.2f} 秒")
    return out, dt


def load(c: Client, args) -> None:
    rnd = random.Random(1)
    total, t_all = 0, time.perf_counter()

    def send(recs: list[dict]) -> None:
        nonlocal total
        for i in range(0, len(recs), 10_000):
            total += c.upload(recs[i : i + 10_000])["new"]

    # 心率：每 5 秒一个采样点，一条记录一个点
    _, dt = timed(f"心率 {args.hr} 条", lambda: send([
        {"source": "iphone:health", "kind": "health.sample", "ext_id": f"hr-{i}",
         "t_event_ms": T0 + i * 5000,
         "payload": {"type": "heart_rate", "value": 55 + rnd.random() * 60, "unit": "count/min"}}
        for i in range(args.hr)]))
    print(f"  → {args.hr / dt:,.0f} 条/秒")

    # 位置：每秒一个点，十分钟装成一条记录
    blocks = args.track_days * 144
    _, dt = timed(f"位置 {blocks} 条记录（{blocks * 600:,} 个点）", lambda: send([
        {"source": "iphone:location", "kind": "location.track", "ext_id": f"trk-{b}",
         "t_event_ms": T0 + b * 600_000, "t_event_end_ms": T0 + (b + 1) * 600_000,
         "payload": {"samples": [
             {"t_ms": T0 + b * 600_000 + s * 1000, "lat": 51.5 + rnd.random() / 100,
              "lon": -0.12 + rnd.random() / 100, "accuracy_m": 5 + rnd.random() * 10}
             for s in range(600)]}}
        for b in range(blocks)]))
    print(f"  → {blocks * 600 / dt:,.0f} 个点/秒")

    # 屏幕使用：30 天 × 24 小时 × 20 个 App
    apps = [f"com.example.app{i}" for i in range(20)]
    usage = [
        {"source": "iphone:usage", "kind": "usage.app", "ext_id": f"{h}|{a}",
         "t_event_ms": T0 + h * 3_600_000, "t_event_end_ms": T0 + (h + 1) * 3_600_000,
         "payload": {"key": a, "metrics": {"seconds": rnd.randint(0, 900), "pickups": rnd.randint(0, 9),
                                           "notifications": rnd.randint(0, 30)}}}
        for h in range(30 * 24) for a in apps]
    timed(f"屏幕使用 {len(usage)} 条", lambda: send(usage))

    # 带文字的记录
    notes = [
        {"source": "iphone:notes", "kind": "note", "ext_id": f"n-{i}",
         "t_event_ms": T0 + i * 60_000,
         "payload": {"text": "，".join(rnd.choices(WORDS, k=12)) + f"。编号 REF{i:06d}"}}
        for i in range(args.notes)]
    timed(f"笔记 {len(notes)} 条", lambda: send(notes))

    dt = time.perf_counter() - t_all
    print(f"合计新增 {total:,} 条记录，用时 {dt:.1f} 秒")


def query(c: Client) -> None:
    def run(label, path, **params):
        best = min(timed_call(c, path, params) for _ in range(5))
        print(f"{label}: {best * 1000:.0f} 毫秒")

    st = c.status()
    print("日志位置:", st["log_head_seq"], "投影:", [(p["name"], p["lag"]) for p in st["projections"]])
    for s in c.get("/v1/series")["series"]:
        print(f"  序列 {s['series']}: {s['points']:,} 个点")
    run("心率 按小时平均（全部数据）", "/v1/series/health.sample.heart_rate", bucket="1h", agg="avg")
    run("心率 某一天的原始点", "/v1/series/health.sample.heart_rate",
        **{"from": "2026-12-05", "to": "2026-12-06", "limit": 200000})
    run("位置 某一小时的原始点", "/v1/series/location.track",
        **{"from": "2026-12-03T10:00:00", "to": "2026-12-03T11:00:00"})
    run("某个 App 按天合计使用时长", "/v1/series/usage.app.seconds", key="com.example.app7",
        bucket="1d", agg="sum")
    run("检索 两个词", "/v1/search", q="机场 发票", mode="keyword")
    run("检索 同义词扩展 + 时间范围", "/v1/search", q="机票", mode="keyword",
        **{"from": "2026-12-03", "to": "2026-12-04"})
    run("检索 精确编号", "/v1/search", q="REF012345", mode="keyword")
    run("时间线 某一天的笔记", "/v1/records", kind="note", **{"from": "2026-12-05", "to": "2026-12-06"})


def timed_call(c: Client, path: str, params: dict) -> float:
    t = time.perf_counter()
    c.get(path, **params)
    return time.perf_counter() - t


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hr", type=int, default=500_000)
    ap.add_argument("--track-days", type=int, default=7)
    ap.add_argument("--notes", type=int, default=20_000)
    args = ap.parse_args()
    testdb.reset(testdb.DSN)
    migrate(testdb.DSN)
    testdb.approve(testdb.DSN)
    with tempfile.TemporaryDirectory(prefix="bench-") as tmp:
        Path(tmp, "archive").mkdir()
        app = create_app(Settings(dsn=testdb.DSN, blob_dir=f"{tmp}/archive", diary_dir=f"{tmp}/总结", dictionary=f"{tmp}/词典.md",
                                  about_me=f"{tmp}/关于我.md", habits=f"{tmp}/我的习惯.md"), embedder=None)
        pool = app.state.pool
        with pool.connection() as conn, conn.transaction():
            token = auth.create_token(conn, auth.create_device(conn, "压力测试", "server"), ["write", "read"])
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
        thread = threading.Thread(target=server.run)
        thread.start()
        while not server.started:
            time.sleep(0.05)
        try:
            c = Client(f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}", token)
            load(c, args)
            done, _ = timed("投影", lambda: run_all(pool, app.state.ctx, [p for p in REGISTRY if p.name in ("timeseries", "search", "events_jsonld")]))
            print("  → " + "，".join(f"{k} {n:,} 条" for k, n in done.items()))
            query(c)
        finally:
            server.should_exit = True
            thread.join()


if __name__ == "__main__":
    main()
