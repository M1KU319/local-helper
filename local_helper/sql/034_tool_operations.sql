-- Capability grants are installed by the trusted host. No tool can grant itself access.
CREATE SEQUENCE tool_grant_revision;
CREATE TABLE tool_access (
    owner text PRIMARY KEY REFERENCES tokens(token_sha256) ON DELETE CASCADE,
    revision bigint NOT NULL DEFAULT nextval('tool_grant_revision'),
    tools text[] NOT NULL,
    targets text[],
    local_only boolean NOT NULL,
    restricted boolean NOT NULL DEFAULT false,
    expires timestamptz
);

-- Only fingerprints and ledger references survive. A transcript, query, URL or result
-- body must never acquire another retention lifetime by passing through a tool.
CREATE TABLE tool_operations (
    operation_id uuid PRIMARY KEY,
    owner text NOT NULL,
    revision bigint NOT NULL,
    tool text NOT NULL,
    request_hash text NOT NULL,
    binding_hash text,
    effect_key text,
    approved_until timestamptz,
    started timestamptz NOT NULL DEFAULT clock_timestamp(),
    deadline timestamptz NOT NULL,
    dispatched timestamptz,
    finished timestamptz,
    state text NOT NULL CHECK (state IN (
        'running','waiting','cancelled','failed','dispatched','unknown','partial','confirmed')),
    code text NOT NULL,
    retryable boolean NOT NULL DEFAULT false,
    refs bigint[] NOT NULL DEFAULT '{}'
);
-- Resource and business effect, independent of device, adapter, session and transient version.
CREATE UNIQUE INDEX outstanding_tool_effect ON tool_operations (effect_key)
    WHERE state IN ('dispatched','unknown','partial');

-- A version becomes eligible for editing only when this grant actually received it.
CREATE TABLE tool_observations (
    owner text NOT NULL,
    revision bigint NOT NULL,
    seq bigint NOT NULL REFERENCES records(seq),
    editable boolean NOT NULL,
    PRIMARY KEY (revision, seq)
);
CREATE TABLE tool_pages (
    id uuid PRIMARY KEY,
    revision bigint NOT NULL,
    selection text NOT NULL,
    watermark bigint NOT NULL,
    position bigint NOT NULL,
    expires timestamptz NOT NULL DEFAULT now() + interval '1 hour'
);
