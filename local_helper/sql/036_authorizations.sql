-- 036: what each source may be used for (local_helper/authorization.py, docs/authorization.md).
-- Both tables are append-only. The newest row for a key is the decision in force; the older rows are its history.
-- Only the user's command writes here (local-helper permission, local-helper destination). No HTTP route or tool does.

CREATE TABLE permissions (
  seq        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source     text NOT NULL CHECK (source ~ '^([*]|[A-Za-z0-9_.:@+/-]{1,200})$'),     -- a source_id, or * for every source
  activity   text NOT NULL CHECK (activity IN ('collect', 'retain', 'analyze', 'access', 'disclose')),
  party      text NOT NULL,                     -- this-machine, lan:<name>, external:<host>, a device_id, or *
  effect     text NOT NULL CHECK (effect IN ('allow', 'deny', 'revoke')),
  expires    timestamptz,
  decided_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  CHECK (expires IS NULL OR effect = 'allow'),
  -- Approval to analyze or disclose always names one destination.
  CHECK (NOT (effect = 'allow' AND activity IN ('analyze', 'disclose') AND party = '*')),
  CHECK (activity NOT IN ('collect', 'retain') OR party = 'this-machine'),
  CHECK (activity NOT IN ('analyze', 'disclose') OR party ~ '^([*]|this-machine|lan:[a-z0-9][a-z0-9._-]{0,62}|external:[a-z0-9][a-z0-9.:-]{0,252})$'),
  CHECK (activity <> 'disclose' OR party <> 'this-machine')
);
CREATE INDEX permissions_key ON permissions (source, activity, party, seq DESC);

-- Where an address on this machine or the local network really delivers what is sent to it.
CREATE TABLE destinations (
  seq         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  endpoint    text NOT NULL,                    -- host:port
  destination text NOT NULL CHECK (destination ~ '^(this-machine|lan:[a-z0-9][a-z0-9._-]{0,62}|external:[a-z0-9][a-z0-9.:-]{0,252})$'),
  declared_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX destinations_endpoint ON destinations (endpoint, seq DESC);

CREATE FUNCTION decisions_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% is append-only: record a new decision instead', TG_TABLE_NAME;
END $$;
CREATE TRIGGER permissions_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON permissions
  FOR EACH STATEMENT EXECUTE FUNCTION decisions_append_only();
CREATE TRIGGER destinations_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON destinations
  FOR EACH STATEMENT EXECUTE FUNCTION decisions_append_only();

-- Existing installations keep collecting, storing and reading the sources they already have, on the devices that can read them now.
-- Analysis and disclosure had no recorded approval, so they get none here. Sources and devices added later start with none of the five.
-- The sources only this Mac's own programs write (ingest.LOCAL_SOURCES) are not collected: nothing outside may touch them.
INSERT INTO permissions (source, activity, party, effect)
  SELECT source_id, activity, 'this-machine', 'allow' FROM sources, unnest(ARRAY['collect', 'retain']) activity
   WHERE source_id NOT IN ('secretary', 'mac:gateway', 'local-helper') ORDER BY source_id, activity;
INSERT INTO permissions (source, activity, party, effect)
  SELECT s.source_id, 'access', d.device_id, 'allow' FROM sources s, devices d
   WHERE d.revoked_at IS NULL AND (d.sign_pub IS NOT NULL OR EXISTS (SELECT 1 FROM tokens t WHERE t.device_id = d.device_id
     AND t.revoked_at IS NULL AND t.scopes && ARRAY['read', 'chat', 'admin', 'tools:read'])) ORDER BY s.source_id, d.device_id;

-- ───────────────────────── Scoped reads ─────────────────────────
-- Views named like the tables they filter. authorization.enter puts public_visible first in search_path for one transaction and lists
-- the sources that transaction may see, so the same queries return only those. With no list set, a read fails.
--   local_helper.sources   sources whose records may be read
--   local_helper.analyzed  the ones among them whose model output (descriptions, summaries, transcripts, vectors) may be read
-- A new table that holds a source's data needs a view like these; tests/test_authorization.py lists the bookkeeping tables that do not.

-- The sources an hour or a day was written from: every source with a screen frame or a voice memo in that time, for a day also in its hours.
-- Counted on the ledger. Segments and transcripts are cleared and rebuilt while a summary written from them stays.
-- The body is bound to the tables here and now, so it gives the same answer inside a scoped read.
CREATE FUNCTION summary_sources(level text, day date, t_start timestamptz, t_end timestamptz) RETURNS text[] LANGUAGE sql STABLE
BEGIN ATOMIC
  WITH spans AS (
    SELECT summary_sources.t_start AS a, summary_sources.t_end AS b
    UNION ALL SELECT h.t_start, h.t_end FROM screen_summaries h WHERE summary_sources.level = 'day' AND h.level = 'hour' AND h.day = summary_sources.day)
  SELECT coalesce(array_agg(s.source_id ORDER BY s.source_id), '{}') FROM sources s WHERE EXISTS (
    SELECT 1 FROM spans JOIN records r ON r.source_id = s.source_id AND r.t_event >= spans.a AND r.t_event < spans.b
     WHERE r.kind IN ('screen.frame', 'voice.memo'));
END;

DO $views$
DECLARE
  visible  text := quote_ident(current_schema() || '_visible');
  own      text := quote_ident(current_schema());
  readable text := 'ANY ((SELECT current_setting(''local_helper.sources'')::text[])::text[])';
  analyzed text := 'ANY ((SELECT current_setting(''local_helper.analyzed'')::text[])::text[])';
  t text;
BEGIN
  EXECUTE format('CREATE SCHEMA IF NOT EXISTS %s', visible);
  FOREACH t IN ARRAY ARRAY['records', 'sources', 'ts_points', 'events', 'screen_segments', 'screen_frame_video', 'name_texts'] LOOP
    EXECUTE format('CREATE VIEW %s.%I AS SELECT * FROM %s.%I WHERE source_id = %s', visible, t, own, t, readable);
  END LOOP;
  FOREACH t IN ARRAY ARRAY['record_blobs', 'projection_errors', 'chat_conversations', 'chat_turns', 'chat_reminders'] LOOP
    EXECUTE format('CREATE VIEW %s.%I AS SELECT * FROM %s.%I x WHERE EXISTS (SELECT 1 FROM %s.records r WHERE r.seq = x.record_seq)',
                   visible, t, own, t, visible);
  END LOOP;
  EXECUTE format('CREATE VIEW %s.blobs AS SELECT * FROM %s.blobs b WHERE EXISTS (SELECT 1 FROM %s.record_blobs x WHERE x.sha256 = b.sha256)',
                 visible, own, visible);
  EXECUTE format('CREATE VIEW %s.name_lines AS SELECT * FROM %s.name_lines l WHERE EXISTS (SELECT 1 FROM %s.name_texts x WHERE x.lines @> ARRAY[l.hash])',
                 visible, own, visible);
  FOREACH t IN ARRAY ARRAY['screen_descriptions', 'voice_transcripts'] LOOP
    EXECUTE format('CREATE VIEW %s.%I AS SELECT * FROM %s.%I WHERE source_id = %s', visible, t, own, t, analyzed);
  END LOOP;
  -- A summary carries the name of one source. If any source it was written from may not be read, it is hidden.
  EXECUTE format('CREATE VIEW %s.screen_summaries AS SELECT * FROM %s.screen_summaries s WHERE s.source_id = %s'
                 ' AND %s.summary_sources(s.level, s.day, s.t_start, s.t_end) <@ (SELECT current_setting(''local_helper.analyzed'')::text[])',
                 visible, own, analyzed, own);
  EXECUTE format('CREATE VIEW %s.search_docs AS SELECT * FROM %s.search_docs d WHERE d.source_id = %s AND CASE'
                 ' WHEN d.kind IN (''screen.description'', ''voice.transcript'') THEN d.source_id = %s'
                 ' WHEN d.kind IN (''screen.hour'', ''screen.day'') THEN EXISTS (SELECT 1 FROM %s.screen_summaries s WHERE s.source_id = d.source_id'
                 '  AND s.level = substr(d.kind, 8) AND s.t_start = d.t_event) ELSE true END',
                 visible, own, readable, analyzed, visible);
END $views$;

-- The vector column changes its size with the model, and PostgreSQL refuses that while a view reads it: the projector drops this view
-- and calls the function again (projections/vectors.py).
CREATE FUNCTION scope_chunks() RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  visible text := quote_ident(current_schema() || '_visible');
BEGIN
  EXECUTE format('CREATE VIEW %s.chunks AS SELECT * FROM %s.chunks c WHERE c.source_id = ANY ((SELECT current_setting(''local_helper.analyzed'')::text[])::text[])'
                 ' AND (c.kind NOT IN (''screen.hour'', ''screen.day'') OR EXISTS (SELECT 1 FROM %s.screen_summaries s WHERE s.source_id = c.source_id'
                 '  AND s.level = substr(c.kind, 8) AND s.t_start = c.t_event))', visible, quote_ident(current_schema()), visible);
END $$;
SELECT scope_chunks();
