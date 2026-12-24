// 顶替 @qwen-code/browser-use：同样的几个方法，后面是一个不露面的 WKWebView（webview.swift），不碰 Chrome。
// 编的网页会不会被屏幕记录当成用户看过的：见 webview.swift。
// ERRAND_STUB 是测试起的一个网址：看、点、打字、列标签页、换标签页以前先去那儿问一声（POST /snapshot、/click、/fill、/tabs.list、/tabs.get），它什么时候回话就什么时候往下走，
// 回的 JSON 说要怎样：{"error":"…","done":true}（报这个错，点还是点了）、{"tabs":["t1","t2"]}。没设就什么都不等。
// 快照和找东西用的是 Playwright 自己送进网页的那段脚本（从装好的 playwright-core 里取出来），和真的一样；点和打字是网页里模拟的，不是真鼠标。
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import readline from 'node:readline';
import { fileURLToPath } from 'node:url';

const HERE = fileURLToPath(new URL('.', import.meta.url)), core = fs.readFileSync(HERE + 'coreBundle.js', 'utf8');
const from = core.indexOf("source4 = '") + 'source4 = '.length, SOURCE = (0, eval)(core.slice(from, core.indexOf("';\n", from) + 1));
const READY = `if (!window.__pw) { window.__pw = (() => { const module = {}; ${SOURCE}
  return new (module.exports.InjectedScript())(globalThis, { isUnderTest: false, sdkLanguage: 'javascript', frameSeq: 0, testIdAttributeName: 'data-testid', stableRafCount: 1, browserName: 'webkit', shouldPrependErrorPrefix: false, isUtilityWorld: false, customEngines: [] }); })();
  window.alert = (m) => { window.__box = { type: 'alert', message: m }; }; }`;
let view, n = 0; const waiting = new Map(), sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));
function send(o) {
  view ??= (() => { const p = spawn(HERE + 'local-helper-test', { stdio: ['pipe', 'pipe', 'ignore'] });
    readline.createInterface({ input: p.stdout }).on('line', (l) => { const m = JSON.parse(l), [ok, no] = waiting.get(m.id); waiting.delete(m.id); m.error ? no(new Error(m.error)) : ok(m.value); }); return p; })();
  return new Promise((ok, no) => { waiting.set(++n, [ok, no]); view.stdin.write(JSON.stringify({ id: n, ...o }) + '\n'); });
}
const ready = async () => { if (!(await send({ js: 'return !!window.__pw' }))) await send({ js: READY }); };
const js = async (code) => { await ready(); return JSON.parse(await send({ js: `return JSON.stringify((await (async () => { ${code} })()) ?? null)` })); };
const run = async (code) => { await ready(); return send({ run: `(() => { ${code}; return true })()` }); };     // 同步的：点了按钮页面跳走，也先回话
const told = async (what, body = {}) => (process.env.ERRAND_STUB ? (await fetch(`${process.env.ERRAND_STUB}/${what}`, { method: 'POST', body: JSON.stringify(body) })).json() : {});
const locator = (sel) => {
  const on = (code) => js(`const el = __pw.querySelector(__pw.parseSelector(${JSON.stringify(sel)}), document, true); ${code}`), J = JSON.stringify;
  return { count: () => js(`return __pw.querySelectorAll(__pw.parseSelector(${J(sel)}), document).length`), evaluate: (fn, arg) => on(`return (${fn})(el, ${J(arg ?? null)})`),
    click: async ({ timeoutMs = 5000 } = {}) => {                    // 和 Playwright 一样：到了时限还没点就报错，以后也不会再点
      const now = await Promise.race([told('click', { sel }), sleep(timeoutMs).then(() => ({ error: `locator.click failed: locator.click: Timeout ${timeoutMs}ms exceeded.\nCall log:\n  - waiting for locator('${sel}')` }))]);
      if (!now.error || now.done) await run(`const el = __pw.querySelector(__pw.parseSelector(${J(sel)}), document, true); el.removeAttribute('target'); el.click()`);
      if (now.error) throw new Error(now.error);
    }, check: () => on('el.checked || el.click()'), setChecked: (v) => on(`el.checked === ${v} || el.click()`),
    selectOption: ({ label }) => on(`const r = __pw.selectOptions(el, [{ label: ${J(label)} }]); if (typeof r === 'string') throw new Error(r)`),
    fill: async (v) => { await told('fill'); await on(`if (__pw.fill(el, ${J(v)}) === 'needsinput') { el.value = ${J(v)}; el.dispatchEvent(new Event('input', { bubbles: true })); }`); } };
};
const tab = { id: 't1', goto: (url) => send({ load: url }), url: () => js('return location.href'), title: () => js('return document.title'),
  getJsDialog: async () => (await js('const b = window.__box; window.__box = null; return b')) ?? undefined,
  playwright: { locator, domSnapshot: async () => { await told('snapshot'); return js("return __pw.ariaSnapshotWithRefs(document.body, { mode: 'ai' }).text"); }, evaluate: (fn, arg) => js(`return (${fn})(${JSON.stringify(arg ?? null)})`),
    waitForTimeout: (ms) => sleep(Math.min(ms, 300)), waitForLoadState: async () => { while ((await send({ js: 'return document.readyState' })) === 'loading') await sleep(20); } } };
const browser = { tabs: { new: async () => tab, list: async () => ((await told('tabs.list')).tabs ?? ['t1']).map((id) => ({ id })), get: async (id) => { await told('tabs.get', { id }); return { ...tab, id }; }, finalize: async () => {} } };
export const setupBrowserRuntime = async () => ({ browsers: { get: async () => browser } });
export const closeBrowserRuntime = async () => { view?.kill(); };
