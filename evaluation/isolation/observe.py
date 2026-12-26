"""Read-only snapshots of one synthetic Lh conversation. Do not import production code."""
from collections import defaultdict

# Message transport, model request text and replies are measured separately.
GATEWAY = set("conversation turn status error_code plan workflow found found_total memory why why_of why_pages why_rejected budget_rejection "
              "refused caught stay privacy_check paused heeded cloud_called answered_by missing "
              "receipt_targets itemized receipt_first prompts models usage took_ms".split())
EXCLUDE = set("signature signature_input sign_pub sign_key push_key push_token token secret api_key "
              "authorization private_key cloud_key headers env dsn".split())
OBJECTS = ("chat.reminder", "chat.fact", "chat.habit")


def _clean(x):
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items() if k.lower().replace("-", "_") not in EXCLUDE}
    if isinstance(x, list):
        return [_clean(v) for v in x]
    return x


# Objects can keep their original conversation after an edit in a different
# turn. Expand only committed object identities, never arbitrary model targets.
# append_batch uses nested savepoints. xmin is a subtransaction marker; records.t_received
# defaults to PostgreSQL now() (outer transaction start) and is a time-based group,
# not a unique transaction id. Use seq/batch and actual audit effect ids for attribution.
SQL = """
WITH eligible AS (
 SELECT r.seq, r.kind, r.ext_id, r.payload, r.t_captured, r.gone, r.xmin::text AS xmin,
        (extract(epoch FROM r.t_received)*1000000)::bigint::text AS tx,
        r.batch_sha256, (extract(epoch FROM r.t_event)*1000)::bigint AS event_ms
 FROM records r
 WHERE r.erased_by IS NULL AND (
    (r.source_id='secretary' AND (r.device_id='dev_secretary' OR EXISTS (
      SELECT FROM devices d WHERE d.device_id=r.device_id AND d.sign_pub IS NOT NULL))
     AND (r.kind LIKE 'audit.%%' OR r.kind=ANY(%(kinds)s)))
    OR (r.source_id='mac:gateway' AND r.kind='gateway.turn' AND r.device_id='dev_gateway'))
), mine AS (
 SELECT * FROM eligible
 WHERE split_part(ext_id, '/', 1)=%(conv)s
    OR payload->>'conversation_id'=%(conv)s OR payload->>'conversation'=%(conv)s
    OR payload#>>'{origin,conversation_id}'=%(conv)s OR payload#>>'{said_in,conversation_id}'=%(conv)s
    OR payload#>>'{where,conversation_id}'=%(conv)s
), scoped AS (
 SELECT * FROM mine
 UNION ALL
 SELECT * FROM eligible e
 WHERE e.kind=ANY(%(objects)s) AND e.seq NOT IN (SELECT seq FROM mine)
 AND EXISTS (SELECT FROM mine m WHERE (e.kind=m.kind AND e.ext_id=m.ext_id)
              OR e.kind='chat.reminder' AND m.payload->>'reminder_id'=e.ext_id
              OR m.kind='audit.correct' AND
                  (m.payload->'memory_ids' ? e.ext_id OR m.payload->'reminder_ids' ? e.ext_id))
)
SELECT seq, kind, ext_id, tx, xmin, event_ms, gone, payload,
       min(seq) OVER (PARTITION BY tx, batch_sha256) AS batch,
       row_number() OVER (PARTITION BY kind, ext_id ORDER BY t_captured DESC, seq DESC)=1 AS head
FROM scoped ORDER BY seq
"""


def snapshot(lh, conv):
    """Retain all scoped revisions; indexes use ledger sequences, never guessed effect counts."""
    if not isinstance(conv, str) or not conv or "/" in conv:
        raise ValueError("one conversation id required")
    kinds = [*OBJECTS, "chat.message", "chat.decision", "chat.correction", "chat.consent", "chat.learn"]
    with lh.env.pool.connection() as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        if not conn.execute("""SELECT current_user='local_helper_test'
            AND starts_with(current_database(),'local_helper_test')
            AND shobj_description(oid,'pg_database')='local-helper test database' AS ok
            FROM pg_database WHERE datname=current_database()""").fetchone()["ok"]:
            raise ValueError("test database required")
        events = conn.execute(SQL, dict(conv=conv, kinds=kinds, objects=list(OBJECTS))).fetchall()

    versions, tx, current, batches = defaultdict(list), defaultdict(list), {}, []
    previous = {}
    for e in events:
        kind, ident, seq = e["kind"], e["ext_id"], e["seq"]
        key = kind + "/" + ident
        tx[e["tx"]].append(seq)
        versions[key].append(seq)
        payload = e["payload"]
        if kind == "chat.message":
            payload = {k: payload[k] for k in ("turn", "scope", "tz") if k in payload}
        if kind == "gateway.turn":
            payload = {k: v for k, v in payload.items() if k in GATEWAY}
        p = e["payload"] = _clean(payload)
        if e["head"] and not e["gone"] and kind in OBJECTS:
            current[key] = e
        # New audit.correct heads contain a cumulative trace. Index only its fresh suffix.
        # Old audit.correct stays native. Lack of a trace is not a successful decision.
        if kind == "audit.correct" and isinstance(p.get("result"), dict):
            trace, prior = p.get("found", []), previous.get(ident, [])
            offset = len(prior) if trace[:len(prior)] == prior else 0
            previous[ident] = trace
            batches.append(dict(audit_seq=seq, tx=e["tx"], turn=p.get("turn"), number=p.get("batch"),
                                code=p["result"].get("code"), trace_start=offset, trace_end=len(trace)))
    return dict(scope=conv, events=events, current=current, versions=dict(versions), tx=dict(tx), batches=batches)
