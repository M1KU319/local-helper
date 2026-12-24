// 顶替 @qwen-code/browser-use：同样的几个方法，后面是一个不露面的 WKWebView（webview.swift），不碰 Chrome。
// 编的网页会不会被屏幕记录当成用户看过的：见 webview.swift。
// ERRAND_STUB 是测试起的一个网址：看、点、打字、列标签页、换标签页以前先去那儿问一声（POST /snapshot、/click、/fill、/tabs.list、/tabs.get、/tabs.new），它什么时候回话就什么时候往下走，
// 回的 JSON 说要怎样：{"error":"…","done":true}（报这个错，点还是点了）、{"tabs":["t1","t2"]}。没设就什么都不等。
// 快照、找东西、点得到点不到、传文件用的是 Playwright 自己送进网页的那段脚本（从装好的 playwright-core 里取出来），和真的一样；点是网页里模拟的，不是真鼠标，按键打字走网页的编辑命令。
// ERRAND_SHUT 是一个文件，有了它就是那一页给关掉了。
// page 是 browser.mjs 直接用的那个 Playwright Page 的几样：只有一个标签页，t1、t2 都是它；iframe 里的东西找不到。
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import readline from 'node:readline';
import { fileURLToPath } from 'node:url';

const HERE = fileURLToPath(new URL('.', import.meta.url)), core = fs.readFileSync(HERE + 'coreBundle.js', 'utf8');
const from = core.indexOf("source4 = '") + 'source4 = '.length, SOURCE = (0, eval)(core.slice(from, core.indexOf("';\n", from) + 1));
// 选文件的框在网页里接住：真的框要有真的鼠标才弹
const READY = `if (!window.__pw) { window.__pw = (() => { const module = {}; ${SOURCE}
  return new (module.exports.InjectedScript())(globalThis, { isUnderTest: false, sdkLanguage: 'javascript', frameSeq: 0, testIdAttributeName: 'data-testid', stableRafCount: 1, browserName: 'webkit', shouldPrependErrorPrefix: false, isUtilityWorld: false, customEngines: [] }); })();
  window.__held = []; const click = HTMLInputElement.prototype.click; HTMLInputElement.prototype.click = function () { if (this.type === 'file') window.__chooser = this; else click.call(this); }; }`;
let view, n = 0, dialog = null; const waiting = new Map(), hears = { dialog: [], download: [], request: [], requestfinished: [], requestfailed: [] }, going = new Map(), sleep = (ms) => new Promise((ok) => setTimeout(ok, ms)), J = JSON.stringify;
const fell = {};                                                    // 正在下的那几个，按名字
const events = {
  dialog: (m) => { dialog = m; hears.dialog.forEach((f) => f({ type: () => m.type, message: () => m.message })); },
  download: (m) => { const done = new Promise((ok) => { fell[m.name] = ok; }); hears.download.forEach((f) => f({ suggestedFilename: () => m.name, failure: () => done })); },
  downloaded: (m) => fell[m.name](m.error),
  request: (m) => { const r = { isNavigationRequest: () => m.kind === 'document', resourceType: () => m.kind, method: () => m.method, url: () => m.url, frame: () => 'top' }; going.set(m.id, r); hears.request.forEach((f) => f(r)); },
  requestfinished: (m) => hears.requestfinished.forEach((f) => f(going.get(m.id))) };
function send(o) {
  view ??= (() => { const p = spawn(HERE + 'local-helper-test', { stdio: ['pipe', 'pipe', 'ignore'] });
    readline.createInterface({ input: p.stdout }).on('line', (l) => { const m = JSON.parse(l); if (m.event) return events[m.event](m); const [ok, no] = waiting.get(m.id); waiting.delete(m.id); m.error ? no(new Error(m.error)) : ok(m.value); }); return p; })();
  return new Promise((ok, no) => { waiting.set(++n, [ok, no]); view.stdin.write(J({ id: n, ...o }) + '\n'); });
}
const ready = async () => { if (!(await send({ js: 'return !!window.__pw' }))) await send({ js: READY }); };
const js = async (code) => { await ready(); return JSON.parse(await send({ js: `return JSON.stringify((await (async () => { ${code} })()) ?? null)` })); };
const run = async (code) => { await ready(); return send({ run: `(() => { ${code}; return true })()` }); };     // 同步的：点了按钮页面跳走，也先回话
const told = async (what, body = {}) => (process.env.ERRAND_STUB ? (await fetch(`${process.env.ERRAND_STUB}/${what}`, { method: 'POST', body: J(body) })).json() : {});
const cut = (p, ms, what) => Promise.race([p, sleep(ms).then(() => { throw new Error(`${what}: Timeout ${ms}ms exceeded.`); })]);

// 拿住的一样东西（ElementHandle），是 __held 里的第几个；换了一张网页就没有了
const handle = (k) => {
  const on = (code) => js(`const el = window.__held[${k}]; if (!el?.isConnected) throw new Error('Element is not attached to the DOM'); ${code}`);
  const failed = (what, ms, log) => new Error(`elementHandle.${what}: Timeout ${ms}ms exceeded.\nCall log:\n  - attempting ${what} action\n${log.map((l) => `  - ${l}\n`).join('')}`);
  const h = { dispose: async () => {},
    evaluate: (fn, arg) => js(`const el = window.__held[${k}]; if (!el) throw new Error('Execution context was destroyed'); return await (${fn})(el, ${J(arg ?? null)})`),
    click: async ({ timeout = 5000, position } = {}) => {            // 和 Playwright 一样：看不见、灰着、被别的东西挡住的一直等，到了时限报错，以后也不会再点
      const now = await Promise.race([told('click', { k }), sleep(timeout).then(() => ({ error: failed('click', timeout, ['waiting for element to be visible, enabled and stable']).message }))]);
      if (now.error && !now.done) throw new Error(now.error);
      for (const until = Date.now() + timeout; ; await sleep(200)) {
        const why = await on(`const bad = (await __pw.checkElementStates(el, ['visible', 'enabled']))?.missingState; if (bad) return 'element is not ' + bad;
          el.scrollIntoViewIfNeeded(); const r = el.getBoundingClientRect(), at = ${J(position ?? null)} ? { x: r.left + el.clientLeft + ${position?.x}, y: r.top + el.clientTop + ${position?.y} } : { x: r.left + r.width / 2, y: r.top + r.height / 2 };
          const hit = __pw.expectHitTarget(at, el); if (hit !== 'done') return hit.hitTargetDescription + ' intercepts pointer events'; window.__at = at; return null`);
        if (!why) break;
        if (Date.now() > until) throw failed('click', timeout, [why]);
      }
      // 按下去：最上面的那个东西收到，焦点跟着走；新标签页不开，在这一页里去
      await run(`const el = document.elementFromPoint(window.__at.x, window.__at.y); el.closest('a')?.removeAttribute('target');
        for (const t of ['mousedown', 'mouseup']) el.dispatchEvent(new MouseEvent(t, { bubbles: true, cancelable: true, view: window }));
        el.closest('input,select,textarea,button,a[href],[tabindex],[contenteditable]')?.focus(); el.click ? el.click() : el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }))`);
      if (now.error) throw new Error(now.error);
    },
    check: () => on('el.checked || (await 0, el.click())'), setChecked: (v) => on(`el.checked === ${v} || el.click()`),
    selectOption: ({ label }) => on(`const r = __pw.selectOptions(el, [{ label: ${J(label)} }]); if (typeof r === 'string') throw new Error(r)`),
    fill: async (v) => { await told('fill'); await on(`if (__pw.fill(el, ${J(v)}) === 'needsinput') document.execCommand(${J(v)} ? 'insertText' : 'delete', false, ${J(v)})`); },
    selectText: () => on('__pw.selectText(el)'), press: (key) => on(`el.focus(); const at = el.contains(document.activeElement) ? document.activeElement : el, o = { key: ${J(key)}, bubbles: true, cancelable: true }, go = at.dispatchEvent(new KeyboardEvent('keydown', o));
      if (go && ${J(key)} === 'Backspace') document.execCommand('delete');
      if (go && ${J(key)} === 'Enter') setTimeout(() => (at.matches('button,a,summary') ? at.click() : at.matches('input') && at.form ? at.form.requestSubmit(at.form.querySelector('button:not([type=button]),input[type=submit]')) : at.matches('textarea') && document.execCommand('insertText', false, '\\n')));
      at.dispatchEvent(new KeyboardEvent('keyup', o))`),
    type: async (v) => { for (const c of v) await on(`el.focus(); const o = { key: ${J(c)}, bubbles: true, cancelable: true }; if (el.dispatchEvent(new KeyboardEvent('keydown', o))) document.execCommand('insertText', false, ${J(c)}); el.dispatchEvent(new KeyboardEvent('keyup', o))`); },
    setInputFiles: ({ name, buffer }) => on(`await __pw.setInputFiles(__pw.retarget(el, 'follow-label'), [{ name: ${J(name)}, mimeType: 'application/octet-stream', buffer: ${J(buffer.toString('base64'))} }])`) };
  return h;
};
const locator = (sel) => {
  const find = `const el = __pw.querySelector(__pw.parseSelector(${J(sel)}), document, true);`;
  return { count: () => js(`return __pw.querySelectorAll(__pw.parseSelector(${J(sel)}), document).length`), elementHandles: async () => (await js(`return __pw.querySelectorAll(__pw.parseSelector(${J(sel)}), document).map((el) => window.__held.push(el) - 1)`)).map(handle),
    elementHandle: async () => handle(await js(`${find} if (!el) throw new Error('locator.elementHandle: Timeout'); return window.__held.push(el) - 1`)) };
};
const context = { on: (what, fn) => hears[what].push(fn) };
const page = { locator, context: () => context, on: (what, fn) => hears[what].push(fn), isClosed: () => false, mainFrame: () => 'top', ariaSnapshot: async () => { await told('snapshot'); return js("return __pw.ariaSnapshotWithRefs(document.body, { mode: 'ai' }).text"); },
  evaluate: (fn, arg) => js(`return await (${fn})(${J(arg ?? null)})`),
  waitForLoadState: async () => { while ((await send({ js: 'return document.readyState' })) === 'loading') await sleep(20); },
  waitForEvent: (what, { timeout }) => cut((async () => { for (;;) { await sleep(100); if (await js('return !!window.__chooser')) { const k = await js('const el = window.__chooser; window.__chooser = null; return window.__held.push(el) - 1'); return { setFiles: (f) => handle(k).setInputFiles(f) }; } } })(), timeout, 'page.waitForEvent') };
const shut = () => Boolean(process.env.ERRAND_SHUT) && fs.existsSync(process.env.ERRAND_SHUT);
const closed = () => { if (dialog) throw new Error('A JavaScript dialog is open; call tab.getJsDialog() and accept or dismiss it before continuing'); };
const reply = (ok, text) => { dialog = null; return send({ answer: ok, text }); };
const tab = { id: 't1', context: { backend: { session: { tabs: { get: () => (shut() ? undefined : { page }) } } } }, url: () => (dialog ? '' : js('return location.href')), title: async () => { closed(); return js('return document.title'); },
  goto: async (url) => { closed(); try { return await send({ load: url }); } catch (e) { throw new Error(/WebKitErrorDomain Code=102|interrupted/.test(e.message) ? 'page.goto: Download is starting' : `page.goto: net::ERR_FAILED at ${url} ${e.message}`); } },
  getJsDialog: async () => { if (shut()) throw new Error('STALE_TAB'); return dialog && { type: dialog.type, message: dialog.message, dismiss: () => reply(false), ...(dialog.type === 'confirm' && { accept: () => reply(true) }), ...(dialog.type === 'prompt' && { defaultValue: dialog.text, accept: (text) => reply(true, text) }) }; } };
const browser = { tabs: { new: async () => { const { error } = await told('tabs.new'); if (error) throw new Error(error); return tab; }, list: async () => ((await told('tabs.list')).tabs ?? (shut() ? [] : ['t1'])).map((id) => ({ id })), get: async (id) => { await told('tabs.get', { id }); return { ...tab, id }; }, finalize: async () => {} } };
export const setupBrowserRuntime = async () => ({ browsers: { get: async () => browser } });
export const closeBrowserRuntime = async () => { view?.kill(); };
