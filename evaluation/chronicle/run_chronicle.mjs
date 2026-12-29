#!/usr/bin/env node
/**
 * Reproducible Node.js ESM bridge for executing pinned Chronicle 6caefe2
 * Extractors, Transformers, and core SQLite snapshot/WAL/schema checks against
 * synthetic SQLite fixtures.
 *
 * Research-only harness (Refs #38). Never reads user home directories or
 * Chronicle's persistence store.
 */

import { execFileSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { pathToFileURL } from 'node:url';

function parseArgs(argv) {
  const args = {};
  for (let i = 0; i < argv.length; i++) {
    const token = argv[i];
    if (!token.startsWith('--')) continue;
    const key = token.slice(2);
    const next = argv[i + 1];
    if (!next || next.startsWith('--')) {
      args[key] = true;
    } else {
      args[key] = next;
      i++;
    }
  }
  return args;
}

async function importFromChronicle(chronicleDir, relPath) {
  const full = resolve(chronicleDir, relPath);
  if (!existsSync(full)) {
    throw new Error(`Missing built Chronicle artifact: ${full}. Run tsc -b in the Chronicle checkout first.`);
  }
  return import(pathToFileURL(full).href);
}

function readGitCommit(chronicleDir) {
  return execFileSync('git', ['-C', chronicleDir, 'rev-parse', 'HEAD'], { encoding: 'utf8' }).trim();
}

function serializeValue(v) {
  if (v instanceof Date) return v.toISOString();
  if (Array.isArray(v)) return v.map(serializeValue);
  if (v && typeof v === 'object') {
    const out = {};
    for (const [k, val] of Object.entries(v)) {
      if (val !== undefined) out[k] = serializeValue(val);
    }
    return out;
  }
  return v;
}

export async function transformExtractedRecords(records, extractor, transformer, options = {}) {
  // Optional synthetic duplicate-injection switch for regression testing the runner itself.
  const repeatId = options.repeatVisitId !== undefined ? String(options.repeatVisitId) : null;
  const inputRecords = [];
  for (const rec of records) {
    inputRecords.push(rec);
    if (repeatId !== null && String(rec.data.visit_id) === repeatId) {
      inputRecords.push(rec);
    }
  }

  const extracted = [];
  const transformedById = {};
  const transformedOccurrences = [];
  for (let idx = 0; idx < inputRecords.length; idx++) {
    const rec = inputRecords[idx];
    const id = String(rec.data.visit_id);
    extracted.push({
      key: extractor.keyOf(rec),
      data: serializeValue(rec.data),
      context: serializeValue(rec.context),
      extraction: serializeValue(rec.extraction),
    });
    const out = await transformer.performTransform(rec);
    const actions = out.map(o => serializeValue(o.data));
    // Preserve every transformed occurrence for the same ID instead of overwriting earlier outputs.
    if (!transformedById[id]) transformedById[id] = [];
    transformedById[id].push(...actions);
    transformedOccurrences.push({ index: idx, id, actions });
  }

  return {
    extracted,
    transformed_by_id: transformedById,
    transformed_occurrences: transformedOccurrences,
  };
}

async function runChromeThreeLayer(chronicleDir, historyPath, options = {}) {
  const { ChromeExtractor, ChromeTransformer } = await importFromChronicle(
    chronicleDir,
    'plugins/chrome/dist/index.js'
  );
  const config = { input: historyPath };
  if (options.since) config.since = new Date(options.since);
  if (options.until) config.until = new Date(options.until);
  if (options.limit !== undefined) config.limit = options.limit;

  const extractor = new ChromeExtractor(config);
  const records = [];
  let count = null;
  let survey = null;
  try {
    await extractor.setup();
    count = await extractor.determineCount();
    survey = await extractor.survey({ byMonth: true });
    for await (const rec of extractor.extract()) {
      records.push(rec);
    }
  } finally {
    await extractor.teardown();
  }

  const transformer = new ChromeTransformer();
  const transformed = await transformExtractedRecords(records, extractor, transformer, options);

  return {
    determine_count: count,
    survey: serializeValue(survey),
    ...transformed,
  };
}

async function runWalAndSnapshotProbe(chronicleDir, workDir) {
  const { snapshot, SqliteExtractor, iterateRows } = await importFromChronicle(
    chronicleDir,
    'core/etl-sqlite/dist/index.js'
  );
  const { ChromeExtractor } = await importFromChronicle(
    chronicleDir,
    'plugins/chrome/dist/index.js'
  );

  const probeDir = join(workDir, 'wal_probe');
  mkdirSync(probeDir, { recursive: true });
  const dbPath = join(probeDir, 'events.sqlite');
  const db = new DatabaseSync(dbPath);
  db.exec('PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;');
  db.exec('CREATE TABLE events (id INTEGER PRIMARY KEY, label TEXT);');
  db.exec("INSERT INTO events VALUES (1, 'checkpointed');");
  db.exec('PRAGMA wal_checkpoint(TRUNCATE);');
  // Leave rows 2 and 3 strictly uncheckpointed in -wal while writer remains open.
  db.exec("INSERT INTO events VALUES (2, 'wal_only_a'), (3, 'wal_only_b');");

  class DeclaredProbeExtractor extends SqliteExtractor {
    static source = 'probe';
    static strategy = 'sqlite';
    static databases = [{ tables: { events: ['id', 'label'] } }];
    async *extract() {
      for (const row of iterateRows(this.db.prepare('SELECT id, label FROM events ORDER BY id'))) {
        yield this.createRecord(row);
      }
    }
  }

  const sourceFilesBefore = readdirSync(probeDir).sort();
  let snapshotRows = [];
  const ext = new DeclaredProbeExtractor({ input: dbPath });
  try {
    await ext.setup();
    for await (const rec of ext.extract()) snapshotRows.push(rec.data);
  } finally {
    await ext.teardown();
  }
  const sourceFilesAfter = readdirSync(probeDir).sort();

  // Compare against copying ONLY the main file (without -wal)
  const mainOnlyDir = join(workDir, 'wal_main_only');
  mkdirSync(mainOnlyDir, { recursive: true });
  const mainOnlyCopy = join(mainOnlyDir, 'events.sqlite');
  copyFileSync(dbPath, mainOnlyCopy);
  const mainOnlyDb = new DatabaseSync(mainOnlyCopy, { readOnly: true });
  const mainOnlyRows = mainOnlyDb.prepare('SELECT id, label FROM events ORDER BY id').all();
  mainOnlyDb.close();

  // Also test Chronicle's snapshot() helper directly
  const snapDir = join(workDir, 'wal_snapshot_direct');
  mkdirSync(snapDir, { recursive: true });
  const snappedPath = await snapshot(dbPath, snapDir);
  const snappedWalExists = existsSync(`${snappedPath}-wal`);
  db.close();

  // Now test ChromeExtractor.copyHistory() on a WAL-mode Chrome History DB with uncheckpointed visit
  const chromeWalDir = join(workDir, 'chrome_wal_probe');
  mkdirSync(chromeWalDir, { recursive: true });
  const chromeDbPath = join(chromeWalDir, 'History');
  const cdb = new DatabaseSync(chromeDbPath);
  const BASE_CHROME_US = (1_738_404_000_000 + 11_644_473_600_000) * 1000;
  const NORMAL_TRANS = 0x30_00_00_00; // LINK | CHAIN_START | CHAIN_END
  cdb.exec('PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;');
  cdb.exec(`
    CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT);
    CREATE TABLE visits (id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER, from_visit INTEGER, opener_visit INTEGER, transition INTEGER);
    CREATE TABLE visit_source (id INTEGER PRIMARY KEY, source INTEGER);
    INSERT INTO urls VALUES (1, 'https://example.test/main', 'Main'), (2, 'https://example.test/wal', 'WAL Visit');
    INSERT INTO visits VALUES (1, 1, ${BASE_CHROME_US + 1_000_000}, 0, 0, ${NORMAL_TRANS});
    PRAGMA wal_checkpoint(TRUNCATE);
    INSERT INTO visits VALUES (2, 2, ${BASE_CHROME_US + 2_000_000}, 0, 0, ${NORMAL_TRANS});
  `);

  const chromeWalIds = [];
  const chromeExt = new ChromeExtractor({ input: chromeDbPath });
  try {
    await chromeExt.setup();
    for await (const rec of chromeExt.extract()) {
      chromeWalIds.push(rec.data.visit_id);
    }
  } finally {
    await chromeExt.teardown();
  }
  cdb.close();

  return {
    raw_wal_probe_expected_ids: [1, 2, 3],
    sqlite_extractor_snapshot_ids: snapshotRows.map(r => r.id),
    sqlite_extractor_copied_wal: snappedWalExists,
    main_file_only_copy_ids: mainOnlyRows.map(r => r.id),
    source_dir_unchanged: JSON.stringify(sourceFilesBefore) === JSON.stringify(sourceFilesAfter),
    chrome_wal_expected_ids: [1, 2],
    chrome_extractor_wal_observed_ids: chromeWalIds,
    chrome_extractor_missed_uncheckpointed_wal: !chromeWalIds.includes(2),
  };
}

async function runSchemaDriftProbe(chronicleDir, workDir) {
  const { assertDatabaseSchema, writeSchemaDatabase } = await importFromChronicle(
    chronicleDir,
    'core/etl-sqlite/dist/index.js'
  );

  const dir = join(workDir, 'schema_probe');
  mkdirSync(dir, { recursive: true });
  const schema = {
    name: 'v1',
    tables: {
      events: ['id', 'at', 'note?'],
    },
  };
  const unsupportedSchema = {
    name: 'v0-legacy',
    supported: false,
    tables: {
      legacy_events: ['id'],
    },
  };

  function checkCase(name, buildFn) {
    const p = join(dir, `${name}.sqlite`);
    buildFn(p);
    const db = new DatabaseSync(p, { readOnly: true });
    try {
      const cols = assertDatabaseSchema(db, [schema, unsupportedSchema], p);
      return {
        case: name,
        accepted: true,
        tables: Object.fromEntries([...cols.entries()].map(([k, v]) => [k, [...v].sort()])),
      };
    } catch (err) {
      return {
        case: name,
        accepted: false,
        error_code: err.code ?? err.name,
        message: err.message,
        missing: err.fields?.missing ?? null,
      };
    } finally {
      db.close();
    }
  }

  return [
    checkCase('full_schema', p => writeSchemaDatabase(p, schema, { optional: true })),
    checkCase('optional_column_omitted', p => writeSchemaDatabase(p, schema, { optional: false })),
    checkCase('required_column_missing', p => {
      const db = new DatabaseSync(p);
      db.exec('CREATE TABLE events (id INTEGER)');
      db.close();
    }),
    checkCase('unsupported_schema_version', p => {
      const db = new DatabaseSync(p);
      db.exec('CREATE TABLE legacy_events (id INTEGER)');
      db.close();
    }),
    checkCase('unknown_database', p => {
      const db = new DatabaseSync(p);
      db.exec('CREATE TABLE unrelated (x TEXT)');
      db.close();
    }),
  ];
}

async function runTimeRangeProbe(chronicleDir) {
  const { timeRangeConditions } = await importFromChronicle(
    chronicleDir,
    'core/etl-sqlite/dist/index.js'
  );
  const db = new DatabaseSync(':memory:');
  db.exec('CREATE TABLE ticks (id INTEGER PRIMARY KEY, ts INTEGER);');
  db.exec('INSERT INTO ticks VALUES (1, 1000), (2, 1500), (3, 2000);');

  const strict = timeRangeConditions('ts', {
    since: new Date(1000 * 1000),
    until: new Date(2000 * 1000),
  });
  const strictRows = db
    .prepare(`SELECT id, ts FROM ticks WHERE ${strict.conditions.join(' AND ')} ORDER BY id`)
    .all(...strict.values);

  const inclusive = timeRangeConditions(
    'ts',
    { since: new Date(1000 * 1000), until: new Date(2000 * 1000) },
    { sinceOp: '>=', untilOp: '<=' }
  );
  const inclusiveRows = db
    .prepare(`SELECT id, ts FROM ticks WHERE ${inclusive.conditions.join(' AND ')} ORDER BY id`)
    .all(...inclusive.values);
  db.close();

  return {
    raw_ids: [1, 2, 3],
    default_strict_where: strict.conditions,
    default_strict_ids: strictRows.map(r => r.id),
    inclusive_where: inclusive.conditions,
    inclusive_ids: inclusiveRows.map(r => r.id),
  };
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const chronicleDir = args['chronicle-dir'];
  const suite = args.suite;
  const expectedCommit = args['expected-commit'];
  const allowUnpinned = Boolean(args['allow-unpinned']);

  if (!chronicleDir || !suite) {
    console.error('Usage: run_chronicle.mjs --chronicle-dir <path> --suite <baseline|chrome-history> [--work-dir <dir>]');
    process.exit(2);
  }

  const actualCommit = readGitCommit(chronicleDir);
  if (expectedCommit && actualCommit !== expectedCommit && !allowUnpinned) {
    console.error(`Pinned commit mismatch: expected ${expectedCommit}, got ${actualCommit}`);
    process.exit(3);
  }

  const workDir = args['work-dir']
    ? resolve(args['work-dir'])
    : mkdtempSync('/tmp/chronicle-eval-');
  mkdirSync(workDir, { recursive: true });

  if (suite === 'baseline') {
    const historyPath = args['history-path'];
    if (!historyPath) {
      console.error('--suite baseline requires --history-path <path>');
      process.exit(2);
    }
    const smoke = await runChromeThreeLayer(chronicleDir, resolve(historyPath));
    const wal = await runWalAndSnapshotProbe(chronicleDir, workDir);
    const schemaDrift = await runSchemaDriftProbe(chronicleDir, workDir);
    const timeRange = await runTimeRangeProbe(chronicleDir);
    console.log(
      JSON.stringify(
        {
          suite: 'baseline',
          upstream_commit: actualCommit,
          node_version: process.version,
          smoke_three_layer: smoke,
          wal_and_snapshot_probe: wal,
          schema_drift_probe: schemaDrift,
          time_range_probe: timeRange,
        },
        null,
        2
      )
    );
    return;
  }

  if (suite === 'chrome-history') {
    const historyPath = args['history-path'];
    if (!historyPath) {
      console.error('--suite chrome-history requires --history-path <path>');
      process.exit(2);
    }
    const opts = {};
    if (args.since) opts.since = args.since;
    if (args.until) opts.until = args.until;
    if (args.limit !== undefined) opts.limit = Number(args.limit);
    if (args['repeat-visit-id'] !== undefined) opts.repeatVisitId = args['repeat-visit-id'];
    const result = await runChromeThreeLayer(chronicleDir, resolve(historyPath), opts);
    console.log(
      JSON.stringify(
        {
          suite: 'chrome-history',
          upstream_commit: actualCommit,
          node_version: process.version,
          ...result,
        },
        null,
        2
      )
    );
    return;
  }

  if (suite === 'chrome-fidelity') {
    const fixtureRoot = resolve(args['fixture-root'] || workDir);
    const { ChromeLocator } = await importFromChronicle(
      chronicleDir,
      'plugins/chrome/dist/index.js'
    );

    const primary = await runChromeThreeLayer(
      chronicleDir,
      join(fixtureRoot, 'primary', 'History')
    );

    // Before/after title history experiment on one SQLite DB + unchanged-title control
    let titleHistory = null;
    const titleHistoryPath = join(fixtureRoot, 'title_history', 'History');
    if (existsSync(titleHistoryPath)) {
      const before = await runChromeThreeLayer(chronicleDir, titleHistoryPath);
      const tdb = new DatabaseSync(titleHistoryPath);
      const BASE_MS = 1_740_830_400_000;
      const CHROME_OFFSET_MS = 11_644_473_600_000;
      const toChromeUs = ms => (ms + CHROME_OFFSET_MS) * 1000;
      const NORMAL = 0x30_00_00_00; // LINK | CHAIN_START | CHAIN_END
      tdb.exec(`
        UPDATE urls SET title = 'Renamed Title v2', visit_count = 2, last_visit_time = ${toChromeUs(BASE_MS + 60_000)} WHERE id = 1;
        UPDATE urls SET visit_count = 2, last_visit_time = ${toChromeUs(BASE_MS + 61_000)} WHERE id = 2;
        INSERT INTO visits (id, url, visit_time, from_visit, opener_visit, transition, visit_duration)
        VALUES
          (3, 1, ${toChromeUs(BASE_MS + 60_000)}, 0, 0, ${NORMAL}, 6000000),
          (4, 2, ${toChromeUs(BASE_MS + 61_000)}, 0, 0, ${NORMAL}, 4000000);
      `);
      tdb.close();
      const after = await runChromeThreeLayer(chronicleDir, titleHistoryPath);
      titleHistory = { before, after };
    }

    const redirectLimit = await runChromeThreeLayer(
      chronicleDir,
      join(fixtureRoot, 'redirect_limit', 'History')
    );
    const legacyPre2022 = await runChromeThreeLayer(
      chronicleDir,
      join(fixtureRoot, 'legacy_pre2022', 'History')
    );

    // Multi-profile discovery via ChromeLocator + per-profile extraction
    const userDataDir = join(fixtureRoot, 'user_data');
    const profileFolders = ['Default', 'Profile 1', 'Profile 2', 'System Profile'];
    const locationMatches = profileFolders.map(profile => ({
      path: join(userDataDir, profile, 'History'),
      options: { profile },
    }));
    const locator = new ChromeLocator({
      home: fixtureRoot,
      platform: process.platform,
      env: {},
    });
    const located = [];
    for await (const cand of locator.locate(locationMatches)) {
      located.push({
        label: cand.label ?? null,
        profile: cand.config.profile,
      });
    }

    const profiles = {};
    for (const profile of ['Default', 'Profile 1', 'Profile 2']) {
      profiles[profile] = await runChromeThreeLayer(
        chronicleDir,
        join(userDataDir, profile, 'History')
      );
    }

    // Boundary & limit scenarios
    const boundaryHistory = join(fixtureRoot, 'boundary', 'History');
    const sinceIso = args['boundary-since'];
    const untilIso = args['boundary-until'];
    const boundaryWindow = await runChromeThreeLayer(chronicleDir, boundaryHistory, {
      since: sinceIso,
      until: untilIso,
    });
    const boundaryLimit2 = await runChromeThreeLayer(chronicleDir, boundaryHistory, {
      limit: 2,
    });
    const boundaryUnlimited = await runChromeThreeLayer(chronicleDir, boundaryHistory, {
      limit: 0,
    });

    // Scale & incremental scan cost (optional when scale_10k exists)
    let scaleBenchmark = null;
    const scaleIndexed = join(fixtureRoot, 'scale_10k_indexed', 'History');
    const scaleUnindexed = join(fixtureRoot, 'scale_10k_unindexed', 'History');
    if (existsSync(scaleIndexed) && existsSync(scaleUnindexed) && args['scale-since']) {
      const measure = async (historyPath, opts) => {
        const { ChromeExtractor } = await importFromChronicle(
          chronicleDir,
          'plugins/chrome/dist/index.js'
        );
        const t0 = performance.now();
        const cfg = { input: historyPath, ...opts };
        const ext = new ChromeExtractor(cfg);
        let rows = 0;
        let setupMs = 0;
        let extractMs = 0;
        try {
          await ext.setup();
          setupMs = performance.now() - t0;
          const t1 = performance.now();
          for await (const _rec of ext.extract()) {
            rows++;
          }
          extractMs = performance.now() - t1;
        } finally {
          await ext.teardown();
        }
        const totalMs = performance.now() - t0;
        return {
          rows,
          setup_ms: Number(setupMs.toFixed(2)),
          extract_ms: Number(extractMs.toFixed(2)),
          total_ms: Number(totalMs.toFixed(2)),
        };
      };
      const scaleSince = new Date(args['scale-since']);
      scaleBenchmark = {
        indexed_full_10k: await measure(scaleIndexed, { limit: 0 }),
        indexed_incremental_1d: await measure(scaleIndexed, { limit: 0, since: scaleSince }),
        unindexed_full_10k: await measure(scaleUnindexed, { limit: 0 }),
        unindexed_incremental_1d: await measure(scaleUnindexed, { limit: 0, since: scaleSince }),
      };
    }

    console.log(
      JSON.stringify(
        {
          suite: 'chrome-fidelity',
          upstream_commit: actualCommit,
          node_version: process.version,
          primary,
          title_history: titleHistory,
          redirect_limit: redirectLimit,
          legacy_pre2022: legacyPre2022,
          multi_profile: {
            located,
            profiles,
          },
          boundary_and_limits: {
            since_iso: sinceIso,
            until_iso: untilIso,
            windowed: boundaryWindow,
            limit_2: boundaryLimit2,
            limit_0: boundaryUnlimited,
          },
          scale_benchmark: scaleBenchmark,
        },
        null,
        2
      )
    );
    return;
  }

  console.error(`Unknown suite: ${suite}`);
  process.exit(2);
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  main().catch(err => {
    console.error(err);
    process.exit(1);
  });
}
