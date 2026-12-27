-- Only host-issued ledger coordinates. Empty for ordinary independent calls.
-- A different entrance must never resume, disclose or cancel a scoped claim.
ALTER TABLE tool_operations ADD COLUMN context_refs bigint[] NOT NULL DEFAULT '{}';

-- Revalidate disclosed account bindings without persisting account names,
-- credentials, request arguments, provider IDs or external content.
CREATE INDEX tool_context_lookup ON tool_operations(owner, context_refs) WHERE context_refs <> '{}';
CREATE TABLE tool_mail_evidence (
    operation_id uuid NOT NULL REFERENCES tool_operations(operation_id) ON DELETE CASCADE,
    binding text NOT NULL,
    record_seq bigint REFERENCES records(seq),
    revision text,
    PRIMARY KEY (operation_id, binding)
);

-- Exact local versions returned by a signed read. Internal deletion evidence,
-- separate from public receipts, queries, cursor lookahead and provider identifiers.
CREATE TABLE tool_deliveries (
    operation_id uuid NOT NULL REFERENCES tool_operations(operation_id) ON DELETE CASCADE,
    record_seq bigint NOT NULL REFERENCES records(seq),
    PRIMARY KEY (operation_id, record_seq)
);
