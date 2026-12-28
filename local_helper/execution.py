"""Local data operations. The catalog is closed over installed local-helper resources."""
from __future__ import annotations

from time import monotonic

from psycopg.errors import QueryCanceled

from .local_tools import LocalData
from .contracts import Conflict
from .operation_log import Claim, Journal, Lease, _receipt
from .tool_protocol import Receipt


class Call(Lease):
    def __init__(self, conn, kernel, claim):
        super().__init__(conn, kernel, claim)
        self.settings = kernel.settings
        self.refs = []

    def delivered(self, seqs):
        """Bind only actually returned versions to the signed conversation for erasure."""
        if self.context and seqs:
            self.conn.execute("INSERT INTO tool_deliveries(operation_id,record_seq)"
                              " SELECT %s, unnest(%s::bigint[])", (self.operation_id, sorted(seqs)))


class Client(Journal):
    def __init__(self, data: LocalData, owner: str):
        if type(data) is not LocalData:
            raise TypeError("the local executor requires a LocalData catalog")
        super().__init__(data, owner)

    def call(self, name: str, args: dict, operation_id: str | None = None, timeout: float = 60) -> Receipt:
        claim = self.start(name, args, operation_id, timeout)
        if isinstance(claim, Receipt):
            return claim
        tool = claim.tool
        call = None
        try:
            pool = self._host.pool
            with (tool.connection(pool, self._host.settings) if tool.connection else pool.connection()) as conn:
                call = Call(conn, self._host, claim)
                call.check()
                conn.execute("SELECT set_config('statement_timeout',%s,true)", (str(max(1, int(call.remaining()*1000))),))
                value = tool.execute(call, claim.params)
                receipt = call.finish("confirmed", "ok", data=tool.serialize(value), refs=call.refs)
            return receipt
        except Conflict as problem:
            error = problem
        except (TimeoutError, QueryCanceled):
            error = Conflict("timeout", retryable=False)
        except Exception:
            error = Conflict("adapter_failed", retryable=False)
        return self._interrupted(claim.key, error.result, call)

    def _restore(self, conn, rule, row, tool):
        if tool.recover and row["state"] in ("confirmed", "partial"):
            claim = Claim(tool, rule, str(row["operation_id"]), monotonic() + 60, None)
            try:
                value = tool.recover(Call(conn, self._host, claim), row["refs"])
                if value is not None:
                    return _receipt(row, tool.serialize(value), replayed=True)
            except Conflict:
                raise
            except Exception:
                return _receipt(row, evidence={"recovery": "unavailable"}, replayed=True)
        return _receipt(row, replayed=True)
