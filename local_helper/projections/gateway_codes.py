"""代号对照表：从总账里秘书网关的每一轮（gateway.turn，见 gateway.py）算出来，随时可以清空重算。

每一轮的记录里带着到这一轮为止的全部代号（codes，每个记着第几轮起用的）；这里每个代号一行，记在起用它的那一轮名下。
只收网关自己的设备（dev_gateway，见 sql/008）写的：有写权限的采集端也能写 mac:gateway 的记录，那些不算。
发出前最后一查拿全部对话的真值再对一遍（只拿人物、公司、机构、地址和各类号码）：别的对话里认出过的，这次本地模型漏了也拦得住。
"""

from __future__ import annotations

from psycopg import Cursor

from . import Ctx, Projector

SOURCE, TURN, DEVICE = "mac:gateway", "gateway.turn", "dev_gateway"


class GatewayCodesProjector(Projector):
    name = "gateway_codes"
    version = 3              # 3：别的设备写的一版不算，也不清掉网关记的
    tables = ("gateway_codes",)

    def wants(self, rec: dict) -> bool:
        return rec["kind"] == TURN

    def keep(self, cur: Cursor, rec: dict) -> bool:
        return rec["device_id"] == DEVICE

    def clear(self, cur: Cursor, rec: dict, seqs: list[int]) -> None:
        if rec["kind"] == TURN:     # 删除时各投影器都会被叫来清（projections._forget）：只清自己的种类
            cur.execute("DELETE FROM gateway_codes WHERE source_id = %s AND ext_id = %s", (rec["source_id"], rec["ext_id"]))

    def project(self, ctx: Ctx, cur: Cursor, head: dict) -> None:
        p = head["payload"]
        for c in p.get("codes", []):          # App 的入口补写的中断记录不带 codes（docs/秘书接口.md 第 7 节）
            if c["turn"] == p["turn"]:
                cur.execute("INSERT INTO gateway_codes (conversation, code, category, value, turn, source_id, ext_id,"
                            " record_seq) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                            (p["conversation"], c["code"], c["category"], c["value"], c["turn"], head["source_id"],
                             head["ext_id"], head["seq"]))
