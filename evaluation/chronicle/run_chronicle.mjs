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

async function runAppleNotesThreeLayer(chronicleDir, noteStorePath, options = {}) {
  const { AppleNotesExtractor, AppleNotesEditsExtractor, AppleNotesTransformer } =
    await importFromChronicle(chronicleDir, 'plugins/apple-notes/dist/index.js');

  const baseConfig = { input: noteStorePath, limit: options.limit ?? 0 };
  if (options.since) baseConfig.since = new Date(options.since);
  if (options.until) baseConfig.until = new Date(options.until);

  const notesExt = new AppleNotesExtractor(baseConfig);
  const noteRecords = [];
  let surveyAll = null;
  try {
    await notesExt.setup();
    surveyAll = await notesExt.survey({ byMonth: true });
    for await (const rec of notesExt.extract()) {
      noteRecords.push(rec);
    }
  } finally {
    await notesExt.teardown();
  }

  // Always pass explicit account (default null) and explicit no-op lookupContact so normal
  // suite runs never touch real macOS iCloud defaults or host Contacts.
  const transformer = new AppleNotesTransformer({
    account: options.account !== undefined ? options.account : null,
    lookupContact: options.lookupContact ?? (() => null),
  });

  const notesExtracted = [];
  const notesTransformedById = {};
  const notesTransformedOccurrences = [];
  for (let idx = 0; idx < noteRecords.length; idx++) {
    const rec = noteRecords[idx];
    const id = String(rec.data.id);
    notesExtracted.push({
      key: typeof notesExt.keyOf === 'function' ? notesExt.keyOf(rec) : null,
      data: serializeValue(rec.data),
      context: serializeValue(rec.context),
      extraction: serializeValue(rec.extraction),
    });
    const out = await transformer.performTransform(rec);
    const actions = out.map(o => serializeValue(o.data));
    if (!notesTransformedById[id]) notesTransformedById[id] = [];
    notesTransformedById[id].push(...actions);
    notesTransformedOccurrences.push({ index: idx, id, actions });
  }

  let editsResult = null;
  if (options.includeEdits !== false) {
    const editsCfg = { ...baseConfig };
    if (options.sessionGap !== undefined) editsCfg.sessionGap = options.sessionGap;
    const editsExt = new AppleNotesEditsExtractor(editsCfg);
    const editRecords = [];
    try {
      await editsExt.setup();
      for await (const rec of editsExt.extract()) {
        editRecords.push(rec);
      }
    } finally {
      await editsExt.teardown();
    }
    const editsExtracted = [];
    const editsTransformedById = {};
    const editsTransformedOccurrences = [];
    for (let idx = 0; idx < editRecords.length; idx++) {
      const rec = editRecords[idx];
      const editId = `${rec.data.note.id}#${idx}`;
      editsExtracted.push({
        key: typeof editsExt.keyOf === 'function' ? editsExt.keyOf(rec) : null,
        data: serializeValue(rec.data),
        context: serializeValue(rec.context),
        extraction: serializeValue(rec.extraction),
      });
      const out = await transformer.performTransform(rec);
      const actions = out.map(o => serializeValue(o.data));
      if (!editsTransformedById[editId]) editsTransformedById[editId] = [];
      editsTransformedById[editId].push(...actions);
      editsTransformedOccurrences.push({ index: idx, id: editId, note_id: rec.data.note.id, actions });
    }
    editsResult = {
      extracted: editsExtracted,
      transformed_by_id: editsTransformedById,
      transformed_occurrences: editsTransformedOccurrences,
    };
  }

  return {
    static_databases_declared: Boolean(AppleNotesExtractor.databases),
    survey: serializeValue(surveyAll),
    notes: {
      extracted: notesExtracted,
      transformed_by_id: notesTransformedById,
      transformed_occurrences: notesTransformedOccurrences,
    },
    edits: editsResult,
  };
}

function runIsolatedContactsSubprocess(chronicleDir, noteStorePath, fakeHomeDir, mode) {
  const pluginUrl = pathToFileURL(
    resolve(chronicleDir, 'plugins/apple-notes/dist/index.js')
  ).href;
  const script = `
import { homedir } from 'node:os';
const expectedHome = process.env.EXPECTED_FAKE_HOME;
if (homedir() !== expectedHome) {
  throw new Error('Isolation guard failed: os.homedir() did not match synthetic fake HOME');
}
const { AppleNotesExtractor, AppleNotesEditsExtractor, AppleNotesTransformer } = await import(process.env.PLUGIN_URL);
const mode = process.env.CONTACT_MODE;
const input = process.env.NOTESTORE_PATH;

const notesExt = new AppleNotesExtractor({ input, limit: 0 });
const noteRecs = [];
try {
  await notesExt.setup();
  for await (const rec of notesExt.extract()) noteRecs.push(rec);
} finally {
  await notesExt.teardown();
}

if (mode === 'extractor_only') {
  const editsExt = new AppleNotesEditsExtractor({ input, limit: 0 });
  const editRecs = [];
  try {
    await editsExt.setup();
    for await (const rec of editsExt.extract()) editRecs.push(rec);
  } finally {
    await editsExt.teardown();
  }
  const sharedNote = noteRecs.find(r => r.data.id === 'NOTE-PARTNER-SHARED');
  const samEdit = editRecs.find(r => r.data.note.id === 'NOTE-SHARED-EDITS' && r.data.author && !r.data.author.self);
  console.log(JSON.stringify({
    homedir_isolated: homedir() === expectedHome,
    note_creator: sharedNote?.data.creator ?? null,
    edit_author: samEdit?.data.author ?? null,
  }));
  process.exit(0);
}

const attemptedHandles = [];
const transformerOpts =
  mode === 'default_unauthorized'
    ? { account: null }
    : {
        account: null,
        lookupContact: handle => {
          attemptedHandles.push(handle);
          return null;
        },
      };
const transformer = new AppleNotesTransformer(transformerOpts);
const allActions = [];
for (const rec of noteRecs) {
  for (const out of await transformer.performTransform(rec)) {
    allActions.push(out.data);
  }
}
const partnerCreate = allActions.find(
  a => a['@type'] === 'CreateAction' && a.result?.sourceId === 'NOTE-PARTNER-SHARED'
);
const contactNodes = [];
const walk = obj => {
  if (!obj || typeof obj !== 'object') return;
  if (Array.isArray(obj)) { obj.forEach(walk); return; }
  if (obj.source === 'apple-contacts') contactNodes.push(obj);
  for (const v of Object.values(obj)) walk(v);
};
walk(allActions);
console.log(JSON.stringify({
  homedir_isolated: homedir() === expectedHome,
  partner_creator_agent: partnerCreate?.agent ?? null,
  apple_contacts_nodes: contactNodes,
  attempted_handles: attemptedHandles,
}));
`;
  const stdout = execFileSync(process.execPath, ['--input-type=module', '-e', script], {
    encoding: 'utf8',
    env: {
      PATH: process.env.PATH ?? '',
      HOME: fakeHomeDir,
      EXPECTED_FAKE_HOME: fakeHomeDir,
      PLUGIN_URL: pluginUrl,
      NOTESTORE_PATH: noteStorePath,
      CONTACT_MODE: mode,
    },
  });
  return JSON.parse(stdout);
}

async function runNotesWalAndLockProbe(chronicleDir, walDbPath, workDir) {
  const { AppleNotesExtractor } = await importFromChronicle(
    chronicleDir,
    'plugins/apple-notes/dist/index.js'
  );
  const { snapshot } = await importFromChronicle(chronicleDir, 'core/etl-sqlite/dist/index.js');

  const walDir = resolve(walDbPath, '..');
  const writer = new DatabaseSync(walDbPath);
  writer.exec('PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;');
  // Checkpoint initial row (NOTE-WAL-CHECKPOINTED), then append uncheckpointed row in -wal.
  writer.exec('PRAGMA wal_checkpoint(TRUNCATE);');
  const pendingRow = writer
    .prepare("SELECT Z_PK, ZDATA FROM ZICNOTEDATA WHERE ZNOTE = 101")
    .get();
  writer.exec(`
    INSERT INTO ZICCLOUDSYNCINGOBJECT (
      Z_PK, Z_ENT, ZIDENTIFIER, ZMARKEDFORDELETION, ZTITLE1,
      ZCREATIONDATE3, ZMODIFICATIONDATE1, ZISPASSWORDPROTECTED, ZISPINNED,
      ZFOLDER, ZACCOUNT7
    ) VALUES (
      102, 12, 'NOTE-WAL-UNCHECKPOINTED', 0, 'Uncheckpointed WAL Note',
      760000100.0, 760000200.0, 0, 0, 2, 1
    );
  `);
  writer.prepare('INSERT INTO ZICNOTEDATA (ZNOTE, ZDATA) VALUES (102, ?)').run(pendingRow.ZDATA);

  const sourceFilesBefore = readdirSync(walDir).sort();

  // 1. Direct AppleNotesExtractor read while WAL writer is open (not exclusively locked)
  const directIds = [];
  const directExt = new AppleNotesExtractor({ input: walDbPath, limit: 0 });
  try {
    await directExt.setup();
    for await (const rec of directExt.extract()) directIds.push(rec.data.id);
  } finally {
    await directExt.teardown();
  }
  const sourceFilesAfterDirect = readdirSync(walDir).sort();

  // 2. Main-file-only copy without -wal (control proving WAL loss if -wal is omitted)
  const mainOnlyDir = join(workDir, 'notes_wal_main_only');
  mkdirSync(mainOnlyDir, { recursive: true });
  const mainOnlyCopy = join(mainOnlyDir, 'NoteStore.sqlite');
  copyFileSync(walDbPath, mainOnlyCopy);
  const mainOnlyIds = [];
  const mainOnlyExt = new AppleNotesExtractor({ input: mainOnlyCopy, limit: 0 });
  try {
    await mainOnlyExt.setup();
    for await (const rec of mainOnlyExt.extract()) mainOnlyIds.push(rec.data.id);
  } finally {
    await mainOnlyExt.teardown();
  }

  // 3. Exclusive lock test: hold BEGIN EXCLUSIVE on writer, test direct extractor vs snapshot()
  writer.exec('BEGIN EXCLUSIVE;');
  let exclusiveDirectError = null;
  let exclusiveDirectIds = [];
  const lockedExt = new AppleNotesExtractor({ input: walDbPath, limit: 0 });
  try {
    await lockedExt.setup();
    for await (const rec of lockedExt.extract()) exclusiveDirectIds.push(rec.data.id);
  } catch (err) {
    exclusiveDirectError = String(err.message ?? err);
  } finally {
    await lockedExt.teardown();
  }

  // Chronicle's snapshot() copies NoteStore.sqlite + -wal into an isolated temp directory
  const snapDir = join(workDir, 'notes_wal_snapshot');
  mkdirSync(snapDir, { recursive: true });
  const snappedPath = await snapshot(walDbPath, snapDir);
  const snappedWalExists = existsSync(`${snappedPath}-wal`);
  const snapshotIds = [];
  const snapExt = new AppleNotesExtractor({ input: snappedPath, limit: 0 });
  try {
    await snapExt.setup();
    for await (const rec of snapExt.extract()) snapshotIds.push(rec.data.id);
  } finally {
    await snapExt.teardown();
  }

  writer.exec('ROLLBACK;');
  writer.close();

  // 4. Genuine exclusive locking_mode=EXCLUSIVE lock test (direct AppleNotesExtractor vs snapshot())
  const exclDir = join(workDir, 'notes_exclusive_mode_probe');
  mkdirSync(exclDir, { recursive: true });
  const exclDbPath = join(exclDir, 'NoteStore.sqlite');
  copyFileSync(walDbPath, exclDbPath);
  const exclWriter = new DatabaseSync(exclDbPath);
  exclWriter.exec('PRAGMA journal_mode=WAL; PRAGMA locking_mode=EXCLUSIVE; BEGIN EXCLUSIVE;');
  exclWriter.exec("UPDATE ZICCLOUDSYNCINGOBJECT SET ZISPINNED = 1 WHERE Z_PK = 101;");
  let lockingModeDirectError = null;
  const exclExt = new AppleNotesExtractor({ input: exclDbPath, limit: 0 });
  try {
    await exclExt.setup();
    for await (const _rec of exclExt.extract()) {
      // consume
    }
  } catch (err) {
    lockingModeDirectError = String(err.message ?? err);
  } finally {
    await exclExt.teardown();
  }
  const exclSnapDir = join(workDir, 'notes_exclusive_mode_snapshot');
  mkdirSync(exclSnapDir, { recursive: true });
  const exclSnappedPath = await snapshot(exclDbPath, exclSnapDir);
  const exclSnapshotIds = [];
  const exclSnapExt = new AppleNotesExtractor({ input: exclSnappedPath, limit: 0 });
  try {
    await exclSnapExt.setup();
    for await (const rec of exclSnapExt.extract()) exclSnapshotIds.push(rec.data.id);
  } finally {
    await exclSnapExt.teardown();
  }
  exclWriter.exec('ROLLBACK;');
  exclWriter.close();

  return {
    static_databases_declared: Boolean(AppleNotesExtractor.databases),
    expected_ids: ['NOTE-WAL-UNCHECKPOINTED', 'NOTE-WAL-CHECKPOINTED'],
    direct_wal_observed_ids: directIds,
    source_dir_unchanged_after_direct:
      JSON.stringify(sourceFilesBefore) === JSON.stringify(sourceFilesAfterDirect),
    main_file_only_copy_ids: mainOnlyIds,
    main_file_only_missed_wal: !mainOnlyIds.includes('NOTE-WAL-UNCHECKPOINTED'),
    wal_begin_exclusive_direct_error: exclusiveDirectError,
    wal_begin_exclusive_direct_ids: exclusiveDirectIds,
    locking_mode_exclusive_direct_error: lockingModeDirectError,
    locking_mode_exclusive_snapshot_ids: exclSnapshotIds,
    snapshot_copied_wal: snappedWalExists,
    snapshot_under_exclusive_lock_ids: snapshotIds,
  };
}

async function runNotesSchemaDriftProbe(chronicleDir, fixtureRoot) {
  const { AppleNotesExtractor } = await importFromChronicle(
    chronicleDir,
    'plugins/apple-notes/dist/index.js'
  );
  const cases = [
    ['legacy_column_suffix_drift', join(fixtureRoot, 'schema_legacy_suffix', 'NoteStore.sqlite')],
    ['missing_icnote_entity', join(fixtureRoot, 'schema_missing_entity', 'NoteStore.sqlite')],
    ['corrupt_metadata_blobs', join(fixtureRoot, 'schema_corrupt_meta', 'NoteStore.sqlite')],
  ];
  const results = [];
  for (const [name, dbPath] of cases) {
    if (!existsSync(dbPath)) continue;
    let setupOk = false;
    let extractError = null;
    let extractedNotes = [];
    const ext = new AppleNotesExtractor({ input: dbPath, limit: 0 });
    try {
      await ext.setup();
      setupOk = true;
      for await (const rec of ext.extract()) {
        extractedNotes.push({
          id: rec.data.id,
          body: rec.data.body,
          creator: rec.data.creator,
          lastEdit: rec.data.lastEdit,
        });
      }
    } catch (err) {
      extractError = String(err.message ?? err);
    } finally {
      await ext.teardown();
    }
    results.push({
      case: name,
      setup_succeeded_without_schema_preflight: setupOk,
      extract_error: extractError,
      extracted_count: extractedNotes.length,
      extracted_summary: extractedNotes,
    });
  }
  return results;
}

async function runAppleNotesFidelitySuite(chronicleDir, fixtureRoot, workDir, args) {
  const primaryPath = join(fixtureRoot, 'primary', 'NoteStore.sqlite');
  const primary = await runAppleNotesThreeLayer(chronicleDir, primaryPath, { includeEdits: true });

  // Also test sessionGap split on primary fixture (sessionGap = 0.5 min = 30s)
  const primaryFineGap = await runAppleNotesThreeLayer(chronicleDir, primaryPath, {
    includeEdits: true,
    sessionGap: 0.5,
  });

  // Offline Contacts negative control with isolated synthetic fake HOME
  const fakeHomeDir = join(fixtureRoot, 'fake_home');
  const contactsControl = {
    extractor_only_with_decoy_home: runIsolatedContactsSubprocess(
      chronicleDir,
      primaryPath,
      fakeHomeDir,
      'extractor_only'
    ),
    transformer_default_unauthorized_on_decoy_home: runIsolatedContactsSubprocess(
      chronicleDir,
      primaryPath,
      fakeHomeDir,
      'default_unauthorized'
    ),
    transformer_no_contact_auth_negative_control: runIsolatedContactsSubprocess(
      chronicleDir,
      primaryPath,
      fakeHomeDir,
      'no_contact_auth'
    ),
  };

  // WAL & exclusive-lock snapshot probe
  const walDbPath = join(fixtureRoot, 'wal_probe', 'NoteStore.sqlite');
  const walProbe = await runNotesWalAndLockProbe(chronicleDir, walDbPath, workDir);

  // Schema drift & corrupt metadata probe
  const schemaDrift = await runNotesSchemaDriftProbe(chronicleDir, fixtureRoot);

  // Boundary & survey probe (half-open [since, until))
  const boundaryPath = join(fixtureRoot, 'boundary', 'NoteStore.sqlite');
  const sinceIso = args['boundary-since'];
  const untilIso = args['boundary-until'];
  const boundaryAll = await runAppleNotesThreeLayer(chronicleDir, boundaryPath, {
    includeEdits: false,
  });
  const boundaryWindowed = await runAppleNotesThreeLayer(chronicleDir, boundaryPath, {
    since: sinceIso,
    until: untilIso,
    includeEdits: false,
  });
  const boundaryLimit2 = await runAppleNotesThreeLayer(chronicleDir, boundaryPath, {
    limit: 2,
    includeEdits: false,
  });

  // Scale & incremental scan benchmark (optional when scale_2k exists)
  let scaleBenchmark = null;
  const scalePath = join(fixtureRoot, 'scale_2k', 'NoteStore.sqlite');
  if (existsSync(scalePath) && args['scale-since']) {
    const { AppleNotesExtractor, AppleNotesEditsExtractor } = await importFromChronicle(
      chronicleDir,
      'plugins/apple-notes/dist/index.js'
    );
    const measure = async (ExtractorClass, opts) => {
      const t0 = performance.now();
      const ext = new ExtractorClass({ input: scalePath, ...opts });
      let rows = 0;
      let setupMs = 0;
      let extractMs = 0;
      try {
        await ext.setup();
        setupMs = performance.now() - t0;
        const t1 = performance.now();
        for await (const _rec of ext.extract()) rows++;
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
    const scaleSinceApple = scaleSince.getTime() / 1000 - 978_307_200;
    const tMeta0 = performance.now();
    const mdb = new DatabaseSync(scalePath, { readOnly: true });
    const metaRows = mdb
      .prepare(
        `SELECT ZIDENTIFIER FROM ZICCLOUDSYNCINGOBJECT
         WHERE Z_ENT = 12 AND ZCREATIONDATE3 IS NOT NULL AND coalesce(ZMARKEDFORDELETION, 0) = 0
           AND coalesce(ZMODIFICATIONDATE1, ZCREATIONDATE3) >= ?`
      )
      .all(scaleSinceApple);
    mdb.close();
    const metaMs = performance.now() - tMeta0;

    scaleBenchmark = {
      notes_full_2000: await measure(AppleNotesExtractor, { limit: 0 }),
      notes_incremental_1d: await measure(AppleNotesExtractor, { limit: 0, since: scaleSince }),
      notes_limit_10: await measure(AppleNotesExtractor, { limit: 10 }),
      edits_full_2000: await measure(AppleNotesEditsExtractor, { limit: 0 }),
      edits_incremental_1d: await measure(AppleNotesEditsExtractor, { limit: 0, since: scaleSince }),
      raw_sqlite_metadata_only_1d: {
        rows: metaRows.length,
        total_ms: Number(metaMs.toFixed(2)),
      },
    };
  }

  return {
    primary,
    primary_fine_session_gap_edits_count: primaryFineGap.edits.extracted.length,
    contacts_negative_control: contactsControl,
    wal_and_lock_probe: walProbe,
    schema_drift_probe: schemaDrift,
    boundary_and_survey: {
      since_iso: sinceIso,
      until_iso: untilIso,
      survey_without_since: boundaryAll.survey,
      survey_with_since: boundaryWindowed.survey,
      all_note_ids: boundaryAll.notes.extracted.map(r => r.data.id),
      windowed_note_ids: boundaryWindowed.notes.extracted.map(r => r.data.id),
      windowed_last_edits: Object.fromEntries(
        boundaryWindowed.notes.extracted.map(r => [r.data.id, r.data.lastEdit.at])
      ),
      limit_2_note_ids: boundaryLimit2.notes.extracted.map(r => r.data.id),
    },
    scale_benchmark: scaleBenchmark,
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

  if (suite === 'apple-notes-db') {
    const noteStorePath = args['note-store-path'];
    if (!noteStorePath) {
      console.error('--suite apple-notes-db requires --note-store-path <path>');
      process.exit(2);
    }
    const result = await runAppleNotesThreeLayer(chronicleDir, resolve(noteStorePath), {
      includeEdits: true,
    });
    console.log(
      JSON.stringify(
        {
          suite: 'apple-notes-db',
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

  if (suite === 'apple-notes-fidelity') {
    const fixtureRoot = resolve(args['fixture-root'] || workDir);
    const result = await runAppleNotesFidelitySuite(chronicleDir, fixtureRoot, workDir, args);
    console.log(
      JSON.stringify(
        {
          suite: 'apple-notes-fidelity',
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

  console.error(`Unknown suite: ${suite}`);
  process.exit(2);
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  main().catch(err => {
    console.error(err);
    process.exit(1);
  });
}
