"""秘书 App 的对话、轮次、提醒三张表：从总账里 App 这层的记录（docs/秘书接口.md 第 7 节）算出来，随时可以清空重算。

入口（secretary/server.py）发消息时查对话、定下一轮的轮次，启动时找没答完的轮次，到点发提醒，都读这三张表；
入口自己写完记录马上跑一遍这个投影器，读之前也先追到日志末尾，所以不用等常驻的投影器。
只认入口（dev_secretary）和配对过的 App 写的 chat.*，秘书网关（dev_gateway）写的 gateway.turn（keep）：
别的设备写的版本完全不理，挑当前版本时也不算（8090 的收件接口本来就拒收这些，见 ingest.LOCAL_SOURCES）。
"""

from __future__ import annotations

from psycopg import Cursor

from ..secretary import CONVERSATION, GATEWAY, MESSAGE, REMINDER, SERVER, SOURCE
from . import Ctx, Projector
from .gateway_codes import SOURCE as GW_SOURCE, TURN


class ChatProjector(Projector):
    name = "chat"
    version = 3              # 3：消息又写了一版，这一轮的状态还在
    tables = ("chat_conversations", "chat_turns", "chat_reminders")

    def wants(self, rec: dict) -> bool:
        return ((rec["source_id"] == SOURCE and rec["kind"] in (CONVERSATION, MESSAGE, REMINDER))
                or (rec["source_id"] == GW_SOURCE and rec["kind"] == TURN))

    def keep(self, cur: Cursor, rec: dict) -> bool:
        if rec["kind"] == TURN:
            return rec["device_id"] == GATEWAY
        return rec["device_id"] == SERVER or bool(cur.execute(
            "SELECT 1 FROM devices WHERE device_id = %s AND sign_pub IS NOT NULL", (rec["device_id"],)).fetchone())

    def clear(self, cur: Cursor, rec: dict, seqs: list[int]) -> None:
        """按完整的身份清：删除记录（ledger.erase）清空的每条记录都会走到这里，不看 wants，别的来源的同名种类不能误清。"""
        kind, ext_id = rec["kind"], rec["ext_id"]
        if rec["source_id"] != (GW_SOURCE if kind == TURN else SOURCE):
            return
        if kind == CONVERSATION:
            cur.execute("DELETE FROM chat_conversations WHERE conversation_id = %s", (ext_id,))
        elif kind == MESSAGE:
            cur.execute("DELETE FROM chat_turns WHERE message_id = %s", (ext_id,))
        elif kind == REMINDER:
            cur.execute("DELETE FROM chat_reminders WHERE reminder_id = %s", (ext_id,))
        elif kind == TURN:     # ext_id 是「对话/轮」（彻底删除时内容已经清空，只剩它）
            conversation, turn = ext_id.rsplit("/", 1)
            cur.execute("UPDATE chat_turns SET status = NULL WHERE conversation_id = %s AND turn = %s",
                        (conversation, int(turn)))

    def project(self, ctx: Ctx, cur: Cursor, head: dict) -> None:
        kind, p = head["kind"], head["payload"]
        if kind == TURN:
            cur.execute("UPDATE chat_turns SET status = %s WHERE conversation_id = %s AND turn = %s",
                        (p["status"], p["conversation"], p["turn"]))
        elif kind == CONVERSATION:
            cur.execute("INSERT INTO chat_conversations (conversation_id, title, created_at, record_seq)"
                        " VALUES (%s, %s, %s, %s)", (head["ext_id"], p["title"], head["t_event"], head["seq"]))
        elif kind == MESSAGE:
            # 这一轮的状态照网关那条记录现在的版本写：消息可能写在它后面（又写了一版）
            cur.execute("INSERT INTO chat_turns (conversation_id, turn, message_id, record_seq, status) VALUES (%s, %s, %s, %s,"
                        " (SELECT CASE WHEN NOT gone THEN payload->>'status' END FROM records WHERE source_id = %s AND kind = %s"
                        " AND ext_id = %s AND device_id = %s AND erased_by IS NULL ORDER BY t_captured DESC, seq DESC LIMIT 1))",
                        (p["conversation_id"], p["turn"], head["ext_id"], head["seq"],
                         GW_SOURCE, TURN, f"{p['conversation_id']}/{p['turn']}", GATEWAY))
        else:
            cur.execute("INSERT INTO chat_reminders (reminder_id, conversation_id, text, due_ms, tz, status, fired_ms,"
                        " origin, record_seq) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                        (head["ext_id"], p["conversation_id"], p["text"], p["due_ms"], p["tz"], p["status"],
                         p["fired_ms"], p["origin"], head["seq"]))
