"""Read only previously synced mail and its original blobs. No remote adapter."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from email.parser import BytesHeaderParser
from hashlib import sha256

from . import authorization, cjk
from .blobstore import blob_key
from .contracts import Conflict
from .mail_protocol import Directory, Header, Listing, Part, register
from .secretary import ledger, watches
from .textview import MAIL, parse_email
from .tool_schema import Binding, Tool, digest


@dataclass(frozen=True)
class Account:
    id: str
    owner: str
    scopes: frozenset[str]
    source: str = field(repr=False)
    collector: str = field(repr=False)
    version: str = "1"
    restricted: bool = True
    provider = "local"

    def __post_init__(self):
        if (not self.id or len(self.id) > 1024 or not self.owner or not self.version
                or type(self.restricted) is not bool or not isinstance(self.scopes, frozenset)
                or not self.source or not self.collector):
            raise ValueError("invalid local mailbox binding")

    def binding(self, tool):
        version = digest([self.owner, self.version, sorted(self.scopes), self.restricted,
                          [self.source, self.collector]])
        return Binding("mail:" + self.id, tool, version)


def _raw(blobs, key):
    try:
        data = blobs.get_bytes(blob_key(key))
    except OSError:
        raise Conflict("mail_unavailable") from None
    if sha256(data).hexdigest() != key:
        raise Conflict("mail_integrity", retryable=False)
    return data


def _snapshot(conn, account, key):
    query, args = watches.MAIL_ROWS, [account.source, account.collector]
    if key is not None:
        query += " AND r.ext_id=%s"
        args.append(key)
    row = conn.execute(
        "WITH visible AS (" + query + ") SELECT last_received, (SELECT encode(sha256(convert_to("
        "coalesce(string_agg(seq::text,',' ORDER BY seq),''),'UTF8')),'hex') FROM visible) revision"
        " FROM sources WHERE source_id=%s AND device_id=%s", [*args, account.source, account.collector]).fetchone()
    if not row:
        raise Conflict("mail_unavailable")
    last = row["last_received"]
    return row["revision"], ledger.ms(last) if last else None


def observed(conn, account, request, value) -> set[int]:
    """Resolve only this page's actual local originals, including attachment and header reads."""
    if isinstance(value, Directory):
        return set()
    ids = {item.id for item in value.messages} if isinstance(value, Listing) else {request.id}
    if not ids:
        return set()
    rows = conn.execute("SELECT seq FROM (" + watches.MAIL_ROWS + " AND r.ext_id=ANY(%s)) AS returned",
                        (account.source, account.collector, list(ids))).fetchall()
    if len(rows) != len(ids):
        raise Conflict("mail_changed")
    return {r["seq"] for r in rows}


def _header(row, anchor=None):
    p, key = row["payload"], row["ext_id"]
    return Header(id=key, thread_id=anchor or key, date_ms=ledger.ms(row["t_event"]), message_id=p.get("message_id"),
                  time_source=p.get("time_from", "date"), headers_partial=p.get("headers_cut", False),
                  sender=p.get("from"), to=p.get("to"), cc=p.get("cc"), subject=p.get("subject"))


def _search(conn, account, request, offset):
    query, args = watches.MAIL_ROWS, [account.source, account.collector]
    if request.q is not None:
        terms = cjk.build_tsquery(request.q)
        if not terms:
            raise Conflict("mail_invalid_query", retryable=False)
        doc = ("(SELECT 1 FROM search_docs d WHERE d.source_id=r.source_id AND d.kind=r.kind"
               " AND d.ext_id=r.ext_id AND d.record_seq=r.seq")
        if conn.execute(query + " AND NOT EXISTS " + doc + ") LIMIT 1", args).fetchone():
            raise Conflict("mail_index_pending")
        query += " AND EXISTS " + doc + " AND d.tokens @@ %s::tsquery)"
        args.append(terms)
    rows = conn.execute(query + " ORDER BY r.t_event DESC,r.seq DESC LIMIT %s OFFSET %s",
                        [*args, request.limit + 1, offset]).fetchall()
    return [_header(row) for row in rows[:request.limit]], offset + request.limit if len(rows) > request.limit else None


def _thread(call, account, blobs, anchor):
    """A local thread is anchored by an original hash. Only explicit parent headers link it."""
    rows = call.conn.execute(watches.MAIL_ROWS + " ORDER BY r.t_event,r.seq",
                             (account.source, account.collector)).fetchall()
    if not any(r["ext_id"] == anchor for r in rows):
        raise Conflict("mail_not_found", retryable=False)
    ids, links = defaultdict(list), {}
    for row in rows:
        call.check()
        key = row["ext_id"]
        headers = BytesHeaderParser(policy=MAIL).parsebytes(_raw(blobs, key))
        mids = headers.get_all("Message-ID", [])
        if len(mids) == 1 and str(mids[0]).strip():
            ids[str(mids[0]).strip()].append(key)
        if parent := watches.reply_to(headers):
            links[key] = parent
    adjacent, ambiguous = defaultdict(set), set()
    for key, parent in links.items():
        matches = ids[parent]
        if len(matches) > 1:
            ambiguous.update([key, *matches])
        elif matches:
            adjacent[key].add(matches[0])
            adjacent[matches[0]].add(key)
    included, todo = set(), [anchor]
    while todo:
        key = todo.pop()
        if key in ambiguous:
            raise Conflict("mail_ambiguous", retryable=False)
        if key not in included:
            included.add(key)
            todo.extend(adjacent[key] - included)
    return [_header(row, anchor) for row in rows if row["ext_id"] in included]


class _Local:
    def __init__(self, call, account, blobs):
        self.call, self.account, self.blobs = call, account, blobs

    def snapshot(self, request):
        key = getattr(request, "id", None)
        identifier = key or getattr(request, "thread_id", None)
        if identifier and (len(identifier) != 64 or any(ch not in "0123456789abcdef" for ch in identifier)):
            raise Conflict("mail_invalid_id", retryable=False)
        return _snapshot(self.call.conn, self.account, key)

    def search(self, request, marker):
        return _search(self.call.conn, self.account, request, marker or 0)

    def thread(self, anchor):
        return _thread(self.call, self.account, self.blobs, anchor)

    def message(self, key):
        row = self.call.conn.execute(watches.MAIL_ROWS + " AND r.ext_id=%s",
                                     (self.account.source, self.account.collector, key)).fetchone()
        if not row:
            raise Conflict("mail_not_found", retryable=False)
        return _header(row), parse_email(_raw(self.blobs, key))

    @staticmethod
    def part(_message_id, node):
        def raw():
            data = node.get_payload(decode=True)
            if data is None or node.defects:
                raise Conflict("mail_unsupported_part", retryable=False)
            return data
        return Part(node, node.iter_parts() if node.is_multipart() else None, raw)


ERRORS = {
    "mail_index_pending": "Wait for the local full-text projection.",
    "mail_integrity": "The local original failed verification.",
    "mail_ambiguous": "Multiple local originals share a parent Message-ID.",
    "mail_invalid_query": "Provide a query containing searchable terms.",
}


def _record(call, name, request, value, accounts):
    """Bind only the validated page to a signed turn, in the same transaction."""
    if not call.context:
        return
    for account in accounts:
        seqs = observed(call.conn, account, request, value)
        call.delivered(seqs)
        # Even a one-item listing has a mailbox revision, not a per-message one.
        seq = next(iter(seqs)) if seqs and not isinstance(value, Listing) else None
        revision = digest(value.revision) if hasattr(value, "revision") else None
        call.conn.execute("INSERT INTO tool_mail_evidence(operation_id,binding,record_seq,revision)"
                          " VALUES (%s,%s,%s,%s)",
                          (call.operation_id, account.binding(name).fingerprint, seq, revision))


def tools(blobs, accounts=None) -> list[Tool]:
    def source(call, account):
        if authorization.load(call.conn).refusal(account.source, authorization.ACCESS, call.device_id):
            raise Conflict("scope_denied", retryable=False)
        watches.bound_source(call.conn, account.source, account.collector)

    def connect(call, account, binding, check):
        return _Local(call, account, blobs)

    return register("mail", accounts if accounts is not None else lambda: (),
                    Account, connect, check_source=source, errors=ERRORS, delivered=_record)
